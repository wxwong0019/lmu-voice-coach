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


class LapBuilder:
    """Closes a lap when distance wraps or the lap number changes."""

    def __init__(self) -> None:
        self.samples: list[Sample] = []
        self.prev_dist: float | None = None
        self.prev_lap: int | None = None
        self.pit_samples = 0
        self.invalid_flag = False
        self.count_one = 0
        self.moving = 0

    def reset_lap(self) -> None:
        self.samples = []
        self.pit_samples = 0
        self.invalid_flag = False
        self.count_one = 0
        self.moving = 0

    def push(self, sample: Sample) -> FinishedLap | None:
        finished = None
        if self.prev_dist is not None and sample.track_length_m > 100 and self.samples:
            wrapped = (
                self.prev_dist > sample.track_length_m * 0.50
                and sample.lap_dist_m < self.prev_dist - sample.track_length_m * 0.25
            )
            lap_changed = (
                self.prev_lap is not None
                and sample.lap_number != self.prev_lap
                and sample.lap_number != 0
            )
            if wrapped or lap_changed:
                finished = self._close(sample)
                self.reset_lap()
        if sample.in_pits:
            self.pit_samples += 1
        else:
            self.samples.append(sample)
        if sample.lap_invalid:
            self.invalid_flag = True
        if sample.speed_mps > 12:
            self.moving += 1
            if sample.count_lap == 1:
                self.count_one += 1
        self.prev_dist = sample.lap_dist_m
        self.prev_lap = sample.lap_number
        return finished

    def _close(self, marker: Sample) -> FinishedLap:
        samples = list(self.samples)
        track = samples[-1].track if samples else marker.track
        car = samples[-1].car if samples else marker.car
        lap_number = self.prev_lap or marker.lap_number
        lap_time = marker.last_lap_time_s
        trace = trace_from_samples(samples)
        valid = True
        reason = ""
        if self.invalid_flag:
            valid, reason = False, "invalidated"
        elif self.pit_samples >= 5:
            valid, reason = False, "pit lap"
        elif lap_time <= 20:
            valid, reason = False, "no lap time"
        elif trace is None or trace.coverage < 0.85:
            valid, reason = False, "incomplete"
        elif self.moving > 20 and self.count_one / self.moving > 0.4:
            valid, reason = False, "time not counted"
        return FinishedLap(
            track=track,
            car=car,
            lap_number=lap_number,
            lap_time_s=lap_time,
            valid=valid,
            reason=reason,
            trace=trace,
            samples=samples,
        )
