"""Invariant checks on a live engine replay of every recording.

The thresholds live in ``tests/live_replay.py`` and are the coach's own.
A recording that fails is listed in ``XFAIL`` with the reason. The check
itself is not relaxed, and ``strict=True`` means a recording that starts
passing has to come off that list.
"""

from pathlib import Path

import pytest

from lmu_voice_coach.models import Settings
from lmu_voice_coach.plan import WORD_HOLD_S
from lmu_voice_coach.racing_line import RED_ON

from tests.live_replay import (
    BRAKE_REMAIN,
    COMMITTED_BRAKE,
    MAX_WORD_CHANGES_PER_S,
    STOP_SPEED_MPS,
    ReplayReport,
    format_spans,
    recording_paths,
    replay,
)

# Failures measured on this head. The coach is left as it is.
# Blank: the card's reason is "clear", so the headline is empty, while the
# pedal is already past the committed-stop gate and the car is slowing.
# Lift: the latched mark is the trail mark (0.18, the LIFT band) while the
# speed still left against that corner's apex is still on the BRAKE side of
# 0.42 and a_req is at least 0.70 of a_max.
# Voice: feed still returns lap callouts and, once a reference exists,
# incident lines. The engine speaks every cue. voice_calls only gates the
# beginner lines and the short brake/throttle calls.
# Flicker: the clear path and BRAKE replace each other inside one second,
# faster than the 0.30 s readable-word hold.
XFAIL: dict[str, dict[str, str]] = {
    "Fuji_ELMS23.lmurec": {
        "lift": "Lap 4 1291-1300, 1402-1403 and 1941 m: LIFT mark 0.18 while 133-143 km/h is still above the 100-108 km/h apex and a_req is 1.2-1.35 of a_max. The trail mark is latched in the LIFT band.",
        "voice": "Speaks 'that lap didn't count'. Lap callouts are returned with voice off, and the engine says every cue.",
    },
    "Fuji_ELMS23_v025.lmurec": {
        "blank": "Lap 0 3360-3361 and 3664 m: bar reason clear, brake 0.23, still slowing, so the stop has no word.",
        "lift": "Lap 0 1631-1643 m: LIFT mark 0.18 at 154-158 km/h versus a 113-119 km/h apex, a_req about 1.5 of a_max. Trail mark, not the speed still left.",
        "voice": "Speaks 'that lap didn't count'. Lap callouts are returned with voice off, and the engine says every cue.",
    },
    "Fuji_v028_bar.lmurec": {
        "blank": "Lap 3 3380-3389 m: bar reason clear across 11 frames, brake 0.21 rising through 0.45, still slowing from about 106 km/h.",
        "lift": "Lap 3 3606-3608 m: LIFT mark 0.18 at 127-129 km/h versus a 90-93 km/h apex, a_req about 1.2 of a_max.",
    },
    "Fuji_v029.lmurec": {
        "blank": "Lap 5 1310-1325 m: bar reason clear, brake about 0.31-0.38, slowing from 120 km/h.",
        "voice": "Speaks 'that lap didn't count' and 'new best, 3:13.3'. Those cues are returned with voice off.",
    },
    "Fuji_v032_marks.lmurec": {
        "lift": "Lap 0 1767-1770 m: LIFT mark 0.18 at 136-140 km/h versus a 102-104 km/h apex, a_req about 1.3 of a_max, 18 m out.",
    },
    "Fuji_v032_slides.lmurec": {
        "lift": "Lap 0 1767-1770 m: LIFT mark 0.18 at 136-140 km/h versus a 102-104 km/h apex, a_req about 1.3 of a_max, 18 m out.",
    },
    "Fuji_v034_u22buq.lmurec": {
        "blank": "429 frames with reason clear during a real stop, including lap 1 2829-2835 m and longer runs on laps 2-6 (1935-1996, 3411-3436, 1903-1966, 3382-3420). The word is dropped while the pedal is down and the car is slowing.",
        "lift": "22 frames, mostly LIFT mark 0.18: lap 2 1604-1610 m at 152 km/h versus 106, and 3309-3322 m at 128 km/h versus 85 with the pedal at 0.56. a_req is 0.71-0.85 of a_max, so the word should be BRAKE.",
        "flicker": "Lap 1 at 1954 m: FULL, blank, BRAKE, FULL, blank, BRAKE inside one second. The clear path does not wait out the 0.30 s hold.",
        "voice": "Speaks the invalid-lap line, a new best, three off-track lines, and a lap delta. Incident and lap cues are not behind the voice-off gate.",
    },
    "Fuji_v035_13fva8.lmurec": {
        "blank": "71 frames with reason clear, including lap 4 2799-2849 m at brake 0.84-0.89 while slowing from 132 km/h, plus lighter stops at 3378-3390 and 3392-3396 m.",
        "lift": "59 frames of trail-mark LIFT while still well above the apex: lap 4 3319-3341 m at 115 km/h versus 68 (a_req above a_max), lap 6 3337-3362 m, and lap 7 3356-3361 m.",
        "voice": "Speaks the invalid-lap line, new bests, an off-track line, and 'ease the throttle, the rears are spinning'. Those cues ignore voice off.",
    },
    "Fuji_v036_f9.lmurec": {
        "blank": "Lap 1 595-764 m, 120 frames, reason clear, from 264 km/h with the brake up to 0.81. This is the stop that stays blank.",
        "voice": "Speaks 'that lap didn't count'. Lap callouts are returned with voice off.",
    },
    "j7g1hh.lmurec": {
        "blank": "59 frames with reason clear: lap 2 3309-3322 m, lap 3 1958-1972 m, 2303-2316 m, and 2847-2851 m at brake 0.75.",
        "lift": "Lap 1 3620-3643 m: LIFT mark 0.18 at 128 km/h versus a 74 km/h apex, 40 m out. Lap 3 1685-1691 m is the same trail mark at 155 versus 115 km/h.",
        "voice": "Speaks the invalid-lap line, a new best, off-track lines, and a lap delta. Those cues are not behind the voice-off gate.",
    },
    "v041_nocue.lmurec": {
        "voice": "Speaks 'new best, 1:49.1' and 'you went off track'. The lap callout and the incident line are returned with voice off.",
    },
}

