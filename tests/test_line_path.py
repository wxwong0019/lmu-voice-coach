"""The look-ahead window is the next 170 m of the saved lap, not a forward slab.

Live replays learn as the samples arrive. No finished map is loaded. The bar's
word is not decided here.
"""

from __future__ import annotations

import shutil
import subprocess
import tempfile
from dataclasses import replace
from pathlib import Path

import pytest

from lmu_voice_coach.engine import Engine
from lmu_voice_coach.line_window import (
    BASE_H,
    BASE_W,
    GREEN,
    RED,
    LineWindow,
    _chevron_flat,
    _clip_polygon,
    _clip_segment,
    _color_runs,
)
from lmu_voice_coach.models import Settings
from lmu_voice_coach.overlay_window import OverlayWindow
from lmu_voice_coach.racing_line import (
    LOOK_M,
    DrawPoint,
    _along_lap,
    nose_from_mark,
    screen_point,
    travel_heading,
)
from lmu_voice_coach.record import load_recording
from lmu_voice_coach.store import Store
from lmu_voice_coach.telemetry import LiveRead

RECORDINGS = Path(__file__).resolve().parent / "recordings"
PREVIEW = Path("line-preview")
# On the racing line, the next 40 m that still falls on the glass stays in
# the lane. A kink that has left the window is kept for the clipper and is
# not part of this. The striped window was the other straight.
STRAIGHT_LATERAL_M = 30.0
# The long Fuji straight, checked end to end.
NAMED_STRAIGHT_M = 12.0
# On a straight the whole path stays in the window. A corner may leave the
# frame as it bends; that is not the other straight drawn across the glass.

# A negative lap means any lap that already has a saved shape.
NAMED = (
    ("v041_nocue.lmurec", 5, 167.0, "v041_167_straight"),
    ("v041_nocue.lmurec", 5, 540.0, "v041_540_fade"),
    ("v041_nocue.lmurec", 5, 562.0, "v041_562_approach"),
    ("v041_nocue.lmurec", 5, 700.0, "v041_700_stop"),
    ("v041_nocue.lmurec", 5, 760.0, "v041_760_exit"),
    ("Fuji_v034_u22buq.lmurec", 2, 1786.0, "fuji_v034_1786"),
    ("Fuji_v034_u22buq.lmurec", 2, 161.0, "fuji_v034_161"),
    ("Fuji_v034_u22buq.lmurec", 2, 400.0, "fuji_v034_400"),
    ("Fuji_v034_u22buq.lmurec", 2, 620.0, "fuji_v034_620"),
    ("Fuji_v034_u22buq.lmurec", 2, 700.0, "fuji_v034_700"),
    ("Fuji_v034_u22buq.lmurec", 2, 760.0, "fuji_v034_760"),
    ("Fuji_v034_u22buq.lmurec", 2, 840.0, "fuji_v034_840"),
    ("j7g1hh.lmurec", -1, 537.0, "j7g1hh_537"),
)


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


def _recordings():
    return sorted(path for path in RECORDINGS.glob("*.lmurec") if path.stat().st_size > 0)


def _straight(sample) -> bool:
    return (
        not sample.in_pits
        and sample.speed_mps > 45.0
        and sample.brake < 0.05
        and abs(sample.steering) < 0.06
        and abs(sample.lat_g) < 0.40
    )


def _live(samples, aggression: float):
    store = Store(Path(tempfile.mkdtemp()))
    engine = Engine(
        store,
        Settings(
            aggression=aggression,
            voice_calls=False,
            voice_beeps=False,
            overlay_enabled=True,
            coaching=True,
            record_session=False,
        ),
        _Silent(),
    )
    engine.source = _Source(samples)
    engine._loaded_key = store.key(samples[0].track, samples[0].car)
    return engine


def test_left_of_the_line_is_left_on_the_screen():
    centre = screen_point(12.0, 0.0, BASE_W, BASE_H)[0]
    left = screen_point(12.0, 5.0, BASE_W, BASE_H)[0]
    assert left < centre
    assert _chevron_flat(BASE_W, BASE_H, 5.0)[0] < _chevron_flat(BASE_W, BASE_H, 0.0)[0]


