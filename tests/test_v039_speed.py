"""The brake point is the speed he has now, and the straight mark falls with it."""

from pathlib import Path

from lmu_voice_coach.coach import CoachSession
from lmu_voice_coach.hud import hud_state
from lmu_voice_coach.models import Settings
from lmu_voice_coach.plan import SpeedCurve, _speed_left_mark, pedal_target
from lmu_voice_coach.record import SessionRecorder, load_recording

BRAKE_WORDS = {"BRAKE", "LIFT"}


def _fast_entry_curve() -> SpeedCurve:
    """A stop learned from a fast lap. Today's speed is much lower."""
    curve = SpeedCurve(length_m=4635.0)
    curve.apexes = [(370.0, 17.5, 63.0, 14.0)]
    curve.peak_decel = 16.8
    return curve


def test_a_slower_lap_does_not_keep_the_fast_lap_braking_distance():
    curve = _fast_entry_curve()
    common = dict(
        length_m=4635.0, curve=curve, brake=0.0, lat_g=0.1, slip=0.2, steer=0.0,
        throttle=1.0, off_track=False, aggression=0.95, lat_limit_g=1.55, decel_g=1.65,
    )
    # 39 m/s down to 17.5 m/s at the class cap is about 50 m, plus the reaction.
    # The stored 63 m/s entry used to call this from around 239 m.
    early = pedal_target(speed_mps=39.0, dist_m=239.0, **common)
    assert early.word not in ("BRAKE", "LIFT", "READY"), early.word
    near = pedal_target(speed_mps=44.0, dist_m=310.0, **common)
    assert near.word == "BRAKE", near.word
    # Faster than the stored entry lengthens the gap. It is the same formula.
    fast = pedal_target(speed_mps=70.0, dist_m=230.0, **common)
    assert fast.word == "BRAKE", fast.word


def test_the_straight_mark_falls_as_the_speed_left_falls():
    far = _speed_left_mark(44.0, 17.5)
    close = _speed_left_mark(25.0, 17.5)
    there = _speed_left_mark(17.5, 17.5)
    assert far < close < there == 0.0
    curve = _fast_entry_curve()
    common = dict(
        dist_m=340.0, length_m=4635.0, curve=curve, brake=0.6, lat_g=0.1, slip=0.2,
        steer=0.0, throttle=0.0, off_track=False, aggression=0.95,
        lat_limit_g=1.55, decel_g=1.65,
    )
    full = pedal_target(speed_mps=44.0, **common)
    eased = pedal_target(speed_mps=25.0, **common)
    assert full.word == "BRAKE"
    assert eased.signed > full.signed
    assert eased.word in ("BRAKE", "LIFT")
    # The wheel can only take it lower.
    turned = pedal_target(speed_mps=25.0, steer=0.40, lat_g=0.8, **{k: v for k, v in common.items() if k != "steer" and k != "lat_g"})
    assert turned.signed >= eased.signed


def test_the_shown_mark_is_what_gets_recorded(tmp_path):
    curve = _fast_entry_curve()
    state = hud_state(
        speed_mps=44.0, lap_dist_m=320.0, length_m=4635.0, brake=0.0,
        points=[], steer=0.0, lat_g=0.1, throttle=1.0, now_t=1.0,
        aggression=0.95, lat_limit_g=1.55, decel_g=1.65, curve=curve,
    )
    assert state.headline == "BRAKE"
    assert state.target_brake > 0.4
    from lmu_voice_coach.models import Sample

    recorder = SessionRecorder(tmp_path)
    recorder.open("Algarve International Circuit", "United Autosports 2025 #23:ELMS")
    recorder.write_sample(
        Sample(
            t=1.0, lap_dist_m=320.0, track_length_m=4635.0, speed_mps=44.0,
            throttle=1.0, brake=0.0, steering=0.0, gear=4, rpm=7000, lap_number=1,
            sector=1, in_pits=False, last_lap_time_s=0, best_lap_time_s=-1,
            lap_invalid=False, track="Algarve International Circuit",
            car="United Autosports 2025 #23:ELMS", vehicle_class="LMGT3",
        ),
        headline=state.headline, phase=state.phase,
        mark=state.target_throttle - state.target_brake,
    )
    recorder.close()
    samples, _marks, _header = load_recording(recorder.path)
    assert samples[0].shown_mark is not None
    assert samples[0].shown_mark < -0.4
    assert samples[0].vehicle_class == "LMGT3"


