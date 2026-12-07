"""Second overlay: the lane, the saved line, and one chevron.

It is an ordinary window, same as the pedal bar. It does not draw into the
game. No words, no countdown, and no delta.
"""

from __future__ import annotations

import tkinter as tk

from .overlay import clamp_scale
from .overlay_window import KEY, _apply_layered, _raise_top
from .racing_line import screen_point

BASE_W = 480
BASE_H = 300
# A ribbon around the saved line. The telemetry's nearest edge, mirrored,
# is about 7 m a side. At the bumper that is the whole glass, so the lane
# is drawn as a road the arrow can sit in, not as that mirrored edge.
ROAD_HALF_M = 4.0
LANE = "#2a3038"
EDGE = "#4a5360"
RED = "#e07a5f"
YELLOW = "#f0b429"
GREEN = "#7dcea0"
CHEVRON = "#f4f1ea"
_COLOR = {"red": RED, "yellow": YELLOW, "green": GREEN}


def _size(scale: float) -> tuple[int, int]:
    scale = clamp_scale(scale)
    return max(220, int(BASE_W * scale)), max(140, int(BASE_H * scale))


class LineWindow:
    def __init__(self, root: tk.Misc, get_settings, get_frame, get_adjust, on_move) -> None:
        self.root = root
        self.get_settings = get_settings
        self.get_frame = get_frame
        self.get_adjust = get_adjust
        self.on_move = on_move
        self.win: tk.Toplevel | None = None
        self.canvas: tk.Canvas | None = None
        self._after: str | None = None
        self._sig = None
        self._adjust = False
        self._opacity = -1.0
        self._box = (0, 0)
        self._drag: tuple[int, int] | None = None
        # Reused canvas items. Deleting the picture every tick flashed the window.
        self._bg: int | None = None
        self._lane: int | None = None
        self._strokes: list[int] = []
        self._chevron: int | None = None
        self._adjust_box: int | None = None
        # 0 hidden, 1 solid. One step per tick, so the line does not pop.
        self._fade = 0.0

    def set_visible(self, visible: bool) -> None:
        if not visible:
            self._cancel()
            if self.win is not None:
                self.win.withdraw()
            return
        self._ensure()
        assert self.win is not None
        self._sig = None
        self.win.deiconify()
        self.win.overrideredirect(True)
        self._place()
        self._apply_chrome(force=True)
        self._draw(force=True)
        try:
            self.win.update_idletasks()
        except tk.TclError:
            pass
        self._schedule()

    def close(self) -> None:
        self._cancel()
        if self.win is not None:
            self.win.destroy()
            self.win = None
            self.canvas = None
            self._bg = self._lane = self._chevron = self._adjust_box = None
            self._strokes = []
            self._fade = 0.0

    def _ensure(self) -> None:
        if self.win is not None:
            return
        settings = self.get_settings()
        width, height = _size(settings.overlay_scale)
        self._box = (width, height)
        win = tk.Toplevel(self.root)
        win.title("LMU Voice Coach line")
        win.overrideredirect(True)
        x, y = int(getattr(settings, "line_x", 80)), int(getattr(settings, "line_y", 80))
        win.geometry(f"{width}x{height}+{x}+{y}")
        win.configure(bg=KEY)
        try:
            win.attributes("-topmost", True)
        except tk.TclError:
            pass
        win.protocol("WM_DELETE_WINDOW", lambda: self.set_visible(False))
        canvas = tk.Canvas(win, width=width, height=height, bg=KEY, highlightthickness=0, bd=0)
        canvas.pack(fill="both", expand=True)
        canvas.bind("<ButtonPress-1>", self._press)
        canvas.bind("<B1-Motion>", self._motion)
        canvas.bind("<ButtonRelease-1>", self._release)
        canvas.bind("<MouseWheel>", self._wheel)
        canvas.bind("<Button-4>", self._wheel)
        canvas.bind("<Button-5>", self._wheel)
        self.win = win
        self.canvas = canvas
        win.withdraw()

    def _schedule(self) -> None:
        if self.win is None or self._after is not None:
            return
        self._after = self.win.after(32, self._tick)

    def _cancel(self) -> None:
        if self.win is not None and self._after is not None:
            self.win.after_cancel(self._after)
        self._after = None

    def _tick(self) -> None:
        self._after = None
        if self.win is None or not self.win.winfo_exists():
            return
        if not self.get_settings().overlay_enabled:
            return
        self._draw(force=False)
        self._schedule()

    def _draw(self, force: bool) -> None:
        if self.canvas is None:
            return
        self._apply_chrome(force=force)
        frame = self.get_frame()
        scale = clamp_scale(self.get_settings().overlay_scale)
        width, height = _size(scale)
        points = getattr(frame, "points", ()) or ()
        nose = getattr(frame, "nose", "") or ""
        off = bool(getattr(frame, "off", False))
        show_line = bool(getattr(frame, "show_line", False))
        car_lateral = float(getattr(frame, "car_lateral", 0.0) or 0.0)
        sig = (
            nose,
            off,
            show_line,
            round(car_lateral, 1),
            round(scale, 2),
            self._adjust,
            round(self._fade, 2),
            tuple((round(point.forward, 0), round(point.lateral, 1), point.color) for point in points[::2]),
        )
        if not force and sig == self._sig and (width, height) == self._box:
            return
        self._sig = sig
        self._box = (width, height)
        self.canvas.configure(width=width, height=height)
        self._render(points, nose, off, show_line, car_lateral, width, height)

    def _render(self, points, nose: str, off: bool, show_line: bool, car_lateral: float, width: int, height: int) -> None:
        assert self.canvas is not None
        canvas = self.canvas
        margin = 8
        box = (margin, margin, width - margin, height - margin)
        if self._bg is None:
            self._bg = canvas.create_rectangle(*box, fill="#14181f", outline="", tags="bg")
        else:
            canvas.coords(self._bg, *box)
        # One lateral scale for the lane, the stroke, and the arrow. It is 1
        # until the arrow would leave the glass.
        scale = _fit_scale(car_lateral, width, height)
        self._update_lane(points, width, height, scale)
        # A short ramp. One tick does not go from hidden to solid.
        self._fade = min(1.0, self._fade + 0.34) if show_line else max(0.0, self._fade - 0.34)
        self._update_strokes(points, nose, width, height, self._fade, scale)
        del off
        self._update_chevron(width, height, car_lateral, scale)
        if self._adjust:
            if self._adjust_box is None:
                self._adjust_box = canvas.create_rectangle(*box, outline="#f0b429", width=2, tags="adjust")
            else:
                canvas.coords(self._adjust_box, *box)
                canvas.itemconfigure(self._adjust_box, state="normal")
        elif self._adjust_box is not None:
            canvas.itemconfigure(self._adjust_box, state="hidden")
        # The lane is created whenever the path appears. Keep the stroke and
        # the chevron above it; raising is not a redraw.
        if self._lane is not None:
            canvas.tag_raise(self._lane)
        canvas.tag_raise("stroke")
        if self._chevron is not None:
            canvas.tag_raise(self._chevron)
        if self._adjust_box is not None:
            canvas.tag_raise(self._adjust_box)

    def _update_lane(self, points, width: int, height: int, scale: float) -> None:
        assert self.canvas is not None
        flat = _lane_flat(points, width, height, scale)
        if len(flat) < 6:
            if self._lane is not None:
                self.canvas.itemconfigure(self._lane, state="hidden")
            return
        if self._lane is None:
            self._lane = self.canvas.create_polygon(*flat, fill=LANE, outline=EDGE, tags="lane")
        else:
            self.canvas.coords(self._lane, *flat)
            self.canvas.itemconfigure(self._lane, state="normal")

    def _update_strokes(self, points, nose: str, width: int, height: int, fade: float, scale: float) -> None:
        assert self.canvas is not None
        runs = _color_runs(points, nose, width, height, scale) if fade > 0.02 else []
        stipple = "" if fade >= 0.85 else "gray50" if fade >= 0.45 else "gray25"
        for index, (run, color) in enumerate(runs):
            flat = [coord for pair in run for coord in pair]
            if index < len(self._strokes):
                item = self._strokes[index]
                self.canvas.coords(item, *flat)
                self.canvas.itemconfigure(item, fill=color, stipple=stipple, state="normal")
            else:
                self._strokes.append(_stroke(self.canvas, run, color, stipple))
        for item in self._strokes[len(runs):]:
            self.canvas.itemconfigure(item, state="hidden")

    def _update_chevron(self, width: int, height: int, lateral: float, scale: float) -> None:
        assert self.canvas is not None
        flat = _chevron_flat(width, height, lateral, scale)
        if self._chevron is None:
            self._chevron = self.canvas.create_polygon(*flat, fill=CHEVRON, outline="", tags="chevron")
        else:
            self.canvas.coords(self._chevron, *flat)

    def _apply_chrome(self, force: bool) -> None:
        assert self.win is not None and self.canvas is not None
        opacity = float(self.get_settings().overlay_opacity)
        adjust = bool(self.get_adjust())
        if force or abs(opacity - self._opacity) > 0.001 or adjust != self._adjust:
            self._opacity = opacity
            self._adjust = adjust
            self.canvas.configure(cursor="fleur" if adjust else "arrow")
            _apply_layered(self.win, opacity, click_through=not adjust)
        if force:
            _raise_top(self.win)

    def _place(self) -> None:
        assert self.win is not None
        settings = self.get_settings()
        width, height = self._box
        if not getattr(settings, "line_placed", False):
            # To the right of the pedal bar. The bar's own place is unchanged.
            x = int(settings.overlay_x) + int(560 * clamp_scale(settings.overlay_scale)) + 18
            y = int(settings.overlay_y)
            settings.line_x = x
            settings.line_y = y
            settings.line_placed = True
            try:
                self.on_move(x, y)
            except Exception:
                pass
        else:
            x, y = int(settings.line_x), int(settings.line_y)
        self.win.geometry(f"{width}x{height}+{x}+{y}")

    def _press(self, event) -> None:
        if not self._adjust or self.win is None:
            return
        self._drag = (event.x_root - self.win.winfo_x(), event.y_root - self.win.winfo_y())

    def _motion(self, event) -> None:
        if self._drag is None or self.win is None:
            return
        x = event.x_root - self._drag[0]
        y = event.y_root - self._drag[1]
        self.win.geometry(f"+{x}+{y}")

    def _release(self, _event) -> None:
        if self._drag is None or self.win is None:
            return
        self._drag = None
        try:
            self.on_move(self.win.winfo_x(), self.win.winfo_y())
        except Exception:
            return

    def _wheel(self, event) -> None:
        if not self._adjust:
            return
        step = 1 if getattr(event, "delta", 0) > 0 or getattr(event, "num", 0) == 4 else -1
        settings = self.get_settings()
        settings.overlay_scale = clamp_scale(settings.overlay_scale + step * 0.05)
        self._sig = None
        self._draw(force=True)


