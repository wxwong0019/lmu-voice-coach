"""Always-on-top track overlay.

A separate borderless Tk window. It does not hook the game or touch DirectX.
On Windows it is click-through unless the driver is moving it. The picture
refreshes about 25 times a second and redraws only when the text or bars change.
"""

from __future__ import annotations

import ctypes
import os
import tkinter as tk

from .overlay import clamp_opacity, clamp_scale, frame_from_inputs, frame_signature, normalise_hotkey

BASE_W = 440
BASE_H = 152
TICK_MS = 40  # 25 Hz
KEY = "#010203"
PANEL = "#14181f"
TEXT = "#f4f1ea"
MUTED = "#b7c0c9"
AMBER = "#f0b429"
GREEN = "#7dcea0"
BRAKE = "#e07a5f"
BAR = "#2c333c"
AHEAD = "#7dcea0"
BEHIND = "#e07a5f"

_DELTA_COLOR = {"ahead": AHEAD, "behind": BEHIND, "even": TEXT, "none": MUTED}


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
        self._apply_chrome(force=True)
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
        _set_color_key(win)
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
        win.withdraw()

    def _create_items(self) -> None:
        assert self.canvas is not None
        canvas = self.canvas
        self._ids = {
            "panel": canvas.create_rectangle(0, 0, 10, 10, fill=PANEL, outline=""),
            "delta": canvas.create_text(0, 0, anchor="nw", fill=TEXT, text=""),
            "corner": canvas.create_text(0, 0, anchor="ne", fill=AMBER, text=""),
            "tip": canvas.create_text(0, 0, anchor="nw", fill=TEXT, text=""),
            "marker_bg": canvas.create_rectangle(0, 0, 10, 10, fill=BAR, outline=""),
            "marker": canvas.create_rectangle(0, 0, 10, 10, fill=AMBER, outline=""),
            "marker_label": canvas.create_text(0, 0, anchor="e", fill=MUTED, text=""),
            "thr_bg": canvas.create_rectangle(0, 0, 10, 10, fill=BAR, outline=""),
            "thr": canvas.create_rectangle(0, 0, 10, 10, fill=GREEN, outline=""),
            "thr_label": canvas.create_text(0, 0, anchor="w", fill=MUTED, text="throttle"),
            "brk_bg": canvas.create_rectangle(0, 0, 10, 10, fill=BAR, outline=""),
            "brk": canvas.create_rectangle(0, 0, 10, 10, fill=BRAKE, outline=""),
            "brk_label": canvas.create_text(0, 0, anchor="w", fill=MUTED, text="brake"),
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
        try:
            visible = bool(self.win.winfo_viewable())
        except tk.TclError:
            return
        if not visible:
            self._schedule()
            return
        self._ticks += 1
        self._apply_chrome(force=self._ticks % 50 == 0)
        settings = self.get_settings()
        scale = clamp_scale(settings.overlay_scale)
        frame = frame_from_inputs(self.get_inputs())
        sig = (frame_signature(frame), round(scale, 2), self._adjust)
        if sig != self._sig:
            self._sig = sig
            self._render(frame, scale)
        self._schedule()

    def _apply_chrome(self, force: bool = False) -> None:
        assert self.win is not None and self.canvas is not None
        opacity = clamp_opacity(self.get_settings().overlay_opacity)
        if force or opacity != self._opacity:
            self._opacity = opacity
            try:
                self.win.attributes("-alpha", opacity)
            except tk.TclError:
                pass
            _set_color_key(self.win)
        adjust = bool(self.get_adjust())
        if force or adjust != self._adjust:
            self._adjust = adjust
            self.canvas.configure(cursor="fleur" if adjust else "arrow")
            _set_click_through(self.win, enabled=not adjust)
            self._sig = None
        if force:
            _raise_top(self.win)

    def _render(self, frame, scale: float) -> None:
        assert self.canvas is not None and self.win is not None
        width, height = _size(scale)
        if (width, height) != self._box:
            self._box = (width, height)
            x, y = self.win.winfo_x(), self.win.winfo_y()
            self.win.geometry(f"{width}x{height}+{x}+{y}")
            self.canvas.configure(width=width, height=height)
        canvas = self.canvas
        s = scale
        pad = max(8, int(12 * s))
        title = max(9, int(12 * s))
        body = max(10, int(15 * s))
        small = max(8, int(9 * s))
        canvas.coords(self._ids["panel"], 0, 0, width, height)
        canvas.itemconfigure(
            self._ids["panel"],
            outline=AMBER if self._adjust else "",
            width=max(1, int(2 * s)) if self._adjust else 0,
        )
        canvas.coords(self._ids["delta"], pad, int(8 * s))
        canvas.itemconfigure(
            self._ids["delta"],
            text=frame.delta_text,
            fill=_DELTA_COLOR.get(frame.delta_kind, TEXT),
            font=("Segoe UI", title, "bold"),
        )
        corner = frame.corner_name
        if frame.target_speed_text:
            corner = f"{corner}   {frame.target_speed_text}".strip()
        canvas.coords(self._ids["corner"], width - pad, int(8 * s))
        canvas.itemconfigure(self._ids["corner"], text=corner, font=("Segoe UI", title, "bold"))
        canvas.coords(self._ids["tip"], pad, int(34 * s))
        canvas.itemconfigure(
            self._ids["tip"],
            text=frame.tip or "Waiting for a tip",
            fill=TEXT if frame.tip else MUTED,
            font=("Segoe UI", body, "bold"),
            width=width - pad * 2,
        )
        bar_y = int(78 * s)
        bar_h = max(8, int(12 * s))
        bar_x = pad
        bar_w = width - pad * 2
        canvas.coords(self._ids["marker_bg"], bar_x, bar_y, bar_x + bar_w, bar_y + bar_h)
        canvas.coords(
            self._ids["marker"],
            bar_x,
            bar_y,
            bar_x + bar_w * frame.marker_fill,
            bar_y + bar_h,
        )
        canvas.coords(self._ids["marker_label"], bar_x + bar_w - 4, bar_y - int(2 * s))
        canvas.itemconfigure(self._ids["marker_label"], text=frame.marker_label, font=("Segoe UI", small))
        pedal_y = int(112 * s)
        pedal_h = max(6, int(8 * s))
        gap = int(10 * s)
        half = (bar_w - gap) / 2
        self._pedal("thr", bar_x, pedal_y, half, pedal_h, frame.throttle, "throttle", small)
        self._pedal("brk", bar_x + half + gap, pedal_y, half, pedal_h, frame.brake, "brake", small)
        canvas.coords(self._ids["move"], width - pad, height - int(4 * s))
        canvas.itemconfigure(
            self._ids["move"],
            text="drag · scroll" if self._adjust else "",
            font=("Segoe UI", small),
        )

    def _pedal(self, prefix: str, x: float, y: float, width: float, height: float, fraction: float, label: str, font: int) -> None:
        assert self.canvas is not None
        self.canvas.coords(self._ids[f"{prefix}_bg"], x, y, x + width, y + height)
        self.canvas.coords(self._ids[prefix], x, y, x + width * fraction, y + height)
        self.canvas.coords(self._ids[f"{prefix}_label"], x, y + height + int(2 * max(font / 9, 1)))
        self.canvas.itemconfigure(self._ids[f"{prefix}_label"], text=label, font=("Segoe UI", font))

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

    def __init__(self, root: tk.Misc, callback) -> None:
        self.root = root
        self.callback = callback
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
            _drain_hotkey(self.callback)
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
            _unregister_hotkey(self._hwnd)
        self._registered = False
        self._hwnd = None


def _set_color_key(widget: tk.Misc) -> None:
    try:
        widget.attributes("-transparentcolor", KEY)
    except tk.TclError:
        return


def _window_handle(widget: tk.Misc) -> int:
    widget.update_idletasks()
    return int(widget.winfo_id())


def _set_click_through(widget: tk.Misc, enabled: bool) -> None:
    if os.name != "nt":
        return
    try:
        hwnd = _window_handle(widget)
        user32 = ctypes.windll.user32
        get_long, set_long = _long_pair(user32)
        style = get_long(hwnd, -20)
        layered = 0x00080000
        transparent = 0x00000020
        tool = 0x00000080
        noactivate = 0x08000000
        style |= layered | tool | noactivate
        if enabled:
            style |= transparent
        else:
            style &= ~transparent
        set_long(hwnd, -20, style)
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
        hwnd = _window_handle(widget)
        user32 = ctypes.windll.user32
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
        if not user32.RegisterHotKey(hwnd, 1, 0x4000, vk):
            return False
    except (OSError, AttributeError, tk.TclError, ValueError):
        return False
    hotkey._registered = True
    hotkey._hwnd = hwnd
    return True


def _unregister_hotkey(hwnd: int) -> None:
    try:
        ctypes.windll.user32.UnregisterHotKey(hwnd, 1)
    except (OSError, AttributeError):
        return


def _drain_hotkey(callback) -> None:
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
    while user32.PeekMessageW(ctypes.byref(msg), None, 0x0312, 0x0312, 0x0001):
        callback()