def test_a_segment_that_leaves_the_window_is_cut_at_the_edge():
    """No vertex is moved onto the border. The piece outside is dropped."""
    clipped = _clip_segment(-40.0, 150.0, 200.0, 150.0, (0.0, 0.0, 480.0, 300.0))
    assert clipped is not None
    x0, y0, x1, y1 = clipped
    assert x0 == pytest.approx(0.0)
    assert x1 == pytest.approx(200.0)
    assert y0 == pytest.approx(150.0) and y1 == pytest.approx(150.0)
    assert _clip_segment(-40.0, -20.0, -10.0, -5.0, (0.0, 0.0, 480.0, 300.0)) is None
    ring = _clip_polygon([(-30.0, 100.0), (200.0, 80.0), (180.0, 220.0), (-20.0, 200.0)], (0.0, 0.0, 480.0, 300.0))
    assert len(ring) >= 3
    assert all(0.0 <= x <= 480.0 and 0.0 <= y <= 300.0 for x, y in ring)
    on_left = [point for point in ring if point[0] <= 1.0]
    assert len(on_left) <= 2


def test_a_single_nose_point_paints_the_segment_that_leaves_the_car():
    points = (
        DrawPoint(2.0, 0.0, "green", 4.0, 0.0, 10.0),
        DrawPoint(24.0, 0.0, "red", 4.0, 0.0, 30.0),
        DrawPoint(40.0, 1.0, "red", 4.0, 0.0, 48.0),
    )
    runs = _color_runs(points, "green", BASE_W, BASE_H)
    assert runs
    assert runs[0][1] == GREEN
    assert runs[-1][1] == RED