def _horizon(points) -> float:
    far = max((point.forward for point in points), default=170.0)
    return max(100.0, min(170.0, far))


def _fit_scale(lateral: float, width: int, height: int) -> float:
    """Shrink the view so the arrow stays whole. Do not pan, and do not pin it.

    Screen x is how far the car sits from the line, and the line is the
    origin. Panning would slide that origin to keep the arrow in the middle,
    so a straight stop would yaw as the car drifted and the offset would
    stop meaning anything. Scaling leaves the origin where it is: the line
    stays centred, the arrow moves toward the edge in proportion to the
    offset, and the metres-to-pixels factor shrinks only when the arrow
    would otherwise leave the glass. The lane and the stroke use the same
    factor, so the arrow's place in the lane does not change.
    """
    origin = screen_point(2.0, 0.0, width, height)[0]
    one = screen_point(2.0, 1.0, width, height)[0]
    px = abs(origin - one)
    half = 11.0 * 0.7
    room = width * 0.5 - 10.0 - half
    need = abs(float(lateral)) * px
    if px < 1e-6 or room <= 1.0 or need <= room:
        return 1.0
    return room / need


def _placed(forward: float, lateral: float, width: int, height: int, horizon: float, scale: float) -> tuple[float, float]:
    """Unclamped perspective, then the frame's lateral scale. No border pin."""
    sx, sy = screen_point(forward, lateral, width, height, horizon)
    return width * 0.5 + (sx - width * 0.5) * scale, sy


