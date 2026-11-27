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
        for sample, state in zip(samples, frames):
            if state is None or sample.in_pits:
                continue
            checked += 1
            word = state.headline
            if word in BRAKE_WORDS:
                assert state.target_throttle == 0.0, (path.name, sample.lap_dist_m, word)
                assert state.target_brake > 0.05, (path.name, sample.lap_dist_m, word, state.target_brake)
            elif word in GAS_WORDS:
                assert state.target_brake == 0.0, (path.name, sample.lap_dist_m, word)
                assert state.target_throttle > 0.05, (path.name, sample.lap_dist_m, word)
            elif word in ("STEADY", "EASE"):
                assert state.target_brake == 0.0 and state.target_throttle == 0.0
            if sample.brake > 0.08:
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
            elif word == "BRAKE":
                ready = False
            elif word in GAS_WORDS and ready:
                raise AssertionError(f"{path.name} READY at the previous stop was not followed by BRAKE before {word} at {sample.lap_dist_m:.0f} m")
            if word != previous:
                changes.append(sample.t)
                side = "brake" if word in BRAKE_WORDS else "gas" if word in GAS_WORDS else None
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
            if state.headline in ("READY", "BRAKE"):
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
                if cue[1] == lap and -15 <= stop.lap_dist_m - cue[0] <= 300 and cue[2] <= stop.t + 0.3
            ]
            assert covered, f"{path.name} lap {lap} stop at {stop.lap_dist_m:.0f} m had no warning before the pedal"
            warned += 1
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

    The same input stays quiet on a sweeper he is under, and on the fast kink
    whose radius still holds the speed he is carrying.
    """
    from lmu_voice_coach.plan import pedal_target

    common = dict(
        dist_m=2800.0, length_m=4536.0, curve=None, brake=0.0, lat_g=1.1,
        slip=1.0, off_track=False, aggression=0.85, lat_limit_g=1.55, decel_g=1.65,
    )
    # 210 km/h on a 120 m radius. That is the 2839 m kink, pedal still up.
    over = pedal_target(speed_mps=58.0, yaw_rate=58.0 / 120.0, **common)
    assert over.word in ("BRAKE", "LIFT", "READY")
    assert over.signed < 0
    # Sweeper: 180 km/h, yaw 0.10. The radius still holds it.
    sweeper = pedal_target(speed_mps=50.0, yaw_rate=0.10, lat_g=1.0, **{k: v for k, v in common.items() if k != "lat_g"})
    assert sweeper.word != "BRAKE"
    assert sweeper.signed >= 0
    # 160 km/h on a 155 m radius. He is not over it.
    kink = pedal_target(speed_mps=44.5, yaw_rate=44.5 / 155.0, lat_g=1.0, **{k: v for k, v in common.items() if k != "lat_g"})
    assert kink.word != "READY"
    assert kink.word != "BRAKE"
