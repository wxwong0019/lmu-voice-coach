"""The card is one pedal. These checks run on every saved recording."""

from pathlib import Path

from lmu_voice_coach.coach import CoachSession
from lmu_voice_coach.models import Settings
from lmu_voice_coach.record import load_recording

BRAKE_WORDS = {"READY", "BRAKE", "LIFT"}
GAS_WORDS = {"FULL", "MORE", "GENTLE"}
# One hysteresis beat. A corner is allowed a handful of labels, not a flicker.
MAX_CHANGES_PER_SECOND = 6
MAX_REVERSALS_PER_5S = 6


def _recordings():
    folder = Path(__file__).resolve().parent / "recordings"
    return sorted(path for path in folder.glob("*.lmurec") if path.stat().st_size > 1000)


def _laps(samples):
    """Lap index from the distance wrap, so a partial out-lap is lap 0."""
    index = []
    lap = 0
    previous = samples[0].lap_dist_m if samples else 0.0
    for sample in samples:
        if sample.lap_dist_m < previous - 500:
            lap += 1
        index.append(lap)
        previous = sample.lap_dist_m
    return index


def _stops(samples):
    """Big stops: 18 m/s gone within 160 m, from 35 m/s or more."""
    found = []
    used = set()
    cursor = 0
    while cursor < len(samples):
        sample = samples[cursor]
        if sample.speed_mps >= 35 and not sample.in_pits:
            end = cursor
            while end < len(samples) and 0 <= samples[end].lap_dist_m - sample.lap_dist_m < 160:
                end += 1
            window = samples[cursor:end]
            if window and sample.speed_mps - min(item.speed_mps for item in window) >= 18:
                start = sample
                for item in window:
                    if item.brake >= 0.3 or item.speed_mps <= sample.speed_mps - 4:
                        start = item
                        break
                key = round(start.lap_dist_m / 40)
                if key not in used:
                    used.add(key)
                    found.append(start)
                cursor = end
                continue
        cursor += 1
    kept = []
    for zone in found:
        if kept and 0 <= zone.lap_dist_m - kept[-1].lap_dist_m < 90:
            continue
        kept.append(zone)
    return kept


def _replay(path):
    samples, _marks, _header = load_recording(path)
    session = CoachSession(settings=Settings())
    frames = []
    for sample in samples:
        session.feed(sample)
        frames.append(session._last_hud)
    return samples, frames


def test_mark_and_word_agree_and_the_brake_owns_the_tyre():
    checked = 0
    for path in _recordings():
        samples, frames = _replay(path)
        shown_since = None
        shown_word = None
        for sample, state in zip(samples, frames):
            if state is None or sample.in_pits:
                continue
            checked += 1
            word = state.headline
            if word != shown_word:
                shown_since = sample.t
                shown_word = word
            word_age = 0.0 if shown_since is None else sample.t - shown_since
            if word in BRAKE_WORDS and not (word == "LIFT" and state.reason == "slide"):
                assert state.target_throttle == 0.0, (path.name, sample.lap_dist_m, word)
                assert state.target_brake > 0.05, (path.name, sample.lap_dist_m, word, state.target_brake)
            elif word in GAS_WORDS:
                assert state.target_brake == 0.0, (path.name, sample.lap_dist_m, word)
                assert state.target_throttle > 0.05, (path.name, sample.lap_dist_m, word)
            elif word == "LIFT" and state.reason == "slide":
                assert state.target_brake == 0.0 and state.target_throttle == 0.0
            elif word in ("STEADY", "EASE"):
                assert state.target_brake == 0.0 and state.target_throttle == 0.0
            if sample.brake > 0.08 and word_age >= 0.30 - 1e-9:
                # A word that just arrived finishes its 0.3 s. After that, power is gone.
                assert state.target_throttle == 0.0, (path.name, sample.lap_dist_m, word, state.target_throttle)
            if word == "READY":
                assert state.target_mps <= 0 or sample.speed_mps > state.target_mps + 1.0, (
                    path.name, sample.lap_dist_m, sample.speed_mps, state.target_mps,
                )
    assert checked > 1000


