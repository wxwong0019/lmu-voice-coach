"""The stop stays on the card until the trail is done.

A saved stop used to drop once speed was within 4 m/s of the apex, or the
car was within 3 m of it. The pedal was still down, so the card went blank
and the bar never trailed off with the wheel.
"""

from pathlib import Path

from lmu_voice_coach.coach import CoachSession
from lmu_voice_coach.hud import hud_state
from lmu_voice_coach.models import Settings
from lmu_voice_coach.plan import SpeedCurve, _lap_apexes, _sustained_decel, pedal_target
from lmu_voice_coach.record import load_recording


def _stop_curve() -> SpeedCurve:
    curve = SpeedCurve(length_m=4536.0)
    curve.apexes = [(740.0, 18.0, 70.0, 14.0)]
    curve.peak_decel = 16.0
    return curve


def _call(**overrides):
    values = dict(
        speed_mps=40.0,
        dist_m=700.0,
        length_m=4536.0,
        curve=_stop_curve(),
        brake=0.6,
        lat_g=0.2,
        slip=0.3,
        steer=0.0,
        throttle=0.0,
        off_track=False,
        aggression=0.95,
        lat_limit_g=1.55,
        decel_g=1.65,
    )
    values.update(overrides)
    return pedal_target(**values)


def test_a_slow_straight_stop_stays_bound_and_says_lift():
    # 21 m/s is within 4 m/s of the 18 m/s apex, so the old card dropped the
    # stop and went blank. Little speed is left, so the straight-line mark
    # has already fallen, and the bar stays up.
    still_there = _call(speed_mps=21.0, dist_m=732.0, steer=0.04, lat_g=0.3, brake=0.69)
    assert still_there.bound, still_there
    assert still_there.word == "LIFT", still_there.word
    assert still_there.signed > -0.42
    fast = _call(speed_mps=40.0, dist_m=700.0, steer=0.0, lat_g=0.1, brake=0.0)
    assert fast.word == "BRAKE", fast.word
    close = hud_state(
        speed_mps=21.0, lap_dist_m=738.5, length_m=4536.0, brake=0.69,
        points=[], steer=0.04, lat_g=0.3, throttle=0.0, now_t=1.0,
        aggression=0.95, lat_limit_g=1.55, decel_g=1.65, curve=_stop_curve(),
    )
    assert close.in_stop and close.show_pedal and close.headline == "LIFT"
    # At the apex speed, on a near-straight wheel, still on the brakes: LIFT.
    call = _call(speed_mps=17.0, dist_m=732.0, steer=0.04, lat_g=0.3, brake=0.69)
    assert call.bound, call
    assert call.word == "LIFT", call.word
    assert -0.42 < call.signed <= -0.08
    state = hud_state(
        speed_mps=17.0, lap_dist_m=732.0, length_m=4536.0, brake=0.69,
        points=[], steer=0.04, lat_g=0.3, throttle=0.0, now_t=1.2,
        aggression=0.95, lat_limit_g=1.55, decel_g=1.65, curve=_stop_curve(),
    )
    assert state.in_stop
    assert state.show_pedal
    assert state.headline == "LIFT"
    assert 0.05 < state.target_brake < 0.42


def test_within_3m_of_the_apex_the_bar_is_still_there():
    call = _call(speed_mps=22.0, dist_m=738.0, steer=0.2, lat_g=0.6, brake=0.4)
    assert call.bound
    assert call.word in ("BRAKE", "LIFT", "")
    state = hud_state(
        speed_mps=22.0, lap_dist_m=738.0, length_m=4536.0, brake=0.4,
        points=[], steer=0.2, lat_g=0.6, now_t=2.0,
        aggression=0.95, lat_limit_g=1.55, decel_g=1.65, curve=_stop_curve(),
    )
    assert state.show_pedal
    assert state.in_stop


def test_the_trail_falls_with_the_wheel_and_does_not_blank():
    marks = []
    words = []
    for steer in (0.0, 0.1, 0.2, 0.3, 0.4, 0.5, 0.55):
        # Near the apex speed the wheel may finish the release. Well above it
        # the mark is the speed still left, so a fast car is not lifted by lock.
        call = _call(speed_mps=24.0, dist_m=700.0, steer=steer, lat_g=0.3, brake=0.5)
        assert call.bound, steer
        marks.append(-call.signed)
        words.append(call.word)
        state = hud_state(
            speed_mps=24.0, lap_dist_m=700.0, length_m=4536.0, brake=0.5,
            points=[], steer=steer, lat_g=0.3, now_t=steer + 1.0,
            aggression=0.95, lat_limit_g=1.55, decel_g=1.65, curve=_stop_curve(),
        )
        assert state.show_pedal, steer
        assert state.in_stop
        if state.headline == "":
            assert state.target_brake <= 0.05
    assert words[0] == "BRAKE"
    assert "LIFT" in words
    assert marks[-1] == 0.0
    for earlier, later in zip(marks, marks[1:]):
        assert later <= earlier + 1e-9, marks


