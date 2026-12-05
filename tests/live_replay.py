"""Live replay of a recording through the engine, then the invariant checks.

Each sample is polled the way a live session is polled. Nothing is loaded
from a finished map. The bar is the overlay the window paints, and the nose
is the look-ahead line painted on that same tick.

Thresholds are the coach's own, not values chosen so a recording passes.

* A stop is underway when the pedal is at the committed-stop gate
  (``_learning_stop`` ignores a pedal under 0.20 and a car under 15 m/s),
  the car is slowing by at least ``MIN_DECEL``, it is not in the pits, and
  it is not past the edge (``|lat| > |edge|``). The bar must not be blank.
* BRAKE versus LIFT is the kinetic-energy line in ``_label``: a signed mark
  of -0.42 or firmer is BRAKE. "Well above" the apex is that line. "Near"
  a_max is ``RED_ON`` (0.70), the ratio the line already calls a real brake.
* The nose color is the bar's word. BRAKE is red, LIFT is yellow, and every
  other word is green. The mark is the bar's pedal (brake mark on a brake
  word, throttle mark on a throttle word).
* ``WORD_HOLD_S`` is 0.30 s, so a held word can change at most four times
  inside one second. A fifth change is flicker.
* Voice defaults off, and a live tick must not ask the speaker to talk.
* A saved shape must not contain a point past the edge, a stall
  (``STALL_MPS``), or a lap outside the lap-length gates.
"""

from __future__ import annotations

import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from lmu_voice_coach.engine import Engine
from lmu_voice_coach.hud import CLASS_G, class_from_telemetry
from lmu_voice_coach.models import Settings
from lmu_voice_coach.plan import (
    MIN_DECEL,
    MIN_GAP_MPS,
    SAME_CORNER_M,
    STALL_MPS,
    WORD_HOLD_S,
    look_bind,
)
from lmu_voice_coach.racing_line import (
    MAX_LAP_S,
    MIN_COVER,
    MIN_LAP_S,
    RED_ON,
    _between,
    _coverage,
    _past_edge,
    finish_open_line,
)
from lmu_voice_coach.record import load_recording
from lmu_voice_coach.store import Store
from lmu_voice_coach.telemetry import LiveRead

# _learning_stop: a pedal under this, or a car under 15 m/s, is not a stop.
COMMITTED_BRAKE = 0.20
STOP_SPEED_MPS = 15.0
# _label: signed <= -0.42 is BRAKE. Shallower than that, down to -0.05, is LIFT.
BRAKE_REMAIN = 0.42
# A held word lasts WORD_HOLD_S. Inside one second the changes can fall at
# 0, 0.30, 0.60 and 0.90. One more is the word failing to stay readable.
MAX_WORD_CHANGES_PER_S = int(1.0 / WORD_HOLD_S) + 1
# A sample gap outside this is not a measured deceleration.
DECEL_DT_MIN = 0.02
DECEL_DT_MAX = 0.25

RECORDINGS = Path(__file__).resolve().parent / "recordings"


@dataclass
class Span:
    lap: int
    dist0: float
    dist1: float
    count: int
    detail: str


@dataclass
class ReplayReport:
    name: str
    samples: int
    blanks: list[Span] = field(default_factory=list)
    early_lifts: list[Span] = field(default_factory=list)
    nose_mismatches: list[Span] = field(default_factory=list)
    flickers: list[Span] = field(default_factory=list)
    spoken: list[str] = field(default_factory=list)
    saved_offs: list[str] = field(default_factory=list)
    max_word_changes: int = 0


class _Silent:
    def __init__(self) -> None:
        self.said: list[str] = []

    def say(self, phrase) -> None:
        self.said.append(getattr(phrase, "text", str(phrase)))

    def stop(self) -> None:
        return None

    def set_position(self, *args, **kwargs) -> None:
        return None


class _Source:
    def __init__(self, samples) -> None:
        self.samples = list(samples)
        self.index = 0

    def poll(self, stop=None):
        if self.index >= len(self.samples):
            return LiveRead(True, "recording", "done", None, True)
        sample = self.samples[self.index]
        self.index += 1
        return LiveRead(True, "recording", "ok", sample, True)

    def close(self) -> None:
        return None

    def diagnostic_text(self) -> str:
        return ""

    def consume_log_lines(self):
        return []