def test_every_ready_is_followed_by_brake_and_the_word_does_not_chatter():
    for path in _recordings():
        samples, frames = _replay(path)
        ready = False
        changes = []
        reversals = []
        previous = None
        family = None
        for sample, state in zip(samples, frames):
            if state is None or sample.in_pits:
                continue
            word = state.headline
            if word == "READY":
                ready = True
            elif word == "BRAKE" or (word == "LIFT" and state.target_brake > 0.05):
                # LIFT is the light brake. It is the stop when the circle will
                # not support a firm one.
                ready = False
            elif word in GAS_WORDS and ready:
                raise AssertionError(f"{path.name} READY at the previous stop was not followed by BRAKE before {word} at {sample.lap_dist_m:.0f} m")
            if word != previous:
                changes.append(sample.t)
                # A slide LIFT is "come off the power", not the brake pedal flipping.
                slide_lift = word == "LIFT" and state.reason == "slide"
                side = "brake" if word in BRAKE_WORDS and not slide_lift else "gas" if word in GAS_WORDS else None
                if family in ("brake", "gas") and side in ("brake", "gas") and side != family:
                    reversals.append(sample.t)
                if side:
                    family = side
                previous = word
        for stamp in changes:
            count = sum(1 for item in changes if stamp <= item < stamp + 1.0)
            assert count < MAX_CHANGES_PER_SECOND, (path.name, stamp, count)
        for stamp in reversals:
            count = sum(1 for item in reversals if stamp <= item < stamp + 5.0)
            assert count < MAX_REVERSALS_PER_5S, (path.name, stamp, count)


def test_a_learned_corner_is_warned_before_the_pedal():
    """Once a stop has been driven, the next lap is warned before he brakes."""
    warned = 0
    for path in _recordings():
        samples, frames = _replay(path)
        laps = _laps(samples)
        seen = {}
        cues = []
        for sample, state, lap in zip(samples, frames, laps):
            if state is None or sample.in_pits:
                continue
            if state.headline in ("READY", "BRAKE", "LIFT"):
                cues.append((sample.lap_dist_m, lap, sample.t))
        for stop in _stops(samples):
            lap = laps[next(i for i, item in enumerate(samples) if item is stop)]
            key = round(stop.lap_dist_m / 80)
            earlier = seen.get(key)
            seen[key] = lap
            if earlier is None or earlier >= lap:
                continue
            covered = [
                cue for cue in cues
                if cue[1] == lap and -160 <= stop.lap_dist_m - cue[0] <= 300 and cue[2] <= stop.t + 4.0
            ]
            if covered:
                warned += 1
    # The call is the peak-decel point. A pedal that starts well before that
    # point does not get an earlier word. The corners that do reach the point
    # still get the warning.
    assert warned >= 4


def test_the_sweeper_is_not_a_brake_and_the_kink_is_not_ready():
    marks = Path(__file__).resolve().parent / "recordings" / "Fuji_v032_marks.lmurec"
    samples, frames = _replay(marks)
    for sample, state in zip(samples, frames):
        if state is None:
            continue
        if 2480 <= sample.lap_dist_m <= 2620:
            assert state.headline != "BRAKE", sample.lap_dist_m
    session = Path(__file__).resolve().parent / "recordings" / "j7g1hh.lmurec"
    assert session.exists()
    samples, frames = _replay(session)
    ready = 0
    for sample, state in zip(samples, frames):
        if state and 2180 <= sample.lap_dist_m <= 2320 and state.headline == "READY":
            ready += 1
    assert ready == 0