def _preload(samples):
    from lmu_voice_coach.plan import SpeedCurve, _lap_apexes, _sustained_decel

    def laps_of(rows):
        laps, cur, prev = [], [], None
        for item in rows:
            if prev is not None and item.lap_dist_m < prev - 500 and len(cur) > 30:
                laps.append(cur)
                cur = []
            cur.append(item)
            prev = item.lap_dist_m
        if len(cur) > 30:
            laps.append(cur)
        return laps

    built = laps_of(samples)
    source = built[:-1] if len(built) > 1 else built
    curve = SpeedCurve(length_m=samples[0].track_length_m or 0.0)
    for lap in source:
        if len(lap) < 40:
            continue
        curve.apexes.extend(row for row in _lap_apexes(lap) if row[3] >= 4.0)
        curve.peak_decel = max(curve.peak_decel, _sustained_decel(lap))
    return curve


def _replay(path, preloaded=False):
    samples, _marks, header = load_recording(path)
    session = CoachSession(settings=Settings(
        aggression=float(header.get("aggression") or 0.85),
        voice_calls=False,
        voice_beeps=False,
    ))
    if preloaded:
        session._speed_curve = _preload(samples)
    frames = []
    for sample in samples:
        session.feed(sample)
        frames.append(session._last_hud)
    return samples, frames


def test_the_word_does_not_flicker_and_the_mark_does_not_jump():
    """One pass through a corner. No blip words, and the brake mark walks."""
    folder = Path(__file__).resolve().parent / "recordings"
    paths = sorted(folder.glob("Fuji_v03*.lmurec"))
    assert len(paths) >= 4
    checked = 0
    for path in paths:
        samples, frames = _replay(path)
        spells = []
        released = False
        for sample, state in zip(samples, frames):
            if state is None or sample.in_pits:
                continue
            checked += 1
            word = state.headline
            if spells and spells[-1][0] == word:
                spells[-1] = (word, spells[-1][1], sample.t)
            else:
                # LIFT after BRAKE is the release. Going back to BRAKE is a
                # bounce. LIFT before the first BRAKE is the early pedal, and
                # the point may still arrive.
                if spells and spells[-1][0] == "LIFT" and word == "BRAKE" and released:
                    raise AssertionError(f"{path.name} went back to BRAKE at {sample.lap_dist_m:.0f} m")
                spells.append((word, sample.t, sample.t))
            if word == "BRAKE":
                released = True
            elif word in ("", "FULL", "MORE", "GENTLE", "STEADY"):
                released = False
        for index, (word, start, _end) in enumerate(spells[:-1]):
            nxt = spells[index + 1][1]
            nxt_word = spells[index + 1][0]
            # A slide may cut a brake word. Anything else has to be readable.
            if word in BRAKE_WORDS and nxt - start < 0.30 - 1e-4 and nxt_word != "EASE":
                raise AssertionError(f"{path.name} {word} lasted {nxt - start:.2f}s at t={start:.2f}")
        prev_brake = None
        prev_word = None
        for sample, state in zip(samples, frames):
            if state is None or sample.in_pits:
                prev_brake = None
                prev_word = None
                continue
            if state.headline in BRAKE_WORDS and prev_brake is not None:
                jump = abs(state.target_brake - prev_brake)
                fall_to_lift = prev_word == "BRAKE" and state.headline == "LIFT"
                if not fall_to_lift:
                    assert jump <= 0.22 + 1e-6, (path.name, sample.lap_dist_m, prev_brake, state.target_brake)
            prev_brake = state.target_brake if state.headline in BRAKE_WORDS else None
            prev_word = state.headline
    assert checked > 1000


def test_no_word_on_the_card_is_shorter_than_a_third_of_a_second():
    """Fresh and preloaded. A word stays long enough to read, on every lap."""
    folder = Path(__file__).resolve().parent / "recordings"
    paths = sorted(folder.glob("Fuji_v03*.lmurec"))
    assert len(paths) >= 5
    for path in paths:
        for preloaded in (False, True):
            samples, frames = _replay(path, preloaded=preloaded)
            spells = []
            for sample, state in zip(samples, frames):
                if state is None or sample.in_pits:
                    continue
                word = state.headline
                if spells and spells[-1][0] == word:
                    spells[-1] = (word, spells[-1][1], sample.t, spells[-1][3])
                else:
                    spells.append((word, sample.t, sample.t, sample.lap_dist_m))
            for index, (word, start, _end, dist) in enumerate(spells[:-1]):
                if not word:
                    continue
                nxt_word, nxt_t, _nxt_end, _nxt_dist = spells[index + 1]
                # Reaching the apex speed may cut BRAKE. The release then holds.
                if word == "BRAKE" and nxt_word == "LIFT":
                    continue
                assert nxt_t - start >= 0.30 - 1e-9, (
                    path.name, "preloaded" if preloaded else "fresh", word, round(nxt_t - start, 3), dist,
                )