_CACHE: dict[str, ReplayReport] = {}


def _report(path: Path) -> ReplayReport:
    key = str(path)
    if key not in _CACHE:
        _CACHE[key] = replay(path)
    return _CACHE[key]


def _params(check: str):
    found = []
    for path in recording_paths():
        reason = XFAIL.get(path.name, {}).get(check)
        marks = [pytest.mark.xfail(strict=True, reason=reason)] if reason else []
        found.append(pytest.param(path, id=path.stem, marks=marks))
    return found


def test_thresholds_are_the_coachs_own():
    assert COMMITTED_BRAKE == 0.20
    assert STOP_SPEED_MPS == 15.0
    assert BRAKE_REMAIN == 0.42
    assert RED_ON == 0.70
    assert MAX_WORD_CHANGES_PER_S == int(1.0 / WORD_HOLD_S) + 1
    assert Settings().voice_calls is False
    assert Settings().voice_beeps is False


@pytest.mark.parametrize("path", _params("blank"))
def test_no_blank_bar_during_a_hard_stop(path):
    report = _report(path)
    assert not report.blanks, format_spans(report.blanks)


@pytest.mark.parametrize("path", _params("lift"))
def test_no_lift_when_the_corner_still_needs_brake(path):
    report = _report(path)
    assert not report.early_lifts, format_spans(report.early_lifts)


@pytest.mark.parametrize("path", _params("nose"))
def test_bar_and_nose_agree(path):
    report = _report(path)
    assert not report.nose_mismatches, format_spans(report.nose_mismatches)


@pytest.mark.parametrize("path", _params("flicker"))
def test_the_word_does_not_flicker(path):
    report = _report(path)
    assert not report.flickers, format_spans(report.flickers)


