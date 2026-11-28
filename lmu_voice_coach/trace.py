"""Lap traces resampled onto a fixed distance grid."""

from __future__ import annotations

from dataclasses import dataclass

from .models import Sample

BIN_M = 2.0


@dataclass
class LapTrace:
    track: str
    car: str
    track_length_m: float
    bin_m: float
    speed: list[float]
    throttle: list[float]
    brake: list[float]
    steer: list[float]
    x: list[float]
    z: list[float]
    lateral: list[float]
    edge: list[float]
    front_slip: list[float]
    abs_on: list[float]
    coverage: float

    def bin_count(self) -> int:
        return len(self.speed)

    def dist_of(self, index: int) -> float:
        return index * self.bin_m

    def index_of(self, dist_m: float) -> int:
        n = self.bin_count()
        if n <= 0 or self.track_length_m <= 0:
            return 0
        return int(dist_m / self.bin_m) % n


def _fill_circular(values: list[float | None]) -> list[float]:
    n = len(values)
    if n == 0:
        return []
    known = [i for i, value in enumerate(values) if value is not None]
    if not known:
        return [0.0] * n
    out = [0.0] * n
    for start, end in zip(known, known[1:] + [known[0] + n]):
        left = values[start]
        right = values[end % n]
        span = max(1, end - start)
        assert left is not None and right is not None
        for step in range(span):
            blend = step / span
            out[(start + step) % n] = left + (right - left) * blend
    return out


def trace_from_samples(samples: list[Sample], bin_m: float = BIN_M) -> LapTrace | None:
    usable = [s for s in samples if s.track_length_m > 100 and not s.in_pits]
    if len(usable) < 10:
        return None
    length = usable[-1].track_length_m
    count = max(8, int(round(length / bin_m)))
    step = length / count
    buckets: list[list[Sample]] = [[] for _ in range(count)]
    for sample in usable:
        index = int(sample.lap_dist_m / length * count) % count
        buckets[index].append(sample)

    def column(name: str) -> list[float]:
        raw: list[float | None] = []
        for bucket in buckets:
            if not bucket:
                raw.append(None)
            else:
                raw.append(sum(getattr(item, name) for item in bucket) / len(bucket))
        return _fill_circular(raw)

    filled = sum(1 for bucket in buckets if bucket)
    return LapTrace(
        track=usable[-1].track,
        car=usable[-1].car,
        track_length_m=length,
        bin_m=step,
        speed=column("speed_mps"),
        throttle=column("throttle"),
        brake=column("brake"),
        steer=column("steering"),
        x=column("x"),
        z=column("z"),
        lateral=column("lateral_m"),
        edge=column("track_edge_m"),
        front_slip=column("front_slip"),
        abs_on=column("abs_active"),
        coverage=filled / count,
    )


def forward_m(start: float, end: float, length: float) -> float:
    if length <= 0:
        return 0.0
    return (end - start) % length


def signed_delta_m(current: float, reference: float, length: float) -> float:
    """Signed difference current-reference, wrapped to +/- half a lap."""
    if length <= 0:
        return current - reference
    delta = (current - reference) % length
    if delta > length / 2:
        delta -= length
    return delta


def time_between(trace: LapTrace, start_m: float, end_m: float) -> float:
    """Integrate ds/v along the lap from start to end, going forward."""
    length = trace.track_length_m
    if length <= 0:
        return 0.0
    distance = forward_m(start_m, end_m, length)
    if distance <= trace.bin_m:
        speed = max(trace.speed[trace.index_of(start_m)], 1.0)
        return distance / speed
    steps = max(1, int(distance / trace.bin_m))
    total = 0.0
    for step in range(steps):
        dist = (start_m + step * trace.bin_m) % length
        speed = max(trace.speed[trace.index_of(dist)], 1.0)
        total += trace.bin_m / speed
    return total


def iter_window(trace: LapTrace, start_m: float, end_m: float):
    n = trace.bin_count()
    if n == 0:
        return
    first = trace.index_of(start_m)
    last = trace.index_of(end_m)
    index = first
    for _ in range(n):
        yield index
        if index == last:
            break
        index = (index + 1) % n