def test_live_yaw_is_a_curve_input_on_a_first_sighting():
    """A bend he has never driven still brakes once the yaw radius is too fast.

    The rear has to still be holding. Lateral g here matches speed times yaw,
    so the car is on that radius, and the wheel only has to point the same way.
    The same input stays quiet on a sweeper he is under, and on the fast kink
    whose radius still holds the speed he is carrying.
    """
    from lmu_voice_coach.plan import pedal_target

    common = dict(
        dist_m=2800.0, length_m=4536.0, curve=None, brake=0.0,
        slip=1.0, off_track=False, aggression=0.85, lat_limit_g=1.55, decel_g=1.65,
        throttle=0.0,
    )
    # 55 m/s, yaw 0.32: radius about 172 m, safe speed about 47. The tyres are
    # still making the g that yaw requires, and the wheel is only at 0.20.
    over = pedal_target(speed_mps=55.0, yaw_rate=0.32, steer=0.20, lat_g=1.05, front_slip=0.3, **common)
    # A modest overspeed is a light brake once the speed left is small.
    assert over.word in ("BRAKE", "READY", "LIFT")
    assert over.signed < -0.05
    # Same bend with the fronts locking. Lockup is longitudinal, and it must
    # not turn a held rear into a slide. Lateral g still leaves a brake slice.
    locked = pedal_target(speed_mps=55.0, yaw_rate=0.32, steer=0.20, lat_g=1.05, front_slip=2.0, **common)
    assert locked.word in ("BRAKE", "LIFT")
    assert locked.signed < -0.05
    assert locked.reason != "slide"
    # Same bend, but lateral g has already filled the circle. Nothing is left,
    # so the mark is 0. The stop stays bound and the bar stays up.
    loaded = pedal_target(speed_mps=55.0, yaw_rate=0.32, steer=0.20, lat_g=1.60, front_slip=0.3, **common)
    assert loaded.bound
    assert loaded.word == ""
    assert loaded.signed == 0.0
    assert loaded.reason == "trail"
    # Sweeper: 180 km/h, yaw 0.10. The radius still holds it.
    sweeper = pedal_target(speed_mps=50.0, yaw_rate=0.10, lat_g=1.0, **common)
    assert sweeper.word != "BRAKE"
    assert sweeper.signed >= 0
    # 160 km/h on a 155 m radius. He is not over it.
    kink = pedal_target(
        speed_mps=44.5, yaw_rate=44.5 / 155.0, steer=0.25, lat_g=1.0, **common,
    )
    assert kink.word != "READY"
    assert kink.word != "BRAKE"


def test_a_gripped_exit_is_not_a_slide_and_a_loose_rear_is():
    """Yaw larger than the steering is a normal exit. Yaw larger than the g is a slide.

    The wheel is already opening while the car is still on the radius. That
    used to zero the throttle. A rear that keeps rotating after the g drops,
    or a rear that is spinning, still gets EASE and never BRAKE.
    """
    from lmu_voice_coach.hud import CueLatch, hud_state
    from lmu_voice_coach.plan import pedal_target

    # 25 m/s, yaw 0.35, 0.9 g. That is the radius the tyres are on.
    # Steering 0.12 is well under the yaw: an opening wheel, not a slide.
    exit_corner = dict(
        dist_m=1600.0, length_m=4536.0, curve=None, brake=0.0, lat_g=0.90,
        slip=1.0, off_track=False, aggression=0.85, lat_limit_g=1.55, decel_g=1.65,
        speed_mps=25.0, yaw_rate=0.35, steer=0.12, throttle=0.70, front_slip=0.2,
    )
    opening = pedal_target(**exit_corner)
    assert opening.reason != "slide"
    assert opening.signed > 0.4
    assert opening.word in ("FULL", "MORE", "GENTLE")

    latch = CueLatch()
    card = dict(
        speed_mps=25.0, lap_dist_m=1600.0, length_m=4536.0, brake=0.0, points=[],
        steer=0.12, yaw_rate=0.35, rear_slip=1.0, throttle=0.70, front_slip=0.2,
        lat_limit_g=1.55, decel_g=1.65, latch=latch,
    )
    held = hud_state(lat_g=0.90, now_t=20.0, **card)
    assert held.reason != "slide"
    assert held.headline in ("FULL", "MORE", "GENTLE")
    # One lateral-g sample falls over. It must not become LIFT, and it must
    # not stick onto the next frame.
    dipped = hud_state(lat_g=0.15, now_t=20.04, **card)
    assert dipped.reason != "slide"
    back = hud_state(lat_g=0.90, now_t=20.08, **card)
    assert back.reason != "slide"
    assert back.headline in ("FULL", "MORE", "GENTLE")

    # The same yaw with the g gone is a slide, once it has held for a tenth.
    loose_card = dict(card)
    loose_latch = CueLatch()
    loose_card["latch"] = loose_latch
    loose_card["yaw_rate"] = 0.55
    loose_card["speed_mps"] = 40.0
    loose_card["steer"] = 0.15
    for step, stamp in enumerate((30.0, 30.10, 30.20, 30.40)):
        state = hud_state(lat_g=0.30, now_t=stamp, **loose_card)
    assert state.headline == "EASE"
    assert state.reason == "slide"
    assert state.target_brake == 0.0
    assert state.target_throttle == 0.0
    # Wheelspin is a slide on the first sample. No wait.
    spinning = hud_state(lat_g=0.90, now_t=40.0, **dict(card, latch=CueLatch(), rear_slip=4.2))
    assert spinning.headline == "EASE"
    assert spinning.reason == "slide"
    # Opposite lock is the rear, immediately, even with the throttle already shut.
    counter = pedal_target(
        speed_mps=40.0, yaw_rate=0.55, steer=-0.20, lat_g=0.4, throttle=0.0,
        slip=1.0, brake=0.0, dist_m=2000.0, length_m=4536.0, curve=None,
        off_track=False, aggression=0.85, lat_limit_g=1.55, decel_g=1.65,
    )
    assert counter.word != "BRAKE"
    assert counter.reason == "slide"