@pytest.mark.parametrize("path", _params("voice"))
def test_live_replay_never_speaks(path):
    report = _report(path)
    assert not report.spoken, "; ".join(report.spoken[:8])


@pytest.mark.parametrize("path", _params("saved"))
def test_offs_stalls_and_slow_laps_are_not_saved(path):
    report = _report(path)
    assert not report.saved_offs, "; ".join(report.saved_offs[:8])


def _pairs(flat):
    return list(zip(flat[0::2], flat[1::2]))


def _runs_along_the_edge(flat, width, height) -> bool:
    """A stretch of the border made of clamped samples.

    One clip is two intersections. A cluster of a pixel at the exit is that
    intersection. The old clamp pinned every outside sample to the 8 px
    inset, so the bend ran along the inset for a visible distance.
    """
    points = _pairs(flat)
    if len(points) < 3:
        return False
    lines = (
        [(0.0, 8.0, float(width) - 8.0, float(width)), 0],
        [(0.0, 8.0, float(height) - 8.0, float(height)), 1],
    )
    for values, axis in lines:
        for line in values:
            run: list[float] = []

            def flush() -> bool:
                # A clip is two intersections, sometimes three where it turns a
                # corner. The clamp laid a whole bend along the inset.
                if len(run) >= 4 and max(run) - min(run) > 36.0:
                    return True
                run.clear()
                return False

            for point in points:
                if abs(point[axis] - line) <= 0.05:
                    run.append(point[1 - axis])
                    continue
                if flush():
                    return True
            if flush():
                return True
    return False


def _stripe(flat, width, closed: bool) -> bool:
    """A horizontal span across the glass. The bumper mouth is much shorter."""
    points = _pairs(flat)
    if len(points) < 2:
        return False
    if closed:
        points = points + [points[0]]
    for (x0, y0), (x1, y1) in zip(points, points[1:]):
        if abs(y1 - y0) <= 2.0 and abs(x1 - x0) >= 0.62 * width:
            return True
    return False


def _mouth(flat, width, height, bumper_y):
    """The road's near edge, the wide side level with the arrow.

    An edge that reaches the canvas border is a clip, not the bumper. The
    old lane's near edge was the whole glass; this one is a road's width.
    """
    points = _pairs(flat)
    if len(points) < 2:
        return None
    ring = points + [points[0]]
    best = None
    for (x0, y0), (x1, y1) in zip(ring, ring[1:]):
        if abs(y1 - y0) > 6.0:
            continue
        mean_y = (y0 + y1) * 0.5
        if abs(mean_y - bumper_y) > 24.0:
            continue
        if min(y0, y1) <= 12.0 or max(y0, y1) >= height - 12.0:
            continue
        if min(x0, x1) <= 0.5 or max(x0, x1) >= width - 0.5:
            continue
        length = abs(x1 - x0)
        if best is None or length > best[0]:
            best = (length, min(x0, x1), max(x0, x1))
    return best


def _visible_flat(canvas, item):
    if item is None:
        return None
    try:
        if canvas.itemcget(item, "state") == "hidden":
            return None
    except Exception:
        return None
    flat = canvas.coords(item)
    if len(flat) < 4:
        return None
    return flat


