"""Always-on-top track overlay.

A separate borderless Tk window. It does not hook the game or touch DirectX.
On Windows it is click-through unless the driver is moving it. The picture
refreshes about 25 times a second and redraws only when the text or bars change.
"""

from __future__ import annotations

import ctypes
import os
import tkinter as tk
import tkinter.font as tkfont

from .log import log_line
from .overlay import clamp_opacity, clamp_scale, normalise_hotkey

BASE_W = 560
BASE_H = 168
# Words that explain a coast. They sit on the cue line, not under it.
SUBREASONS = frozenset({"grip", "too fast", "slide"})
TICK_MS = 32  # just over 30 Hz, in step with the coach loop
KEY = "#010203"
PANEL = "#14181f"
TEXT = "#f4f1ea"
MUTED = "#b7c0c9"
AMBER = "#f0b429"
GREEN = "#7dcea0"
BRAKE = "#e07a5f"
BAR = "#2c333c"
ZONE = "#80868a"  # white at 40% over the bar, since Tk has no alpha
AHEAD = "#7dcea0"
BEHIND = "#e07a5f"

_ACCENT = {"red": BRAKE, "green": GREEN, "amber": AMBER, "neutral": TEXT}


def is_subreason(hint: str, reason: str = "") -> bool:
    """True when the small label is why the cue says what it says, not a speed or a percent."""
    text = (hint or "").strip()
    if not text:
        return False
    if text.casefold() in SUBREASONS:
        return True
    extra = (reason or "").strip()
    return bool(extra) and text == extra