def _clip_segment(x0: float, y0: float, x1: float, y1: float, rect: tuple[float, float, float, float]):
    """Liang–Barsky. The visible piece of one segment, or None when it misses.

    A bend that leaves the glass ends at the intersection. It is not pinned
    to the border and then drawn along it.
    """
    xmin, ymin, xmax, ymax = rect
    dx = x1 - x0
    dy = y1 - y0
    p = (-dx, dx, -dy, dy)
    q = (x0 - xmin, xmax - x0, y0 - ymin, ymax - y0)
    u0, u1 = 0.0, 1.0
    for pi, qi in zip(p, q):
        if abs(pi) < 1e-12:
            if qi < 0.0:
                return None
            continue
        t = qi / pi
        if pi < 0.0:
            if t > u1:
                return None
            if t > u0:
                u0 = t
        else:
            if t < u0:
                return None
            if t < u1:
                u1 = t
    return (x0 + u0 * dx, y0 + u0 * dy, x0 + u1 * dx, y0 + u1 * dy)


def _clip_polygon(poly: list[tuple[float, float]], rect: tuple[float, float, float, float]) -> list[tuple[float, float]]:
    """Sutherland–Hodgman against the window rectangle."""
    xmin, ymin, xmax, ymax = rect
    edges = (
        ("left", xmin),
        ("right", xmax),
        ("top", ymin),
        ("bottom", ymax),
    )
    output = list(poly)
    for side, limit in edges:
        if not output:
            return []
        incoming = output
        output = []
        previous = incoming[-1]
        for point in incoming:
            if _inside(point, side, limit):
                if not _inside(previous, side, limit):
                    output.append(_cross(previous, point, side, limit))
                output.append(point)
            elif _inside(previous, side, limit):
                output.append(_cross(previous, point, side, limit))
            previous = point
    return _dedupe(output)


