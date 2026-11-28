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
        dist_m=560.0,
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