def test_overslow_moves_toward_nothing_but_stays_lift():
    at = _call(speed_mps=18.0, dist_m=710.0, steer=0.02, lat_g=0.2, brake=0.7)
    under = _call(speed_mps=10.0, dist_m=710.0, steer=0.02, lat_g=0.2, brake=0.7)
    assert at.word == "LIFT" and under.word == "LIFT"
    assert under.signed > at.signed  # closer to 0
    assert under.signed <= -0.08
    # Turning the wheel cannot put the brake back.
    turned = _call(speed_mps=10.0, dist_m=710.0, steer=0.35, lat_g=0.4, brake=0.7)
    assert -turned.signed <= -under.signed + 1e-9


def test_a_passed_fast_apex_does_not_lift_a_slower_stop_still_ahead():
    # 2721 m is already behind him at 42.9 m/s. 2847 m still wants 12.5 m/s.
    # He is at 38 m/s on a straight wheel, so the passed apex looks "slow
    # enough" and the one ahead does not. The card stays on the firm brake.
    curve = SpeedCurve(length_m=4536.0)
    curve.apexes = [
        (2721.0, 42.9, 62.4, 13.1),
        (2847.0, 12.5, 62.4, 9.2),
    ]
    curve.peak_decel = 16.0
    call = pedal_target(
        speed_mps=40.0, dist_m=2755.0, length_m=4536.0, curve=curve,
        brake=0.5, lat_g=0.05, slip=0.2, steer=0.0, throttle=0.0,
        off_track=False, aggression=0.95, lat_limit_g=1.55, decel_g=1.65,
    )
    assert call.bound
    assert call.word == "BRAKE", call.word
    assert call.signed <= -0.42


def test_the_pedal_coming_up_ends_the_stop():
    call = _call(speed_mps=16.0, dist_m=730.0, steer=0.05, brake=0.0, throttle=0.4)
    assert not call.bound
    assert call.word not in ("BRAKE", "LIFT")


def test_braking_that_is_not_this_stop_is_still_blank():
    early = _call(speed_mps=70.0, dist_m=200.0, brake=0.6, steer=0.0)
    assert early.word == ""
    assert not early.bound


def _recordings():
    folder = Path(__file__).resolve().parent / "recordings"
    return sorted(path for path in folder.glob("*.lmurec") if path.stat().st_size > 1000)


def _laps(samples):
    laps = []
    current = []
    previous = None
    for item in samples:
        if previous is not None and item.lap_dist_m < previous - 500 and len(current) > 30:
            laps.append(current)
            current = []
        current.append(item)
        previous = item.lap_dist_m
    if len(current) > 30:
        laps.append(current)
    return laps


def _map_from(samples, source_laps):
    curve = SpeedCurve(length_m=samples[0].track_length_m or 0.0)
    apexes = []
    for lap in source_laps:
        if len(lap) < 40:
            continue
        apexes.extend(row for row in _lap_apexes(lap) if row[3] >= 4.0)
        curve.peak_decel = max(curve.peak_decel, _sustained_decel(lap))
    curve.apexes = apexes
    return curve


def _replay(path, *, preloaded):
    samples, _marks, header = load_recording(path)
    aggression = float(header.get("aggression") or 0.85)
    session = CoachSession(settings=Settings(aggression=aggression, voice_calls=False, voice_beeps=False))
    if preloaded and samples:
        laps = _laps(samples)
        source = laps[:-1] if len(laps) > 1 else laps
        session._speed_curve = _map_from(samples, source)
    frames = []
    for item in samples:
        session.feed(item)
        frames.append(session._last_hud)
    return samples, frames


