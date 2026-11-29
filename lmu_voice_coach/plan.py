"""One signed pedal for one corner.

The corner runs forward only: brake, release, apex, exit. The mark is negative
while there is speed to shed, zero at the apex, and positive on the way out.
The target is the speed the corner's radius can hold at the grip this car has
shown, pushed toward the class limit by Aggression. A stored lap supplies the
place. It does not supply a crawl, a spin, or the speed he happened to be at.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

BIN_M = 10.0
# A chord looser than this is a straight. Tighter than this is a spin kink.
KAPPA_MIN = 0.0018
KAPPA_MAX = 0.045
# Below this gap the bend is not a stop. A fast kink lives inside it.
MIN_GAP_MPS = 4.0
# A crawl is not an apex. 13 km/h at the end of a spin does not become the corner.
STALL_MPS = 8.0
# Two stored points this close are one corner. A stall 20 m away is not.
SAME_CORNER_M = 12.0
# How far around a bend to look for its tightest radius. The entry is wider
# than the apex; the apex is the target.
CORNER_SPAN_M = 55.0
# Still this far above the apex speed, the mark is the speed left to shed.
# Inside it, the wheel may finish the release.
NEAR_TARGET_MPS = 6.0
# Until a clean lap has shown grip, the class cap is not the tyre. A cold
# out-lap was using the full GT3 figure and calling a 114 km/h apex.
OUT_LAP_GRIP = 0.75
# Below this required deceleration the bend is not worth a brake word.
MIN_DECEL = 1.6
# The brake word is this long before the point where peak decel must begin.
# It is a reaction, not a second way of moving the point down the straight.
REACTION_LEAD_S = 0.25
# The pedal has to leave its current value by this much, and stay there.
HYSTERESIS = 0.10
HYSTERESIS_S = 0.12
# A word has to be there for this long before it can be replaced. One frame
# of LIFT between throttle words is the flicker.
WORD_HOLD_S = 0.30


def _held_long_enough(elapsed: float) -> bool:
    """True once a word has been up for the dwell, within a sample of rounding."""
    return elapsed >= WORD_HOLD_S - 1e-4
# How fast the brake mark may move, per second, once the stop is on the card.
MARK_RATE = 0.60
# Brake pedal above this means the tyre is already braking. No throttle target.
BRAKE_IN_USE = 0.08
# A slide is wheelspin past this. Normal straight-line wheelspin is below it
# and does not shrink the throttle circle.
REAR_SLIP_SLIDE = 3.5
# Apex lock. The exit ceiling is a little throttle here, and full when the
# wheel is straight.
APEX_STEER = 0.55
# The stop stays this far past the apex so the trail can finish. Further
# than this, a pedal that is still down is not this stop.
TRAIL_PAST_M = 40.0
# How fast the exit mark may rise, per second. Slow enough to walk
# GENTLE, then MORE, then FULL.
EXIT_RAMP_PER_S = 0.65
# Yaw, in rad/s, past the yaw the current lateral acceleration accounts for.
# A gripped car, wheel already opening, sits near zero. One lateral-g sample
# can cross this; the card waits SLIDE_HOLD_S before it treats that as a slide.
YAW_OVER_GRIP = 0.18
SLIDE_HOLD_S = 0.12


@dataclass
class SpeedCurve:
    """Learned curvature along the lap. Empty bins are not a limit yet."""

    length_m: float
    bin_m: float = BIN_M
    observations: list[list[float]] = field(default_factory=list)
    # Tightest chord in each bin. A wide line is kept in ``observations`` for
    # the "is this a bend" test, and it must not outvote this.
    tightest: list[float] = field(default_factory=list)
    seen: int = 0
    last_dist: float | None = None
    recent: list = field(default_factory=list)
    # Best lap so far: where it was slowest, and the hardest stop he has held.
    apexes: list = field(default_factory=list)
    peak_decel: float = 0.0
    # Highest sustained lateral acceleration this car has held, m/s².
    # Only a clean lap may raise it. A stall, a spin or a slow lap must not.
    lat_peak: float = 0.0
    best_time: float | None = None
    stop_seen: int = 0
    stop_buf: list = field(default_factory=list)

    def bins(self) -> int:
        if self.length_m <= 0:
            return 0
        return max(1, int(math.ceil(self.length_m / self.bin_m)))

    def _grow(self) -> None:
        count = self.bins()
        if len(self.observations) < count:
            self.observations.extend([] for _ in range(count - len(self.observations)))
        if len(self.tightest) < count:
            self.tightest.extend(0.0 for _ in range(count - len(self.tightest)))

    def add(self, dist_m: float, kappa: float) -> None:
        if self.length_m <= 0 or kappa <= 0:
            return
        self._grow()
        index = int(dist_m / self.bin_m) % self.bins()
        bucket = self.observations[index]
        # A wider line from a slow lap must not erase the corner already learned.
        if bucket and kappa < min(bucket) * 0.75:
            # The radius reference still keeps a tighter chord already stored.
            return
        bucket.append(kappa)
        if len(bucket) > 9:
            del bucket[:-9]
        # The target uses the tightest real chord. Later wide laps stay in the
        # bucket and must not pull this back down. A spin kink is above KAPPA_MAX
        # and never gets here.
        if KAPPA_MIN < kappa <= KAPPA_MAX and kappa > self.tightest[index]:
            self.tightest[index] = kappa

    def _bin_tight(self, index: int) -> float | None:
        count = self.bins()
        if count == 0:
            return None
        index %= count
        stored = self.tightest[index] if index < len(self.tightest) else 0.0
        if KAPPA_MIN < stored <= KAPPA_MAX:
            return stored
        best = 0.0
        bucket = self.observations[index] if index < len(self.observations) else []
        for value in bucket:
            if KAPPA_MIN < value <= KAPPA_MAX and value > best:
                best = value
        return best or None

    def tight_at(self, dist_m: float) -> float | None:
        """Tightest real chord in this bin. A wide-line median does not vote.

        Neighbours are not copied in. One tight spike must not paint the
        metres beside it as the same slow corner.
        """
        self._grow()
        count = self.bins()
        if count == 0:
            return None
        return self._bin_tight(int(dist_m / self.bin_m) % count)

    def kappa_at(self, dist_m: float) -> float | None:
        """Median curvature of this metre and its neighbours. One noisy chord cannot win."""
        self._grow()
        count = self.bins()
        if count == 0 or len(self.observations) < count:
            return None
        index = int(dist_m / self.bin_m) % count
        centre = self.observations[index]
        samples: list[float] = []
        neighbour = False
        for step in (-1, 0, 1):
            bucket = self.observations[(index + step) % count]
            if step != 0 and bucket:
                neighbour = True
            samples.extend(bucket)
        # One chord in this bin is enough. A bin with nothing of its own needs
        # a neighbour on both sides, so a single spike does not paint the straight.
        if centre:
            pass
        elif neighbour and len(samples) >= 2:
            pass
        else:
            return None
        samples.sort()
        return samples[len(samples) // 2]

    def v_full(self, dist_m: float, lat_limit: float) -> float | None:
        """Safe speed at full aggression. None where the lap has not been learned."""
        kappa = self.kappa_at(dist_m)
        if kappa is None or kappa < KAPPA_MIN:
            return None
        return math.sqrt(max(lat_limit, 0.1) / kappa)

    def v_safe(self, dist_m: float, lat_limit: float, aggression: float) -> float | None:
        full = self.v_full(dist_m, lat_limit)
        if full is None:
            return None
        return full * math.sqrt(max(0.5, min(1.0, aggression)))

    def known_ahead(self, dist_m: float, length_m: float, look_m: float = 500.0) -> bool:
        """True when a stop or a measured bend is inside the brake lookahead.

        An empty stretch is not a straight. FULL or STEADY there would be a guess
        about a corner that has not been learned yet. The lookahead matches the
        furthest brake point, so a known stop is not hidden on the way in.
        """
        length = length_m if length_m > 100 else self.length_m
        if length <= 0:
            return False
        if self.apexes:
            for apex_dist, _apex_speed, _entry, _decel in self.apexes:
                ahead = (apex_dist - dist_m) % length
                behind = (dist_m - apex_dist) % length
                # Ahead: the brake point can see it. Behind: the exit of a
                # corner just driven is known, it is not a new straight.
                if ahead <= look_m or behind <= 160.0:
                    return True
        if not any(self.observations):
            return False
        self._grow()
        step = max(self.bin_m, 1.0)
        travelled = 0.0
        while travelled <= look_m:
            if self.kappa_at((dist_m + travelled) % length) is not None:
                return True
            travelled += step
        # The bend just behind is the corner we are leaving. A kink further
        # back must not make the next unseen straight look known.
        travelled = step
        while travelled <= 80.0:
            if self.kappa_at((dist_m - travelled) % length) is not None:
                return True
            travelled += step
        return False


def curve_from_points(points, length_m: float, lat_limit: float) -> SpeedCurve:
    """A curve with one dip per saved corner, for callers that still pass apexes.

    The live card does not use this. It learns curvature from the driven line.
    """
    curve = SpeedCurve(length_m=length_m)
    if length_m <= 0:
        return curve
    for point in points:
        # Two neighbouring bins, so the median smoother still sees the dip.
        dist = point.apex_m % length_m
        speed = max(8.0, point.target_mps)
        kappa = lat_limit / (speed * speed)
        curve.add(dist, kappa)
        curve.add(dist, kappa)
        # The point is a known stop. Geometry alone is one bin, which is not
        # a measured corner; the apex row is what the card brakes for.
        curve.apexes.append((dist, speed, max(speed, float(getattr(point, "entry_mps", speed) or speed)), 12.0))
    # A saved corner is a reference, not a cold out-lap.
    curve.best_time = 90.0
    return curve


def learn_curve(curve: SpeedCurve | None, samples, lat_limit: float) -> SpeedCurve:
    """Fold new samples into the curve. A spin's kink is not a corner.

    Only the new tail is walked, so a long recording stays cheap and the
    corner is known as soon as its chord exists.
    """
    if curve is None:
        curve = SpeedCurve(length_m=0.0)
    if not samples:
        return curve
    curve.length_m = samples[-1].track_length_m or curve.length_m
    curve._grow()
    start = curve.seen
    for item in samples[start:]:
        if item.track_length_m <= 100 or item.in_pits:
            continue
        last = curve.last_dist
        if last is not None and item.lap_dist_m >= last and item.lap_dist_m - last < 8.0:
            continue
        curve.recent.append(item)
        curve.last_dist = item.lap_dist_m
        if len(curve.recent) > 3:
            del curve.recent[:-3]
        if len(curve.recent) < 3:
            continue
        before, here, after = curve.recent
        if _slipped(before) or _slipped(here) or _slipped(after) or here.speed_mps < 12.0:
            continue
        if getattr(here, "lap_invalid", False) or _past_edge(before) or _past_edge(here) or _past_edge(after):
            # An off or a lap the game has already thrown out is not the radius.
            continue
        kappa = _kappa(before, here, after)
        if kappa is None or not (KAPPA_MIN < kappa < KAPPA_MAX):
            continue
        if here.speed_mps * here.speed_mps * kappa < lat_limit * 0.35:
            continue
        curve.add(here.lap_dist_m, kappa)
    curve.seen = len(samples)
    return curve


def learn_stops(curve: SpeedCurve | None, samples) -> SpeedCurve:
    """Remember the best lap's apex speeds, and how hard he can actually stop.

    The brake point is that decel aimed at those speeds. A slower lap does not
    replace the best one, and a one-frame spike is not the decel.
    """
    if curve is None:
        curve = SpeedCurve(length_m=0.0)
    if not samples:
        return curve
    # The lap builder drops its list when a lap closes. Finish the copy we kept.
    if curve.stop_seen > len(samples):
        _finish_lap(curve, curve.stop_buf)
        curve.stop_buf = []
        curve.stop_seen = 0
    cursor = curve.stop_seen
    while cursor < len(samples):
        item = samples[cursor]
        if curve.stop_buf and item.lap_dist_m < curve.stop_buf[-1].lap_dist_m - 400.0:
            _finish_lap(curve, curve.stop_buf)
            curve.stop_buf = []
        if item.track_length_m > 100:
            curve.stop_buf.append(item)
        cursor += 1
    curve.stop_seen = len(samples)
    return curve


def _lap_is_dirty(lap) -> bool:
    """An off, a spin or a stall. It must not move the reference."""
    if not lap:
        return True
    off = 0
    for sample in lap:
        if getattr(sample, "off_track", False):
            off += 1
        if not sample.in_pits and 1.0 < sample.speed_mps < STALL_MPS:
            return True
    return off / len(lap) > 0.08


def _sustained_lat(lap) -> float:
    """Lateral acceleration held for about a third of a second, in m/s²."""
    peak = 0.0
    last = len(lap) - 1
    for index, sample in enumerate(lap):
        if sample.in_pits or sample.speed_mps < 15.0:
            continue
        cursor = index
        while cursor < last and lap[cursor].t < sample.t + 0.30:
            cursor += 1
        if lap[cursor].t - sample.t < 0.22:
            continue
        window = lap[index:cursor + 1]
        # A single frame, or a slide spike, is not the grip this car holds.
        if any(abs(item.lat_g) > 2.2 for item in window):
            continue
        held = min(abs(item.lat_g) for item in window) * 9.81
        if held > peak:
            peak = held
    return peak


def _finish_lap(curve: SpeedCurve, lap) -> None:
    if len(lap) < 40 or _lap_is_dirty(lap):
        return
    peak = _sustained_decel(lap)
    if peak > curve.peak_decel:
        curve.peak_decel = peak
    lateral = _sustained_lat(lap)
    if lateral > curve.lat_peak:
        curve.lat_peak = lateral
    apexes = _lap_apexes(lap)
    duration = lap[-1].t - lap[0].t
    pits = sum(1 for sample in lap if sample.in_pits) / len(lap)
    moving = sum(1 for sample in lap if sample.speed_mps > 20.0) / len(lap)
    qualifying = 80.0 < duration < 200.0 and pits < 0.20 and moving > 0.70
    if qualifying and (curve.best_time is None or duration < curve.best_time - 0.05):
        curve.best_time = duration
        # A full lap saw the whole track. Its stops replace the list.
        curve.apexes = list(apexes)
        return
    # A harder bite at one corner raises that corner even when the lap
    # is not a new best. The apex speed stays. A gentle pass cannot lower it.
    _raise_bites(curve, apexes)
    if curve.best_time is None:
        # No full lap yet. Keep what was loaded, and add this lap's corners.
        _install_apexes(curve, apexes, authoritative=True)
        return
    # A later partial only adds a corner the best lap never drove through.
    for new in apexes:
        if new[3] < 4.0:
            continue
        if any(_apex_near(curve, new[0], old[0]) for old in curve.apexes):
            continue
        if curve.kappa_at(new[0]) is not None:
            continue
        curve.apexes.append(new)


def _raise_bites(curve: SpeedCurve, apexes) -> None:
    """A later clean pass can raise the braking this corner held.

    The whole lap does not have to be a new best. The apex speed is left
    alone, so a slow pass cannot lower the reference.
    """
    for new in apexes:
        if len(new) < 4 or new[3] < 4.0:
            continue
        for index, old in enumerate(curve.apexes):
            if not _apex_near(curve, new[0], old[0]):
                continue
            if new[3] > old[3] + 0.25:
                curve.apexes[index] = (old[0], old[1], old[2], new[3])
            break


def _apex_near(curve: SpeedCurve, dist_a: float, dist_b: float) -> bool:
    length = curve.length_m if curve.length_m > 100 else 0.0
    if length <= 0:
        return abs(dist_a - dist_b) < SAME_CORNER_M
    delta = abs((dist_a - dist_b + length * 0.5) % length - length * 0.5)
    return delta < SAME_CORNER_M


def _install_apexes(curve: SpeedCurve, apexes, *, authoritative: bool) -> None:
    """Keep a real stop. A partial lap fills a gap. It does not replace the best one.

    A slow sample that was not a stop used to take the place of the stop already
    stored. The next lap then had no brake point there.
    """
    real = [row for row in apexes if len(row) >= 4 and row[3] >= 4.0]
    if authoritative:
        kept = []
        for old in curve.apexes:
            if any(_apex_near(curve, old[0], new[0]) for new in real):
                # A newer real stop at this corner replaces whatever was stored.
                continue
            kept.append(old)
        for new in real:
            if any(_apex_near(curve, new[0], old[0]) for old in kept):
                continue
            kept.append(new)
        curve.apexes = kept
        return
    for new in real:
        if any(_apex_near(curve, new[0], old[0]) for old in curve.apexes):
            continue
        curve.apexes.append(new)


def curve_to_json(curve: SpeedCurve) -> dict:
    """The map a new session needs. Runtime buffers stay in memory."""
    observations = []
    for bucket in curve.observations:
        observations.append([round(float(value), 5) for value in bucket[-9:]])
    tightest = [round(float(value), 5) if value > KAPPA_MIN else 0.0 for value in curve.tightest]
    apexes = []
    for dist_m, apex_speed, entry_speed, decel in export_apexes(curve):
        apexes.append([
            round(float(dist_m), 1),
            round(float(apex_speed), 2),
            round(float(entry_speed), 2),
            round(float(decel), 2),
        ])
    return {
        "version": 1,
        "length_m": round(float(curve.length_m), 1),
        "bin_m": float(curve.bin_m),
        "observations": observations,
        "tightest": tightest,
        "apexes": apexes,
        "peak_decel": round(float(curve.peak_decel), 2),
        "lat_peak": round(float(getattr(curve, "lat_peak", 0.0) or 0.0), 2),
        "best_time": None if curve.best_time is None else round(float(curve.best_time), 3),
    }


def _finite(value, low: float, high: float) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number or number in (float("inf"), float("-inf")):
        return None
    if number < low or number > high:
        return None
    return number


def _drop_bad_apexes(curve: SpeedCurve) -> None:
    """Forget a stall, a straight that was stored as a corner, and a duplicate a metre away.

    The radius decides the speed. A stored crawl cannot sit on top of a bend,
    and it cannot take the place of the corner twenty metres earlier.
    """
    kept = []
    for row in curve.apexes:
        if len(row) < 4:
            continue
        dist, speed = float(row[0]), float(row[1])
        if speed < STALL_MPS:
            continue
        # The tight chord, not the wide-line median. A wide measurement used
        # to call the hold speed ~220 km/h and throw out the real apex.
        kappa = curve.tight_at(dist)
        if kappa is None:
            kappa = curve.kappa_at(dist)
        if kappa is not None and kappa < KAPPA_MIN:
            # The line here is a straight. This stored speed is not a corner.
            continue
        if kappa is not None and KAPPA_MIN <= kappa <= KAPPA_MAX:
            usable = curve.lat_peak if curve.lat_peak > 1.0 else 12.0
            hold = math.sqrt(usable / kappa)
            if speed < hold * 0.45:
                continue
        replaced = False
        for index, old in enumerate(kept):
            if _apex_near(curve, dist, old[0]):
                # One corner. A faster number from a wide line must not
                # replace the apex the radius can actually hold.
                if kappa is not None and KAPPA_MIN <= kappa <= KAPPA_MAX:
                    usable = curve.lat_peak if curve.lat_peak > 1.0 else 12.0
                    hold = math.sqrt(usable / kappa)

                    def _score(value: float, ceiling: float = hold) -> float:
                        if value > ceiling * 1.15:
                            return -1.0
                        return value

                    if _score(speed) > _score(old[1]):
                        kept[index] = row
                elif speed > old[1]:
                    kept[index] = row
                replaced = True
                break
        if not replaced:
            kept.append(row)
    curve.apexes = kept


def curve_from_json(raw: dict) -> SpeedCurve | None:
    """A stored map, ready to learn the new session on top. Empty input is nothing.

    One bad number is skipped. It must not take the session down, and a tiny
    bin size must not try to allocate the whole lap as millions of buckets.
    """
    if not isinstance(raw, dict):
        return None
    length = _finite(raw.get("length_m"), 100.0, 20000.0)
    bin_m = _finite(raw.get("bin_m") or BIN_M, 1.0, 25.0)
    if length is None or bin_m is None:
        return None
    curve = SpeedCurve(length_m=length, bin_m=bin_m)
    curve._grow()
    observations = raw.get("observations") or []
    if isinstance(observations, list):
        for index, bucket in enumerate(observations):
            if index >= len(curve.observations) or not isinstance(bucket, list):
                continue
            kept = []
            for value in bucket[:9]:
                number = _finite(value, 0.0, 1.0)
                if number is not None and number > 0.0:
                    kept.append(number)
            curve.observations[index] = kept
    tight_raw = raw.get("tightest")
    if isinstance(tight_raw, list):
        for index, value in enumerate(tight_raw):
            if index >= len(curve.tightest):
                break
            number = _finite(value, 0.0, 1.0)
            if number is not None and KAPPA_MIN < number <= KAPPA_MAX:
                curve.tightest[index] = number
    # A map saved before the tight radius was stored: the tightest chord
    # already in the bin is that radius. The median is what hid it.
    for index, bucket in enumerate(curve.observations):
        if index >= len(curve.tightest):
            break
        for value in bucket:
            if KAPPA_MIN < value <= KAPPA_MAX and value > curve.tightest[index]:
                curve.tightest[index] = value
    apexes = []
    for row in raw.get("apexes") or []:
        if not isinstance(row, (list, tuple)) or len(row) < 4:
            continue
        dist = _finite(row[0], 0.0, length)
        apex_speed = _finite(row[1], 3.0, 120.0)
        entry_speed = _finite(row[2], 3.0, 120.0)
        decel = _finite(row[3], 0.0, 40.0)
        if None in (dist, apex_speed, entry_speed, decel):
            continue
        apexes.append((dist, apex_speed, entry_speed, decel))
    curve.apexes = apexes
    peak = _finite(raw.get("peak_decel") or 0.0, 0.0, 40.0)
    curve.peak_decel = 0.0 if peak is None else peak
    lateral = _finite(raw.get("lat_peak") or 0.0, 0.0, 40.0)
    curve.lat_peak = 0.0 if lateral is None else lateral
    _drop_bad_apexes(curve)
    best = raw.get("best_time")
    if best is None:
        curve.best_time = None
    else:
        parsed = _finite(best, 40.0, 600.0)
        curve.best_time = parsed
    # seen and stop_seen stay 0 so this session's samples are learned on top.
    if not curve.apexes and not any(curve.observations):
        return None
    return curve


def curve_from_trace(trace, lat_limit: float) -> SpeedCurve | None:
    """The map implied by a best lap saved before the map itself was stored.

    Older sessions wrote best_laps.json and not the corners. The first start
    of this version would otherwise treat that car as new.
    """
    from .models import Sample

    count = trace.bin_count()
    if count < 40 or trace.track_length_m <= 100 or getattr(trace, "coverage", 0.0) < 0.5:
        return None
    samples = []
    clock = 0.0
    previous = 0.0
    for index in range(count):
        speed = max(float(trace.speed[index]), 0.5)
        dist = float(trace.dist_of(index))
        if index:
            step = (dist - previous) % trace.track_length_m
            clock += step / speed
        previous = dist
        samples.append(Sample(
            t=clock,
            lap_dist_m=dist,
            track_length_m=float(trace.track_length_m),
            speed_mps=speed,
            throttle=float(trace.throttle[index]),
            brake=float(trace.brake[index]),
            steering=float(trace.steer[index]),
            gear=3,
            rpm=0.0,
            lap_number=1,
            sector=0,
            in_pits=False,
            last_lap_time_s=0.0,
            best_lap_time_s=0.0,
            lap_invalid=False,
            track=trace.track,
            car=trace.car,
            x=float(trace.x[index]),
            z=float(trace.z[index]),
            lateral_m=float(trace.lateral[index]),
        ))
    curve = learn_curve(None, samples, lat_limit)
    curve = learn_stops(curve, samples)
    if len(curve.stop_buf) >= 40:
        _finish_lap(curve, curve.stop_buf)
        curve.stop_buf = []
        curve.stop_seen = 0
    if not any(row[3] >= 4.0 for row in curve.apexes) and not any(curve.observations):
        return None
    return curve


def export_apexes(curve: SpeedCurve) -> list:
    """Stops to write down, including a lap that has not crossed the line yet."""
    merged: list = list(curve.apexes)
    if len(curve.stop_buf) < 40:
        return merged
    scratch = SpeedCurve(length_m=curve.length_m, bin_m=curve.bin_m, apexes=list(merged))
    _install_apexes(scratch, _lap_apexes(curve.stop_buf), authoritative=False)
    return scratch.apexes


def _sustained_decel(lap) -> float:
    """The hardest stop held for about a third of a second, in m/s²."""
    peak = 0.0
    last = len(lap) - 1
    for index, sample in enumerate(lap):
        if sample.in_pits or sample.brake < 0.20 or sample.speed_mps < 15.0:
            continue
        cursor = index
        while cursor < last and lap[cursor].t < sample.t + 0.30:
            cursor += 1
        dt = lap[cursor].t - sample.t
        if dt < 0.22:
            continue
        decel = (sample.speed_mps - lap[cursor].speed_mps) / dt
        if decel > peak:
            peak = decel
    return peak


def _lap_apexes(lap) -> list:
    """The slow point of each stop, not the speed he carried on the way in."""
    found = []
    for index in range(8, len(lap) - 8):
        sample = lap[index]
        if sample.in_pits or sample.speed_mps < STALL_MPS:
            continue
        if sample.speed_mps > lap[index - 1].speed_mps or sample.speed_mps > lap[index + 1].speed_mps:
            continue
        if any(lap[other].speed_mps < sample.speed_mps - 0.4 for other in range(index - 8, index + 9) if other != index):
            continue
        earlier = lap[max(0, index - 140):index]
        if not earlier or max(item.speed_mps for item in earlier) - sample.speed_mps < 8.0:
            continue
        if found and 0 <= sample.lap_dist_m - found[-1][0] < 70.0:
            if sample.speed_mps < found[-1][1]:
                found[-1] = _stop_of(lap, index)
            continue
        found.append(_stop_of(lap, index))
    return found


def _stop_of(lap, index) -> tuple:
    """Apex, the speed he carried in, and the decel that stop actually used.

    One peak for the whole lap is the hardest stop. A lighter corner then
    has its brake point too late, and once he is already slowing the point
    moves away, so the word never comes. The entry is the start of this
    stop: the fastest point on the way in, then the first time the pedal
    goes down. A brake blip near the apex is not that start.
    """
    sample = lap[index]
    peak_i = index
    for cursor in range(index - 1, max(0, index - 400), -1):
        # A metre of lap-distance noise is not the start of the lap. Stopping
        # on it left the apex with no brake and no decel, so the next lap
        # never heard the stop.
        if lap[cursor].lap_dist_m > lap[cursor + 1].lap_dist_m + 200.0:
            break
        if lap[cursor].speed_mps >= lap[peak_i].speed_mps:
            peak_i = cursor
        elif lap[peak_i].speed_mps - lap[cursor].speed_mps > 4.0 and index - cursor > 20:
            break
    onset = None
    for cursor in range(peak_i, index):
        if lap[cursor].brake >= 0.15:
            onset = cursor
            break
    if onset is None or lap[onset].speed_mps < sample.speed_mps + 8.0:
        # No real brake on the way in, or only a blip once the car is slow.
        return (sample.lap_dist_m, sample.speed_mps, sample.speed_mps, 0.0)
    entry = lap[onset]
    gap = sample.lap_dist_m - entry.lap_dist_m
    if gap < 12.0:
        return (sample.lap_dist_m, sample.speed_mps, entry.speed_mps, 0.0)
    # The average from the first touch to the minimum includes the coast
    # after an early pedal. That made a 14 m/s² bite look like 5 m/s², so
    # the brake point sat on the early touch and aggression could not move it.
    # The bite is the hardest third of a second the pedal was actually working.
    decel = _bite_decel(lap, onset, index)
    if decel < 4.0:
        decel = (entry.speed_mps * entry.speed_mps - sample.speed_mps * sample.speed_mps) / (2.0 * gap)
    if decel < 4.0:
        return (sample.lap_dist_m, sample.speed_mps, entry.speed_mps, 0.0)
    return (sample.lap_dist_m, sample.speed_mps, entry.speed_mps, decel)


def _bite_decel(lap, onset: int, apex: int) -> float:
    """Hardest ~0.35 s of this stop while the pedal is in the bite, in m/s²."""
    peak = 0.0
    last = min(apex, len(lap) - 1)
    for index in range(onset, last):
        if lap[index].brake < 0.50:
            continue
        cursor = index
        while cursor < last and lap[cursor].t < lap[index].t + 0.35:
            cursor += 1
        dt = lap[cursor].t - lap[index].t
        if dt < 0.22:
            continue
        window = lap[index:cursor + 1]
        if min(item.brake for item in window) < 0.40:
            continue
        decel = (lap[index].speed_mps - lap[cursor].speed_mps) / dt
        if decel > peak:
            peak = decel
    return peak


def _slipped(sample) -> bool:
    return abs(getattr(sample, "rear_slip", 0.0) or 0.0) > 3.5


def _past_edge(sample) -> bool:
    """True when the car is outside the nearest edge. The far curb is not in the sample."""
    edge = abs(float(getattr(sample, "track_edge_m", 0.0) or 0.0))
    if edge < 0.5:
        return False
    return abs(float(getattr(sample, "lateral_m", 0.0) or 0.0)) > edge + 1.5


def _kappa(before, here, after) -> float | None:
    ax, az = before.x, before.z
    bx, bz = here.x, here.z
    cx, cz = after.x, after.z
    a = math.hypot(bx - ax, bz - az)
    b = math.hypot(cx - bx, cz - bz)
    c = math.hypot(cx - ax, cz - az)
    if a < 1.0 or b < 1.0 or c < 1.0:
        return None
    area = abs((bx - ax) * (cz - az) - (cx - ax) * (bz - az)) * 0.5
    return 4.0 * area / (a * b * c)


@dataclass(frozen=True)
class Pedal:
    """The only number the card shows. Negative is brake, positive is throttle."""

    signed: float
    word: str
    reason: str
    above: bool
    real_brake: bool
    distance_m: float
    safe_mps: float
    drop_firm: bool = False
    # Still this stop. The bar stays up through the trail, including at 0.
    bound: bool = False


def pedal_target(
    *,
    speed_mps: float,
    dist_m: float,
    length_m: float,
    curve: SpeedCurve | None,
    brake: float,
    lat_g: float,
    slip: float,
    off_track: bool,
    aggression: float,
    lat_limit_g: float,
    decel_g: float,
    yaw_rate: float = 0.0,
    steer: float = 0.0,
    front_slip: float = 0.0,
    throttle: float = 0.0,
    slip_rising: bool = False,
    rear_loose: bool | None = None,
    accel_g: float | None = None,
    closed_dist: float | None = None,
    committed_m: float | None = None,
) -> Pedal:
    share = max(0.5, min(1.0, aggression))
    lat_limit = max(0.8, lat_limit_g) * 9.81
    long_max = max(0.8, decel_g) * share * 9.81
    # Throttle spends the cornering budget. Rear slip below a real slide does
    # not shrink it: that wheelspin is how a straight puts the power down.
    # The braking budget stays on the brake side.
    corner_budget = lat_limit * share
    circle = corner_budget
    # The slice is what lateral g has not used. The brake he is already
    # applying does not shrink the target: the target is the whole brake,
    # and the coast branch keeps it off the throttle while the pedal is down.
    long_left = math.sqrt(max(0.0, circle * circle - (abs(lat_g) * 9.81) ** 2)) if abs(lat_g) * 9.81 < circle else 0.0

    # Rising wheelspin is already in the circle above. It is not a second
    # slide rule: a tenth of a metre per frame of longitudinal slip is how a
    # normal exit puts the power down. Callers still pass the flag.
    del slip_rising
    # None means this one sample. The card passes the held answer, so a
    # single dip in lateral g cannot zero the throttle.
    if rear_loose is None:
        loose = slip > REAR_SLIP_SLIDE or yaw_ahead(steer, yaw_rate, speed_mps, lat_g)
    else:
        loose = rear_loose
    agree = yaw_agrees(steer, yaw_rate, speed_mps, lat_g) and not loose
    chosen = _binding(
        speed_mps, dist_m, length_m, curve, lat_limit, share, long_max,
        yaw_rate=yaw_rate if agree else 0.0,
        brake=brake,
        closed_dist=closed_dist,
        committed_m=committed_m,
        accel_g=accel_g,
    )
    phase, demand, distance, safe = chosen.phase, chosen.demand, chosen.distance_m, chosen.target_mps
    if phase == "none":
        # Upcoming corner stays on ``chosen`` for the line. The card has
        # no target until the stop is the word.
        demand, distance, safe = 0.0, 0.0, 0.0
    if _not_a_stop(speed_mps, safe, steer, brake, accel_g, lat_g):
        phase, demand, distance, safe = "none", 0.0, 0.0, 0.0
    above = safe > 0.0 and speed_mps > safe + 1.0
    real = phase in ("brake", "ready") and above
    push = front_push(steer, yaw_rate, speed_mps, front_slip, slip, lat_g) and real
    bound = False

    if off_track or slip > 6.0 or (loose and not push):
        # EASE is the only slide word. The mark stays in the centre.
        signed, kind = 0.0, "slide"
    elif phase in ("brake", "ready"):
        # Past the brake point the mark is the grip the corner has not used.
        # A straight wheel is a full stop. The wheel and the lateral g take
        # it down together: BRAKE, then LIFT, then 0 at apex lock. The bar
        # stays up for the whole stop. It does not clear because the speed
        # has reached the apex target.
        bound = True
        signed = _trail_mark(long_left, long_max, steer, lat_g)
        # Well above the apex the mark follows the speed still left, so it
        # keeps falling. A mid trail used to park it near -0.47. A tyre that
        # has nothing left still releases. Close to the apex the wheel may
        # finish the release.
        if safe > 1.0 and speed_mps > safe:
            left = _speed_left_mark(speed_mps, safe)
            if signed > -0.05 and speed_mps <= safe + NEAR_TARGET_MPS:
                # At the apex speed the wheel may finish the release.
                pass
            elif signed > -0.05 and speed_mps > safe + NEAR_TARGET_MPS:
                # Lock zeroed the mark while he is still fast. Put the brake
                # back only for the slice the tyre has not already used.
                # A full circle stays at 0: that is not a release and not a
                # second full stop.
                circle_cap = long_left / max(long_max, 1.0)
                if circle_cap >= 0.15:
                    signed = max(left, -circle_cap)
            elif speed_mps > safe + NEAR_TARGET_MPS and (abs(steer) > 0.08 or abs(lat_g) > 0.50):
                signed = min(signed, left)
            elif speed_mps > safe + NEAR_TARGET_MPS:
                signed = left
            else:
                signed = max(signed, left)
        if phase == "brake" and brake >= BRAKE_IN_USE and safe > 0.0 and speed_mps <= safe + 0.05:
            # Already at the corner speed, still on the brakes, and no slower
            # stop is still in front of him. Ask him to release and carry speed.
            # The wheel can only take the mark lower.
            signed = max(signed, _release_mark(speed_mps, safe))
            kind = "trail" if signed > -0.05 else "brake"
        elif phase == "ready" and brake >= BRAKE_IN_USE:
            # The point is still ahead. LIFT keeps the card up without
            # calling BRAKE at the early pedal. The BRAKE word is the gap.
            signed, kind, bound = -0.18, "trail", False
        elif phase == "ready" and long_left >= 0.08 * long_max:
            signed, kind = -0.32, "ready"
        elif signed > -0.05:
            # Apex lock, or the circle is full. The mark is 0 and the bar stays.
            kind = "trail"
        else:
            kind = "brake"
        # A loaded tyre is not a full stop. A one-frame g spike must not
        # put the mark back to a hard brake either.
        if abs(lat_g) >= 1.32 and signed < -0.74:
            signed = -0.74
    elif not _road_known(curve, dist_m, length_m) and (
        abs(steer) < 0.10 and abs(lat_g) < 0.80 or brake >= BRAKE_IN_USE
    ):
        # Nothing learned in the brake lookahead. A straight FULL, or STEADY
        # because the pedal is down, would be a guess about that corner.
        signed, kind = 0.0, "clear"
    elif brake >= BRAKE_IN_USE:
        # The pedal is down and this is not the stop. STEADY was that snap:
        # the mark sat in the centre while his foot was still on the brake.
        signed, kind = 0.0, "clear"
    else:
        circle_frac = long_left / max(corner_budget, 1.0)
        signed = min(1.0, circle_frac, _exit_ceiling(steer))
        if signed < 0.14:
            signed, kind = 0.0, "grip"
        else:
            kind = "go"
    word, reason = _label(signed, kind, real, above, distance)
    # A full circle zeros the mark. With the pedal still down that used to
    # clear the word, so the bar went blank in the middle of the stop.
    if (
        word == ""
        and reason == "trail"
        and brake >= BRAKE_IN_USE
        and phase == "brake"
        and above
        and abs(lat_g) >= 1.20
    ):
        # The tyre is full and he is still above the apex. A light word
        # keeps the card up. Wheel lock at the apex is left at nothing.
        word = "LIFT"
        if signed > -0.05:
            signed = -0.18
    # Full circle, and this sample is not a stop. A firm mark must not linger.
    drop_firm = word == "STEADY" and abs(lat_g) >= 1.20 and phase == "none"
    return Pedal(signed, word, reason, above, real, distance, safe, drop_firm, bound)


def _chord_of_stored_apex(curve, dist, length, travelled, kappa_target) -> bool:
    """True when this chord is the radius of a stop already stored.

    The tight bins start before the speed minimum. Calling them on their own
    used the lap's hardest decel instead of the bite this stop held.
    """
    if curve is None or length <= 100:
        return False
    at = (dist + travelled) % length
    for apex_dist, apex_speed, _entry, apex_decel in curve.apexes:
        if apex_decel < 4.0:
            continue
        delta = abs((at - apex_dist + length * 0.5) % length - length * 0.5)
        if delta > 80.0:
            continue
        if kappa_target >= apex_speed - 2.0:
            return True
    return False


def _slower_apex_not_yet_due(speed, dist, length, curve, long_max, share, lat_limit, travelled, kappa_target) -> bool:
    """True when this wider bin is the entry of a slower apex whose point is still ahead."""
    if curve is None or length <= 0:
        return False
    for apex_dist, apex_speed, _entry, apex_decel in curve.apexes:
        if apex_decel < 4.0 or apex_speed < STALL_MPS:
            continue
        ahead = (apex_dist - dist) % length
        if ahead > length * 0.5 or not (8.0 <= ahead <= 220.0):
            continue
        target = _grip_speed(curve, apex_dist, lat_limit, share, apex_speed, length)
        if target is None or target >= kappa_target - 1.0:
            continue
        held = _braking_decel(long_max, share, apex_decel)
        gap = _stopping_distance(speed, target, held) + speed * REACTION_LEAD_S
        # His point for the real apex is still in front of him, and this bin
        # is not past that apex.
        if ahead > gap and travelled < ahead:
            return True
    return False


def _slower_stop_still_ahead(speed, dist, length, curve, long_max, share, lat_limit) -> bool:
    """A stop in front of the car still wants a lower speed.

    The apex just passed can already be at its own target while the car is
    still braking for a slower one ahead. Releasing on the passed apex is a
    lift in the middle of that stop.
    """
    if curve is None or length <= 0:
        return False
    for apex_dist, apex_speed, _entry_speed, apex_decel in curve.apexes:
        if apex_decel < 4.0:
            continue
        ahead = (apex_dist - dist) % length
        if ahead > length * 0.5 or ahead < 8.0:
            continue
        target = _grip_speed(curve, apex_dist, _usable_lat(curve, lat_limit), share, apex_speed)
        if target is None or speed <= target + 1.0:
            continue
        held = _braking_decel(long_max, share, apex_decel)
        gap = _stopping_distance(speed, target, held) + speed * REACTION_LEAD_S
        if 8.0 <= ahead <= gap:
            return True
    return False


def _braking_decel(long_max: float, share: float, peak: float) -> float:
    """Metres per second squared for the brake point.

    ``peak`` is the decel this stop held, not the hardest moment on the lap.
    The class figure is the cap. Aggression scales it, so a higher setting
    puts the point later. With nothing measured, the class times the
    aggression is the whole decel.
    """
    class_cap = long_max / max(share, 0.5)
    if peak > 1.0:
        return min(class_cap, peak * share)
    return long_max


def _speed_left_mark(speed: float, target: float) -> float:
    """Brake still justified by the speed above the apex. 0 when he is there.

    This is the share of his kinetic energy that is still above the apex
    speed. It falls as he slows, with the wheel straight.
    """
    if speed <= target or speed < 1.0:
        return 0.0
    remain = 1.0 - (target / speed) ** 2
    return -min(1.0, max(0.0, remain))


def _release_mark(speed: float, target: float) -> float:
    """Light brake once he is already at the corner speed. Closer to 0 the slower he is.

    The word for this band is LIFT: release the pedal and carry the speed.
    It stays above the LIFT line so the bar does not vanish.
    """
    under = max(0.0, target - speed)
    return -max(0.08, 0.28 - min(0.20, under * 0.02))


def _trail_mark(long_left: float, long_max: float, steer: float, lat_g: float) -> float:
    """Brake left after the brake point. 0 is nothing, -1 is a full stop.

    The circle is what lateral g has not used. The wheel takes the rest:
    full at a straight wheel, nothing at apex lock.
    """
    # Lateral g is already out of long_left. A second cap on lat_g snapped the mark.
    del lat_g
    circle = long_left / max(long_max, 1.0)
    wheel = max(0.0, 1.0 - abs(steer) / APEX_STEER)
    # Both spend the same grip. The mark is whatever is left, so it falls as
    # the wheel turns and as lateral g rises. A step at one lateral-g value
    # snapped a firm brake to a fixed trail and then jumped back.
    return -min(1.0, max(0.0, circle), wheel)


def _road_known(curve: SpeedCurve | None, dist_m: float, length_m: float) -> bool:
    if curve is None:
        return False
    return curve.known_ahead(dist_m, length_m)


def _stopping_distance(speed: float, target: float, decel: float) -> float:
    """Metres of braking at ``decel`` to arrive at ``target``."""
    if speed <= target or decel < 0.5:
        return 0.0
    return (speed * speed - target * target) / (2.0 * decel)


def _usable_lat(curve, lat_limit: float) -> float:
    """Grip for the apex speed. A clean lap's sustained load wins, then the class.

    With no clean lap yet the class cap is too much: a cold out-lap was aimed
    at 114 km/h. A single-frame spike never gets stored in ``lat_peak``.
    """
    demonstrated = float(getattr(curve, "lat_peak", 0.0) or 0.0) if curve is not None else 0.0
    if demonstrated > 1.0:
        return min(lat_limit, demonstrated)
    if curve is None or getattr(curve, "best_time", None) is None:
        return lat_limit * OUT_LAP_GRIP
    return lat_limit


def _speed_for_kappa(kappa: float, usable: float, share: float) -> float:
    return math.sqrt(max(usable, 0.1) / kappa) * math.sqrt(max(0.5, min(1.0, share)))


def _tight_kappa(curve, dist: float, length: float) -> float | None:
    """The tightest real bend within this corner, not the wider bin beside it.

    The entry of a hairpin is a 60 m arc. The apex is half that. Using the
    entry made the target 114 km/h and the release arrived 50 km/h early.
    """
    if curve is None:
        return None
    if length <= 100:
        kappa = curve.tight_at(dist)
        return kappa if kappa is not None and kappa >= KAPPA_MIN else None
    best = None
    step = max(curve.bin_m, 1.0)
    travelled = -CORNER_SPAN_M
    while travelled <= CORNER_SPAN_M:
        kappa = curve.tight_at((dist + travelled) % length)
        if kappa is not None and KAPPA_MIN <= kappa <= KAPPA_MAX and (best is None or kappa > best):
            best = kappa
        travelled += step
    return best


def _apex_chord(curve, dist: float, length: float) -> bool:
    """True when a chord has been measured on the apex, not only on the entry.

    The entry is a wide arc. Using it before the apex exists called a
    67 km/h stop a 178 km/h bend.
    """
    if curve is None:
        return False
    span = curve.length_m if curve.length_m > 100 else length
    if span <= 100:
        return curve._bin_tight(int(dist / max(curve.bin_m, 1.0))) is not None
    step = max(curve.bin_m, 1.0)
    travelled = -20.0
    while travelled <= 20.0:
        if curve._bin_tight(int(((dist + travelled) % span) / step)) is not None:
            return True
        travelled += step
    return False


def _grip_speed(curve, dist, lat_limit: float, share: float, stored: float, length: float = 0.0) -> float | None:
    """Speed the tightest radius of this corner can hold.

    With no apex chord yet, a real stored stop is the stand-in. A wide entry
    must not replace it. Once the apex has been measured, that radius is the
    target, including when it is faster than the speed he happened to carry.
    A stall is neither.
    """
    span = length if length > 100 else (curve.length_m if curve is not None else 0.0)
    if _apex_chord(curve, dist, span):
        kappa = _tight_kappa(curve, dist, span)
        if kappa is not None:
            # ``lat_limit`` is already the usable grip. Callers apply the out-lap
            # factor once, so a cold lap is not discounted twice.
            return _speed_for_kappa(kappa, lat_limit, share)
    if stored >= STALL_MPS:
        return stored
    return None


def _corner_targets(curve, dist: float, length: float, look: float, lat_limit: float, share: float):
    """One target per bend ahead: its tightest radius, at that radius's distance.

    A wider bin closer to the car used to win on its own, so the hairpin was
    braked as a 114 km/h kink. The bins of one corner share the slow apex.
    """
    if curve is None or length <= 100:
        return []
    step = max(curve.bin_m, 1.0)
    found = []
    travelled = step
    while travelled <= look:
        kappa = curve.tight_at((dist + travelled) % length)
        if kappa is not None and KAPPA_MIN <= kappa <= KAPPA_MAX:
            found.append((travelled, kappa))
        travelled += step
    if not found:
        return []
    groups = [[found[0]]]
    for item in found[1:]:
        if item[0] - groups[-1][-1][0] <= step * 2.5:
            groups[-1].append(item)
        else:
            groups.append([item])
    corners = []
    for group in groups:
        peak = max(item[1] for item in group)
        # The first metre that is actually this tight. A constant arc must not
        # put its apex at the far end, or the brake point lands inside the bend.
        # One bin is a spike. A corner is a run of chords.
        if len(group) < 2:
            continue
        tight = [item for item in group if item[1] >= peak * 0.95]
        apex_at = tight[0][0]
        corners.append((apex_at, _speed_for_kappa(peak, lat_limit, share)))
    return corners


def _not_a_stop(speed: float, target: float, steer: float, brake: float, accel_g: float | None, lat_g: float = 0.0) -> bool:
    """A straight he is still building, or a bend he is already holding.

    The first is a target next to his present speed with the wheel centred
    and the car accelerating. The second is a target far below a speed he is
    holding, pedal up, with the wheel already in the corner. A straight
    approach to a slower corner is still a stop.
    """
    if accel_g is None or target <= 1.0 or speed < 8.0:
        return False
    straight = abs(steer) < 0.10 and abs(lat_g) < 0.80
    loaded = abs(steer) >= 0.10 or abs(lat_g) >= 0.80
    accelerating = accel_g > 0.20
    steady = abs(accel_g) <= 0.25 and brake < BRAKE_IN_USE
    near = speed * 0.82 <= target <= speed * 1.08
    if straight and accelerating and near:
        return True
    # A bend he is already holding, only a little under its radius, is not a stop.
    # The Fuji sweeper was braked at 174 km/h for a 150 km/h arc.
    if loaded and steady and target < speed * 0.92:
        return True
    return False


def _closed_corner(dist: float, length: float, closed) -> bool:
    if closed is None or length <= 100:
        return False
    delta = abs((dist - float(closed) + length * 0.5) % length - length * 0.5)
    return delta < SAME_CORNER_M + 8.0


@dataclass(frozen=True)
class Bind:
    """The corner the pedal and the look-ahead line both use.

    ``phase`` is ``brake`` only when the stop should be on the card. The
    target and the decel are filled for the upcoming corner even when the
    word is not brake yet, so the line can color the distance ahead.
    """

    phase: str
    demand: float
    distance_m: float
    target_mps: float
    decel: float = 0.0
    apex_m: float = 0.0


_NONE = Bind("none", 0.0, 0.0, 0.0)


def _binding(speed, dist, length, curve, lat_limit, share, long_max, yaw_rate=0.0, brake=0.0, closed_dist=None, committed_m=None, accel_g=None) -> Bind:
    """Where peak decel must begin, and the decel the mark should show now.

    The word is not 'the average from here is already half the budget'. That
    fires hundreds of metres early. It is the point at which his decel, capped
    by the class budget, has to start if he is going to make the target speed.
    The target is the speed the corner's radius can hold at this car's grip.
    A stored speed is only the stand-in until that radius has been measured.
    Live yaw is the same rule for a corner that has not been learned yet.
    """
    if speed < 8.0 or length <= 0:
        return _NONE
    lat_limit = _usable_lat(curve, lat_limit)
    decel = _braking_decel(long_max, share, 0.0 if curve is None else curve.peak_decel)
    step = curve.bin_m if curve is not None else BIN_M
    # A gentle stop starts further out than the distance to halt at peak decel.
    # That shorter window hid the point, so a known corner stayed STEADY while
    # he was already on the brakes. The gap test below is what places the call.
    look = 600.0
    lead = speed * REACTION_LEAD_S
    best_slack = None
    # phase, demand, travelled, target, decel, apex
    best = ("none", 0.0, 0.0, 0.0, 0.0, 0.0)
    # Pedal down for a known corner whose point has not arrived.
    # (ahead, target, decel, apex, demand). The nearest one.
    early = None

    def consider(travelled: float, target: float) -> None:
        nonlocal best_slack, best
        if travelled < 5.0 or target <= 0.0 or speed <= target + MIN_GAP_MPS:
            return
        need = _stopping_distance(speed, target, decel)
        if need < 5.0:
            return
        # Positive once the brake point, including the reaction, has arrived.
        slack = need + lead - travelled
        if best_slack is not None and slack <= best_slack:
            return
        demand = (speed * speed - target * target) / (2.0 * travelled)
        if demand < MIN_DECEL and slack < 0.0:
            return
        best_slack = slack
        apex_m = (dist + travelled) % length if length > 0 else dist + travelled
        best = ("pending", demand, travelled, target, decel, apex_m)

    learned_corner = False
    if curve is not None:
        for travelled, target in _corner_targets(curve, dist, length, look, lat_limit, share):
            # A wider arc just before a known slower apex is that corner's
            # entry, not a separate stop. Braking it early was the 114 km/h call.
            if _slower_apex_not_yet_due(speed, dist, length, curve, long_max, share, lat_limit, travelled, target):
                continue
            # The same stop's radius, measured a few bins before the speed
            # minimum. The apex row carries that stop's bite. A second call
            # here used the hardest stop on the lap and moved the point.
            if _chord_of_stored_apex(curve, dist, length, travelled, target):
                continue
            learned_corner = True
            consider(travelled, target)
        for apex_dist, apex_speed, _entry_speed, apex_decel in curve.apexes:
            raw_ahead = (apex_dist - dist) % length
            # Positive before the apex, negative just after it. A full-lap
            # wrap is not "3 m short of the apex".
            ahead = raw_ahead if raw_ahead <= length * 0.5 else raw_ahead - length
            # The brake phase ends at the apex. Past it, this corner is the exit.
            if ahead > look or ahead < 0.0:
                continue
            if _closed_corner(apex_dist, length, closed_dist):
                continue
            target = _grip_speed(curve, apex_dist, lat_limit, share, apex_speed, length)
            if target is None:
                continue
            if apex_decel < 4.0:
                # The onset was not a real stop. Keep the class budget.
                if ahead >= 3.0:
                    consider(max(ahead, step), target)
                continue
            # The distance is from the speed he has now, at the decel this
            # stop actually held. The single hardest third of a second on the
            # lap is a different corner: using it here put the call after the
            # pedal. Aggression scales that decel and the class caps it. A
            # slower lap is a shorter gap because the speed is lower. The
            # reaction is only added on top. The stop's own average already
            # includes the time the brake takes to build.
            held = _braking_decel(long_max, share, apex_decel)
            gap = _stopping_distance(speed, target, held) + lead
            pedal_down = brake >= BRAKE_IN_USE
            if speed > target and ahead > 1.0:
                demand = (speed * speed - target * target) / (2.0 * ahead)
            else:
                demand = 0.0
            # The call is this corner's own bite, times aggression, under the
            # class cap. A pedal that went down early is not the call: that
            # is what put BRAKE 115 m out at a 37 m gap. Once the point has
            # been reached, the trail stays up inside 80 m, and a stop the
            # card has already committed stays up as the gap shrinks.
            same = (
                committed_m is not None
                and length > 100
                and abs((apex_dist - float(committed_m) + length * 0.5) % length - length * 0.5) < SAME_CORNER_M + 8.0
            )
            held_stop = same and pedal_down and ahead >= 0.0
            # Within a few metres of the bite's gap this is the stop, even
            # when one sample is still just outside it. Further out, the
            # pedal is early: 115 m is not a 37 m gap. Near the apex speed
            # the trail stays up inside 80 m so the release is not dropped.
            near_point = pedal_down and 0.0 <= ahead <= gap + 8.0
            # The release stays up through the last 80 m, including once he
            # is slower than the apex. It does not pull the call out: that
            # is near_point, which is the bite's gap.
            near_apex = (
                pedal_down
                and 0.0 <= ahead <= 80.0
                and speed <= target + 12.0
                and speed >= 8.0
                and apex_decel >= 13.0
            )
            trail = near_point or near_apex
            if ahead > gap and not held_stop and not trail:
                # Not the call yet. Keep the corner so the line can color
                # the distance. A lesser bend must not take its place.
                slack = gap - ahead
                if best_slack is None or slack > best_slack:
                    best_slack = slack
                    best = ("pending", demand, max(ahead, 0.0), target, held, apex_dist)
                if (
                    pedal_down
                    and speed > target + MIN_GAP_MPS
                    and 8.0 <= ahead <= 220.0
                    and (early is None or ahead < early[0])
                ):
                    early = (ahead, target, held, apex_dist, demand)
                continue
            # Inside the stop. Being within 4 m/s of the apex speed, or within
            # 3 m of the apex, used to drop the binding while the pedal was
            # still down. Keep it until the pedal is up. The wheel takes the
            # mark to 0; it does not clear the card.
            if not pedal_down and (speed <= target + MIN_GAP_MPS or ahead < 3.0):
                continue
            slack = gap - ahead
            if (held_stop or trail) and slack < 0.0:
                slack = 0.0
            if best_slack is not None and slack <= best_slack:
                continue
            best_slack = slack
            best = ("pending", demand, max(ahead, 0.0), target, held, apex_dist)
    # Yaw is only for a bend the map has not learned. A wide arc he is on
    # must not replace the tight apex still ahead.
    live = None if learned_corner else _yaw_speed(speed, yaw_rate, lat_limit, share)
    if live is not None and speed > live + MIN_GAP_MPS:
        ahead = max(18.0, min(40.0, speed * 0.45))
        if not _slower_apex_not_yet_due(
            speed, dist, length, curve, long_max, share, lat_limit, ahead, live,
        ):
            consider(ahead, live)
    phase, demand, travelled, target, used_decel, apex_m = best
    due = phase == "pending" and best_slack is not None and best_slack >= 0.0
    if due:
        return Bind("brake", demand, travelled, target, used_decel, apex_m)
    if early is not None:
        # Known corner, pedal already down, point still ahead. The card
        # stays up. The BRAKE word waits for the bite's gap.
        ahead, target, held, apex, demand = early
        return Bind("ready", demand, ahead, target, held, apex)
    # The lap that is still learning the corner has no apex row yet.
    # A pedal already down for a real stop stays on the card. A wide chord
    # is not used as the apex speed.
    started = _learning_stop(
        speed, dist, length, curve, lat_limit, share, long_max, brake, accel_g, committed_m,
    )
    if started is not None:
        return started
    if phase != "pending":
        return _NONE
    return Bind("none", demand, travelled, target, used_decel, apex_m)


def _tight_just_driven(curve, dist, length, lat_limit, share, speed):
    """Slowest tight chord in the last 40 m, if it is still a real stop under him."""
    if curve is None or length <= 100:
        return None
    best = None
    step = max(curve.bin_m, 1.0)
    back = 0.0
    while back <= 40.0:
        kappa = curve._bin_tight(int(((dist - back) % length) / step))
        if kappa is not None:
            hold = _speed_for_kappa(kappa, lat_limit, share)
            if speed > hold + MIN_GAP_MPS and (best is None or hold < best[0]):
                best = (hold, back)
        back += step
    return best


def _learning_stop(speed, dist, length, curve, lat_limit, share, long_max, brake, accel_g, committed_m):
    """The stop under a pedal, before this lap has stored the apex.

    Returns a bind, or None when this is not a stop he has started.
    """
    if curve is None or length <= 100 or speed < 15.0 or brake < 0.20:
        return None
    # A map that already has corners places the call from those corners.
    # This path is only the lap that has not stored one yet. A pedal on a
    # known straight is not a new stop.
    if getattr(curve, "apexes", None):
        return None
    # Accelerating with a light pedal is not a stop. The first sample of a
    # real stop can still read flat, so only a clear acceleration is out.
    if accel_g is not None and accel_g > 0.15 and brake < 0.75:
        return None
    decel = _braking_decel(long_max, share, 0.0 if curve is None else getattr(curve, "peak_decel", 0.0) or 0.0)
    tight = None
    if curve is not None:
        for travelled, target in _corner_targets(curve, dist, length, 220.0, lat_limit, share):
            if speed <= target + MIN_GAP_MPS:
                # Already at what this chord can hold. A wide line is not the apex.
                continue
            demand = (speed * speed - target * target) / (2.0 * max(travelled, 1.0))
            if demand < MIN_DECEL:
                continue
            if tight is None or travelled < tight[0]:
                tight = (travelled, target, demand)
        # The apex chord is often just behind the car once he has turned in.
        # Ahead-only search never sees it, so the stop kept a blank target.
        behind = _tight_just_driven(curve, dist, length, lat_limit, share, speed)
        if behind is not None and (tight is None or behind[0] < tight[1]):
            hold, back = behind
            travelled = max(8.0, 12.0 - back) if back < 12.0 else 8.0
            demand = (speed * speed - hold * hold) / (2.0 * travelled)
            if demand >= MIN_DECEL and speed > hold + MIN_GAP_MPS:
                tight = (travelled, hold, demand)
    if tight is not None:
        travelled, target, demand = tight
        apex = (dist + travelled) % length
        return Bind("brake", demand, travelled, target, decel, apex)
    # A moderate stop with no measured apex is not called from 100 m out.
    # The hairpin is entered well above this. 150 km/h (the 3683 stop) is
    # under it, so that call waits for the bite instead of firing at 115 m.
    # Once a fast stop is committed, it stays up as the speed falls.
    # A commitment that is already under the car is the stop he just
    # finished. It must not start a new one on the exit.
    if speed < 45.0:
        still_ahead = False
        if committed_m is not None and length > 100:
            raw = (float(committed_m) - dist) % length
            signed = raw if raw <= length * 0.5 else raw - length
            still_ahead = 8.0 <= signed <= 220.0
        if not still_ahead:
            # Corner not learned, and not a hairpin entry. LIFT keeps the
            # card up. BRAKE waits until this stop's bite says the point
            # is here, which a later lap can know.
            return Bind("ready", decel, 80.0, 0.0, decel, (dist + 80.0) % length)
    ahead = None
    if committed_m is not None:
        raw = (float(committed_m) - dist) % length
        signed = raw if raw <= length * 0.5 else raw - length
        if 8.0 <= signed <= 220.0:
            ahead = signed
    if ahead is None:
        # Far enough that a hairpin's pedal is up before this guess runs out.
        # Reaching it early turned the line green while the bar was still BRAKE.
        ahead = 220.0
    # No measured apex yet. The card stays on the stop; the speed is not invented.
    return Bind("brake", decel, ahead, 0.0, decel, (dist + ahead) % length)


def look_bind(
    *,
    speed_mps: float,
    dist_m: float,
    length_m: float,
    curve: SpeedCurve | None,
    brake: float,
    aggression: float,
    lat_limit_g: float,
    decel_g: float,
    yaw_rate: float = 0.0,
    steer: float = 0.0,
    lat_g: float = 0.0,
    slip: float = 0.0,
    closed_dist: float | None = None,
    committed_m: float | None = None,
    accel_g: float | None = None,
) -> Bind:
    """Same corner, same apex speed, and same braking strength as the card.

    The line paints from this. It does not keep a second target.
    """
    share = max(0.5, min(1.0, aggression))
    lat_limit = max(0.8, lat_limit_g) * 9.81
    long_max = max(0.8, decel_g) * share * 9.81
    loose = slip > REAR_SLIP_SLIDE or yaw_ahead(steer, yaw_rate, speed_mps, lat_g)
    agree = yaw_agrees(steer, yaw_rate, speed_mps, lat_g) and not loose
    return _binding(
        speed_mps, dist_m, length_m, curve, lat_limit, share, long_max,
        yaw_rate=yaw_rate if agree else 0.0,
        brake=brake,
        closed_dist=closed_dist,
        committed_m=committed_m,
        accel_g=accel_g,
    )


def _target_speed(curve: SpeedCurve, dist_m: float, curve_speed: float) -> float:
    """The radius is the target. A stored speed fills in only where it was not measured.

    A crawl stored next to a bend used to pull the whole bin down to the crawl.
    """
    if curve_speed > 1.0:
        return curve_speed
    target = curve_speed
    if curve.length_m <= 0:
        return target
    for apex_dist, apex_speed, _entry_speed, _apex_decel in curve.apexes:
        if apex_speed < STALL_MPS:
            continue
        delta = abs((apex_dist - dist_m + curve.length_m * 0.5) % curve.length_m - curve.length_m * 0.5)
        if delta <= curve.bin_m and (target <= 1.0 or apex_speed < target):
            target = apex_speed
    return target


def _yaw_speed(speed: float, yaw_rate: float, lat_limit: float, share: float) -> float | None:
    """Safe speed of the radius the car is rotating on, or nothing on a straight.

    A fast kink he is only a few km/h over does not qualify: the same gap the
    learned curve uses, and only once the yaw is a real bend.
    """
    # Under 35 m/s a small yaw is a hairpin he is already in, not the
    # fast kink a first sighting has to warn for. Those stay on the curve.
    if speed < 35.0 or abs(yaw_rate) < 0.22:
        return None
    kappa = abs(yaw_rate) / speed
    if not (KAPPA_MIN < kappa < KAPPA_MAX):
        return None
    return math.sqrt(max(lat_limit, 0.1) / kappa) * math.sqrt(max(0.5, min(1.0, share)))


def yaw_over_grip(speed: float, yaw: float, lat_g: float) -> float:
    """How far yaw is past the lateral acceleration the tyres are making.

    A car on its tyres has lateral acceleration about equal to speed times
    yaw, so this is near zero while the wheel is opening on exit. A rear
    that has let go keeps rotating after the lateral g falls away.
    """
    if speed < 8.0:
        return 0.0
    supported = abs(lat_g) * 9.81 / speed
    return abs(yaw) - supported


def _opposite_lock(steer: float, yaw: float) -> bool:
    """The wheel is against the rotation. That is the rear, not road noise."""
    return abs(steer) >= 0.05 and steer * yaw < 0.0 and abs(yaw) > 0.40


def yaw_ahead(steer: float, yaw: float, speed: float, lat_g: float = 0.0) -> bool:
    """This sample has the rear rotating past the grip it still has.

    A nearly straight wheel with a small yaw is road noise. Opposite lock
    counts once the yaw is real. Yaw merely larger than the steering does
    not: that is how a gripped exit looks.
    """
    if abs(yaw) < 0.30:
        return False
    if _opposite_lock(steer, yaw):
        return True
    return yaw_over_grip(speed, yaw, lat_g) > YAW_OVER_GRIP


def yaw_agrees(steer: float, yaw: float, speed: float, lat_g: float = 0.0) -> bool:
    """Live yaw may lower the safe speed while the rear is still holding.

    Agreeing means the same direction. It does not mean the yaw matches the
    wheel's magnitude: the wheel opens before the car does.
    """
    if abs(yaw) < 0.22 or abs(steer) < 0.08:
        return False
    if steer * yaw <= 0:
        return False
    if yaw_ahead(steer, yaw, speed, lat_g):
        return False
    return True


def front_push(
    steer: float,
    yaw: float,
    speed: float,
    front_slip: float,
    rear_slip: float,
    lat_g: float = 0.0,
) -> bool:
    """Fronts locking, rear still holding.

    front_slip is how far the front wheels are slower than the car, in m/s.
    It is lockup, not a lateral slip angle, and it is never negative.
    A front that only pushes sideways, with the wheels still rolling, is not
    this signal. That car is still gripped, so the brake comes from the
    safe speed on its own.
    """
    if rear_slip >= 2.0 or front_slip < 1.2:
        return False
    if yaw_ahead(steer, yaw, speed, lat_g):
        return False
    if abs(steer) < 0.12 or steer * yaw < 0.0:
        return False
    return True


class RearSlide:
    """Whether the card may treat the rear as loose.

    Wheelspin past the slide line, and opposite lock, are immediate. Yaw
    that merely exceeds the grip has to last a tenth of a second. One
    lateral-g sample dips that far on a car that is still on its tyres.
    The same timestamp returns the same answer, so the card and the glass agree.
    """

    def __init__(self) -> None:
        self.since: float | None = None
        self.active: bool = False
        self.seen_t: float | None = None

    def update(
        self,
        now_t: float | None,
        steer: float,
        yaw: float,
        speed: float,
        lat_g: float,
        slip: float,
    ) -> bool:
        if now_t is not None and self.seen_t is not None and now_t == self.seen_t:
            return self.active
        self.seen_t = now_t
        # Wheelspin past the line, and opposite lock, are this sample.
        # The next sample that is back on the tyre clears it, so one spike
        # cannot stay EASE for the rest of the stop.
        if slip > REAR_SLIP_SLIDE or _opposite_lock(steer, yaw):
            self.since = now_t
            self.active = True
            return True
        if yaw_ahead(steer, yaw, speed, lat_g):
            if self.since is None:
                self.since = now_t
            held = now_t is None or now_t - (self.since or now_t) >= SLIDE_HOLD_S
            self.active = bool(held)
            return self.active
        self.since = None
        self.active = False
        return False


def _label(signed: float, kind: str, real: bool, above: bool, distance: float) -> tuple[str, str]:
    """The word is this pedal. READY is a brake target whose point is still ahead."""
    if kind == "clear":
        return "", ""
    if kind == "trail" and signed > -0.05:
        # The trail has reached nothing. The bar stays, the word does not.
        return "", "trail"
    if kind == "slide":
        return "EASE", "slide"
    if kind == "ready":
        return "READY", ""
    if signed <= -0.05:
        # READY is only the short preview. A light mark after the brake point is the trail.
        if signed <= -0.42:
            return "BRAKE", ""
        return "LIFT", ""
    if signed >= 0.72:
        return "FULL", ""
    if signed >= 0.42:
        return "MORE", ""
    if signed >= 0.14:
        return "GENTLE", ""
    if kind == "grip":
        return "STEADY", "grip"
    if kind == "slide":
        return "STEADY", "slide"
    return "STEADY", ""


def _throttle_word(signed: float, shown: str) -> str:
    """STEADY, GENTLE, MORE, FULL. A tenth of noise does not cross the line."""
    full, more, gentle = 0.72, 0.42, 0.14
    band = HYSTERESIS
    if shown == "FULL" and signed >= full - band:
        return "FULL"
    if shown == "MORE" and signed >= more - band:
        if signed >= full:
            return "FULL"
        return "MORE"
    if shown == "GENTLE" and signed >= gentle - band:
        if signed >= full:
            return "FULL"
        if signed >= more:
            return "MORE"
        return "GENTLE"
    if shown == "STEADY" and signed < gentle:
        return "STEADY"
    if signed >= full:
        return "FULL"
    if signed >= more:
        return "MORE"
    if signed >= gentle:
        return "GENTLE"
    return "STEADY"


def _candidate_word(held: Pedal, shown: str, mark: float) -> str:
    """The word the mark is asking for, before the dwell."""
    if held.word == "EASE" or held.reason == "slide":
        return "EASE"
    if held.word == "READY":
        return "READY"
    if held.word in ("BRAKE", "LIFT") or mark <= -0.05:
        if mark <= -0.42:
            return "BRAKE"
        if mark <= -0.05:
            return "LIFT"
        return ""
    if held.word in ("FULL", "MORE", "GENTLE", "STEADY"):
        return _throttle_word(held.signed, shown)
    return held.word


def _in_word_band(word: str, signed: float) -> bool:
    if word == "BRAKE":
        return signed <= -0.42 + 1e-9
    if word == "LIFT":
        return -0.42 < signed <= -0.05 + 1e-9
    if word == "FULL":
        return signed >= 0.72 - 1e-9
    if word == "MORE":
        return 0.42 - 1e-9 <= signed < 0.72
    if word == "GENTLE":
        return 0.14 - 1e-9 <= signed < 0.42
    if word in ("STEADY", "EASE", ""):
        return abs(signed) <= 0.05
    return True


def _pedal_for(held: Pedal, word: str, mark: float, previous: Pedal | None) -> Pedal:
    """A pedal whose mark sits in the same band as its word."""
    if word == "BRAKE":
        mark = min(mark, -0.42)
    elif word == "LIFT":
        mark = -0.20 if not (-0.42 < mark <= -0.05) else mark
    elif word == "FULL":
        mark = max(mark, 0.72)
    elif word == "MORE":
        mark = min(0.71, max(mark, 0.42))
    elif word == "GENTLE":
        mark = min(0.41, max(mark, 0.14))
    elif word in ("STEADY", "EASE", ""):
        mark = 0.0
    fall_to_lift = word == "LIFT" and previous is not None and previous.word == "BRAKE"
    if not fall_to_lift and previous is not None and previous.word in ("BRAKE", "LIFT") and word in ("BRAKE", "LIFT"):
        step = mark - previous.signed
        if abs(step) > 0.22:
            mark = previous.signed + math.copysign(0.22, step)
    if word == "LIFT" and not (-0.42 < mark <= -0.05):
        mark = -0.20 if mark <= -0.42 else -0.08
    reason = held.reason if word == held.word else ""
    if word == "" and held.bound and held.reason == "trail":
        reason = "trail"
    if word == "EASE":
        reason = "slide"
    return Pedal(
        mark, word, reason, held.above, held.real_brake and word in ("BRAKE", "LIFT"),
        held.distance_m, held.safe_mps, bound=held.bound and word in ("BRAKE", "LIFT"),
    )


def _phase_name(word: str) -> str:
    if word == "BRAKE":
        return "brake"
    if word == "LIFT":
        return "lift"
    return "out"


def _remember_corner(latch) -> None:
    """The apex this BRAKE belongs to. Leaving the stop closes it."""
    ahead = getattr(latch, "_ahead", None)
    dist = getattr(latch, "_here", None)
    length = float(getattr(latch, "_length", 0.0) or 0.0)
    if ahead is None or dist is None or length <= 100:
        return
    latch._stop_apex = (float(dist) + max(float(ahead), 0.0)) % length


def steady_pedal(latch, now_t: float | None, raw: Pedal) -> Pedal:
    """The one place the card's word is chosen.

    A new word has to be asking for 0.3 s before it replaces the one on the
    card, and the one on the card stays up for 0.3 s. The first BRAKE of a
    stop is the exception: it shows at once, and then it too stays for 0.3 s.
    STEADY, GENTLE, MORE and FULL need a tenth past the line before they swap.
    """
    held = hold_pedal(latch, now_t, raw)
    if latch is None or now_t is None:
        return held

    phase = getattr(latch, "_sm_phase", "out")
    prev_mark = getattr(latch, "_sm_mark", None)
    prev_t = getattr(latch, "_sm_t", None)
    shown_word = getattr(latch, "_sm_word", "")

    mark = held.signed
    on_brake = prev_mark is not None and prev_mark <= -0.05 and mark <= 0.05
    if on_brake:
        dt = 0.03 if prev_t is None else max(0.02, min(0.10, now_t - prev_t))
        if abs(mark - prev_mark) < HYSTERESIS:
            mark = prev_mark
        else:
            step = MARK_RATE * dt
            if abs(mark - prev_mark) > step:
                mark = prev_mark + math.copysign(step, mark - prev_mark)
        if phase == "lift":
            mark = max(mark, -0.40)
        # The raw trail is already light. Walk one tenth toward it, and cross
        # onto LIFT once we are close so a loaded tyre does not keep a firm word.
        if raw.signed > -0.42 and prev_mark is not None and prev_mark < -0.42:
            landed = -0.40 if raw.signed > -0.40 else raw.signed
            # Cross onto LIFT in one step when we are already near it.
            # Further away, walk a tenth so the bar does not jump.
            if prev_mark > -0.62:
                mark = landed
            else:
                mark = min(prev_mark + 0.10, landed)

    shown = getattr(latch, "_sm_pedal", None)
    saw_brake = bool(getattr(latch, "_sm_saw_brake", False))
    # The raw pedal is the request. The held one can still be the previous
    # word for a tenth, and that tenth must not keep a throttle mark up.
    if raw.bound and raw.word in ("BRAKE", "LIFT"):
        # The trail was recomputed this frame. A latched firm mark must not
        # outlive it. LIFT is only the release after BRAKE: a light first
        # sample must not enter that phase, or the real stop can never say BRAKE.
        at_apex_speed = raw.safe_mps > 1.0 and not raw.above
        light = raw.signed > -0.42
        pedal_down = float(getattr(latch, "_brake_now", 0.0) or 0.0) >= BRAKE_IN_USE
        # A light mark on the way in, foot still on the power, is not the release.
        # Once the pedal is down the throttle word is gone.
        if not saw_brake and light and not pedal_down:
            candidate = shown_word if shown_word in ("FULL", "MORE", "GENTLE", "STEADY") else ""
            mark = held.signed if held.signed > 0.05 else 0.0
        else:
            candidate = "LIFT" if at_apex_speed or light else "BRAKE"
            if phase == "lift" and saw_brake:
                candidate = "LIFT"
            mark = raw.signed
    elif raw.word == "LIFT" and float(getattr(latch, "_brake_now", 0.0) or 0.0) >= BRAKE_IN_USE:
        # The mark is still walking down from a throttle word. That walk
        # left the card blank for the first samples of a stop.
        candidate = "LIFT"
        mark = raw.signed if raw.signed < -0.05 else -0.18
    elif raw.word == "EASE" or raw.reason == "slide":
        candidate = "EASE"
    elif raw.reason == "clear" and shown_word in ("FULL", "MORE", "GENTLE", "STEADY"):
        candidate = ""
    else:
        candidate = _candidate_word(held, shown_word, mark)
    # A light mark before the firm call is not the release. Showing it locked
    # the next stop out of BRAKE.
    pedal_down = float(getattr(latch, "_brake_now", 0.0) or 0.0) >= BRAKE_IN_USE
    if candidate == "LIFT" and not saw_brake and not pedal_down:
        # The release cannot be the first word while he is still on the power.
        candidate = shown_word if shown_word in ("FULL", "MORE", "GENTLE", "STEADY") else ""
    if phase == "lift" and candidate == "BRAKE":
        # The release, after BRAKE has been shown, does not go back to BRAKE.
        # An early LIFT is not that release: the point can still arrive.
        if saw_brake or not raw.bound:
            candidate = "LIFT"
            mark = max(mark, -0.40)
    # At the apex speed the word is LIFT, even if the trail is still firm.
    # A tenth of a metre per second under the target must not stay BRAKE.
    speed_now = getattr(latch, "_speed", None)
    at_target = (
        (raw.bound and raw.safe_mps > 1.0 and not raw.above)
        or (
            isinstance(shown, Pedal)
            and shown.word == "BRAKE"
            and shown.safe_mps > 1.0
            and speed_now is not None
            and speed_now <= shown.safe_mps + 0.05
        )
    )
    if at_target and (
        candidate in ("BRAKE", "LIFT")
        or (isinstance(shown, Pedal) and shown.word == "BRAKE")
    ):
        candidate = "LIFT"
        if not (-0.42 < mark <= -0.05):
            mark = -0.20

    def settle(word: str, use_mark: float):
        if word == "BRAKE":
            latch._sm_saw_brake = True
            _remember_corner(latch)
        elif word not in ("BRAKE", "LIFT"):
            if getattr(latch, "_sm_saw_brake", False) or phase == "lift":
                closed = getattr(latch, "_stop_apex", None)
                if closed is not None:
                    latch._closed_dist = closed
            latch._sm_saw_brake = False
        chosen = _pedal_for(raw, word, use_mark, shown if isinstance(shown, Pedal) else None)
        # Leaving the stop for the exit may cross zero in one step.
        return _remember_steady(latch, now_t, chosen, _phase_name(word))

    if not isinstance(shown, Pedal):
        latch._sm_pending = None
        return settle(candidate, mark)

    if candidate == shown.word:
        latch._sm_pending = None
        use = mark if _in_word_band(candidate, mark) else shown.signed
        if raw.bound and mark > shown.signed and mark < -0.05:
            # Lighter than the latch. Show the new calculation, not the old firm mark.
            use = mark
            if not _in_word_band(candidate, use):
                nxt = "LIFT" if use > -0.42 else "BRAKE"
                if phase == "lift":
                    nxt = "LIFT"
                # BRAKE has to stay readable. The mark waits on the line, then LIFT.
                word_t = getattr(latch, "_sm_word_t", None)
                shown_for = 0.0 if word_t is None else now_t - word_t
                if candidate == "BRAKE" and nxt == "LIFT" and raw.above and not _held_long_enough(shown_for):
                    use = min(shown.signed, -0.42)
                else:
                    candidate = nxt
        return settle(candidate, use)

    # At the apex speed the word is LIFT on this frame. The dwell keeps
    # throttle words from flickering. BRAKE still has to have been readable.
    word_t = getattr(latch, "_sm_word_t", None)
    shown_for = 0.0 if word_t is None else now_t - word_t
    if candidate == "LIFT" and shown.word in ("BRAKE", "LIFT", "") and (
        at_target or (raw.bound and raw.safe_mps > 1.0 and not raw.above)
    ):
        latch._sm_pending = None
        return settle("LIFT", mark if -0.42 < mark <= -0.05 else -0.20)

    # A stop's first BRAKE, or a slide, can replace a word that has already
    # been up long enough to read. Neither one is allowed to flash.
    word_t = getattr(latch, "_sm_word_t", None)
    shown_for = 0.0 if word_t is None else now_t - word_t
    # A throttle word must not cut BRAKE before it has been readable.
    if (
        isinstance(shown, Pedal)
        and shown.word == "BRAKE"
        and candidate in ("FULL", "MORE", "GENTLE", "STEADY", "")
        and shown_for < WORD_HOLD_S
    ):
        candidate = "BRAKE"
        mark = min(mark, -0.42)
    safety_brake = (
        candidate == "BRAKE"
        and raw.bound
        and not saw_brake
        and shown.word != "BRAKE"
    )
    # Early braking, or a learning stop whose word is LIFT, on an empty card.
    # Waiting out the dwell left the bar blank while the pedal was down.
    safety_hold = (
        candidate == "LIFT"
        and shown.word == ""
        and float(getattr(latch, "_brake_now", 0.0) or 0.0) >= BRAKE_IN_USE
    )
    # A brake word with no corner behind it. One tight chord used to latch
    # BRAKE, then the target was wiped to 0 when the chord was no longer a stop.
    pedal_up = float(getattr(latch, "_brake_now", 0.0) or 0.0) < BRAKE_IN_USE
    if candidate in ("BRAKE", "LIFT") and not raw.bound and pedal_up:
        candidate = raw.word if raw.word in ("FULL", "MORE", "GENTLE", "STEADY", "EASE", "") else ""
    safety_slide = candidate == "EASE" and shown.word != "EASE"
    # The apex is the one place the mark may cross zero in one step. The word
    # that is already up still has to have been readable, and the pedal has
    # to be up: a throttle word must not sit on a foot that is still braking.
    crossing = (
        shown.word in ("BRAKE", "LIFT")
        and candidate in ("FULL", "MORE", "GENTLE", "STEADY")
        and not raw.bound
        and _held_long_enough(shown_for)
        and float(getattr(latch, "_brake_now", 0.0) or 0.0) < BRAKE_IN_USE
    )
    # His foot is on the brake and this is not the stop. A throttle word that
    # has already been readable comes off now. The mark cannot stay on power.
    drop_power = (
        candidate == ""
        and shown.word in ("FULL", "MORE", "GENTLE", "STEADY")
        and _held_long_enough(shown_for)
    )
    # A throttle word that has been readable gives way at once to the brake.
    # Waiting out the dwell kept power on the card after his foot was down.
    leave_power = (
        shown.word in ("FULL", "MORE", "GENTLE", "STEADY")
        and candidate in ("BRAKE", "LIFT")
        and _held_long_enough(shown_for)
    )
    if crossing:
        latch._sm_pending = None
        return settle(candidate, mark if mark > 0.05 else raw.signed)
    if (safety_brake or safety_hold or safety_slide or drop_power or leave_power) and (
        not shown.word or _held_long_enough(shown_for)
    ):
        latch._sm_pending = None
        if safety_brake:
            return settle("BRAKE", min(mark, -0.42))
        if safety_hold:
            return settle("LIFT", mark if -0.42 < mark <= -0.05 else -0.20)
        if safety_slide:
            return settle("EASE", 0.0)
        if leave_power:
            return settle(candidate, mark)
        return settle("", 0.0)
    pending = getattr(latch, "_sm_pending", None)
    if pending != candidate:
        # Count from the previous sample, so a word has to keep asking.
        latch._sm_pending = candidate
        latch._sm_pending_t = prev_t if prev_t is not None else now_t
    asked_for = now_t - (getattr(latch, "_sm_pending_t", now_t) or now_t)
    if shown.word and not _held_long_enough(shown_for):
        latch._sm_t = now_t
        return shown
    if not _held_long_enough(asked_for):
        latch._sm_t = now_t
        return shown
    latch._sm_pending = None
    return settle(candidate, mark)


def _remember_steady(latch, now_t: float | None, pedal: Pedal, phase: str) -> Pedal:
    if latch is not None and now_t is not None:
        latch._sm_mark = pedal.signed
        latch._sm_t = now_t
        latch._sm_phase = phase
        latch._sm_pedal = pedal
        if getattr(latch, "_sm_word", None) != pedal.word:
            latch._sm_word_t = now_t
        latch._sm_word = pedal.word
        latch.plan_pedal = pedal
    return pedal


def hold_pedal(latch, now_t: float | None, raw: Pedal) -> Pedal:
    """One hysteresis. The mark and the word are this one pedal.

    The raw pedal has to leave the shown value and stay out before either changes.
    READY may become BRAKE as the point arrives, because both are the same brake pedal.
    A slide goes to the centre at once. Nothing here restores an older mark.
    """
    if latch is None or now_t is None:
        return raw
    shown = getattr(latch, "plan_pedal", None)
    # BRAKE stays readable. A throttle word must not cut it before a third of a second.
    if isinstance(shown, Pedal) and shown.word in ("BRAKE", "LIFT") and raw.word in ("FULL", "MORE", "GENTLE", "STEADY", ""):
        word_t = getattr(latch, "_sm_word_t", None)
        if word_t is not None and now_t - word_t < WORD_HOLD_S:
            return shown
    # A computed brake replaces a throttle word at once. The warning has to
    # show while his foot is still on the power. Waiting the tenth kept MORE
    # up over a straight that was already too fast.
    if isinstance(shown, Pedal) and raw.word == "" and shown.word in ("MORE", "FULL", "GENTLE", "STEADY", "READY"):
        # The road ahead is not known. Do not leave MORE or STEADY up over that.
        latch.plan_pedal = raw
        latch.plan_pending_signed = None
        latch.plan_pending_t = None
        return raw
    if isinstance(shown, Pedal) and shown.signed > 0.05 and raw.signed < -0.05:
        # A computed brake replaces a throttle word at once. MORE must not
        # sit on a straight that is already over the safe speed.
        latch.plan_pedal = raw
        latch.plan_pending_signed = None
        latch.plan_pending_t = None
        return raw
    sliding = raw.word == "EASE" or raw.reason == "slide"
    shown_sliding = isinstance(shown, Pedal) and (shown.word == "EASE" or shown.reason == "slide")
    # A circle that has just filled cannot keep showing the firm brake from
    # the frame before. The clip is the pedal now.
    if isinstance(shown, Pedal) and shown.word == "READY" and raw.word not in ("READY", "BRAKE", "LIFT"):
        # The preview is over as soon as the stop is no longer coming.
        latch.plan_pedal = raw
        latch.plan_pending_signed = None
        latch.plan_pending_t = None
        return raw
    if (
        isinstance(shown, Pedal)
        and shown.signed <= -0.42
        and raw.word in ("LIFT", "")
        and raw.signed > -0.30
    ):
        # The circle can only take a trail now. The firm mark does not sit
        # through the tenth while the tyres are already full.
        latch.plan_pedal = raw
        latch.plan_pending_signed = None
        latch.plan_pending_t = None
        return raw
    if (
        isinstance(shown, Pedal)
        and shown.signed <= -0.42
        and raw.drop_firm
    ):
        # The tyres are full and this is no longer a stop. Drop the firm mark now.
        latch.plan_pedal = raw
        latch.plan_pending_signed = None
        latch.plan_pending_t = None
        return raw
    # A rear letting go replaces BRAKE at once. The hold must not keep a brake
    # word over a slide, and it must follow LIFT/STEADY/EASE as the throttle moves.
    if sliding and isinstance(shown, Pedal) and shown.reason == "slide" and {shown.word, raw.word} <= {"EASE", "LIFT"}:
        # Slip crossing the big-slide line is the same moment. Keep the word up.
        kept = Pedal(raw.signed, shown.word, "slide", raw.above, False, raw.distance_m, raw.safe_mps, bound=False)
        latch.plan_pedal = kept
        latch.plan_pending_signed = None
        latch.plan_pending_t = None
        return kept
    if sliding and isinstance(shown, Pedal) and (shown.word != raw.word or shown.reason != "slide"):
        latch.plan_pedal = raw
        latch.plan_pending_signed = None
        latch.plan_pending_t = None
        return raw
    if sliding and not shown_sliding:
        latch.plan_pedal = raw
        latch.plan_pending_signed = None
        latch.plan_pending_t = None
        return raw
    if shown_sliding and sliding:
        # Stay on the slide word already showing. Slip wobble is not a new instruction.
        latch.plan_pedal = Pedal(0.0, shown.word, "slide", raw.above, False, raw.distance_m, raw.safe_mps, bound=False)
        latch.plan_pending_signed = None
        latch.plan_pending_t = None
        return latch.plan_pedal
    if shown_sliding and not sliding:
        # Stay with the slide long enough that a corner sample cannot
        # rename it, and a slide sample cannot rename the corner, every frame.
        wait = 0.40
        pending = getattr(latch, "plan_pending_signed", None)
        if pending is None or (raw.signed <= -0.05) != (pending <= -0.05):
            latch.plan_pending_signed = raw.signed
            latch.plan_pending_t = now_t
            return shown
        if now_t - (latch.plan_pending_t or now_t) < wait:
            return shown
        latch.plan_pedal = raw
        latch.plan_pending_signed = None
        latch.plan_pending_t = None
        return raw
    if not isinstance(shown, Pedal):
        latch.plan_pedal = raw
        latch.plan_pending_signed = None
        latch.plan_pending_t = None
        return raw
    if shown.bound and raw.bound and shown.signed <= 0.05 and raw.signed > -0.42:
        # This stop's mark only falls. A tenth is noise. A larger step shows
        # now, and the wheel opening cannot put the firm brake back.
        # A raw firm brake is a slower stop still ahead, so it is not this rule.
        if raw.signed > shown.signed + (HYSTERESIS - 1e-9):
            # Stay on LIFT once the trail is under that line. Clearing the word
            # while the pedal is still down is the blank card.
            signed = raw.signed if raw.signed <= -0.08 else -0.08
            word, reason = _label(signed, "brake", raw.real_brake, raw.above, raw.distance_m)
            chosen = Pedal(
                signed, word, reason, raw.above, raw.real_brake,
                raw.distance_m, raw.safe_mps, bound=True,
            )
        else:
            kind = "trail" if shown.signed > -0.05 else "brake"
            word, reason = _label(shown.signed, kind, raw.real_brake, raw.above, raw.distance_m)
            chosen = Pedal(
                shown.signed, word, reason, raw.above, raw.real_brake,
                raw.distance_m, raw.safe_mps, bound=True,
            )
        latch.plan_pedal = chosen
        latch.plan_pending_signed = None
        latch.plan_pending_t = None
        return chosen
    if abs(raw.signed - shown.signed) < HYSTERESIS:
        latch.plan_pending_signed = None
        latch.plan_pending_t = None
        word, reason = _label(shown.signed, _kind(shown), raw.real_brake, raw.above, raw.distance_m)
        # Leaving a full brake does not walk back through READY. READY is only the way in.
        if shown.word in ("BRAKE", "LIFT") and word == "READY":
            word, reason = "LIFT", ""
        updated = Pedal(
            shown.signed, word, reason, raw.above, raw.real_brake, raw.distance_m, raw.safe_mps,
            bound=raw.bound,
        )
        latch.plan_pedal = updated
        return updated
    pending = getattr(latch, "plan_pending_signed", None)
    same_brake = pending is not None and raw.signed <= -0.05 and pending <= -0.05
    if pending is None or (not same_brake and abs(raw.signed - pending) >= HYSTERESIS):
        latch.plan_pending_signed = raw.signed
        latch.plan_pending_t = now_t
        return shown
    started = getattr(latch, "plan_pending_t", None)
    leaving_firm = isinstance(shown, Pedal) and shown.signed <= -0.42 and raw.signed > -0.05
    wait = 0.28 if leaving_firm else HYSTERESIS_S
    if started is not None and now_t - started >= wait:
        chosen = _leaving_brake(shown, raw)
        latch.plan_pedal = chosen
        latch.plan_pending_signed = None
        latch.plan_pending_t = None
        return chosen
    return shown


def _leaving_brake(shown, raw: Pedal) -> Pedal:
    """READY is only the way into a stop. Leaving BRAKE does not walk back through it."""
    if isinstance(shown, Pedal) and shown.word in ("BRAKE", "LIFT") and raw.word == "READY":
        return Pedal(raw.signed, "LIFT", "", raw.above, raw.real_brake, raw.distance_m, raw.safe_mps, bound=raw.bound)
    return raw


def _exit_ceiling(steer: float) -> float:
    """A little throttle at apex lock, full throttle once the wheel is opening.

    The falloff is steep only near full lock, so a tenth of steering on a
    fast exit does not hide the grip the circle still has.
    """
    lock = min(1.0, abs(steer) / APEX_STEER)
    return max(0.18, 1.0 - 0.82 * (lock ** 2.2))


def ramp_positive(latch, now_t: float | None, raw: Pedal, lat_g: float, steer: float) -> Pedal:
    """The exit mark rises at a followable rate and does not fall unless the rear slides.

    A straight with the car unloaded is the circle itself, so it is FULL
    rather than parked on MORE. A brake or a slide resets the rise.
    """
    if latch is None or now_t is None:
        return raw
    if getattr(latch, "_ramp_t", None) == now_t:
        return getattr(latch, "_ramp_pedal", raw)

    def remember(chosen: Pedal, mark: float, steer_min: float) -> Pedal:
        # Under the GENTLE line the word is STEADY, but the exit mark keeps
        # the fraction so the next frame can keep rising.
        if 0.0 < chosen.signed < 0.14:
            word, reason = _label(0.0, "grip", chosen.real_brake, chosen.above, chosen.distance_m)
            chosen = Pedal(
                0.0, word, reason, chosen.above, chosen.real_brake, chosen.distance_m, chosen.safe_mps,
                bound=chosen.bound,
            )
        latch._exit_mark = mark
        latch._steer_min = steer_min
        latch._ramp_clock = now_t
        latch._ramp_t = now_t
        latch._ramp_pedal = chosen
        return chosen

    steer_abs = abs(steer)
    straight = steer_abs < 0.06 and abs(lat_g) < 0.5
    if straight:
        # Keep the full mark so a tenth of steering on the next frame
        # does not restart the rise from zero.
        latch._circle_dip_t = None
        return remember(raw, max(0.0, raw.signed), steer_abs)
    if raw.signed <= 0.0 or raw.word == "EASE":
        latch._circle_dip_t = None
        return remember(raw, 0.0, steer_abs)

    prev = float(getattr(latch, "_exit_mark", 0.0) or 0.0)
    prev_t = getattr(latch, "_ramp_clock", None)
    # The first sample of a moment shows the circle. The ramp starts after that,
    # so a one-frame call is not held at zero.
    if prev_t is None:
        return remember(raw, max(0.0, raw.signed), steer_abs)
    ref = float(getattr(latch, "_steer_min", steer_abs) or 0.0)
    dt = max(0.0, min(0.25, now_t - prev_t))
    opening = steer_abs + 0.008 < ref
    ceiling = _exit_ceiling(steer)
    # A one-frame dip in the circle keeps the mark. A corner that stays
    # loaded does not: the straight's FULL must not still be the target
    # once the tyres are full. That is the power-on spin.
    below = raw.signed + 0.15 < prev
    dip = getattr(latch, "_circle_dip_t", None)
    if below:
        if dip is None:
            latch._circle_dip_t = now_t
            dip = now_t
    else:
        latch._circle_dip_t = None
        dip = None
    dip_held = dip is not None and now_t - dip >= SLIDE_HOLD_S
    if opening and raw.signed + 1e-6 < prev and not dip_held:
        # The wheel is opening and the circle only dipped. Keep the mark.
        signed = prev
        ref = steer_abs
    elif opening and raw.signed + 1e-6 < prev:
        # Still opening, but the tyres have been short of this mark.
        # Come down toward the circle. One step stays inside the exit hold,
        # so a recorded gap cannot look like the mark fell off a cliff.
        signed = max(raw.signed, prev - min(0.06, EXIT_RAMP_PER_S * max(dt, 0.02)))
        ref = steer_abs
    elif (not opening) and ceiling < prev - 0.08 and raw.signed <= ceiling + 0.02:
        # More lock dropped the steering cap, and the circle agrees. A lateral-g
        # dip under a still-high cap does not pull the mark down.
        signed = raw.signed
        ref = max(ref, steer_abs)
    elif raw.signed + 1e-6 >= prev:
        signed = min(raw.signed, prev + EXIT_RAMP_PER_S * max(dt, 0.02))
        if opening or steer_abs > ref:
            ref = steer_abs
    elif dip_held:
        # Same wheel, and the circle has stayed below the mark. Follow it.
        signed = raw.signed
        if steer_abs > ref:
            ref = steer_abs
    else:
        signed = prev
        if steer_abs > ref:
            ref = steer_abs
    kind = "go" if signed >= 0.14 else "grip"
    word, reason = _label(signed, kind, raw.real_brake, raw.above, raw.distance_m)
    chosen = Pedal(signed, word, reason, raw.above, raw.real_brake, raw.distance_m, raw.safe_mps, bound=raw.bound)
    return remember(chosen, max(0.0, signed), ref)


def _kind(pedal: Pedal) -> str:
    if pedal.word == "":
        return "clear"
    if pedal.word == "READY":
        return "ready"
    if pedal.word == "EASE":
        return "slide"
    if pedal.reason == "slide":
        return "steady-slide"
    if pedal.reason == "grip":
        return "grip"
    if pedal.signed < -0.05:
        return "brake"
    if pedal.signed > 0.05:
        return "go"
    return "coast"