def _inside(point: tuple[float, float], side: str, limit: float) -> bool:
    x, y = point
    if side == "left":
        return x >= limit
    if side == "right":
        return x <= limit
    if side == "top":
        return y >= limit
    return y <= limit


def _cross(a: tuple[float, float], b: tuple[float, float], side: str, limit: float) -> tuple[float, float]:
    ax, ay = a
    bx, by = b
    if side in ("left", "right"):
        span = bx - ax
        t = 0.0 if abs(span) < 1e-12 else (limit - ax) / span
        return limit, ay + t * (by - ay)
    span = by - ay
    t = 0.0 if abs(span) < 1e-12 else (limit - ay) / span
    return ax + t * (bx - ax), limit


def _dedupe(points: list[tuple[float, float]]) -> list[tuple[float, float]]:
    kept: list[tuple[float, float]] = []
    for point in points:
        if kept and abs(kept[-1][0] - point[0]) < 0.4 and abs(kept[-1][1] - point[1]) < 0.4:
            continue
        kept.append(point)
    if len(kept) > 2 and abs(kept[0][0] - kept[-1][0]) < 0.4 and abs(kept[0][1] - kept[-1][1]) < 0.4:
        kept.pop()
    return kept


def _window_rect(width: int, height: int) -> tuple[float, float, float, float]:
    return (0.0, 0.0, float(width), float(height))


