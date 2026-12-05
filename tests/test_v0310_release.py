"""A firm brake must not sit on the card after the apex speed is gone.

The live card latched one mark and then refused a lighter trail, because that
mark no longer matched the word BRAKE. The word never changed, so the mark
never moved. These tests drive the same hud_state the engine calls, including
the overlay paint, frame by frame.
"""

import json
import zlib
from pathlib import Path

from lmu_voice_coach.coach import CoachSession
from lmu_voice_coach.engine import Engine
from lmu_voice_coach.hud import CLASS_G, CueLatch, hud_state
from lmu_voice_coach.models import Settings
from lmu_voice_coach.plan import Pedal, SpeedCurve, _lap_apexes, _sustained_decel
from lmu_voice_coach.record import load_recording
from lmu_voice_coach.store import Store
from lmu_voice_coach.telemetry import LiveRead

RECORDINGS = Path(__file__).resolve().parent / "recordings"
STOPPED = RECORDINGS / "v039_stopped.lmurec"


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


def _rows(path):
    raw = Path(path).read_bytes()
    decoder = zlib.decompressobj(16 + zlib.MAX_WBITS)
    body = decoder.decompress(raw)
    try:
        body += decoder.flush()
    except zlib.error:
        pass
    rows = []
    for line in body.decode("utf-8", "replace").splitlines():
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if row.get("kind") == "sample":
            rows.append(row)
    return rows


def _apex_curve(samples):
    laps, cur, prev = [], [], None
    for item in samples:
        if prev is not None and item.lap_dist_m < prev - 500 and len(cur) > 30:
            laps.append(cur)
            cur = []
        cur.append(item)
        prev = item.lap_dist_m
    if len(cur) > 30:
        laps.append(cur)
    source = laps[:-1] if len(laps) > 1 else laps
    curve = SpeedCurve(length_m=samples[0].track_length_m or 0.0)
    for lap in source:
        if len(lap) < 40:
            continue
        curve.apexes.extend(row for row in _lap_apexes(lap) if row[3] >= 4.0)
        curve.peak_decel = max(curve.peak_decel, _sustained_decel(lap))
    return curve


def _algarve_curve():
    """The two stops from the earlier lap of this car, 63 and 65 km/h."""
    curve = SpeedCurve(length_m=4635.0)
    curve.apexes = [
        (370.0, 63.0 / 3.6, 160.0 / 3.6, 10.2),
        (772.0, 65.0 / 3.6, 156.0 / 3.6, 6.9),
    ]
    curve.peak_decel = 17.0
    return curve


def _live_frames(samples, curve):
    """One engine tick per sample, overlay on, the way a live lap is painted."""
    import tempfile

    store = Store(Path(tempfile.mkdtemp()))
    settings = Settings(
        aggression=0.95,
        voice_calls=False,
        voice_beeps=False,
        overlay_enabled=True,
        coaching=True,
        record_session=False,
    )
    engine = Engine(store, settings, _Silent())
    engine.source = _Source(samples)
    if curve is not None and getattr(curve, "apexes", None):
        engine.session._speed_curve = curve
    if samples:
        engine._loaded_key = store.key(samples[0].track, samples[0].car)
        engine.session.track = samples[0].track
        engine.session.car = samples[0].car
    frames = []
    for _sample in samples:
        engine._tick()
        state = engine.session._last_hud
        overlay = engine.snapshot.overlay
        frames.append((state, overlay))
    return frames


def test_a_latched_firm_mark_follows_the_lighter_trail():
    """The live card sat at 0.544 for 99 frames. The lighter trail has to show."""
    rows = [row for row in _rows(STOPPED) if row.get("mark") == -0.544]
    assert len(rows) == 99
    first = rows[0]
    latch = CueLatch()
    firm = Pedal(-0.544, "BRAKE", "", True, True, 80.0, 65.0 / 3.6, bound=True)
    latch.plan_pedal = firm
    latch._sm_pedal = firm
    latch._sm_mark = -0.544
    latch._sm_word = "BRAKE"
    latch._sm_word_t = first["t"] - 1.0
    latch._sm_t = first["t"] - 0.03
    latch._sm_phase = "brake"
    latch._sm_saw_brake = True
    curve = _algarve_curve()
    stuck = 0
    lifted = False
    previous = -0.544
    for row in rows:
        state = hud_state(
            speed_mps=row["v"],
            lap_dist_m=row["dist"],
            length_m=row["len"],
            brake=row["brk"],
            points=[],
            steer=row["stw"],
            yaw_rate=row["yaw"],
            rear_slip=row["rs"],
            front_slip=row["fs"],
            lat_g=row["gg"],
            throttle=row["thr"],
            now_t=row["t"],
            latch=latch,
            aggression=0.95,
            curve=curve,
            in_pits=bool(row.get("pit")),
        )
        signed = state.target_throttle - state.target_brake
        if abs(signed - (-0.544)) < 1e-6 and state.headline == "BRAKE":
            stuck += 1
        if state.headline == "LIFT":
            lifted = True
        if state.headline == "LIFT" or previous <= -0.42:
            # A fall into LIFT may be larger than the usual step.
            pass
        elif state.headline == "BRAKE":
            assert abs((-state.target_brake) - previous) <= 0.22 + 1e-6
        previous = signed
        assert state.headline != "BRAKE" or row["v"] > 65.0 / 3.6
    # Before the fix this was all 99 frames. The lighter trail has to take over.
    assert stuck < 15
    assert lifted


