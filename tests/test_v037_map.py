"""The map survives a new session, and the mark trails off after the brake point."""

from lmu_voice_coach.engine import Engine
from lmu_voice_coach.models import Settings
from lmu_voice_coach.plan import SpeedCurve, _trail_mark, pedal_target
from lmu_voice_coach.store import Store

from helpers import sample


def _stop_curve() -> SpeedCurve:
    curve = SpeedCurve(length_m=4536.0)
    # A real stop: apex 740 m, carried 70 m/s, apex 18 m/s, about 1.4 g.
    curve.apexes = [(740.0, 18.0, 70.0, 14.0)]
    curve.peak_decel = 16.0
    curve.add(740.0, 0.02)
    curve.add(740.0, 0.02)
    return curve


def test_saved_stops_brake_on_the_first_lap_of_a_new_session(tmp_path):
    store = Store(tmp_path)
    store.save_curve("Fuji Speedway", "Garage 59 2026 #10:LM", _stop_curve())
    again = Store(tmp_path)
    loaded = again.get_curve("Fuji Speedway", "Garage 59 2026 #10:LM")
    assert loaded is not None
    assert loaded.apexes[0][0] == 740.0
    # Same key, including the strip. A space must not miss the file.
    assert again.get_curve(" Fuji Speedway ", "Garage 59 2026 #10:LM") is not None

    engine = Engine(again, Settings(), speaker=object())
    engine._ensure_reference("Fuji Speedway", "Garage 59 2026 #10:LM")
    assert engine.session._speed_curve is not None
    assert engine.session._speed_curve.apexes

    call = pedal_target(
        speed_mps=70.0,
        dist_m=590.0,
        length_m=4536.0,
        curve=engine.session._speed_curve,
        brake=0.0,
        lat_g=0.1,
        slip=0.2,
        steer=0.0,
        throttle=1.0,
        off_track=False,
        aggression=0.95,
        lat_limit_g=1.55,
        decel_g=1.65,
    )
    assert call.word == "BRAKE", call.word
    assert call.signed <= -0.42


def test_a_partial_lap_keeps_a_real_stop(tmp_path):
    from lmu_voice_coach.plan import learn_stops

    curve = SpeedCurve(length_m=4536.0)
    samples = []
    dist = 2500.0
    speed = 60.0
    for i in range(80):
        dist += 3.0
        braking = 20 <= i <= 45
        if braking:
            speed = max(16.0, speed - 1.1)
        elif i > 45:
            speed = min(40.0, speed + 0.8)
        samples.append(sample(
            t=i * 0.05,
            lap_dist_m=dist,
            track_length_m=4536.0,
            speed_mps=speed,
            brake=0.8 if braking else 0.0,
            in_pits=False,
        ))
    # The line has not been crossed. The stop is only in the open lap.
    learn_stops(curve, samples)
    store = Store(tmp_path)
    store.save_curve("Fuji Speedway", "Garage 59 2026 #10:LM", curve)
    loaded = Store(tmp_path).get_curve("Fuji Speedway", "Garage 59 2026 #10:LM")
    assert loaded is not None
    assert any(row[3] >= 4.0 for row in loaded.apexes)


def test_a_torn_curve_file_is_not_replaced(tmp_path):
    path = tmp_path / "speed_curves.json"
    path.write_text("{not json", encoding="utf-8")
    store = Store(tmp_path)
    store.save_curve("Fuji Speedway", "Garage 59 2026 #10:LM", _stop_curve())
    assert path.read_text(encoding="utf-8") == "{not json"


def test_trail_falls_with_the_wheel_and_is_gone_at_apex_lock():
    straight = _trail_mark(long_left=15.0, long_max=15.0, steer=0.0, lat_g=0.1)
    assert straight <= -0.9
    half = _trail_mark(long_left=15.0, long_max=15.0, steer=0.28, lat_g=0.4)
    assert straight < half < -0.05
    apex = _trail_mark(long_left=15.0, long_max=15.0, steer=0.55, lat_g=1.1)
    assert apex == 0.0
    loaded = _trail_mark(long_left=4.0, long_max=15.0, steer=0.0, lat_g=1.40)
    assert loaded > -0.42


def test_a_bad_number_does_not_drop_the_map_or_crash(tmp_path):
    store = Store(tmp_path)
    store.save_curve("Fuji Speedway", "Garage 59 2026 #10:LM", _stop_curve())
    path = tmp_path / "speed_curves.json"
    raw = path.read_text(encoding="utf-8")
    broken = raw.replace("0.02", "\"nope\"", 1)
    path.write_text(broken, encoding="utf-8")
    loaded = Store(tmp_path).get_curve("Fuji Speedway", "Garage 59 2026 #10:LM")
    assert loaded is not None
    assert loaded.apexes


def test_a_non_stop_does_not_erase_a_stored_stop():
    from lmu_voice_coach.plan import _install_apexes

    curve = _stop_curve()
    _install_apexes(curve, [(742.0, 30.0, 30.0, 0.0)], authoritative=True)
    assert curve.apexes[0][3] >= 4.0


