"""Find braking zones and measure what the driver did in each one."""

from __future__ import annotations

from .line import measure_line
from .models import CornerMetrics
from .trace import LapTrace, forward_m, iter_window, time_between


def _marks(trace: LapTrace) -> list[bool]:
    n = trace.bin_count()
    look = max(1, int(round(18.0 / trace.bin_m)))
    marks = [False] * n
    for index in range(n):
        if trace.brake[index] >= 0.12:
            marks[index] = True
            continue
        ahead = trace.speed[(index + look) % n]
        if trace.speed[index] - ahead > 6.0 and trace.speed[index] > 22.0:
            marks[index] = True
    return marks


def _dilate(marks: list[bool], radius: int) -> list[bool]:
    if radius <= 0:
        return marks[:]
    n = len(marks)
    out = marks[:]
    hot = [i for i, on in enumerate(marks) if on]
    for index in hot:
        for step in range(1, radius + 1):
            out[(index + step) % n] = True
            out[(index - step) % n] = True
    return out


def _regions(marks: list[bool]) -> list[tuple[int, int]]:
    n = len(marks)
    if not any(marks):
        return []
    if all(marks):
        return [(0, n - 1)]
    origin = marks.index(False)
    regions: list[tuple[int, int]] = []
    in_run = False
    run_start = 0
    for step in range(n):
        index = (origin + step) % n
        if marks[index] and not in_run:
            in_run = True
            run_start = index
        elif not marks[index] and in_run:
            in_run = False
            regions.append((run_start, (index - 1) % n))
    return regions


def _value_at(trace: LapTrace, dist_m: float, channel: str) -> float:
    values = getattr(trace, channel)
    return values[trace.index_of(dist_m)]


def _first_where(trace: LapTrace, indices: list[int], predicate) -> int | None:
    for index in indices:
        if predicate(index):
            return index
    return None


def measure_window(
    trace: LapTrace,
    start_m: float,
    end_m: float,
    inside_sign: float | None = None,
    name: str = "Turn",
    corner_index: int = 0,
) -> CornerMetrics:
    indices = list(iter_window(trace, start_m, end_m))
    if len(indices) < 3:
        indices = list(range(min(3, trace.bin_count())))
    brake_i = _first_where(trace, indices, lambda i: trace.brake[i] >= 0.20)
    if brake_i is None:
        # Fall back to where speed has fallen 3 m/s from the window entry.
        entry_speed = trace.speed[indices[0]]
        brake_i = _first_where(trace, indices, lambda i: trace.speed[i] <= entry_speed - 3.0)
    if brake_i is None:
        brake_i = indices[0]
    brake_dist = trace.dist_of(brake_i)

    peak_i = max(indices, key=lambda i: trace.brake[i])
    release_i = indices[-1]
    passed_peak = False
    for index in indices:
        if index == peak_i:
            passed_peak = True
            continue
        if passed_peak and trace.brake[index] < 0.08:
            release_i = index
            break
    release_dist = trace.dist_of(release_i)

    slow_i = min(indices, key=lambda i: trace.speed[i])
    min_speed = trace.speed[slow_i]
    min_dist = trace.dist_of(slow_i)
    pre = [i for i in indices if forward_m(trace.dist_of(i), brake_dist, trace.track_length_m) <= 40]
    entry_speed = max((trace.speed[i] for i in (pre or indices[:1])), default=trace.speed[brake_i])

    recover = min_speed + 0.55 * max(0.0, entry_speed - min_speed)
    end_i = indices[-1]
    armed = False
    for index in indices:
        if index == slow_i:
            armed = True
        if not armed:
            continue
        if trace.speed[index] >= recover and forward_m(min_dist, trace.dist_of(index), trace.track_length_m) > 12:
            end_i = index
            break
    end_dist = trace.dist_of(end_i)
    exit_speed = trace.speed[end_i]

    throttle_i = end_i
    for index in indices:
        if forward_m(release_dist, trace.dist_of(index), trace.track_length_m) > trace.track_length_m / 2:
            continue
        if trace.dist_of(index) == release_dist or forward_m(release_dist, trace.dist_of(index), trace.track_length_m) >= 0:
            if trace.throttle[index] >= 0.40 and trace.brake[index] < 0.08:
                throttle_i = index
                break
    throttle_dist = trace.dist_of(throttle_i)
    coast = forward_m(release_dist, throttle_dist, trace.track_length_m)
    if coast > trace.track_length_m / 2:
        coast = 0.0

    peak = trace.brake[peak_i]
    peak_dist = trace.dist_of(peak_i)
    time_to_peak = time_between(trace, brake_dist, peak_dist)
    release_time = time_between(trace, peak_dist, release_dist)

    line = measure_line(trace, start_m, end_m, min_dist, inside_sign)
    turn_in = line["turn_in_dist_m"]
    apex_dist = line["apex_dist_m"]
    brake_at_turn = _value_at(trace, turn_in, "brake")
    brake_at_apex = _value_at(trace, apex_dist, "brake")

    turning = [
        i
        for i in indices
        if abs(trace.steer[i]) >= 0.28
        and forward_m(brake_dist, trace.dist_of(i), trace.track_length_m) < forward_m(brake_dist, end_dist, trace.track_length_m) + 5
    ]
    if turning:
        brake_while_turning = sum(trace.brake[i] for i in turning) / len(turning)
    else:
        brake_while_turning = brake_at_turn

    roughness = _roughness([trace.brake[i] for i in indices])
    braking_bins = [i for i in indices if trace.brake[i] >= 0.2]
    if braking_bins:
        lock_fraction = sum(1 for i in braking_bins if trace.front_slip[i] > 6.0) / len(braking_bins)
    else:
        lock_fraction = 0.0

    length = forward_m(brake_dist, end_dist, trace.track_length_m)
    return CornerMetrics(
        index=corner_index,
        name=name,
        brake_dist_m=brake_dist,
        brake_release_dist_m=release_dist,
        min_speed_mps=min_speed,
        min_speed_dist_m=min_dist,
        entry_speed_mps=entry_speed,
        exit_speed_mps=exit_speed,
        throttle_dist_m=throttle_dist,
        end_dist_m=end_dist,
        start_dist_m=start_m,
        length_m=length,
        coast_m=coast,
        peak_brake=peak,
        time_to_peak_s=time_to_peak,
        release_time_s=release_time,
        brake_at_turn_in=brake_at_turn,
        brake_at_apex=brake_at_apex,
        brake_while_turning=brake_while_turning,
        turn_in_dist_m=turn_in,
        apex_dist_m=apex_dist,
        apex_inside_m=line["apex_inside_m"],
        track_out_dist_m=line["track_out_dist_m"],
        track_out_m=line["track_out_m"],
        inside_sign=line["inside_sign"],
        roughness=roughness,
        lock_fraction=lock_fraction,
        used_lateral=bool(line["used_lateral"]),
    )