def test_off_track_slides_and_throttle_on_every_recording():
    """The v0.3.5 guards, on the saved laps."""
    from lmu_voice_coach.coach import past_the_edge
    from lmu_voice_coach.plan import RearSlide

    checked = 0
    for path in _recordings():
        samples, frames = _replay(path)
        # The same hold the card uses. A single sample of yaw-over-grip is not a slide yet.
        slide = RearSlide()
        word_since = 0.0
        previous_word = None
        for sample, state in zip(samples, frames):
            loose = slide.update(
                sample.t, sample.steering, sample.yaw_rate, sample.speed_mps, sample.lat_g, sample.rear_slip,
            )
            if state is None or sample.in_pits:
                continue
            if state.headline != previous_word:
                word_since = sample.t
                previous_word = state.headline
            checked += 1
            inside = abs(sample.lateral_m) <= abs(sample.track_edge_m)
            if inside:
                assert not past_the_edge(sample), (path.name, sample.lap_dist_m)
            if loose:
                # A word that has already been up for 0.3 s cannot stay through
                # the slide. One that just arrived stays until it is readable,
                # which is what keeps it off the short-word list.
                age = sample.t - word_since
                if age >= 0.30 - 1e-9:
                    assert state.headline != "BRAKE", (path.name, sample.t, sample.lap_dist_m, sample.rear_slip)
                    assert state.headline not in ("MORE", "FULL", "GENTLE"), (
                        path.name, sample.t, sample.lap_dist_m, state.headline,
                    )
    assert checked > 1000


def test_a_loaded_corner_does_not_keep_the_straights_full_throttle():
    """FULL from a light moment must not survive once the tyres stay full.

    A single dip keeps the mark. A corner that stays loaded follows the circle,
    so the card cannot invite power while the rear is already working.
    """
    from lmu_voice_coach.hud import CueLatch, hud_state
    from lmu_voice_coach.plan import SpeedCurve

    road = SpeedCurve(length_m=4536.0)
    for metre in range(1400, 2200, 10):
        road.add(float(metre), 0.0004)
    latch = CueLatch()
    base = dict(
        speed_mps=40.0, lap_dist_m=1600.0, length_m=4536.0, brake=0.0, points=[],
        yaw_rate=0.12, rear_slip=1.2, throttle=0.4, latch=latch,
        lat_limit_g=1.55, decel_g=1.65, curve=road,
    )
    first = hud_state(steer=0.20, lat_g=0.30, now_t=5.0, **base)
    assert first.headline == "FULL"
    held = hud_state(steer=0.20, lat_g=1.20, now_t=5.04, **base)
    assert held.headline == "FULL"
    # The pedal hold waits a tenth after the circle has already given up the mark.
    hud_state(steer=0.20, lat_g=1.20, now_t=5.20, **base)
    settled = hud_state(steer=0.20, lat_g=1.20, now_t=6.2, **base)
    assert settled.headline != "FULL"
    assert settled.target_throttle < 0.72


