"""One corner, from the radius, running only forward.

The three v0.3.10 recordings are replayed through Engine._tick with a seeded
map that still contains the bad apexes. A stall is dropped. A straight is not
a brake. LIFT cannot be the first word, and the exit is the throttle.
"""

import tempfile
from pathlib import Path

from lmu_voice_coach.engine import Engine
from lmu_voice_coach.models import Settings
from lmu_voice_coach.plan import SpeedCurve, _drop_bad_apexes, learn_curve
from lmu_voice_coach.record import load_recording
from lmu_voice_coach.store import Store
from lmu_voice_coach.telemetry import LiveRead

RECORDINGS = Path(__file__).resolve().parent / "recordings"
LAT = 1.55 * 9.81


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


def _seed(samples, apexes, geometry=None):
    curve = SpeedCurve(length_m=samples[0].track_length_m or 4600.0)
    learn_curve(curve, geometry if geometry is not None else samples, LAT)
    curve.apexes = list(apexes)
    curve.peak_decel = 12.0
    _drop_bad_apexes(curve)
    return curve


def _live(samples, curve, aggression):
    store = Store(Path(tempfile.mkdtemp()))
    settings = Settings(
        aggression=aggression,
        voice_calls=False,
        voice_beeps=False,
        overlay_enabled=True,
        coaching=True,
        record_session=False,
    )
    engine = Engine(store, settings, _Silent())
    engine.source = _Source(samples)
    engine.session._speed_curve = curve
    if samples:
        engine._loaded_key = store.key(samples[0].track, samples[0].car)
        engine.session.track = samples[0].track
        engine.session.car = samples[0].car
    frames = []
    for _sample in samples:
        engine._tick()
        frames.append(engine.session._last_hud)
    return frames


def _words(samples, frames):
    spells = []
    for sample, state in zip(samples, frames):
        if state is None:
            continue
        word = state.headline or ""
        if spells and spells[-1][0] == word:
            spells[-1] = (word, spells[-1][1], sample.t, spells[-1][3])
        else:
            spells.append((word, sample.t, sample.t, sample.lap_dist_m))
    return spells


def test_voice_stays_off_and_a_saved_stall_is_dropped(tmp_path):
    assert Settings().voice_calls is False
    store = Store(tmp_path)
    store.save_settings = getattr(store, "save_settings", None)
    curve = SpeedCurve(length_m=4635.0)
    curve.apexes = [
        (370.0, 63.0 / 3.6, 160.0 / 3.6, 10.2),
        (771.0, 65.0 / 3.6, 156.0 / 3.6, 7.0),
        (772.0, 65.0 / 3.6, 156.0 / 3.6, 6.9),
        (753.0, 13.5 / 3.6, 166.0 / 3.6, 8.9),
        (772.0, 14.0 / 3.6, 166.0 / 3.6, 8.9),
    ]
    curve.peak_decel = 10.0
    store.save_curve("Algarve International Circuit", "United Autosports 2025 #23:ELMS", curve)
    settings_path = tmp_path / "settings.json"
    settings_path.write_text('{"voice_calls": false, "aggression": 0.99}\n', encoding="utf-8")
    before = settings_path.read_text(encoding="utf-8")
    loaded = Store(tmp_path).get_curve("Algarve International Circuit", "United Autosports 2025 #23:ELMS")
    assert loaded is not None
    speeds = sorted(round(row[1] * 3.6) for row in loaded.apexes)
    assert 14 not in speeds and 13 not in speeds
    assert 63 in speeds and 65 in speeds
    # A metre apart is one corner.
    near = [row[0] for row in loaded.apexes if 760 < row[0] < 780]
    assert len(near) == 1
    assert settings_path.read_text(encoding="utf-8") == before


