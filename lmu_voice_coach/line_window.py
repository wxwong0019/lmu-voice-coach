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
        self._update_lane(points, width, height)
        # A short ramp. One tick does not go from hidden to solid.
        self._fade = min(1.0, self._fade + 0.34) if show_line else max(0.0, self._fade - 0.34)
        self._update_strokes(points, nose, width, height, self._fade)
        del off
        self._update_chevron(width, height, car_lateral)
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

    def _update_lane(self, points, width: int, height: int) -> None:
        assert self.canvas is not None
        flat = _lane_flat(points, width, height)
        if len(flat) < 6:
            if self._lane is not None:
                self.canvas.itemconfigure(self._lane, state="hidden")
            return
        if self._lane is None:
            self._lane = self.canvas.create_polygon(*flat, fill=LANE, outline=EDGE, tags="lane")
        else:
            self.canvas.coords(self._lane, *flat)
            self.canvas.itemconfigure(self._lane, state="normal")

    def _update_strokes(self, points, nose: str, width: int, height: int, fade: float) -> None:
        assert self.canvas is not None
        runs = _color_runs(points, nose, width, height) if fade > 0.02 else []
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

    def _update_chevron(self, width: int, height: int, lateral: float) -> None:
        assert self.canvas is not None
        flat = _chevron_flat(width, height, lateral)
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


def _lane_flat(points, width: int, height: int) -> list[float]:
    """The lane polygon, in the same path order as the saved line."""
    if len(points) < 2:
        return []
    horizon = _horizon(points)
    left = []
    right = []
    for point in points:
        half = point.half_width if point.half_width > 0.5 else 7.0
        centre = point.centre
        lx, ly = screen_point(point.forward, point.lateral + centre + half, width, height, horizon)
        rx, ry = screen_point(point.forward, point.lateral + centre - half, width, height, horizon)
        left.append((lx, ly))
        right.append((rx, ry))
    return [coord for pair in left + right[::-1] for coord in pair]


def _color_runs(points, nose: str, width: int, height: int) -> list[tuple[list[tuple[float, float]], str]]:
    """One stroke per same-colour run. Each segment uses its start point's colour.

    A nose that is only the first point still paints the segment that leaves
    the car. Dropping that point used to hand the stroke to the next colour.
    """
    if not points:
        return []
    horizon = _horizon(points)
    spots = []
    for point in points:
        sx, sy = screen_point(point.forward, point.lateral, width, height, horizon)
        spots.append((sx, sy, _COLOR.get(point.color, _COLOR.get(nose, GREEN))))
    if len(spots) == 1:
        sx, sy, color = spots[0]
        return [([(sx, sy), (sx, sy - 4.0)], color)]
    runs: list[tuple[list[tuple[float, float]], str]] = []
    for index in range(len(spots) - 1):
        sx, sy, color = spots[index]
        nx, ny, _next = spots[index + 1]
        if runs and runs[-1][1] == color:
            runs[-1][0].append((nx, ny))
        else:
            runs.append(([(sx, sy), (nx, ny)], color))
    return runs


def _horizon(points) -> float:
    far = max((point.forward for point in points), default=170.0)
    return max(100.0, min(170.0, far))


def _chevron_flat(width: int, height: int, lateral: float = 0.0) -> list[float]:
    """The car. ``lateral`` is metres left of the saved line."""
    cx, cy = screen_point(2.0, lateral, width, height)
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