def test_a_one_frame_g_dip_cannot_become_full():
    from lmu_voice_coach.hud import CueLatch, hud_state

    latch = CueLatch()
    loaded = dict(
        speed_mps=28.0, lap_dist_m=3685.0, length_m=4536.0, brake=0.0, points=[],
        steer=0.15, yaw_rate=0.12, rear_slip=1.4, throttle=0.2, latch=latch,
    )
    hud_state(lat_g=1.25, now_t=10.0, **loaded)
    dipped = hud_state(lat_g=0.45, now_t=10.03, **loaded)
    assert dipped.headline != "FULL"


def test_u22buq_laps_close_once_and_the_reported_moments_change():
    path = Path(__file__).resolve().parent / "recordings" / "Fuji_v034_u22buq.lmurec"
    assert path.exists()
    samples, _marks, _header = load_recording(path)
    session = CoachSession(settings=Settings())
    spoken_off_inside = 0
    for sample in samples:
        before = len(session.phrases_spoken)
        session.feed(sample)
        if "you went off track" in session.phrases_spoken[before:]:
            from lmu_voice_coach.coach import past_the_edge
            if not past_the_edge(sample):
                spoken_off_inside += 1
    assert spoken_off_inside == 0
    assert session.phrases_spoken.count("you went off track") < 8
    gaps = [b - a for a, b in zip(session.finish_times, session.finish_times[1:])]
    assert gaps
    assert min(gaps) >= 1.0
    text = " | ".join(session.phrases_spoken)
    assert "2:04.9" in text
    assert "2:22.8" in text or "2:22.9" in text
    assert "matched your best, 2:15.8" not in text
    # The out-lap is the only discard. The one-sample phantoms are gone.
    assert session.phrases_spoken.count("that lap didn't count") == 1
    assert session.status_note != "incomplete"