def _roughness(brakes: list[float]) -> float:
    score = 0.0
    previous = 0
    for left, right in zip(brakes, brakes[1:]):
        delta = right - left
        if abs(delta) < 0.08:
            continue
        sign = 1 if delta > 0 else -1
        if previous and sign != previous:
            score += abs(delta)
        previous = sign
    return score


def _region_drop(trace: LapTrace, start: int, end: int) -> tuple[float, float]:
    indices = []
    n = trace.bin_count()
    index = start
    for _ in range(n):
        indices.append(index)
        if index == end:
            break
        index = (index + 1) % n
    if not indices:
        return 0.0, 0.0
    peak_brake = max(trace.brake[i] for i in indices)
    entry = max(trace.speed[i] for i in indices[: max(1, len(indices) // 5)])
    low = min(trace.speed[i] for i in indices)
    return peak_brake, entry - low


def detect_corners(trace: LapTrace) -> list[CornerMetrics]:
    n = trace.bin_count()
    if n < 8:
        return []
    raw = _marks(trace)
    radius = max(1, int(round(22.0 / trace.bin_m)))
    regions = _regions(_dilate(raw, radius))
    found: list[CornerMetrics] = []
    for start, end in regions:
        peak_brake, drop = _region_drop(trace, start, end)
        if drop < 12.0 / 3.6 and peak_brake < 0.25:
            continue
        low = min(trace.speed[i] for i in _span(n, start, end))
        if low < 4.0 and peak_brake < 0.15:
            continue
        start_m = trace.dist_of(start)
        end_m = trace.dist_of(end)
        # Measure on the dilated span; brake onset is the pedal, not the dilation.
        metrics = measure_window(trace, start_m, end_m)
        if metrics.length_m < 20 and metrics.peak_brake < 0.3:
            continue
        if metrics.entry_speed_mps < 16 and metrics.peak_brake < 0.35:
            continue
        found.append(metrics)
    found.sort(key=lambda item: item.brake_dist_m)
    named: list[CornerMetrics] = []
    for number, item in enumerate(found, start=1):
        item.index = number
        item.name = f"Turn {number}"
        named.append(item)
    return named


def _span(n: int, start: int, end: int):
    index = start
    for _ in range(n):
        yield index
        if index == end:
            break
        index = (index + 1) % n


def window_for(
    corners: list[CornerMetrics],
    corner: CornerMetrics,
    length: float,
    earlier_brake_m: float | None = None,
) -> tuple[float, float]:
    """Distance window used to re-measure this corner on a later lap.

    The window starts well before the reference brake point. If the last
    attempt braked earlier, the window moves back to include that pedal.
    """
    from .trace import signed_delta_m

    previous_end = None
    for other in corners:
        if other.index == corner.index:
            break
        previous_end = other.end_dist_m
    anchor = corner.brake_dist_m
    back = 200.0
    if earlier_brake_m is not None and signed_delta_m(earlier_brake_m, anchor, length) < -1.0:
        anchor = earlier_brake_m
        back = max(back, 80.0)
    if previous_end is not None:
        gap = forward_m(previous_end, anchor, length)
        back = min(back, max(40.0, gap - 10.0))
    start = (anchor - back) % length if length else anchor - back
    end = (corner.end_dist_m + 40.0) % length if length else corner.end_dist_m + 40.0
    return start, end
