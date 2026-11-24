import math

from lmu_voice_coach.corners import detect_corners, measure_window
from lmu_voice_coach.replay import build_lap, default_shapes

from helpers import blank_trace, fill


def _plant_corner(trace, brake_at: float, sign: float = 1.0, inside_scale: float = 1.0) -> None:
    """One obvious stop: firm brake, trail off, apex offset, track-out.

    sign picks the inside edge. inside_scale shrinks how far the car
    reaches toward that edge (1 = on the reference line).
    """
    apex = brake_at + 120
    end = brake_at + 220
    fill(trace, brake_at, brake_at + 30, brake=0.9, throttle=0.0)
    fill(trace, brake_at + 30, brake_at + 80, brake=0.45, throttle=0.0)
    fill(trace, brake_at + 80, brake_at + 110, brake=0.12, throttle=0.2)
    fill(trace, brake_at, apex, throttle=0.0)
    index = trace.index_of(brake_at)
    last = trace.index_of(end)
    n = trace.bin_count()
    for _step in range(n):
        dist = trace.dist_of(index)
        if dist <= apex:
            u = (dist - brake_at) / max(1.0, apex - brake_at)
            trace.speed[index] = 52 - 26 * u
        else:
            u = (dist - apex) / max(1.0, end - apex)
            trace.speed[index] = 26 + 18 * min(1.0, u)
        if brake_at <= dist <= apex:
            u = (dist - brake_at) / max(1.0, apex - brake_at)
            trace.steer[index] = sign * 0.5 * u
            # From the outside (+4 * sign) to the inside (-6 * sign).
            trace.lateral[index] = sign * (4 - 10 * u) * inside_scale
        elif apex < dist <= end:
            u = (dist - apex) / max(1.0, end - apex)
            trace.steer[index] = sign * 0.5 * (1 - u)
            trace.lateral[index] = sign * (-6 + 10 * min(1.0, u)) * inside_scale
        if index == last:
            break
        index = (index + 1) % n


def test_detects_separate_braking_zones():
    trace = blank_trace(2000, 2.0, speed=52)
    for brake_at in (400, 900, 1400, 1900):
        _plant_corner(trace, brake_at, sign=1 if brake_at % 800 else -1)
    corners = detect_corners(trace)
    assert len(corners) == 4
    assert [corner.name for corner in corners] == ["Turn 1", "Turn 2", "Turn 3", "Turn 4"]
    first = corners[0]
    assert abs(first.brake_dist_m - 400) < 20
    assert first.peak_brake >= 0.8
    assert first.min_speed_mps * 3.6 < 120
    assert first.time_to_peak_s < 1.5
    assert first.release_time_s > 0.2


def test_measure_line_from_path_lateral():
    trace = blank_trace()
    _plant_corner(trace, 600, sign=-1)
    measured = measure_window(trace, 500, 900, inside_sign=-1, name="Turn 1", corner_index=1)
    assert measured.apex_inside_m > 3.0
    assert measured.used_lateral
    assert measured.track_out_m > 1.0


def test_wide_line_is_less_inside_than_reference():
    reference = blank_trace()
    current = blank_trace()
    _plant_corner(reference, 600, sign=-1, inside_scale=1.0)
    _plant_corner(current, 600, sign=-1, inside_scale=0.35)
    ref = measure_window(reference, 500, 900, inside_sign=-1, name="Turn 2", corner_index=2)
    cur = measure_window(current, 500, 900, inside_sign=-1, name="Turn 2", corner_index=2)
    assert ref.apex_inside_m - cur.apex_inside_m > 2.0


def test_world_arc_puts_the_apex_toward_the_inside():
    bins = 400
    bin_m = 2.0
    trace = blank_trace(bins, bin_m, speed=40)
    # Quarter-ish arc, travelling with increasing angle. Inside is toward the centre.
    radius = 80.0
    for index in range(bins):
        angle = math.radians(-10 + index * 0.4)
        trace.x[index] = radius * math.cos(angle)
        trace.z[index] = radius * math.sin(angle)
        trace.lateral[index] = 0.0
        # Slow in the middle so the corner detector has a stop to hang the line on.
        if 120 <= index <= 220:
            trace.brake[index] = 0.6
            trace.throttle[index] = 0.0
            trace.speed[index] = 40 - 18 * math.sin((index - 120) / 100 * math.pi)
            trace.steer[index] = 0.4
    measured = measure_window(trace, trace.dist_of(100), trace.dist_of(250), name="Turn 1", corner_index=1)
    assert measured.apex_inside_m > 1.0
    assert not measured.used_lateral


def test_reference_lap_from_the_demo_has_four_corners_and_a_target_speed():
    shapes = default_shapes()
    samples, _t, elapsed = build_lap(shapes, 1, 0.0, 0.0)
    assert elapsed > 20
    from lmu_voice_coach.trace import trace_from_samples

    trace = trace_from_samples(samples)
    assert trace is not None and trace.coverage > 0.9
    corners = detect_corners(trace)
    assert len(corners) >= 4
    # The third stop is the one the demo criticises. Its minimum is about 95 km/h.
    turn = corners[2]
    assert abs(turn.min_speed_mps * 3.6 - 95) < 8
    assert turn.peak_brake > 0.7