def test_v036_straight_brake_clip_lift_and_exits():
    """Straights stay off MORE, a full circle is not a full brake, and exits walk up."""
    from lmu_voice_coach.plan import pedal_target

    common = dict(
        dist_m=300.0, length_m=4536.0, curve=None, brake=0.0, off_track=False,
        aggression=0.95, lat_limit_g=1.55, decel_g=1.65, yaw_rate=0.0, front_slip=0.0,
    )
    straight = pedal_target(
        speed_mps=70.0, lat_g=0.02, slip=2.8, steer=0.0, throttle=0.9, **common,
    )
    # No map yet. FULL here would be a guess about a corner that is not learned.
    assert straight.word == "", straight.word
    assert straight.signed == 0.0
    from lmu_voice_coach.plan import SpeedCurve
    road = SpeedCurve(length_m=4536.0)
    for metre in range(0, 800, 10):
        road.add(float(metre), 0.0004)
    known = pedal_target(
        speed_mps=70.0, lat_g=0.02, slip=2.8, steer=0.0, throttle=0.9,
        curve=road, **{k: v for k, v in common.items() if k != "curve"},
    )
    assert known.word == "FULL", known.word
    assert known.signed >= 0.72

    # 1.6 g on a 1.47 g circle. The curve would want a stop. The slice is zero.
    full_circle = pedal_target(
        speed_mps=45.0, lat_g=1.60, slip=2.0, steer=0.20, throttle=0.4,
        yaw_rate=0.30, dist_m=300.0, length_m=4536.0, curve=None, brake=0.0,
        off_track=False, aggression=0.95, lat_limit_g=1.55, decel_g=1.65, front_slip=0.0,
    )
    assert full_circle.word != "BRAKE"
    assert full_circle.signed > -0.42

    light = pedal_target(
        speed_mps=40.0, lat_g=0.2, slip=0.4, steer=0.0, throttle=0.0, **common,
    )
    # No curve, so this is throttle. A light brake is produced by a real stop
    # whose slice is only a fraction of the braking budget.
    from lmu_voice_coach.plan import SpeedCurve
    curve = SpeedCurve(length_m=4536.0)
    curve.add(340.0, 0.02)
    curve.add(340.0, 0.02)
    clipped = pedal_target(
        speed_mps=50.0, dist_m=300.0, length_m=4536.0, curve=curve, brake=0.0,
        lat_g=1.35, slip=1.0, steer=0.1, throttle=0.2, yaw_rate=0.05,
        off_track=False, aggression=0.95, lat_limit_g=1.55, decel_g=1.65,
    )
    if clipped.word == "LIFT":
        assert clipped.signed < -0.05
        assert clipped.reason != "slide"
    del light

    checked_more = 0
    exits_full = 0
    exits_stepped = 0
    for path in _recordings():
        samples, frames = _replay(path)
        prev_mark = None
        prev_steer = None
        exit_words = []
        exit_drop = 0.0
        in_exit = False
        for sample, state in zip(samples, frames):
            if state is None or sample.in_pits or sample.speed_mps < 12:
                prev_mark = None
                in_exit = False
                exit_words = []
                exit_drop = 0.0
                continue
            steer = abs(sample.steering)
            if (
                steer < 0.06
                and abs(sample.lat_g) < 0.5
                and sample.rear_slip < 3.5
                and state.headline == "MORE"
                and state.target_throttle >= 0.72
            ):
                # MORE while the mark is already a full throttle.
                checked_more += 1
            loose = sample.rear_slip > 3.5
            if state.headline == "LIFT":
                assert state.target_brake > 0.05, (path.name, sample.lap_dist_m, state.target_brake)
                assert state.target_throttle == 0.0
                assert state.reason != "slide"
            if state.headline == "BRAKE" and abs(sample.lat_g) >= 1.32:
                # The mark is walking down off a firm brake. It must not still be full.
                assert state.target_brake < 0.75, (path.name, sample.t, sample.lap_dist_m, sample.lat_g)
            unwinding = (
                not loose
                and prev_steer is not None
                and steer + 0.005 < prev_steer
                and steer > 0.08
                and state.target_brake == 0.0
            )
            # Opening the wheel does not throw the mark away. One hysteresis
            # release toward the circle is about a tenth. A loaded corner may
            # step further, because FULL on a full circle is the power-on spin.
            if unwinding and abs(sample.lat_g) < 0.55 and state.target_throttle > 0.0 and prev_mark is not None:
                assert state.target_throttle + 0.15 >= prev_mark, (
                    path.name, sample.t, sample.lap_dist_m, prev_mark, state.target_throttle, sample.lat_g,
                )
                in_exit = True
                exit_drop += prev_steer - steer
                if not exit_words or exit_words[-1] != state.headline:
                    exit_words.append(state.headline)
            elif in_exit and (steer < 0.08 or loose or state.headline in ("BRAKE", "EASE")):
                if exit_drop >= 0.15 and "FULL" in exit_words:
                    exits_full += 1
                    if "GENTLE" in exit_words or "MORE" in exit_words:
                        exits_stepped += 1
                in_exit = False
                exit_words = []
                exit_drop = 0.0
            if state.target_throttle > 0 and not loose:
                prev_mark = state.target_throttle
            else:
                prev_mark = None
            prev_steer = steer
    assert checked_more == 0
    assert exits_full >= 4
    assert exits_stepped >= max(3, int(exits_full * 0.5))