def _words_agree(state):
    word = state.headline
    brake = state.target_brake
    throttle = state.target_throttle
    if word == "BRAKE":
        assert brake >= 0.42 - 1e-6, brake
        assert throttle == 0.0
    elif word == "LIFT" and state.reason != "slide":
        assert 0.05 < brake < 0.42, brake
        assert throttle == 0.0
    elif word == "READY":
        assert brake > 0.05 and throttle == 0.0
    elif word == "FULL":
        assert throttle >= 0.72 - 1e-6 and brake == 0.0
    elif word == "MORE":
        assert 0.42 <= throttle < 0.72 and brake == 0.0
    elif word == "GENTLE":
        assert 0.14 <= throttle < 0.42 and brake == 0.0
    elif word in ("STEADY", "EASE"):
        assert brake == 0.0 and throttle == 0.0
    elif word == "":
        # Below the LIFT line the word is gone. The bar may still sit just off 0.
        assert brake <= 0.05 and throttle == 0.0
    else:
        raise AssertionError(word)


def test_preloaded_replays_keep_the_trail_on_the_card():
    checked = 0
    overslow = 0
    for path in _recordings():
        samples, frames = _replay(path, preloaded=True)
        previous = None
        for item, state in zip(samples, frames):
            if state is None or item.in_pits:
                previous = None
                continue
            checked += 1
            _words_agree(state)
            if state.in_stop and item.brake > 0.08:
                assert state.show_pedal, (path.name, item.lap_dist_m, state.headline)
                if state.headline == "":
                    assert state.target_brake <= 0.05
                else:
                    assert state.headline in ("BRAKE", "LIFT", "EASE", "READY")
            if (
                state.in_stop
                and item.brake >= 0.15
                and abs(item.steering) <= 0.10
                and abs(item.lat_g) < 0.50
                and state.target_mps > 8.0
                and item.speed_mps <= state.target_mps
                and state.headline != "EASE"
            ):
                # LIFT when this corner's speed is met. BRAKE when a slower stop
                # is still ahead: the target on the card can be the apex just passed.
                assert state.headline in ("LIFT", "BRAKE"), (
                    path.name, round(item.lap_dist_m), state.headline, state.target_brake, state.target_mps,
                )
                if state.headline == "LIFT":
                    overslow += 1
            if (
                previous is not None
                and state.in_stop
                and previous[0].in_stop
                and item.brake >= 0.08
                and abs(item.steering) > abs(previous[1].steering) + 0.04
                and abs(item.lat_g) >= abs(previous[1].lat_g) - 0.15
                and item.speed_mps <= previous[1].speed_mps + 1.0
            ):
                assert state.target_brake <= previous[0].target_brake + 0.12, (
                    path.name, round(item.lap_dist_m), previous[0].target_brake, state.target_brake,
                )
            previous = (state, item)
    assert checked > 1000
    assert overslow > 0


def test_fuji_blank_file_trails_instead_of_clearing():
    path = Path(__file__).resolve().parent / "recordings" / "Fuji_v037_blank.lmurec"
    assert path.exists()
    samples, frames = _replay(path, preloaded=True)
    zones = (640.0, 1179.0, 2680.0, 3051.0)
    seen = {
        zone: {"brake": False, "lift": False, "blank": 0, "pedal": False, "high": None, "low": None}
        for zone in zones
    }
    for item, state in zip(samples, frames):
        if state is None:
            continue
        for zone in zones:
            if not (zone - 30.0 <= item.lap_dist_m <= zone + 160.0):
                continue
            if state.headline == "BRAKE":
                seen[zone]["brake"] = True
            if state.headline == "LIFT" and state.target_brake > 0.05:
                seen[zone]["lift"] = True
            if state.in_stop and state.headline in ("BRAKE", "LIFT") and state.target_brake > 0.05:
                row = seen[zone]
                row["high"] = state.target_brake if row["high"] is None else max(row["high"], state.target_brake)
                row["low"] = state.target_brake if row["low"] is None else min(row["low"], state.target_brake)
            if item.brake >= 0.2:
                seen[zone]["pedal"] = True
                if state.in_stop:
                    assert state.show_pedal, (zone, item.lap_dist_m, state.headline)
                    assert state.headline != "" or state.target_brake <= 0.05
                    if not state.show_pedal:
                        seen[zone]["blank"] += 1
    for zone, row in seen.items():
        row["faded"] = (
            row["high"] is not None and row["low"] is not None and row["low"] <= row["high"] - 0.08
        )
    for zone, row in seen.items():
        assert row["pedal"], zone
        # BRAKE is the bite's gap. An early pedal on a known corner is LIFT
        # until that gap arrives, and it must not clear the card.
        assert row["brake"] or row["lift"], zone
        assert row["blank"] == 0
        assert row["faded"] or row["lift"], zone
    assert any(row["lift"] for row in seen.values())