def _lane_flat(points, width: int, height: int, scale: float = 1.0) -> list[float]:
    """The lane, centred on the saved line and clipped to the window.

    The edges are a road's half-width either side of the line. They are not
    the nearest track edge mirrored out to 7 m, and a vertex past the glass
    is cut at the boundary instead of being moved onto it.
    """
    if len(points) < 2:
        return []
    # A step that jumps sideways in a metre or two is the car pointing away
    # from the saved line, not the next bit of road. Connecting it draws a
    # bar across the glass. The ribbon stops at that fold. The stroke is
    # clipped on its own and can still leave the window.
    kept = [points[0]]
    for point in points[1:]:
        if abs(point.lateral - kept[-1].lateral) > 8.0 and abs(point.forward - kept[-1].forward) < 12.0:
            break
        kept.append(point)
    if len(kept) < 2:
        return []
    horizon = _horizon(kept)
    left = []
    right = []
    for point in kept:
        left.append(_placed(point.forward, point.lateral + ROAD_HALF_M, width, height, horizon, scale))
        right.append(_placed(point.forward, point.lateral - ROAD_HALF_M, width, height, horizon, scale))
    ring = _clip_polygon(left + right[::-1], _window_rect(width, height))
    if len(ring) < 3:
        return []
    return [coord for pair in ring for coord in pair]


def _color_runs(points, nose: str, width: int, height: int, scale: float = 1.0) -> list[tuple[list[tuple[float, float]], str]]:
    """One stroke per same-colour run, clipped one segment at a time.

    Each segment keeps its start point's colour. A piece that misses the
    window is dropped, so the next piece does not draw back across the gap.
    A nose that is only the first point still paints the segment that leaves
    the car.
    """
    if not points:
        return []
    horizon = _horizon(points)
    rect = _window_rect(width, height)
    spots = []
    for point in points:
        sx, sy = _placed(point.forward, point.lateral, width, height, horizon, scale)
        spots.append((sx, sy, _COLOR.get(point.color, _COLOR.get(nose, GREEN))))
    if len(spots) == 1:
        sx, sy, color = spots[0]
        if _clip_segment(sx, sy, sx, sy, rect) is None:
            return []
        return [([(sx, sy), (sx, sy - 4.0)], color)]
    runs: list[tuple[list[tuple[float, float]], str]] = []
    for index in range(len(spots) - 1):
        sx, sy, color = spots[index]
        nx, ny, _next = spots[index + 1]
        clipped = _clip_segment(sx, sy, nx, ny, rect)
        if clipped is None:
            continue
        x0, y0, x1, y1 = clipped
        if (
            runs
            and runs[-1][1] == color
            and abs(runs[-1][0][-1][0] - x0) < 1.0
            and abs(runs[-1][0][-1][1] - y0) < 1.0
        ):
            runs[-1][0].append((x1, y1))
        else:
            runs.append(([(x0, y0), (x1, y1)], color))
    return runs


def _chevron_flat(width: int, height: int, lateral: float = 0.0, scale: float | None = None) -> list[float]:
    """The car. ``lateral`` is metres left of the saved line.

    ``scale`` is the frame's fit. Left alone, a large offset is scaled so
    the whole arrow stays inside the window.
    """
    if scale is None:
        scale = _fit_scale(lateral, width, height)
    cx, cy = _placed(2.0, lateral, width, height, 170.0, scale)
    span = 11
    return [
        cx, cy - span,
        cx - span * 0.7, cy + span * 0.55,
        cx, cy + span * 0.15,
        cx + span * 0.7, cy + span * 0.55,
    ]


def _stroke(canvas: tk.Canvas, run: list[tuple[float, float]], color: str, stipple: str = "") -> int:
    flat = [coord for pair in run for coord in pair]
    if len(flat) < 4:
        flat = flat + flat[-2:]
    return canvas.create_line(*flat, fill=color, width=3, smooth=True, stipple=stipple, tags="stroke")