def recording_paths() -> list[Path]:
    return sorted(path for path in RECORDINGS.glob("*.lmurec") if path.stat().st_size > 0)


def _ranges(rows: list[tuple[int, float, str]]) -> list[Span]:
    """Collapse a run on the same lap. A gap of 30 m starts a new run."""
    spans: list[Span] = []
    for lap, dist, detail in rows:
        if spans and spans[-1].lap == lap and dist + 1.0 >= spans[-1].dist0 and dist - spans[-1].dist1 < 30.0:
            spans[-1].dist1 = max(spans[-1].dist1, dist)
            spans[-1].count += 1
            continue
        spans.append(Span(lap, dist, dist, 1, detail))
    return spans


def _expected_nose(word: str) -> str:
    if word == "BRAKE":
        return "red"
    if word == "LIFT":
        return "yellow"
    return "green"


def _mark_matches_word(word: str, brake_mark: float, throttle_mark: float, reason: str) -> bool:
    """The bar's mark is the pedal that word is. Brake words carry no throttle.

    BRAKE is the -0.42 line and firmer. LIFT is the trail above that, still
    on the brake. A slide LIFT is "off the power", so both marks stay at 0.
    Other words are judged by the nose color, not by a leftover mark.
    """
    if reason == "slide" and word == "LIFT":
        return brake_mark <= 1e-6 and throttle_mark <= 1e-6
    if word == "BRAKE":
        return throttle_mark <= 1e-6 and brake_mark + 1e-9 >= BRAKE_REMAIN
    if word == "LIFT":
        return throttle_mark <= 1e-6 and 0.05 - 1e-9 <= brake_mark < BRAKE_REMAIN
    if word in ("FULL", "MORE", "GENTLE"):
        return brake_mark <= 1e-6 and throttle_mark > 0.05
    return True


def replay(path: Path) -> ReplayReport:
    """Feed ``path`` through the engine and return the invariant failures."""
    samples, _marks, header = load_recording(path)
    report = ReplayReport(path.name, len(samples))
    if not samples:
        return report
    try:
        aggression = float(header.get("aggression") or header.get("agg") or Settings().aggression)
    except (TypeError, ValueError):
        aggression = Settings().aggression
    aggression = max(0.5, min(1.0, aggression))
    speaker = _Silent()
    store = Store(Path(tempfile.mkdtemp()))
    # Voice stays at the live default. The overlay has to be on so the line
    # window's nose is actually painted; that flag does not change the card.
    settings = Settings(aggression=aggression, overlay_enabled=True, record_session=False)
    engine = Engine(store, settings, speaker)
    engine.source = _Source(samples)
    engine._loaded_key = store.key(samples[0].track, samples[0].car)
    blanks: list[tuple[int, float, str]] = []
    lifts: list[tuple[int, float, str]] = []
    noses: list[tuple[int, float, str]] = []
    change_times: list[float] = []
    previous_word = None
    previous = None
    for sample in samples:
        engine._tick()
        overlay = engine.snapshot.overlay
        line = engine.snapshot.line
        word = getattr(overlay, "headline", "") or ""
        brake_mark = float(getattr(overlay, "target_brake", 0.0) or 0.0)
        throttle_mark = float(getattr(overlay, "target_throttle", 0.0) or 0.0)
        nose = getattr(line, "nose", None) if line is not None else None
        off = _past_edge(sample)
        if (
            previous is not None
            and not sample.in_pits
            and not off
            and sample.brake >= COMMITTED_BRAKE
            and sample.speed_mps >= STOP_SPEED_MPS
        ):
            dt = sample.t - previous.t
            if DECEL_DT_MIN <= dt <= DECEL_DT_MAX:
                decel = (previous.speed_mps - sample.speed_mps) / dt
                if decel >= MIN_DECEL and not word:
                    blanks.append((
                        sample.lap_number,
                        sample.lap_dist_m,
                        (
                            f"bar blank ({getattr(overlay, 'reason', '') or 'no word'}), "
                            f"brake {sample.brake:.2f}, slowing {decel:.1f} m/s^2, {sample.speed_mps * 3.6:.0f} km/h"
                        ),
                    ))
        if not sample.in_pits and word != previous_word:
            if previous_word is not None:
                change_times.append((sample.t, previous_word or "blank", word or "blank"))
            previous_word = word
        if line is not None and not sample.in_pits:
            expect = _expected_nose(word)
            mark_ok = _mark_matches_word(word, brake_mark, throttle_mark, getattr(overlay, "reason", "") or "")
            if nose != expect or not mark_ok:
                noses.append((
                    sample.lap_number,
                    sample.lap_dist_m,
                    f"bar {word or 'blank'} brake {brake_mark:.2f} throttle {throttle_mark:.2f}, nose {nose}, expected {expect}",
                ))
        if word == "LIFT" and getattr(overlay, "reason", "") != "slide" and not sample.in_pits and not off:
            _note_early_lift(engine, sample, lifts, brake_mark)
        previous = sample
    report.blanks = _ranges(blanks)
    report.early_lifts = _ranges(lifts)
    report.nose_mismatches = _ranges(noses)
    report.flickers, report.max_word_changes = _flicker(change_times, samples)
    report.spoken = list(speaker.said)
    finish_open_line(getattr(engine.session, "_racing_line", None))
    report.saved_offs = _saved_problems(getattr(engine.session, "_racing_line", None), samples)
    return report