def test_the_card_brakes_from_apexes_alone():
    from lmu_voice_coach.hud import hud_state

    curve = SpeedCurve(length_m=4536.0)
    curve.apexes = [(740.0, 18.0, 70.0, 14.0)]
    curve.peak_decel = 16.0
    state = hud_state(
        speed_mps=70, lap_dist_m=590, length_m=4536, brake=0.0, points=[],
        steer=0.0, lat_g=0.1, throttle=1.0, now_t=1.0,
        aggression=0.95, lat_limit_g=1.55, decel_g=1.65, curve=curve,
    )
    assert state.headline == "BRAKE"
    assert state.target_brake > 0.4


def test_a_gentle_stop_is_called_where_it_starts_and_not_early():
    curve = SpeedCurve(length_m=4536.0)
    # 70 to 20 m/s at 5 m/s² starts about 450 m out. The old window was ~300 m,
    # so this call never arrived.
    curve.apexes = [(1000.0, 20.0, 70.0, 5.0)]
    curve.peak_decel = 16.0
    common = dict(
        speed_mps=70.0, length_m=4536.0, curve=curve, brake=0.0, lat_g=0.1,
        slip=0.2, steer=0.0, throttle=1.0, off_track=False, aggression=0.95,
        lat_limit_g=1.55, decel_g=1.65,
    )
    early = pedal_target(dist_m=400.0, **common)
    # The point is the car's peak braking from the speed he has now, not the
    # gentle average of that one stop. From 70 m/s that is about 160 m out.
    at_the_point = pedal_target(dist_m=850.0, **common)
    assert early.word == ""
    assert at_the_point.word == "BRAKE"


def test_the_trail_follows_the_circle_when_the_tyre_is_loaded():
    # Lateral g has not used the whole circle. The mark stays a firm brake.
    # A fixed cap at 1.32 g used to snap this to a light trail.
    firm = _trail_mark(long_left=8.0, long_max=15.0, steer=0.11, lat_g=1.40)
    assert firm <= -0.42


def test_a_pedal_already_down_is_not_steady():
    curve = _stop_curve()
    # Well before the stop, already on the brakes. Not a throttle word, not STEADY.
    early = pedal_target(
        speed_mps=70.0, dist_m=200.0, length_m=4536.0, curve=curve,
        brake=0.6, lat_g=0.1, slip=0.2, steer=0.0, throttle=0.0,
        off_track=False, aggression=0.95, lat_limit_g=1.55, decel_g=1.65,
    )
    assert early.word == ""


def test_an_unseen_slide_is_still_ease_and_a_known_exit_still_has_throttle():
    slide = pedal_target(
        speed_mps=40.0, dist_m=2600.0, length_m=4536.0, curve=None,
        brake=0.0, lat_g=0.4, slip=4.0, steer=0.2, yaw_rate=0.8, throttle=0.7,
        off_track=False, aggression=0.95, lat_limit_g=1.55, decel_g=1.65,
    )
    assert slide.word == "EASE"
    curve = _stop_curve()
    # Just past the apex, wheel opening, pedal up. The exit is known.
    exit_ = pedal_target(
        speed_mps=24.0, dist_m=820.0, length_m=4536.0, curve=curve,
        brake=0.0, lat_g=0.4, slip=0.3, steer=0.2, throttle=0.4,
        off_track=False, aggression=0.95, lat_limit_g=1.55, decel_g=1.65,
    )
    assert exit_.word in ("GENTLE", "MORE", "FULL")


def test_an_old_best_lap_seeds_the_map(tmp_path):
    from lmu_voice_coach.engine import Engine
    from lmu_voice_coach.trace import trace_from_samples

    samples = []
    dist = 0.0
    clock = 0.0
    speed = 60.0
    while dist < 4000.0:
        braking = 700.0 <= dist <= 980.0
        if braking:
            speed = max(18.0, speed - 1.5)
        elif dist > 980.0:
            speed = min(55.0, speed + 0.5)
        else:
            speed = 60.0
        samples.append(sample(
            t=clock, lap_dist_m=dist, track_length_m=4000.0, speed_mps=speed,
            brake=0.85 if braking else 0.0, throttle=0.0 if braking else 1.0,
            x=dist, z=0.0, track="Fuji Speedway", car="Test Car",
        ))
        clock += 2.0 / max(speed, 1.0)
        dist += 2.0
    trace = trace_from_samples(samples)
    assert trace is not None
    store = Store(tmp_path)
    store.save_best(trace, clock)
    engine = Engine(Store(tmp_path), Settings(), speaker=object())
    engine._ensure_reference("Fuji Speedway", "Test Car")
    curve = engine.session._speed_curve
    assert curve is not None and any(row[3] >= 4.0 for row in curve.apexes)
    again = Store(tmp_path).get_curve("Fuji Speedway", "Test Car")
    assert again is not None and again.apexes


def test_an_unseen_straight_is_not_full_or_steady():
    quiet = pedal_target(
        speed_mps=60.0, dist_m=2600.0, length_m=4536.0, curve=None,
        brake=0.0, lat_g=0.2, slip=0.2, steer=0.02, throttle=1.0,
        off_track=False, aggression=0.95, lat_limit_g=1.55, decel_g=1.65,
    )
    assert quiet.word == ""
    braking = pedal_target(
        speed_mps=55.0, dist_m=2700.0, length_m=4536.0, curve=None,
        brake=0.6, lat_g=0.2, slip=0.2, steer=0.02, throttle=0.0,
        off_track=False, aggression=0.95, lat_limit_g=1.55, decel_g=1.65,
    )
    assert braking.word not in ("FULL", "STEADY", "BRAKE")