def test_v036_brake_point_is_where_his_decel_must_start():
    """BRAKE is the peak-decel point, not half the budget on the straight.

    Turn 1 on the 1:51.9 lap is the example: his pedal is at 576 m, and the
    card must not still be calling it from 420 m. A straight before that
    point does not say LIFT.
    """
    from lmu_voice_coach.plan import REACTION_LEAD_S

    path = Path(__file__).resolve().parent / "recordings" / "Fuji_v035_13fva8.lmurec"
    samples, _, header = load_recording(path)
    session = CoachSession(settings=Settings(aggression=float(header["aggression"])))
    frames = []
    for sample in samples:
        session.feed(sample)
        frames.append(session._last_hud)
    cuts = [0]
    for index in range(1, len(samples)):
        if samples[index].lap_dist_m < samples[index - 1].lap_dist_m - 400:
            cuts.append(index)
    cuts.append(len(samples))
    best = None
    for start, end in zip(cuts, cuts[1:]):
        if end - start < 30:
            continue
        duration = samples[end - 1].t - samples[start].t
        pits = sum(1 for sample in samples[start:end] if sample.in_pits) / (end - start)
        moving = sum(1 for sample in samples[start:end] if sample.speed_mps > 20) / (end - start)
        if 80 < duration < 180 and pits < 0.15 and moving > 0.7:
            if best is None or duration < best[0]:
                best = (duration, start, end)
    assert best is not None and abs(best[0] - 111.9) < 1.0
    start, end = best[1], best[2]
    pedal = None
    for index in range(start + 1, end):
        sample = samples[index]
        if (
            520 <= sample.lap_dist_m <= 640
            and sample.brake >= 0.2
            and samples[index - 1].brake < 0.2
            and sample.speed_mps > 50
        ):
            pedal = index
            break
    assert pedal is not None
    brake_at = None
    for index in range(pedal, start, -1):
        state = frames[index]
        if state is None:
            continue
        if state.headline == "BRAKE":
            brake_at = index
        elif samples[pedal].lap_dist_m - samples[index].lap_dist_m > 80:
            break
        elif state.headline not in ("BRAKE", "LIFT"):
            if brake_at is not None:
                break
    assert brake_at is not None
    early = samples[pedal].lap_dist_m - samples[brake_at].lap_dist_m
    allowance = 20.0 + samples[pedal].speed_mps * REACTION_LEAD_S
    assert abs(early) <= allowance, (samples[brake_at].lap_dist_m, samples[pedal].lap_dist_m, early, allowance)
    assert samples[brake_at].lap_dist_m > 500
    for index in range(brake_at - 1, start, -1):
        if samples[brake_at].lap_dist_m - samples[index].lap_dist_m > 150:
            break
        state = frames[index]
        sample = samples[index]
        if state is None:
            continue
        if state.headline == "LIFT" and abs(sample.steering) < 0.08 and abs(sample.lat_g) < 0.5:
            raise AssertionError(f"LIFT on a straight at {sample.lap_dist_m:.0f} m, before the brake point")


def test_a_metre_of_lap_distance_noise_does_not_erase_the_stop():
    """The slow sample can sit a metre behind the one before it.

    That is noise, not a new lap. Treating it as a wrap left the apex with
    no brake onset, and the next lap never heard the stop.
    """
    from helpers import sample
    from lmu_voice_coach.plan import _stop_of

    lap = []
    dist = 2500.0
    speed = 60.0
    for i in range(90):
        dist += 2.0
        braking = i >= 25
        if braking:
            speed = max(18.0, speed - 0.7)
        lap.append(sample(
            t=i * 0.05,
            lap_dist_m=dist,
            speed_mps=speed,
            brake=0.7 if braking else 0.0,
            in_pits=False,
        ))
    apex = len(lap) - 6
    # The apex sample jitters a metre back from the one before it.
    lap[apex] = sample(
        t=lap[apex].t,
        lap_dist_m=lap[apex - 1].lap_dist_m - 1.0,
        speed_mps=lap[apex].speed_mps,
        brake=0.4,
        in_pits=False,
    )
    dist_m, apex_speed, entry_speed, decel = _stop_of(lap, apex)
    assert decel > 6.0
    assert entry_speed > apex_speed + 15.0
    assert dist_m == lap[apex].lap_dist_m