def subreason_origin(
    headline_x: int,
    headline_top: int,
    headline_w: int,
    headline_h: int,
    reason_h: int,
    gap: int,
) -> tuple[int, int]:
    """Top-left of a sub-reason, on the cue line and clear of the word."""
    x = int(headline_x) + max(0, int(headline_w)) + max(0, int(gap))
    y = int(headline_top) + max(0, (int(headline_h) - int(reason_h)) // 2)
    return x, y


def fit_subreason_size(measure, text: str, room: int, start: int, minimum: int = 9) -> int:
    """Shrink the reason until it fits. ``measure(size, text)`` returns a pixel width."""
    size = max(minimum, int(start))
    while size > minimum and measure(size, text) > room:
        size -= 1
    return size


def _size(scale: float) -> tuple[int, int]:
    scale = clamp_scale(scale)
    return max(200, int(BASE_W * scale)), max(96, int(BASE_H * scale))


class OverlayWindow:
    def __init__(self, root: tk.Misc, get_settings, get_inputs, get_adjust, on_move, on_scale) -> None:
        self.root = root
        self.get_settings = get_settings
        self.get_inputs = get_inputs
        self.get_adjust = get_adjust
        self.on_move = on_move
        self.on_scale = on_scale
        self.win: tk.Toplevel | None = None
        self.canvas: tk.Canvas | None = None
        self._ids: dict[str, int] = {}
        self._after: str | None = None
        self._sig = None
        self._logged_draw = None
        self._adjust = False
        self._opacity = -1.0
        self._box = (0, 0)
        self._drag: tuple[int, int] | None = None
        self._ticks = 0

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
        # Withdraw/deiconify on Windows can drop the borderless flag.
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
            self._ids.clear()

    def _ensure(self) -> None:
        if self.win is not None:
            return
        settings = self.get_settings()
        width, height = _size(settings.overlay_scale)
        self._box = (width, height)
        win = tk.Toplevel(self.root)
        win.title("LMU Voice Coach overlay")
        win.overrideredirect(True)
        win.geometry(f"{width}x{height}+{int(settings.overlay_x)}+{int(settings.overlay_y)}")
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
        self._create_items()
        self._place()
        log_line(
            f"overlay created: pos={win.winfo_x()},{win.winfo_y()} size={width}x{height} "
            f"dpi={_dpi(win)} monitor={_primary_work(win)}"
        )
        win.withdraw()

    def _create_items(self) -> None:
        assert self.canvas is not None
        canvas = self.canvas
        self._ids = {
            "panel": canvas.create_rectangle(0, 0, 10, 10, fill=PANEL, outline=""),
            "speed": canvas.create_text(0, 0, anchor="nw", fill=TEXT, text="0"),
            "headline": canvas.create_text(0, 0, anchor="nw", fill=TEXT, text=""),
            "hint": canvas.create_text(0, 0, anchor="nw", fill=MUTED, text=""),
            "next": canvas.create_text(0, 0, anchor="sw", fill=MUTED, text=""),
            "bar_bg": canvas.create_rectangle(0, 0, 10, 10, fill=BAR, outline=""),
            "bar": canvas.create_rectangle(0, 0, 10, 10, fill=AMBER, outline=""),
            "guide_bg": canvas.create_rectangle(0, 0, 10, 10, fill=BAR, outline=""),
            "guide_ghost": canvas.create_rectangle(0, 0, 10, 10, fill="", outline=TEXT),
            "guide": canvas.create_rectangle(0, 0, 10, 10, fill=BRAKE, outline=""),
            "guide_mark": canvas.create_rectangle(0, 0, 10, 10, fill=TEXT, outline=""),
            "pedal_throttle": canvas.create_rectangle(0, 0, 10, 10, fill=GREEN, outline=""),
            "pedal_center": canvas.create_rectangle(0, 0, 10, 10, fill=TEXT, outline=""),
            "tick_b50": canvas.create_rectangle(0, 0, 1, 1, fill=MUTED, outline=""),
            "tick_b100": canvas.create_rectangle(0, 0, 1, 1, fill=MUTED, outline=""),
            "tick_t30": canvas.create_rectangle(0, 0, 1, 1, fill=MUTED, outline=""),
            "tick_t60": canvas.create_rectangle(0, 0, 1, 1, fill=MUTED, outline=""),
            "tick_t100": canvas.create_rectangle(0, 0, 1, 1, fill=MUTED, outline=""),
            "arrow": canvas.create_polygon(0, 0, 0, 0, 0, 0, fill=TEXT, outline=""),
            "move": canvas.create_text(0, 0, anchor="se", fill=AMBER, text=""),
        }

    def _schedule(self) -> None:
        if self.win is None or self._after is not None:
            return
        self._after = self.win.after(TICK_MS, self._tick)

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
        self._ticks += 1
        self._draw(force=self._ticks % 25 == 0)
        self._schedule()

    def _draw(self, force: bool = False) -> None:
        if self.win is None or self.canvas is None:
            return
        self._apply_chrome(force=force)
        inputs = self.get_inputs()
        scale = clamp_scale(self.get_settings().overlay_scale)
        sig = (
            getattr(inputs, "phase", ""),
            getattr(inputs, "headline", ""),
            getattr(inputs, "hint", ""),
            getattr(inputs, "next_line", ""),
            round(float(getattr(inputs, "bar_fill", 0.0)), 2),
            round(float(getattr(inputs, "live_brake", 0.0)), 2),
            round(float(getattr(inputs, "target_brake", 0.0)), 2),
            round(float(getattr(inputs, "live_throttle", 0.0)), 2),
            round(float(getattr(inputs, "target_throttle", 0.0)), 2),
            round(float(getattr(inputs, "ahead_throttle", 0.0)), 2),
            round(float(getattr(inputs, "ahead_brake", 0.0)), 2),
            getattr(inputs, "pedal_match", ""),
            int(getattr(inputs, "speed_mps", 0.0)),
            round(scale, 2),
            self._adjust,
        )
        if force or sig != self._sig:
            self._sig = sig
            self._render(inputs, scale)

    def _apply_chrome(self, force: bool = False) -> None:
        assert self.win is not None and self.canvas is not None
        opacity = clamp_opacity(self.get_settings().overlay_opacity)
        adjust = bool(self.get_adjust())
        if force or opacity != self._opacity or adjust != self._adjust:
            self._opacity = opacity
            self._adjust = adjust
            self.canvas.configure(cursor="fleur" if adjust else "arrow")
            _apply_layered(self.win, opacity, click_through=not adjust)
            self._sig = None
        if force:
            _raise_top(self.win)

    def _place(self) -> None:
        assert self.win is not None
        settings = self.get_settings()
        width, height = self._box
        if not getattr(settings, "overlay_placed", False):
            x, y = bottom_center(self.win, width, height)
            settings.overlay_x = x
            settings.overlay_y = y
            settings.overlay_placed = True
            try:
                self.on_move(x, y)
            except Exception:
                pass
        else:
            x, y = int(settings.overlay_x), int(settings.overlay_y)
        self.win.geometry(f"{width}x{height}+{x}+{y}")

    def _render(self, inputs, scale: float) -> None:
        assert self.canvas is not None and self.win is not None
        base_w, height = _size(scale)
        s = scale
        margin = max(8, int(10 * s))
        pad = margin + max(8, int(12 * s))
        speed_size = max(18, int(28 * s))
        head_size = max(22, int(36 * s))
        small = max(9, int(11 * s))
        speed = str(int(round(max(0.0, float(getattr(inputs, "speed_mps", 0.0))) * 3.6)))
        unit = getattr(inputs, "speed_unit", "km/h")
        if unit == "mph":
            speed = str(int(round(max(0.0, float(getattr(inputs, "speed_mps", 0.0))) * 2.237)))
        headline = getattr(inputs, "headline", "") or speed
        hint = getattr(inputs, "hint", "") or ""
        width = self._width_for(inputs, headline, hint, speed, base_w, margin, pad, speed_size, head_size, s)
        if (width, height) != self._box:
            self._box = (width, height)
            self.canvas.configure(width=width, height=height)
            self._place()
        canvas = self.canvas
        accent = _ACCENT.get(getattr(inputs, "accent", "neutral"), TEXT)
        # The margin stays the color key so the corners are transparent.
        canvas.configure(bg=KEY)
        canvas.coords(self._ids["panel"], margin, margin, width - margin, height - margin)
        canvas.itemconfigure(
            self._ids["panel"],
            outline=AMBER if self._adjust else "",
            width=max(1, int(2 * s)) if self._adjust else 0,
        )
        nxt = getattr(inputs, "next_line", "") or ""
        canvas.coords(self._ids["speed"], pad, margin + int(8 * s))
        canvas.itemconfigure(self._ids["speed"], text=speed, fill=TEXT, font=("Segoe UI", speed_size, "bold"))
        headline_top = margin + int(6 * s)
        headline_x = self._headline_x(inputs, speed, pad, speed_size, s)
        if getattr(inputs, "draw_arrow", False):
            ax = pad + int(86 * s)
            ay = margin + int(18 * s)
            ah = max(12, int(16 * s))
            canvas.coords(self._ids["arrow"], ax, ay, ax, ay + ah, ax + int(12 * s), ay + ah / 2)
            canvas.itemconfigure(self._ids["arrow"], state="normal", fill=accent)
            headline_x = ax + int(16 * s)
        else:
            canvas.itemconfigure(self._ids["arrow"], state="hidden")
        canvas.coords(self._ids["headline"], headline_x, headline_top)
        canvas.itemconfigure(self._ids["headline"], text=headline, fill=accent, font=("Segoe UI", head_size, "bold"))
        self._place_hint(inputs, hint, accent, headline, headline_x, headline_top, head_size, small, width, margin, s)
        self._pedal_bar(inputs, width, height, margin, pad, s)
        canvas.tag_raise(self._ids["headline"])
        canvas.tag_raise(self._ids["hint"])
        canvas.tag_raise(self._ids["speed"])
        canvas.coords(self._ids["next"], pad, margin + int(78 * s))
        canvas.itemconfigure(self._ids["next"], text=nxt if nxt.startswith("next") else "", font=("Segoe UI", small))
        canvas.coords(self._ids["move"], width - margin, height - margin)
        canvas.itemconfigure(self._ids["move"], text="drag · scroll" if self._adjust else "", font=("Segoe UI", small))
        _clip_to_card(self.win, margin, width, height)
        state = (getattr(inputs, "phase", ""), headline, hint)
        if state != self._logged_draw:
            self._logged_draw = state
            log_line(
                f"overlay draw: phase={state[0]} headline={headline!r} hint={hint!r} "
                f"speed={speed} pos={self.win.winfo_x()},{self.win.winfo_y()} size={width}x{height}"
            )

    def _ui_font(self, size: int) -> tkfont.Font:
        return tkfont.Font(root=self.root, family="Segoe UI", size=int(size), weight="bold")

    def _headline_x(self, inputs, speed: str, pad: int, speed_size: int, scale: float) -> int:
        """Keep the cue clear of the speed number. An arrow still shifts it further right."""
        column = pad + int(90 * scale)
        speed_w = self._ui_font(speed_size).measure(speed)
        clear = pad + speed_w + max(12, int(16 * scale))
        return max(column, clear)

    def _width_for(
        self, inputs, headline: str, hint: str, speed: str, base_w: int,
        margin: int, pad: int, speed_size: int, head_size: int, scale: float,
    ) -> int:
        """Widen the card when a sub-reason would otherwise run off the right edge."""
        if not is_subreason(hint, getattr(inputs, "reason", "")):
            return base_w
        headline_x = self._headline_x(inputs, speed, pad, speed_size, scale)
        if getattr(inputs, "draw_arrow", False):
            headline_x = pad + int(86 * scale) + int(16 * scale)
        gap = max(10, int(14 * scale))
        head_w = self._ui_font(head_size).measure(headline)
        start = max(11, int(head_size * 0.46))

        def measure(size: int, text: str) -> int:
            return self._ui_font(size).measure(text)

        room = base_w - margin - (headline_x + head_w + gap)
        size = fit_subreason_size(measure, hint, max(0, room), start)
        used = headline_x + head_w + gap + measure(size, hint) + margin
        return max(base_w, int(used))

    def _place_hint(
        self, inputs, hint: str, accent: str, headline: str, headline_x: int, headline_top: int,
        head_size: int, small: int, width: int, margin: int, scale: float,
    ) -> None:
        """A sub-reason sits on the cue line. A speed or a percent stays under the word."""
        assert self.canvas is not None
        canvas = self.canvas
        if is_subreason(hint, getattr(inputs, "reason", "")):
            gap = max(10, int(14 * scale))
            head_font = self._ui_font(head_size)
            head_w = head_font.measure(headline)
            head_h = head_font.metrics("linespace")
            start = max(11, int(head_size * 0.46))
            room = width - margin - (headline_x + head_w + gap)

            def measure(size: int, text: str) -> int:
                return self._ui_font(size).measure(text)

            size = fit_subreason_size(measure, hint, max(0, room), start)
            reason_font = self._ui_font(size)
            left, top = subreason_origin(headline_x, headline_top, head_w, head_h, reason_font.metrics("linespace"), gap)
            canvas.coords(self._ids["hint"], left, top)
            canvas.itemconfigure(
                self._ids["hint"], text=hint, fill=accent, font=("Segoe UI", size, "bold"), anchor="nw",
            )
            return
        canvas.coords(self._ids["hint"], headline_x, headline_top + int(46 * scale))
        canvas.itemconfigure(self._ids["hint"], text=hint, fill=accent, font=("Segoe UI", small, "bold"), anchor="nw")

    def _pedal_bar(self, inputs, width: int, height: int, margin: int, pad: int, scale: float) -> None:
        """One horizontal pedal. Center is coast, brake fills left, throttle fills right."""
        assert self.canvas is not None
        canvas = self.canvas
        names = (
            "bar_bg", "bar", "guide", "guide_ghost", "guide_mark", "pedal_throttle", "pedal_center", "guide_bg",
            "tick_b50", "tick_b100", "tick_t30", "tick_t60", "tick_t100",
        )
        if not getattr(inputs, "show_pedal", False):
            for name in names:
                canvas.coords(self._ids[name], 0, 0, 0, 0)
            return
        top = height - margin - int(58 * scale)
        thick = max(22, int(30 * scale))
        left = pad
        right = width - margin
        mid = (left + right) / 2
        half = (right - left) / 2
        canvas.coords(self._ids["bar_bg"], left, top, right, top + thick)
        canvas.itemconfigure(self._ids["bar_bg"], fill=BAR)
        target_brake = min(1.0, max(0.0, float(getattr(inputs, "target_brake", 0.0))))
        target_throttle = min(1.0, max(0.0, float(getattr(inputs, "target_throttle", 0.0))))
        if target_brake >= target_throttle:
            mark_x = mid - half * target_brake
            zone_left, zone_right = mark_x, mid
        else:
            mark_x = mid + half * target_throttle
            zone_left, zone_right = mid, mark_x
        if zone_right - zone_left < 1:
            canvas.coords(self._ids["guide_bg"], 0, 0, 0, 0)
        else:
            canvas.coords(self._ids["guide_bg"], zone_left, top, zone_right, top + thick)
            canvas.itemconfigure(self._ids["guide_bg"], fill=ZONE)
        match = getattr(inputs, "pedal_match", "amber")
        bright = match == "good"
        live_brake = min(1.0, max(0.0, float(getattr(inputs, "live_brake", 0.0))))
        live_throttle = min(1.0, max(0.0, float(getattr(inputs, "live_throttle", 0.0))))
        brake_color = "#ff6d5c" if bright and live_brake >= live_throttle else ("#e08a3a" if match == "amber" and live_brake >= live_throttle else BRAKE)
        gas_color = "#8dffb4" if bright and live_throttle > live_brake else ("#e08a3a" if match == "amber" and live_throttle > live_brake else GREEN)
        inset = max(4, int(5 * scale))
        canvas.coords(self._ids["guide"], mid - half * live_brake, top + inset, mid, top + thick - inset)
        canvas.itemconfigure(self._ids["guide"], fill=brake_color, outline="")
        canvas.coords(self._ids["pedal_throttle"], mid, top + inset, mid + half * live_throttle, top + thick - inset)
        canvas.itemconfigure(self._ids["pedal_throttle"], fill=gas_color, outline="")
        canvas.coords(self._ids["pedal_center"], mid - 1, top, mid + 1, top + thick)
        canvas.itemconfigure(self._ids["pedal_center"], fill=MUTED)
        reach = int(14 * scale)
        width_px = max(5, int(6 * scale))
        canvas.coords(
            self._ids["guide_mark"],
            mark_x - width_px, top - reach, mark_x + width_px, top + thick + reach,
        )
        canvas.itemconfigure(self._ids["guide_mark"], fill="#ffffff")
        canvas.tag_raise(self._ids["guide_mark"])
        for name in ("guide_ghost", "bar", "tick_b50", "tick_b100", "tick_t30", "tick_t60", "tick_t100"):
            canvas.coords(self._ids[name], 0, 0, 0, 0)

    def _press(self, event) -> None:
        if not self.get_adjust() or self.win is None:
            return
        self._drag = (event.x_root - self.win.winfo_x(), event.y_root - self.win.winfo_y())

    def _motion(self, event) -> None:
        if self._drag is None or self.win is None or not self.get_adjust():
            return
        x = int(event.x_root - self._drag[0])
        y = int(event.y_root - self._drag[1])
        self.win.geometry(f"+{x}+{y}")

    def _release(self, _event) -> None:
        if self._drag is None or self.win is None:
            return
        self._drag = None
        if self.get_adjust():
            self.on_move(int(self.win.winfo_x()), int(self.win.winfo_y()))

    def _wheel(self, event) -> None:
        if not self.get_adjust():
            return
        if getattr(event, "num", None) == 5 or getattr(event, "delta", 0) < 0:
            step = -0.05
        else:
            step = 0.05
        self.on_scale(clamp_scale(self.get_settings().overlay_scale + step))


class GlobalHotkey:
    """F-key toggle. System-wide on Windows, otherwise while the coach is focused."""

    def __init__(self, root: tk.Misc, callback, hotkey_id: int = 1) -> None:
        self.root = root
        self.callback = callback
        self.hotkey_id = hotkey_id
        self.key = ""
        self._after: str | None = None
        self._registered = False
        self._hwnd: int | None = None

    def start(self, key: str) -> None:
        self.rebind(key)
        self._pump()

    def rebind(self, key: str) -> None:
        key = normalise_hotkey(key)
        if key == self.key:
            return
        self._release()
        self.key = key
        if not _register_hotkey(self):
            self.root.bind_all(f"<{key}>", self._from_tk, add="+")

    def stop(self) -> None:
        if self._after is not None:
            try:
                self.root.after_cancel(self._after)
            except tk.TclError:
                pass
            self._after = None
        self._release()

    def _from_tk(self, _event=None) -> None:
        self.callback()

    def _pump(self) -> None:
        if self._registered:
            _drain_hotkey(self.hotkey_id, self.callback)
        try:
            self._after = self.root.after(100, self._pump)
        except tk.TclError:
            self._after = None

    def _release(self) -> None:
        if self.key:
            try:
                self.root.unbind_all(f"<{self.key}>")
            except tk.TclError:
                pass
        if self._registered and self._hwnd:
            _unregister_hotkey(self._hwnd, self.hotkey_id)
        self._registered = False
        self._hwnd = None


def _window_handle(widget: tk.Misc) -> int:
    widget.update_idletasks()
    return int(widget.winfo_id())


def _root_hwnd(widget: tk.Misc) -> int:
    hwnd = _window_handle(widget)
    if os.name != "nt":
        return hwnd
    user32 = ctypes.windll.user32
    user32.GetAncestor.argtypes = [ctypes.c_void_p, ctypes.c_uint]
    user32.GetAncestor.restype = ctypes.c_void_p
    root = user32.GetAncestor(hwnd, 2)
    return int(root or hwnd)


def _primary_work(widget: tk.Misc) -> tuple[int, int, int, int]:
    """Work area of the primary monitor, in the same pixels Tk uses."""
    if os.name == "nt":
        try:
            from ctypes import wintypes

            class RECT(ctypes.Structure):
                _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long), ("right", ctypes.c_long), ("bottom", ctypes.c_long)]

            class MONITORINFO(ctypes.Structure):
                _fields_ = [("cbSize", ctypes.c_ulong), ("rcMonitor", RECT), ("rcWork", RECT), ("dwFlags", ctypes.c_ulong)]

            user32 = ctypes.windll.user32
            user32.MonitorFromPoint.argtypes = [wintypes.POINT, ctypes.c_uint]
            user32.MonitorFromPoint.restype = ctypes.c_void_p
            user32.GetMonitorInfoW.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
            user32.GetMonitorInfoW.restype = ctypes.c_bool
            monitor = user32.MonitorFromPoint(wintypes.POINT(0, 0), 1)
            info = MONITORINFO()
            info.cbSize = ctypes.sizeof(MONITORINFO)
            if monitor and user32.GetMonitorInfoW(monitor, ctypes.byref(info)):
                box = info.rcWork
                return int(box.left), int(box.top), int(box.right), int(box.bottom)
        except (OSError, AttributeError, tk.TclError, ValueError):
            pass
    return 0, 0, int(widget.winfo_screenwidth()), int(widget.winfo_screenheight())