def _note_early_lift(engine, sample, lifts, brake_mark: float) -> None:
    """LIFT while the binding corner still needs a real brake."""
    session = engine.session
    latch = getattr(session, "_cue_latch", None)
    budget = class_from_telemetry(getattr(sample, "vehicle_class", ""), sample.car)[1]
    decel_g, lat_g = CLASS_G[budget]
    bind = look_bind(
        speed_mps=sample.speed_mps,
        dist_m=sample.lap_dist_m,
        length_m=sample.track_length_m,
        curve=getattr(session, "_speed_curve", None),
        brake=sample.brake,
        aggression=float(engine.settings.aggression),
        lat_limit_g=lat_g,
        decel_g=decel_g,
        yaw_rate=sample.yaw_rate,
        steer=sample.steering,
        lat_g=sample.lat_g,
        slip=sample.rear_slip,
        closed_dist=getattr(latch, "_closed_dist", None) if latch is not None else None,
        committed_m=getattr(latch, "_committed_m", None) if latch is not None else None,
        accel_g=None,
    )
    target = float(bind.target_mps)
    distance = float(bind.distance_m)
    strength = float(bind.decel)
    if target <= STALL_MPS or distance <= SAME_CORNER_M or strength < MIN_DECEL:
        return
    if sample.speed_mps <= target + MIN_GAP_MPS:
        return
    remain = 1.0 - (target / sample.speed_mps) ** 2
    if remain < BRAKE_REMAIN:
        return
    required = (sample.speed_mps ** 2 - target ** 2) / (2.0 * distance)
    if required < RED_ON * strength:
        return
    lifts.append((
        sample.lap_number,
        sample.lap_dist_m,
        (
            f"bar LIFT mark {brake_mark:.2f}, expected BRAKE, {sample.speed_mps * 3.6:.0f} km/h vs apex {target * 3.6:.0f}, "
            f"a_req {required:.1f} / a_max {strength:.1f} ({required / strength:.2f}), {distance:.0f} m left"
        ),
    ))


def _flicker(changes: list[tuple[float, str, str]], samples) -> tuple[list[Span], int]:
    if not changes:
        return [], 0
    worst = 0
    worst_at = 0
    worst_left = 0
    left = 0
    for right, (stamp, _old, _new) in enumerate(changes):
        while changes[left][0] <= stamp - 1.0:
            left += 1
        count = right - left + 1
        if count > worst:
            worst = count
            worst_at = right
            worst_left = left
    if worst <= MAX_WORD_CHANGES_PER_S:
        return [], worst
    window = changes[worst_left:worst_at + 1]
    stamp = window[-1][0]
    lap, dist = 0, 0.0
    for sample in samples:
        if sample.t >= stamp:
            lap, dist = sample.lap_number, sample.lap_dist_m
            break
    sequence = [window[0][1]]
    sequence.extend(item[2] for item in window)
    detail = (
        f"{worst} word changes in 1 s ({' -> '.join(sequence)}); "
        f"a held word allows {MAX_WORD_CHANGES_PER_S}"
    )
    return [Span(lap, dist, dist, worst, detail)], worst