def test_live_path_releases_at_the_algarve_apex_speed():
    samples, _marks, _header = load_recording(STOPPED)
    frames = _live_frames(samples, _algarve_curve())
    below = []
    for sample, (state, overlay) in zip(samples, frames):
        if state is None or sample.in_pits:
            continue
        if 740.0 <= sample.lap_dist_m <= 756.0 and sample.speed_mps <= 65.0 / 3.6:
            below.append((sample, state, overlay))
    assert below
    for sample, state, overlay in below:
        assert state.headline != "BRAKE", (sample.lap_dist_m, sample.speed_mps, state.headline)
        assert overlay.headline != "BRAKE"
        if state.headline == "LIFT":
            assert 0.05 < state.target_brake < 0.42


def _replay(path, preloaded, live):
    samples, _marks, header = load_recording(path)
    aggression = float(header.get("aggression") or 0.85)
    curve = _apex_curve(samples) if preloaded else None
    if live:
        frames = [state for state, _overlay in _live_frames(samples, curve if preloaded else None)]
        return samples, frames
    session = CoachSession(settings=Settings(aggression=aggression, voice_calls=False, voice_beeps=False))
    if curve is not None and curve.apexes:
        session._speed_curve = curve
    frames = []
    for sample in samples:
        session.feed(sample)
        frames.append(session._last_hud)
    return samples, frames


def test_brake_is_not_shown_at_or_below_the_apex_speed():
    assert Settings().voice_calls is False
    paths = sorted(RECORDINGS.glob("*.lmurec"))
    assert STOPPED in paths
    for path in paths:
        for preloaded in (False, True):
            for live in (False, True):
                samples, frames = _replay(path, preloaded, live)
                for sample, state in zip(samples, frames):
                    if state is None or sample.in_pits:
                        continue
                    if state.headline == "BRAKE" and state.target_mps > 8.0:
                        assert sample.speed_mps > state.target_mps, (
                            path.name,
                            "preloaded" if preloaded else "fresh",
                            "live" if live else "replay",
                            round(sample.lap_dist_m),
                            round(sample.speed_mps * 3.6),
                            round(state.target_mps * 3.6),
                        )


def test_the_card_stays_readable_on_every_recording():
    paths = sorted(p for p in RECORDINGS.glob("Fuji_v03*.lmurec"))
    assert paths
    for path in paths:
        for preloaded in (False, True):
            samples, frames = _replay(path, preloaded, live=False)
            spells = []
            previous_brake = None
            released = False
            for sample, state in zip(samples, frames):
                if state is None or sample.in_pits:
                    previous_brake = None
                    continue
                word = state.headline
                if spells and spells[-1][0] == word:
                    spells[-1] = (word, spells[-1][1], sample.t)
                else:
                    # LIFT before the first BRAKE is the early pedal. The
                    # point may still arrive. LIFT after BRAKE must not bounce.
                    if spells and spells[-1][0] == "LIFT" and word == "BRAKE" and released:
                        raise AssertionError(f"{path.name} went back to BRAKE at {sample.lap_dist_m:.0f}")
                    spells.append((word, sample.t, sample.t))
                if word == "BRAKE":
                    released = True
                elif word in ("", "FULL", "MORE", "GENTLE", "STEADY"):
                    released = False
                if state.in_stop and word == "" and sample.brake >= 0.15 and not state.show_pedal:
                    raise AssertionError(f"{path.name} blank during the stop at {sample.lap_dist_m:.0f}")
                if word == "BRAKE":
                    assert state.target_brake >= 0.42 - 1e-6 and state.target_throttle == 0.0
                elif word == "LIFT" and state.reason != "slide":
                    assert 0.05 < state.target_brake < 0.42 and state.target_throttle == 0.0
                elif word == "FULL":
                    assert state.target_throttle >= 0.72 - 1e-6 and state.target_brake == 0.0
                if word == "BRAKE" and previous_brake is not None:
                    assert abs(state.target_brake - previous_brake) <= 0.22 + 1e-6
                previous_brake = state.target_brake if word == "BRAKE" else None
            for index, (word, start, _end) in enumerate(spells[:-1]):
                if not word:
                    continue
                nxt_word, nxt_t, _nxt_end = spells[index + 1][0], spells[index + 1][1], spells[index + 1][2]
                if nxt_t - start < 0.30 - 1e-4 and not (word == "BRAKE" and nxt_word == "LIFT"):
                    raise AssertionError(f"{path.name} {word} lasted {nxt_t - start:.3f}s")


def test_the_saved_algarve_leads_stay_ahead_of_the_pedal():
    samples, _marks, header = load_recording(RECORDINGS / "Fuji_v038_f9x2.lmurec")
    session = CoachSession(settings=Settings(
        aggression=float(header.get("aggression") or 0.95),
        voice_calls=False,
        voice_beeps=False,
    ))
    session._speed_curve = _algarve_curve()
    calls = []
    previous = None
    for sample in samples:
        session.feed(sample)
        state = session._last_hud
        word = "" if state is None else state.headline
        if word == "BRAKE" and previous != "BRAKE" and sample.brake < 0.08 and sample.t > 18:
            calls.append(sample.lap_dist_m)
        previous = word
    # 278 m leads the pedal at 289 m. 648 m leads the pedal at 660 m.
    assert any(270 <= dist <= 290 for dist in calls), calls
    assert any(635 <= dist <= 660 for dist in calls), calls