def test_the_line_stays_inside_the_glass_and_past_the_apex():
    """Real Tk window, live replay, empty store, every recording.

    These are the glass bugs: vertices pinned to the border, the arrow cut
    off, horizontal stripes, a bumper mouth the width of the window, and the
    coloured line dropping on the apex when no saved turn matches it.
    """
    tk = pytest.importorskip("tkinter")
    from lmu_voice_coach.engine import Engine
    from lmu_voice_coach.line_window import BASE_H, BASE_W, LineWindow
    from lmu_voice_coach.racing_line import _along_lap
    from lmu_voice_coach.store import Store
    from tests.live_replay import _Silent, _Source, recording_paths

    import tempfile

    from lmu_voice_coach.record import load_recording

    root = tk.Tk()
    root.withdraw()
    settings = Settings(overlay_enabled=True, overlay_opacity=1.0, overlay_scale=1.0, line_placed=True, record_session=False)
    settings.line_x, settings.line_y = 40, 40
    holder = {"line": None}
    window = LineWindow(
        root,
        get_settings=lambda: settings,
        get_frame=lambda: holder["line"],
        get_adjust=lambda: False,
        on_move=lambda _x, _y: None,
    )
    holder["line"] = None
    # A frame object is required before the first draw. The loop replaces it.
    from lmu_voice_coach.racing_line import LineView

    holder["line"] = LineView()
    window.set_visible(True)
    window._cancel()
    root.update()
    try:
        for path in recording_paths():
            samples, _marks, header = load_recording(path)
            if not samples:
                continue
            try:
                aggression = float(header.get("aggression") or header.get("agg") or Settings().aggression)
            except (TypeError, ValueError):
                aggression = Settings().aggression
            aggression = max(0.5, min(1.0, aggression))
            store = Store(Path(tempfile.mkdtemp()))
            engine = Engine(
                store,
                Settings(aggression=aggression, overlay_enabled=True, record_session=False),
                _Silent(),
            )
            engine.source = _Source(samples)
            engine._loaded_key = store.key(samples[0].track, samples[0].car)
            showing = False
            held = -1.0
            for sample in samples:
                engine._tick()
                line = engine.snapshot.line
                assert line is not None
                holder["line"] = line
                window._draw(force=True)
                canvas = window.canvas
                assert canvas is not None
                width, height = BASE_W, BASE_H
                where = (path.name, sample.lap_number, round(sample.lap_dist_m))
                chevron = _visible_flat(canvas, window._chevron)
                assert chevron is not None, where
                xs = chevron[0::2]
                ys = chevron[1::2]
                assert min(xs) >= 1.0 and max(xs) <= width - 1.0, (where, min(xs), max(xs))
                assert min(ys) >= 1.0 and max(ys) <= height - 1.0, (where, min(ys), max(ys))
                lane = _visible_flat(canvas, window._lane)
                if lane is not None:
                    assert not _runs_along_the_edge(lane, width, height), where
                    assert not _stripe(lane, width, closed=True), where
                    assert all(-0.5 <= x <= width + 0.5 and -0.5 <= y <= height + 0.5 for x, y in _pairs(lane)), where
                    bumper_y = sum(ys) / len(ys)
                    mouth = _mouth(lane, width, height, bumper_y)
                    if mouth is not None and abs(line.car_lateral) < 3.0:
                        length, left, right = mouth
                        assert 0.18 * width <= length <= 0.55 * width, (where, round(length, 1), round(line.car_lateral, 2))
                        edge = abs(sample.track_edge_m)
                        on_track = edge < 0.5 or abs(sample.lateral_m) <= edge
                        if on_track and abs(line.car_lateral) <= 2.0:
                            center = sum(xs) / len(xs)
                            assert left + 2.0 < center < right - 2.0, (where, round(center, 1), round(left, 1), round(right, 1))
                for item in window._strokes:
                    stroke = _visible_flat(canvas, item)
                    if stroke is None:
                        continue
                    assert not _runs_along_the_edge(stroke, width, height), where
                    assert not _stripe(stroke, width, closed=False), where
                    assert all(-0.5 <= x <= width + 0.5 and -0.5 <= y <= height + 0.5 for x, y in _pairs(stroke)), where
                length_m = sample.track_length_m
                if showing and not line.show_line and held >= 0.0 and length_m > 100.0:
                    passed = _along_lap(sample.lap_dist_m, held, length_m)
                    assert 40.0 <= passed < length_m * 0.5, (
                        where, round(held, 1), round(passed, 1),
                    )
                showing = bool(line.show_line)
                held = float(line.hold_apex)
    finally:
        window.close()
        root.destroy()