def bottom_center(widget: tk.Misc, width: int, height: int) -> tuple[int, int]:
    left, _top, right, bottom = _primary_work(widget)
    x = left + max(0, (right - left - width) // 2)
    y = bottom - height - max(28, height // 6)
    return int(x), int(y)


def _dpi(widget: tk.Misc) -> int:
    if os.name != "nt":
        return 96
    try:
        ctypes.windll.user32.GetDpiForWindow.argtypes = [ctypes.c_void_p]
        ctypes.windll.user32.GetDpiForWindow.restype = ctypes.c_uint
        return int(ctypes.windll.user32.GetDpiForWindow(_root_hwnd(widget))) or 96
    except (OSError, AttributeError, tk.TclError, ValueError):
        return 96


def _hwnd_chain(widget: tk.Misc) -> list[int]:
    hwnd = _window_handle(widget)
    found = []
    if os.name != "nt":
        return [hwnd]
    user32 = ctypes.windll.user32
    user32.GetParent.argtypes = [ctypes.c_void_p]
    user32.GetParent.restype = ctypes.c_void_p
    current = hwnd
    while current and current not in found:
        found.append(int(current))
        parent = user32.GetParent(current)
        current = int(parent or 0)
    root = _root_hwnd(widget)
    if root and root not in found:
        found.append(root)
    return found


def _clip_to_card(widget: tk.Misc, margin: int, width: int, height: int) -> None:
    """Drop the color-key margin from the window so the game shows through even when layered color-key fails."""
    if os.name != "nt":
        return
    try:
        gdi = ctypes.windll.gdi32
        user32 = ctypes.windll.user32
        gdi.CreateRectRgn.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int]
        gdi.CreateRectRgn.restype = ctypes.c_void_p
        user32.SetWindowRgn.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_bool]
        user32.SetWindowRgn.restype = ctypes.c_int
        for hwnd in _hwnd_chain(widget):
            region = gdi.CreateRectRgn(int(margin), int(margin), int(width - margin), int(height - margin))
            if region:
                user32.SetWindowRgn(hwnd, region, True)
    except (OSError, AttributeError, tk.TclError, ValueError):
        return


