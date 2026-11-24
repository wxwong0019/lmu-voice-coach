"""Racing-line measurements for one corner window.

Path lateral (LMU scoring mPathLateral) is used when the lap actually moves
across the track in that channel. Otherwise the world x/z polyline is used.
Inside is learned from the reference lap, not from a track map.
"""

from __future__ import annotations

import math

from .trace import LapTrace, forward_m, iter_window, signed_delta_m


def lateral_is_real(trace: LapTrace) -> bool:
    if not trace.lateral:
        return False
    return max(abs(value) for value in trace.lateral) > 1.0


def _window_indices(trace: LapTrace, start_m: float, end_m: float) -> list[int]:
    return list(iter_window(trace, start_m, end_m))


def _heading(trace: LapTrace, index: int) -> tuple[float, float]:
    n = trace.bin_count()
    prev_i = (index - 1) % n
    next_i = (index + 1) % n
    dx = trace.x[next_i] - trace.x[prev_i]
    dz = trace.z[next_i] - trace.z[prev_i]
    mag = math.hypot(dx, dz)
    if mag < 1e-6:
        return 1.0, 0.0
    return dx / mag, dz / mag


def _left_offset(tangent: tuple[float, float], dx: float, dz: float) -> float:
    # Left of travel in the x/z ground plane (y is up in the rF2 engine).
    return -tangent[1] * dx + tangent[0] * dz


def _curvature(trace: LapTrace, index: int) -> float:
    n = trace.bin_count()
    i0 = (index - 2) % n
    i1 = index
    i2 = (index + 2) % n
    ax = trace.x[i1] - trace.x[i0]
    az = trace.z[i1] - trace.z[i0]
    bx = trace.x[i2] - trace.x[i1]
    bz = trace.z[i2] - trace.z[i1]
    return ax * bz - az * bx


def world_is_real(trace: LapTrace, indices: list[int]) -> bool:
    if len(indices) < 4:
        return False
    xs = [trace.x[i] for i in indices]
    zs = [trace.z[i] for i in indices]
    span = max(xs) - min(xs) + max(zs) - min(zs)
    return span > 8.0


def measure_line(
    trace: LapTrace,
    start_m: float,
    end_m: float,
    min_speed_dist_m: float,
    inside_sign_hint: float | None = None,
) -> dict[str, float]:
    """Return turn-in, apex and track-out numbers for this window.

    apex_inside_m is how many metres toward the inside the car is at the
    apex, relative to where it was at the start of the window. track_out_m
    is how many metres toward the outside it gets after the apex.
    """
    indices = _window_indices(trace, start_m, end_m)
    empty = {
        "turn_in_dist_m": min_speed_dist_m,
        "apex_dist_m": min_speed_dist_m,
        "apex_inside_m": 0.0,
        "track_out_dist_m": end_m,
        "track_out_m": 0.0,
        "inside_sign": 1.0,
        "used_lateral": 0.0,
    }
    if len(indices) < 4:
        return empty

    use_lateral = lateral_is_real(trace) and _lateral_moves(trace, indices)
    if use_lateral:
        measured = _from_lateral(trace, indices, start_m, min_speed_dist_m, inside_sign_hint)
    elif world_is_real(trace, indices):
        measured = _from_world(trace, indices, start_m, min_speed_dist_m, inside_sign_hint)
    else:
        measured = empty
    if inside_sign_hint in (1.0, -1.0):
        measured = align_line_to_reference(measured, float(inside_sign_hint))
    return measured


def _lateral_moves(trace: LapTrace, indices: list[int]) -> bool:
    vals = [trace.lateral[i] for i in indices]
    return max(vals) - min(vals) > 1.0