def test_the_window_is_the_next_170m_of_every_recording():
    """Lane points stay on the lap ahead. The coloured line is only the stop."""
    shots = {}
    straight_windows = 0
    for path in _recordings():
        samples, _marks, header = load_recording(path)
        if not samples:
            continue
        try:
            aggression = float(header.get("aggression") or 0.85)
        except (TypeError, ValueError):
            aggression = 0.85
        engine = _live(samples, max(0.5, min(1.0, aggression)))
        previous = None
        was_showing = False
        rises: dict[int, int] = {}
        anchor = None
        for sample in samples:
            engine._tick()
            line = engine.snapshot.line
            book = getattr(engine.session, "_racing_line", None)
            assert line is not None
            points = tuple(getattr(line, "points", ()) or ())
            saved = bool(book and book.turns)
            heading = None
            if previous is not None:
                heading = travel_heading(previous.x, previous.z, sample.x, sample.z)
            if heading is None and getattr(sample, "heading", None) is not None:
                heading = (1.0, 0.0)
            if not saved:
                assert not points, (path.name, sample.lap_number, round(sample.lap_dist_m))
                assert not line.show_line
                previous = sample
                was_showing = False
                anchor = None
                continue
            length = sample.track_length_m if sample.track_length_m > 100 else book.length_m
            along = [_along_lap(point.dist, sample.lap_dist_m, length) for point in points]
            assert along == sorted(along), (path.name, round(sample.lap_dist_m))
            for point, travelled in zip(points, along):
                assert 0.0 <= travelled <= LOOK_M + 1e-3, (
                    path.name, round(sample.lap_dist_m), round(point.dist), round(travelled),
                )
                # The projection is not clamped. A bend may leave the glass;
                # the window clips the stroke. The near point stays put.
            if points:
                sx = screen_point(points[0].forward, points[0].lateral, BASE_W, BASE_H)[0]
                if anchor is not None:
                    # A heading twitch moves the near point. The old bug, a depth
                    # clamped near zero, jumped it by thousands of pixels.
                    assert abs(sx - anchor) <= 1500.0, (path.name, round(sample.lap_dist_m), round(sx - anchor))
                anchor = sx
            else:
                anchor = None
            hud = engine.session._last_hud
            if line.show_line and points:
                assert points[0].color == line.nose, (
                    path.name, round(sample.lap_dist_m), points[0].color, line.nose, getattr(hud, "headline", ""),
                )
                runs = _color_runs(points, line.nose, BASE_W, BASE_H)
                nose_x, nose_y = screen_point(points[0].forward, points[0].lateral, BASE_W, BASE_H)
                on_glass = 0.0 <= nose_x <= BASE_W and 0.0 <= nose_y <= BASE_H
                # A bend that has left the window draws nothing. When the nose
                # itself is on the glass, the piece that leaves it keeps the bar's colour.
                if on_glass:
                    assert runs and runs[0][1] == {"red": RED, "yellow": "#f0b429", "green": GREEN}[line.nose], (
                        path.name, round(sample.lap_dist_m),
                    )
                if hud is not None and hud.headline:
                    assert line.nose == nose_from_mark(0.0, hud.headline, "")
            if line.show_line and not was_showing:
                key = (sample.lap_number, round(line.hold_apex / 20.0))
                rises[key] = rises.get(key, 0) + 1
            was_showing = bool(line.show_line)
            if (
                saved
                and hud is not None
                and hud.headline == "BRAKE"
                and hud.target_mps > 8.0
                and points
            ):
                assert line.show_line, (path.name, sample.lap_number, round(sample.lap_dist_m))
            if _straight(sample) and points:
                # The road under the current heading, once he is on the saved line.
                # A car already a lane off the line is not this check.
                nearest = min(points, key=lambda point: point.forward if point.forward >= 0 else 1e9)
                near = []
                for point in points:
                    if not 0.0 <= point.forward < 40.0:
                        continue
                    sx, sy = screen_point(point.forward, point.lateral, BASE_W, BASE_H)
                    if 0.0 <= sx <= BASE_W and 0.0 <= sy <= BASE_H:
                        near.append(point)
                if abs(nearest.lateral) <= 8.0 and near:
                    straight_windows += 1
                    span = max(abs(point.lateral) for point in near)
                    assert span <= STRAIGHT_LATERAL_M, (
                        path.name, sample.lap_number, round(sample.lap_dist_m), round(span, 1),
                    )
            for name, lap, dist, label in NAMED:
                lap_ok = lap < 0 or sample.lap_number == lap
                if path.name == name and lap_ok and abs(sample.lap_dist_m - dist) <= 15.0:
                    held = shots.get(label)
                    if held is None or abs(sample.lap_dist_m - dist) < abs(held[0].lap_dist_m - dist):
                        shots[label] = (sample, replace(engine.snapshot.overlay), line)
            previous = sample
        assert all(count <= 1 for count in rises.values()), (path.name, rises)
    assert straight_windows > 10
    missing = [label for _n, _l, _d, label in NAMED if label not in shots]
    assert not missing, missing
    assert not shots["v041_167_straight"][2].show_line
    assert shots["v041_540_fade"][2].show_line
    assert shots["v041_562_approach"][2].show_line
    assert shots["v041_700_stop"][2].show_line and shots["v041_700_stop"][2].nose == "red"
    assert shots["v041_760_exit"][2].show_line
    _render_frames({label: shots[label] for _n, _l, _d, label in NAMED})