def _apply_layered(widget: tk.Misc, opacity: float, click_through: bool) -> None:
    """Color-key the margins and keep the HUD opaque. Tk's -transparentcolor was not reaching the top-level HWND."""
    try:
        widget.attributes("-transparentcolor", KEY)
    except tk.TclError:
        pass
    if os.name != "nt":
        try:
            widget.attributes("-alpha", opacity)
        except tk.TclError:
            pass
        return
    try:
        hwnd = _root_hwnd(widget)
        user32 = ctypes.windll.user32
        get_long, set_long = _long_pair(user32)
        style = get_long(hwnd, -20)
        layered = 0x00080000
        transparent = 0x00000020
        tool = 0x00000080
        noactivate = 0x08000000
        style |= layered | tool | noactivate
        if click_through:
            style |= transparent
        else:
            style &= ~transparent
        set_long(hwnd, -20, style)
        # #010203 stored as COLORREF 0x00bbggrr.
        colorref = 0x00030201
        alpha = int(max(0, min(255, round(opacity * 255))))
        user32.SetLayeredWindowAttributes.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_ubyte, ctypes.c_ulong]
        user32.SetLayeredWindowAttributes.restype = ctypes.c_bool
        user32.SetLayeredWindowAttributes(hwnd, colorref, alpha, 0x1 | 0x2)
    except (OSError, AttributeError, tk.TclError, ValueError):
        return