@dataclass
class FinishedLap:
    track: str
    car: str
    lap_number: int
    lap_time_s: float
    valid: bool
    reason: str
    trace: LapTrace | None
    samples: list[Sample]


# A wrap and a lap-number change this close together are one crossing.
SAME_CROSSING_S = 1.0
# The game often publishes mLastLapTime on the frame after the line.
TIME_WAIT_S = 2.0
# One sample is not a lap.
MIN_LAP_SAMPLES = 8


def _fresh_lap_time(game_time: float, time_at_start: float | None) -> bool:
    """True when mLastLapTime has arrived and is not the value already showing."""
    if game_time <= 20.0:
        return False
    if time_at_start is None or time_at_start <= 0.0:
        return True
    return abs(game_time - time_at_start) > 0.05


class _PendingLap:
    def __init__(self, finished: FinishedLap, time_at_start: float | None, closed_t: float, duration: float, coverage: float) -> None:
        self.finished = finished
        self.time_at_start = time_at_start
        self.closed_t = closed_t
        self.duration = duration
        self.coverage = coverage


class LapBuilder:
    """Closes a lap once per crossing of the line.

    Distance wrap and a lap-number change in the same second are one finish.
    The lap is judged when mLastLapTime changes from the value it held at the
    start of the lap. Until then a complete lap with a real duration still counts.
    """

    def __init__(self) -> None:
        self.samples: list[Sample] = []
        self.prev_dist: float | None = None
        self.prev_lap: int | None = None
        self.pit_samples = 0
        self.invalid_flag = False
        self.count_one = 0
        self.moving = 0
        self.closed_t: float | None = None
        self.time_at_start: float | None = None
        self.prev_t: float | None = None
        self._pending: _PendingLap | None = None
        self._stash: FinishedLap | None = None

    def reset_lap(self) -> None:
        self.samples = []
        self.pit_samples = 0
        self.invalid_flag = False
        self.count_one = 0
        self.moving = 0
        self.time_at_start = None

    def _restarted(self, sample: Sample) -> bool:
        """The session went back to the garage, or the car was put back on the line.

        mElapsedTime only runs backwards when the session restarts. A lap
        counter that drops to 0 with the car sent back down the road is the
        same thing when the clock keeps running. A normal crossing stays in
        the second half of the lap and the clock keeps going forward.
        """
        clock = self.prev_t is not None and sample.t < self.prev_t - 0.5
        garage = (
            self.prev_lap not in (None, 0)
            and sample.lap_number == 0
            and self.prev_dist is not None
            and sample.lap_dist_m < self.prev_dist - 100.0
        )
        jumped = (
            self.prev_dist is not None
            and sample.track_length_m > 100
            and self.prev_dist <= sample.track_length_m * 0.50
            and sample.lap_dist_m < self.prev_dist - 200.0
        )
        return clock or garage or jumped

    def _flush_abandoned(self) -> FinishedLap | None:
        """Keep a lap that already crossed. Drop the half lap so it cannot join the next session.

        The new session's mLastLapTime belongs to the new session. A lap that
        was waiting on the clock is judged from its own duration.
        """
        pending = self._pending
        stashed = self._stash
        self._pending = None
        self._stash = None
        self.reset_lap()
        self.closed_t = None
        self.prev_dist = None
        self.prev_lap = None
        flushed = None
        if pending is not None:
            if pending.coverage >= 0.90 and pending.duration > 20.0 and pending.finished.trace is not None:
                flushed = self._with_time(pending, pending.duration)
            else:
                pending.finished.valid = False
                pending.finished.reason = "session restarted"
                flushed = pending.finished
        if stashed is None:
            return flushed
        if flushed is not None:
            self._stash = flushed
        return stashed

    def push(self, sample: Sample) -> FinishedLap | None:
        restarted = self._restarted(sample)
        if restarted:
            ready = self._flush_abandoned()
            finished = None
        else:
            ready = self._take_pending(sample)
            finished = None
        if not restarted and self.prev_dist is not None and sample.track_length_m > 100 and len(self.samples) >= MIN_LAP_SAMPLES:
            wrapped = (
                self.prev_dist > sample.track_length_m * 0.50
                and sample.lap_dist_m < self.prev_dist - sample.track_length_m * 0.25
            )
            # The lap counter can tick in the pits, or after a tow, without
            # the car crossing the line. That is not a finish. The wrap is
            # the crossing. A counter change in the same second is the same
            # one, so it must not close a second time.
            same = self.closed_t is not None and sample.t - self.closed_t < SAME_CROSSING_S
            if wrapped and not same:
                finished = self._close(sample)
                self.closed_t = sample.t
                self.reset_lap()
        if sample.in_pits:
            self.pit_samples += 1
        else:
            self.samples.append(sample)
            if self.time_at_start is None:
                self.time_at_start = sample.last_lap_time_s
        if sample.lap_invalid:
            self.invalid_flag = True
        if sample.speed_mps > 12:
            self.moving += 1
            if sample.count_lap == 1:
                self.count_one += 1
        self.prev_dist = sample.lap_dist_m
        self.prev_lap = sample.lap_number
        self.prev_t = sample.t
        if ready is not None and finished is not None:
            self._stash = finished
            return ready
        if ready is None and finished is None and self._stash is not None:
            stashed = self._stash
            self._stash = None
            return stashed
        return ready or finished

    def _take_pending(self, sample: Sample) -> FinishedLap | None:
        pending = self._pending
        if pending is None:
            return None
        if _fresh_lap_time(sample.last_lap_time_s, pending.time_at_start):
            self._pending = None
            return self._with_time(pending, sample.last_lap_time_s)
        if sample.t - pending.closed_t >= TIME_WAIT_S:
            self._pending = None
            if pending.coverage >= 0.90 and pending.duration > 20.0 and pending.finished.trace is not None:
                return self._with_time(pending, pending.duration)
            pending.finished.valid = False
            pending.finished.reason = "time not in yet"
            return pending.finished
        return None

    def _with_time(self, pending: _PendingLap, lap_time: float) -> FinishedLap:
        finished = pending.finished
        if finished.reason in ("out-lap", "game-invalidated", "time not counted"):
            return finished
        if lap_time > 20.0 and pending.coverage >= 0.85 and finished.trace is not None:
            finished.lap_time_s = lap_time
            finished.valid = True
            finished.reason = ""
            return finished
        if pending.coverage >= 0.90 and pending.duration > 20.0 and finished.trace is not None:
            finished.lap_time_s = pending.duration
            finished.valid = True
            finished.reason = ""
            return finished
        finished.lap_time_s = lap_time if lap_time > 20.0 else pending.duration
        finished.valid = False
        finished.reason = "incomplete" if lap_time > 20.0 else "time not in yet"
        return finished

    def _close(self, marker: Sample) -> FinishedLap | None:
        samples = list(self.samples)
        if len(samples) < MIN_LAP_SAMPLES:
            return None
        track = samples[-1].track if samples else marker.track
        car = samples[-1].car if samples else marker.car
        lap_number = self.prev_lap or marker.lap_number
        trace = trace_from_samples(samples)
        duration = max(0.0, samples[-1].t - samples[0].t) if len(samples) >= 2 else 0.0
        coverage = trace.coverage if trace is not None else 0.0
        finished = FinishedLap(
            track=track,
            car=car,
            lap_number=lap_number,
            lap_time_s=duration,
            valid=False,
            reason="",
            trace=trace,
            samples=samples,
        )
        if self.invalid_flag:
            finished.reason = "game-invalidated"
            return finished
        if self.pit_samples >= 5:
            finished.reason = "out-lap"
            return finished
        if self.moving > 20 and self.count_one / self.moving > 0.4:
            finished.reason = "time not counted"
            return finished
        if _fresh_lap_time(marker.last_lap_time_s, self.time_at_start):
            pending = _PendingLap(finished, self.time_at_start, marker.t, duration, coverage)
            return self._with_time(pending, marker.last_lap_time_s)
        self._pending = _PendingLap(finished, self.time_at_start, marker.t, duration, coverage)
        return None