def _render_frames(frames: dict) -> None:
    """Draw the real Tk windows and keep the canvas items across two ticks."""
    tk = pytest.importorskip("tkinter")

    root = tk.Tk()
    root.withdraw()
    settings = Settings(
        overlay_enabled=True,
        overlay_opacity=1.0,
        overlay_scale=1.0,
        overlay_placed=True,
        line_placed=True,
    )
    settings.overlay_x, settings.overlay_y = 40, 40
    settings.line_x, settings.line_y = 40, 280
    holder = {"overlay": None, "line": None}

    def overlay_inputs():
        return holder["overlay"]

    def line_frame():
        return holder["line"]

    bar = OverlayWindow(
        root,
        get_settings=lambda: settings,
        get_inputs=overlay_inputs,
        get_adjust=lambda: False,
        on_move=lambda _x, _y: None,
        on_scale=lambda _s: None,
    )
    line = LineWindow(
        root,
        get_settings=lambda: settings,
        get_frame=line_frame,
        get_adjust=lambda: False,
        on_move=lambda _x, _y: None,
    )
    first = next(iter(frames.values()))
    holder["overlay"], holder["line"] = first[1], first[2]
    bar.set_visible(True)
    line.set_visible(True)
    root.update()
    chevron = line._chevron
    lane = line._lane
    assert chevron is not None and lane is not None
    # A second tick must move the same items, not wipe the canvas.
    holder["line"] = first[2]
    line._draw(force=True)
    assert line._chevron == chevron
    assert line._lane == lane
    assert line.canvas.find_withtag("chevron") == (chevron,)

    PREVIEW.mkdir(exist_ok=True)
    artifacts = Path("/opt/cursor/artifacts")
    for label, (sample, overlay, view) in frames.items():
        holder["overlay"], holder["line"] = overlay, view
        pumps = 2 if "fade" in label else 6
        if not getattr(view, "show_line", False):
            line._fade = 0.0
        for _flush in range(pumps):
            bar._draw(force=True)
            line._draw(force=True)
            root.update_idletasks()
            root.update()
        # The canvas, not a screen grab: the compositor can still be showing
        # the previous frame when the window is translucent.
        line_path = PREVIEW / f"{label}_line.png"
        wrote = _save_canvas(bar.canvas, PREVIEW / f"{label}_bar.png", artifacts)
        wrote = _save_canvas(line.canvas, line_path, artifacts) and wrote
        if wrote:
            from PIL import Image

            image = Image.open(line_path)
            assert image.size[0] > 100 and image.size[1] > 80
            # The straight must not be a stroke pinned to the canvas edge.
            if label == "v041_167_straight":
                assert _path_pixels(image) < 40
            if label in ("v041_700_stop", "v041_540_fade"):
                assert _path_pixels(image) > 30
    bar.close()
    line.close()
    root.destroy()


def _save_canvas(canvas, path: Path, artifacts: Path) -> bool:
    """Write a PNG of the canvas. The Windows build has no Ghostscript."""
    if shutil.which("gs") is None:
        return False
    postscript = path.with_suffix(".ps")
    canvas.postscript(file=str(postscript), colormode="color")
    subprocess.run(
        [
            "gs", "-dSAFER", "-dBATCH", "-dNOPAUSE", "-sDEVICE=png16m",
            f"-sOutputFile={path}", str(postscript),
        ],
        check=True,
        capture_output=True,
    )
    postscript.unlink()
    from PIL import Image

    image = Image.open(path)
    if artifacts.is_dir():
        image.save(artifacts / path.name)
    shots = Path("/opt/cursor/artifacts/pr41c")
    shots.mkdir(parents=True, exist_ok=True)
    image.save(shots / path.name)
    return True


def _path_pixels(image) -> int:
    count = 0
    width, height = image.size
    for x in range(width):
        for y in range(height):
            if _is_path_color(*image.getpixel((x, y))[:3]):
                count += 1
    return count


def _assert_line_sits_in_the_window(image) -> None:
    """Line-colored pixels belong in the middle of the window, not on both edges."""
    width, height = image.size
    edge = 6
    line_colors = 0
    edge_colors = 0
    for x in range(width):
        for y in range(height):
            red, green, blue = image.getpixel((x, y))[:3]
            if _is_path_color(red, green, blue):
                line_colors += 1
                if x < edge or x >= width - edge:
                    edge_colors += 1
    assert line_colors > 30, line_colors
    assert edge_colors * 5 < line_colors, (edge_colors, line_colors)


def _is_path_color(red: int, green: int, blue: int) -> bool:
    # The section strokes: green, yellow, red. Not the dark lane or the key.
    if green > 140 and green > red + 20 and green > blue:
        return True
    if red > 160 and green > 120 and blue < 80:
        return True
    if red > 160 and red > green + 20 and red > blue:
        return True
    return False