def _raise_top(widget: tk.Misc) -> None:
    try:
        widget.attributes("-topmost", True)
    except tk.TclError:
        return
    if os.name != "nt":
        return
    try:
        hwnd = _root_hwnd(widget)
        user32 = ctypes.windll.user32
        user32.SetWindowPos.argtypes = [
            ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_uint,
        ]
        user32.SetWindowPos(hwnd, -1, 0, 0, 0, 0, 0x0002 | 0x0001 | 0x0010)
    except (OSError, AttributeError, tk.TclError, ValueError):
        return


def _long_pair(user32):
    if ctypes.sizeof(ctypes.c_void_p) == 8 and hasattr(user32, "GetWindowLongPtrW"):
        get_long = user32.GetWindowLongPtrW
        set_long = user32.SetWindowLongPtrW
        get_long.restype = ctypes.c_longlong
        get_long.argtypes = [ctypes.c_void_p, ctypes.c_int]
        set_long.restype = ctypes.c_longlong
        set_long.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_longlong]
        return get_long, set_long
    get_long = user32.GetWindowLongW
    set_long = user32.SetWindowLongW
    get_long.restype = ctypes.c_long
    get_long.argtypes = [ctypes.c_void_p, ctypes.c_int]
    set_long.restype = ctypes.c_long
    set_long.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_long]
    return get_long, set_long