def _lap_buffers(samples) -> list[list]:
    """The same split the line uses: a distance wrap, pits left out."""
    buffers: list[list] = []
    current: list = []
    for item in samples:
        if current and item.lap_dist_m < current[-1].lap_dist_m - 400.0:
            buffers.append(current)
            current = []
        if item.track_length_m > 100 and not item.in_pits:
            current.append(item)
    if current:
        buffers.append(current)
    return buffers


def _saved_problems(book, samples) -> list[str]:
    """Offs, stalls, and laps outside the save gates must not be in the book."""
    if book is None or not getattr(book, "turns", None):
        return []
    problems = []
    buffers = _lap_buffers(samples)
    for turn in book.turns:
        for point in turn.points:
            edge = abs(float(point.edge))
            if edge >= 0.5 and abs(float(point.lat)) > edge:
                problems.append(
                    f"lap {turn.lap} apex {turn.apex_m:.0f} m saved |lat| {abs(point.lat):.2f} past edge {edge:.2f}"
                )
                break
        source = None
        for buf in buffers:
            if any(abs(item.lap_dist_m - turn.apex_m) <= 8.0 and int(item.lap_number) == int(turn.lap) for item in buf):
                source = buf
                break
        if source is None:
            problems.append(f"lap {turn.lap} apex {turn.apex_m:.0f} m has no source lap in the recording")
            continue
        window = _between(source, turn.entry_m, turn.end_m)
        for sample in window:
            if _past_edge(sample):
                problems.append(
                    f"lap {turn.lap} {sample.lap_dist_m:.0f} m saved through an off (|lat| {abs(sample.lateral_m):.2f} > edge {abs(sample.track_edge_m):.2f})"
                )
                break
            if 1.0 < sample.speed_mps < STALL_MPS:
                problems.append(
                    f"lap {turn.lap} {sample.lap_dist_m:.0f} m saved through a stall at {sample.speed_mps * 3.6:.0f} km/h"
                )
                break
        duration = source[-1].t - source[0].t
        length = book.length_m or source[-1].track_length_m
        cover = _coverage(source, length) if length > 100 else 0.0
        if not (MIN_LAP_S < duration < MAX_LAP_S) or cover < MIN_COVER:
            problems.append(
                f"lap {turn.lap} apex {turn.apex_m:.0f} m saved from a lap of {duration:.0f} s covering {cover:.0%} (gates {MIN_LAP_S:.0f}-{MAX_LAP_S:.0f} s, {MIN_COVER:.0%})"
            )
    return problems


def format_spans(spans: list[Span], limit: int = 8) -> str:
    if not spans:
        return "none"
    shown = spans[:limit]
    text = "; ".join(
        f"lap {item.lap} {item.dist0:.0f}-{item.dist1:.0f} m x{item.count}: {item.detail}"
        for item in shown
    )
    extra = len(spans) - len(shown)
    if extra > 0:
        text += f"; and {extra} more"
    return text


def main() -> None:
    for path in recording_paths():
        report = replay(path)
        print(
            f"{report.name}: samples {report.samples} "
            f"blank {sum(item.count for item in report.blanks)} "
            f"lift {sum(item.count for item in report.early_lifts)} "
            f"nose {sum(item.count for item in report.nose_mismatches)} "
            f"flicker {report.max_word_changes} "
            f"spoken {len(report.spoken)} "
            f"saved {len(report.saved_offs)}"
        )
        if report.blanks:
            print("  blank", format_spans(report.blanks, limit=40))
        if report.early_lifts:
            print("  lift", format_spans(report.early_lifts, limit=40))
        if report.nose_mismatches:
            print("  nose", format_spans(report.nose_mismatches, limit=40))
        if report.flickers:
            print("  flicker", format_spans(report.flickers, limit=40))
        if report.spoken:
            print("  spoken", "; ".join(report.spoken[:6]))
        if report.saved_offs:
            print("  saved", "; ".join(report.saved_offs[:6]))


if __name__ == "__main__":
    main()