def test_the_three_marked_corners_on_the_live_path():
    # Algarve. The map still has the 13 km/h stall and the duplicated apex.
    first, _, header = load_recording(RECORDINGS / "v0310_cues_1.lmurec")
    curve = _seed(first, [
        (370.0, 63 / 3.6, 160 / 3.6, 10.2),
        (753.0, 13.5 / 3.6, 166 / 3.6, 8.9),
        (771.0, 65 / 3.6, 156 / 3.6, 7.0),
        (772.0, 14 / 3.6, 166 / 3.6, 8.9),
        (772.0, 65 / 3.6, 156 / 3.6, 6.9),
    ])
    algarve = _live(first, curve, float(header.get("aggression") or 0.99))
    around = [
        (sample, state)
        for sample, state in zip(first, algarve)
        if state is not None and 748 <= sample.lap_dist_m <= 770
    ]
    assert around
    assert all(state.headline != "BRAKE" for _sample, state in around)
    throttle = [
        state.headline
        for sample, state in zip(first, algarve)
        if state is not None and 735 <= sample.lap_dist_m <= 790 and state.headline in ("GENTLE", "MORE", "FULL")
    ]
    assert throttle, "the exit never took the throttle"

    # The sweeper, and the lift while he was already on the throttle.
    second, _, header = load_recording(RECORDINGS / "v0310_cues_2.lmurec")
    curve = _seed(second, [
        (3450.0, 78 / 3.6, 120 / 3.6, 6.0),
        (3900.0, 113 / 3.6, 180 / 3.6, 5.0),
        (4000.0, 100 / 3.6, 180 / 3.6, 5.0),
    ])
    sweeper = _live(second, curve, float(header.get("aggression") or 0.99))
    for sample, state in zip(second, sweeper):
        if state is None:
            continue
        if 3390 <= sample.lap_dist_m <= 3470 and sample.throttle > 0.15:
            assert state.headline not in ("LIFT", "BRAKE"), (round(sample.lap_dist_m), state.headline)
        if 3720 <= sample.lap_dist_m <= 4050:
            assert state.headline not in ("BRAKE", "LIFT"), (round(sample.lap_dist_m), state.headline)

    # Fuji. The straight's 142 km/h target is in the map. The hairpin is not a lift.
    third, _, header = load_recording(RECORDINGS / "v0310_cues_3.lmurec")
    marked = [sample for sample in third if sample.t > 348]
    curve = _seed(marked, [
        (650.0, 142 / 3.6, 180 / 3.6, 4.5),
        (766.0, 65 / 3.6, 250 / 3.6, 10.4),
    ], geometry=marked)
    fuji = _live(third, curve, float(header.get("aggression") or 0.99))
    lap = [(sample, state) for sample, state in zip(third, fuji) if state is not None and sample.t > 348]
    early = [state.headline for sample, state in lap if 500 <= sample.lap_dist_m <= 650]
    assert early
    assert "BRAKE" not in early and "LIFT" not in early
    assert "FULL" in early
    brakes = [
        (sample, state)
        for sample, state in lap
        if state.headline == "BRAKE" and 640 <= sample.lap_dist_m <= 700
    ]
    assert brakes, "the hairpin never called BRAKE"
    assert brakes[0][1].target_brake >= 0.42
    assert brakes[0][0].lap_dist_m >= 640
    after = [
        state.headline
        for sample, state in lap
        if 760 <= sample.lap_dist_m <= 810 and state.headline in ("GENTLE", "MORE", "FULL")
    ]
    assert after, "no throttle word after the Fuji apex"

    for name, samples, replay in (
        ("algarve", first, algarve),
        ("sweeper", second, sweeper),
        ("fuji", third, fuji),
    ):
        spells = _words(samples, replay)
        for index, (word, start, _end, dist) in enumerate(spells[:-1]):
            if not word:
                continue
            nxt, nxt_t, _nxt_end, _nxt_dist = spells[index + 1]
            if nxt_t - start < 0.30 - 1e-4 and not (word == "BRAKE" and nxt == "LIFT"):
                raise AssertionError(f"{name} {word} lasted {nxt_t - start:.3f}s at {dist:.0f}")