def _vk(key: str) -> int | None:
    if key in {f"F{index}" for index in range(1, 13)}:
        return 0x70 + int(key[1:]) - 1
    return None


def _register_hotkey(hotkey: GlobalHotkey) -> bool:
    if os.name != "nt":
        return False
    vk = _vk(hotkey.key)
    if vk is None:
        return False
    try:
        hwnd = _window_handle(hotkey.root)
        user32 = ctypes.windll.user32
        if not user32.RegisterHotKey(hwnd, int(hotkey.hotkey_id), 0x4000, vk):
            return False
    except (OSError, AttributeError, tk.TclError, ValueError):
        return False
    hotkey._registered = True
    hotkey._hwnd = hwnd
    return True


def _unregister_hotkey(hwnd: int, hotkey_id: int = 1) -> None:
    try:
        ctypes.windll.user32.UnregisterHotKey(hwnd, int(hotkey_id))
    except (OSError, AttributeError):
        return


def _drain_hotkey(hotkey_id: int, callback) -> None:
    if os.name != "nt":
        return
    from ctypes import wintypes

    class _MSG(ctypes.Structure):
        _fields_ = [
            ("hwnd", wintypes.HWND),
            ("message", wintypes.UINT),
            ("wParam", wintypes.WPARAM),
            ("lParam", wintypes.LPARAM),
            ("time", wintypes.DWORD),
            ("pt", wintypes.POINT),
        ]

    user32 = ctypes.windll.user32
    msg = _MSG()
    other: list[tuple[int, int]] = []
    while user32.PeekMessageW(ctypes.byref(msg), None, 0x0312, 0x0312, 0x0001):
        if int(msg.wParam) == int(hotkey_id):
            callback()
        else:
            other.append((int(msg.wParam), int(msg.lParam)))
    if other:
        user32.PostMessageW.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_size_t, ctypes.c_ssize_t]
        for wparam, lparam in other:
            user32.PostMessageW(msg.hwnd, 0x0312, wparam, lparam)