def _from_lateral(
    trace: LapTrace,
    indices: list[int],
    start_m: float,
    min_speed_dist_m: float,
    inside_sign_hint: float | None,
) -> dict[str, float]:
    start_lat = trace.lateral[indices[0]]
    if inside_sign_hint in (1.0, -1.0):
        inside = float(inside_sign_hint)
    else:
        # The apex of the fast lap sits toward one edge. Use the min-speed
        # sample, then fall back to the most extreme lateral in the window.
        apex_i = min(indices, key=lambda i: trace.speed[i])
        extreme = max(indices, key=lambda i: abs(trace.lateral[i] - start_lat))
        chosen = apex_i if abs(trace.lateral[apex_i] - start_lat) > 0.8 else extreme
        delta = trace.lateral[chosen] - start_lat
        inside = 1.0 if delta >= 0 else -1.0

    def inside_m(index: int) -> float:
        return (trace.lateral[index] - start_lat) * inside

    turn_in = trace.dist_of(indices[0])
    for index in indices:
        if inside_m(index) >= 1.2 or abs(trace.steer[index]) >= 0.22:
            turn_in = trace.dist_of(index)
            break

    apex_i = max(indices, key=inside_m)
    # Prefer the inside peak nearest the slow point when they are close.
    slow_i = min(indices, key=lambda i: trace.speed[i])
    if abs(forward_m(trace.dist_of(slow_i), trace.dist_of(apex_i), trace.track_length_m)) < 30:
        if inside_m(slow_i) >= inside_m(apex_i) - 0.4:
            apex_i = slow_i
    apex_dist = trace.dist_of(apex_i)
    apex_inside = inside_m(apex_i)

    after = [i for i in indices if forward_m(apex_dist, trace.dist_of(i), trace.track_length_m) >= 0]
    if not after:
        after = indices
    out_i = min(after, key=inside_m)  # most outside after the apex
    track_out = max(0.0, -inside_m(out_i))
    return {
        "turn_in_dist_m": turn_in,
        "apex_dist_m": apex_dist,
        "apex_inside_m": apex_inside,
        "track_out_dist_m": trace.dist_of(out_i),
        "track_out_m": track_out,
        "inside_sign": inside,
        "used_lateral": 1.0,
    }


def _from_world(
    trace: LapTrace,
    indices: list[int],
    start_m: float,
    min_speed_dist_m: float,
    inside_sign_hint: float | None,
) -> dict[str, float]:
    # Signed left-offset against the reference heading is filled by the
    # caller via inside_sign_hint when comparing. On a single lap, inside is
    # the sign of curvature (positive cross = left turn = inside is left).
    slow_i = min(indices, key=lambda i: trace.speed[i])
    curve = _curvature(trace, slow_i)
    if inside_sign_hint in (1.0, -1.0):
        inside = float(inside_sign_hint)  # +1 means left is inside
    else:
        inside = 1.0 if curve >= 0 else -1.0

    origin = indices[0]
    ox, oz = trace.x[origin], trace.z[origin]
    tangent = _heading(trace, origin)

    def inside_m(index: int) -> float:
        left = _left_offset(tangent, trace.x[index] - ox, trace.z[index] - oz)
        return left * inside

    turn_in = trace.dist_of(indices[0])
    for index in indices:
        if inside_m(index) >= 1.2 or abs(trace.steer[index]) >= 0.22:
            turn_in = trace.dist_of(index)
            break

    apex_i = max(indices, key=inside_m)
    apex_dist = trace.dist_of(apex_i)
    after = [i for i in indices if forward_m(apex_dist, trace.dist_of(i), trace.track_length_m) >= 0]
    out_i = min(after or indices, key=inside_m)
    return {
        "turn_in_dist_m": turn_in,
        "apex_dist_m": apex_dist,
        "apex_inside_m": inside_m(apex_i),
        "track_out_dist_m": trace.dist_of(out_i),
        "track_out_m": max(0.0, -inside_m(out_i)),
        "inside_sign": inside,
        "used_lateral": 0.0,
    }


def cross_track_m(reference: LapTrace, current: LapTrace, dist_m: float) -> float:
    """Signed left-offset of the current car versus the reference point."""
    ri = reference.index_of(dist_m)
    ci = current.index_of(dist_m)
    tangent = _heading(reference, ri)
    return _left_offset(
        tangent,
        current.x[ci] - reference.x[ri],
        current.z[ci] - reference.z[ri],
    )


def align_line_to_reference(current: dict[str, float], reference_sign: float) -> dict[str, float]:
    """Flip a line measured on the opposite inside into the reference frame.

    Apex metres negate. Track-out is how far the car went toward the reference
    outside, which is the old inside direction, so the old apex-inside (when
    positive) becomes the new track-out. The old track-out pointed at the new
    inside and is not reused.
    """
    if reference_sign == 0 or current.get("inside_sign") == reference_sign:
        return current
    old_inside = float(current.get("apex_inside_m", 0.0))
    flipped = dict(current)
    flipped["inside_sign"] = reference_sign
    flipped["apex_inside_m"] = -old_inside
    flipped["track_out_m"] = max(0.0, old_inside)
    return flipped


def plot_points(trace: LapTrace, start_m: float, end_m: float) -> list[tuple[float, float]]:
    points: list[tuple[float, float]] = []
    indices = _window_indices(trace, start_m, end_m)
    use_world = world_is_real(trace, indices)
    for index in indices:
        if use_world:
            points.append((trace.x[index], trace.z[index]))
        else:
            points.append((trace.dist_of(index), trace.lateral[index]))
    return points


def signed_distance(current_m: float, reference_m: float, length: float) -> float:
    return signed_delta_m(current_m, reference_m, length)
