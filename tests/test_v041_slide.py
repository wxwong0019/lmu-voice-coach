"""The hairpin target is its tightest radius, and the mark falls with speed.

v040_slide was braked to about 114 km/h because a wider bin won, then the
mark sat near -0.47 while he was still 50 km/h too fast. The prior clean
line's 32 m bin is the target.
"""

import tempfile
from pathlib import Path

from lmu_voice_coach.engine import Engine
from lmu_voice_coach.hud import CLASS_G
from lmu_voice_coach.models import Settings
from lmu_voice_coach.plan import SpeedCurve, learn_curve
from lmu_voice_coach.record import load_recording
from lmu_voice_coach.store import Store
from lmu_voice_coach.telemetry import LiveRead

RECORDINGS = Path(__file__).resolve().parent / "recordings"
LAT = CLASS_G["gt3"][1] * 9.81


class _Silent:
    def say(self, *args, **kwargs):
        return None

    def stop(self):
        return None

    def set_position(self, *args, **kwargs):
        return None


class _Source:
    def __init__(self, samples):
        self.samples = list(samples)
        self.index = 0

    def poll(self, stop=None):
        if self.index >= len(self.samples):
            return LiveRead(True, "recording", "done", None, True)
        sample = self.samples[self.index]
        self.index += 1
        return LiveRead(True, "recording", "ok", sample, True)

    def close(self):
        return None

    def diagnostic_text(self):
        return ""

    def consume_log_lines(self):
        return []


def _live(samples, curve, aggression=0.99):
    store = Store(Path(tempfile.mkdtemp()))
    engine = Engine(
        store,
        Settings(aggression=aggression, voice_calls=False, voice_beeps=False, overlay_enabled=True, coaching=True, record_session=False),
        _Silent(),
    )
    engine.source = _Source(samples)
    engine.session._speed_curve = curve
    engine._loaded_key = store.key(samples[0].track, samples[0].car)
    frames = []
    for _sample in samples:
        engine._tick()
        frames.append(engine.session._last_hud)
    return frames


def test_voice_is_still_off_and_the_hairpin_uses_its_tight_radius():
    assert Settings().voice_calls is False
    slide, _, _ = load_recording(RECORDINGS / "v040_slide.lmurec")
    clean, _, _ = load_recording(RECORDINGS / "Fuji_v035_13fva8.lmurec")
    curve = SpeedCurve(length_m=slide[0].track_length_m)
    # A clean pass has the 32 m apex. The slide's own wide arc must not replace it.
    learn_curve(curve, [sample for sample in clean if not sample.in_pits], LAT)
    learn_curve(curve, slide, LAT)
    frames = _live(slide, curve)
    brakes = [
        (sample, state)
        for sample, state in zip(slide, frames)
        if state is not None and state.headline == "BRAKE" and 640 <= sample.lap_dist_m <= 780
    ]
    assert brakes, "the hairpin was not a brake"
    assert all(state.target_mps * 3.6 <= 80.0 for _sample, state in brakes), [
        round(state.target_mps * 3.6) for _sample, state in brakes[:4]
    ]
    # Over the stop the mark falls with speed. A tyre loading for one frame
    # may ask for a little more; it must not park there.
    start = brakes[0]
    later = [pair for pair in brakes if pair[0].speed_mps < start[0].speed_mps - 8.0]
    assert later, "he never slowed under the brake"
    assert later[-1][1].target_brake < start[1].target_brake - 0.08
    for sample, state in zip(slide, frames):
        if state is None or state.headline != "LIFT":
            continue
        # LIFT is the release at the target, not 50 km/h above it.
        assert sample.speed_mps <= state.target_mps + 8.0 or state.target_mps <= 1.0, (
            round(sample.lap_dist_m), round(sample.speed_mps * 3.6), round(state.target_mps * 3.6),
        )
    spells = []
    for sample, state in zip(slide, frames):
        if state is None or sample.in_pits:
            continue
        word = state.headline or ""
        if spells and spells[-1][0] == word:
            spells[-1] = (word, spells[-1][1], sample.t)
        else:
            spells.append((word, sample.t, sample.t))
    for index, (word, start, _end) in enumerate(spells[:-1]):
        if not word:
            continue
        nxt, nxt_t, _ = spells[index + 1]
        if nxt_t - start < 0.30 - 1e-4 and not (word == "BRAKE" and nxt == "LIFT"):
            raise AssertionError(f"{word} lasted {nxt_t - start:.3f}s")


def test_a_gentle_stop_stays_up_after_the_pedal_goes_down():
    """Algarve's second stop binds more than 80 m out. Braking must not blank it."""
    samples, _, header = load_recording(RECORDINGS / "Fuji_v038_f9x2.lmurec")
    curve = SpeedCurve(length_m=samples[0].track_length_m)
    from lmu_voice_coach.plan import learn_stops, _finish_lap

    learn_curve(curve, samples, LAT)
    learn_stops(curve, samples)
    if len(curve.stop_buf) >= 40:
        _finish_lap(curve, curve.stop_buf)
    curve.seen = 10**9
    frames = _live(samples, curve, float(header.get("aggression") or 0.95))
    seen_brake = False
    seen_hold = False
    blank = []
    for sample, state in zip(samples, frames):
        if state is None or not (650 <= sample.lap_dist_m <= 730):
            continue
        if state.headline == "BRAKE":
            seen_brake = True
        if state.headline in ("BRAKE", "LIFT"):
            seen_hold = True
        if sample.brake >= 0.5 and not state.headline:
            blank.append(sample.lap_dist_m)
    # The bite's gap is the BRAKE word. Before it, the pedal stays on LIFT.
    assert seen_brake or seen_hold
    assert not blank, blank[:4]
    words = [
        state.headline
        for sample, state in zip(samples, frames)
        if state is not None and 640 <= sample.lap_dist_m <= 740 and state.headline in ("BRAKE", "LIFT")
    ]
    assert "LIFT" in words
