"""Global Mark hotkey and a read-only wheel-button bind.

The keyboard watcher runs on its own thread with a message loop, so F9 still
arrives while Le Mans Ultimate is the foreground window. The wheel poll only
reads button state. It never captures or acquires the device.
"""

from __future__ import annotations

import os
import threading
import time


class GlobalKeyWatcher:
    """F-key listener that does not depend on the coach window having focus."""

    def __init__(self, callback) -> None:
        self.callback = callback
        self.key = "F9"
        self.mode = ""
        self.started = threading.Event()
        self._stop = threading.Event()
        self._rebind = threading.Event()
        self._thread: threading.Thread | None = None
        self._last = 0.0

    def start(self, key: str) -> None:
        self.key = key or "F9"
        if self._thread is None or not self._thread.is_alive():
            self._stop.clear()
            self._thread = threading.Thread(target=self._run, name="lmu-mark-hotkey", daemon=True)
            self._thread.start()
        else:
            self._rebind.set()
        self.started.wait(2.0)

    def rebind(self, key: str) -> None:
        self.key = key or "F9"
        self._rebind.set()

    def stop(self) -> None:
        self._stop.set()
        self._rebind.set()
        thread = self._thread
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(1.5)

    def _fire(self) -> None:
        now = time.monotonic()
        if now - self._last < 0.35:
            return
        self._last = now
        try:
            self.callback()
        except Exception:
            return

    def _run(self) -> None:
        if os.name != "nt":
            self.mode = "inactive"
            self.started.set()
            while not self._stop.is_set():
                self._stop.wait(0.2)
            return
        try:
            self._run_windows()
        except Exception:
            self.mode = "inactive"
            self.started.set()

    def _run_windows(self) -> None:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        hwnd = user32.CreateWindowExW(0, "STATIC", "LMUMarkHotkey", 0, 0, 0, 0, 0, ctypes.c_void_p(-3), 0, 0, None)
        registered = self._register(user32, hwnd)
        hook = None
        proc = None
        if registered:
            self.mode = "register"
        else:
            hook, proc = self._install_hook(user32)
            self.mode = "hook" if hook else "inactive"
        self.started.set()
        msg = wintypes.MSG()
        while not self._stop.is_set():
            if self._rebind.is_set():
                self._rebind.clear()
                if hwnd:
                    user32.UnregisterHotKey(hwnd, 1)
                registered = self._register(user32, hwnd)
                if not registered and hook is None:
                    hook, proc = self._install_hook(user32)
                self.mode = "register" if registered else ("hook" if hook else "inactive")
            while user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 1):
                if msg.message == 0x0312:
                    self._fire()
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
            self._stop.wait(0.015)
        if hwnd:
            user32.UnregisterHotKey(hwnd, 1)
            user32.DestroyWindow(hwnd)
        if hook:
            user32.UnhookWindowsHookEx(hook)
        self._hook_proc = proc

    def _vk(self) -> int | None:
        key = (self.key or "").upper()
        if len(key) == 2 and key[0] == "F" and key[1].isdigit():
            number = int(key[1])
            if 1 <= number <= 9:
                return 0x70 + number - 1
        if key.startswith("F") and key[1:].isdigit():
            number = int(key[1:])
            if 1 <= number <= 12:
                return 0x70 + number - 1
        return None

    def _register(self, user32, hwnd) -> bool:
        vk = self._vk()
        if vk is None or not hwnd:
            return False
        return bool(user32.RegisterHotKey(hwnd, 1, 0x4000, vk))

    def _install_hook(self, user32):
        import ctypes
        from ctypes import wintypes

        vk = self._vk()
        if vk is None:
            return None, None

        class HOOK(ctypes.Structure):
            _fields_ = [
                ("vkCode", wintypes.DWORD),
                ("scanCode", wintypes.DWORD),
                ("flags", wintypes.DWORD),
                ("time", wintypes.DWORD),
                ("dwExtraInfo", ctypes.c_size_t),
            ]

        prototype = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)

        def handle(code, wparam, lparam):
            if code >= 0 and wparam in (0x0100, 0x0104):
                info = ctypes.cast(lparam, ctypes.POINTER(HOOK)).contents
                if int(info.vkCode) == vk and not (int(info.flags) & 0x80):
                    self._fire()
            return user32.CallNextHookEx(None, code, wparam, lparam)

        callback = prototype(handle)
        self._hook_proc = callback
        module = ctypes.windll.kernel32.GetModuleHandleW(None)
        hook = user32.SetWindowsHookExW(13, callback, module, 0)
        return hook, callback


class WheelBinder:
    """Remember one wheel button and fire a marker when it is pressed."""

    def __init__(self) -> None:
        self.device_id = ""
        self.name = ""
        self.button = -1
        self._last = 0.0
        self._capture_until = 0.0
        self._baseline: set[tuple[str, int]] = set()

    def configure(self, device_id: str, name: str, button: int) -> None:
        self.device_id = device_id or ""
        self.name = name or ""
        try:
            self.button = int(button)
        except (TypeError, ValueError):
            self.button = -1

    def label(self) -> str:
        if self.button < 0:
            return "No wheel button"
        who = self.name or self.device_id or "Wheel"
        return f"{who} button {self.button + 1}"

    def arm(self, now: float, already: list[tuple[str, str, int]]) -> None:
        self._capture_until = now + 8.0
        self._baseline = {(dev, index) for dev, _name, index in already}

    def capturing(self, now: float) -> bool:
        return self._capture_until > now

    def note(self, downs: list[tuple[str, str, int]], now: float, on_mark) -> str | None:
        """Apply the latest button sample. Returns UI text while a bind is in progress."""
        if self._capture_until:
            if now > self._capture_until:
                self._capture_until = 0.0
                return self.label()
            for dev, name, index in downs:
                if (dev, index) in self._baseline:
                    continue
                self.device_id = dev
                self.name = name
                self.button = index
                self._capture_until = 0.0
                self._last = now
                return self.label()
            return "Press a wheel button…"
        if self.button < 0:
            return None
        hit = False
        for dev, name, index in downs:
            same_device = not self.device_id or dev == self.device_id or (self.name and name == self.name)
            if index == self.button and same_device:
                hit = True
                break
        if hit and now - self._last >= 0.45:
            self._last = now
            on_mark()
        return None


def poll_wheel_buttons() -> list[tuple[str, str, int]]:
    """Buttons currently held, as (device id, product name, index). Read-only."""
    if os.name != "nt":
        return []
    try:
        return _winmm_buttons()
    except Exception:
        return []


def _winmm_buttons() -> list[tuple[str, str, int]]:
    import ctypes
    from ctypes import wintypes

    winmm = ctypes.windll.winmm

    class JOYCAPS(ctypes.Structure):
        _fields_ = [
            ("wMid", ctypes.c_ushort),
            ("wPid", ctypes.c_ushort),
            ("szPname", ctypes.c_wchar * 32),
            ("wXmin", wintypes.UINT),
            ("wXmax", wintypes.UINT),
            ("wYmin", wintypes.UINT),
            ("wYmax", wintypes.UINT),
            ("wZmin", wintypes.UINT),
            ("wZmax", wintypes.UINT),
            ("wNumButtons", wintypes.UINT),
            ("wPeriodMin", wintypes.UINT),
            ("wPeriodMax", wintypes.UINT),
            ("wRmin", wintypes.UINT),
            ("wRmax", wintypes.UINT),
            ("wUmin", wintypes.UINT),
            ("wUmax", wintypes.UINT),
            ("wVmin", wintypes.UINT),
            ("wVmax", wintypes.UINT),
            ("wCaps", wintypes.UINT),
            ("wMaxAxes", wintypes.UINT),
            ("wNumAxes", wintypes.UINT),
            ("wMaxButtons", wintypes.UINT),
            ("szRegKey", ctypes.c_wchar * 32),
            ("szOEMVxD", ctypes.c_wchar * 260),
        ]

    class JOYINFOEX(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD),
            ("dwFlags", wintypes.DWORD),
            ("dwXpos", wintypes.DWORD),
            ("dwYpos", wintypes.DWORD),
            ("dwZpos", wintypes.DWORD),
            ("dwRpos", wintypes.DWORD),
            ("dwUpos", wintypes.DWORD),
            ("dwVpos", wintypes.DWORD),
            ("dwButtons", wintypes.DWORD),
            ("dwButtonNumber", wintypes.DWORD),
            ("dwPOV", wintypes.DWORD),
            ("dwReserved1", wintypes.DWORD),
            ("dwReserved2", wintypes.DWORD),
        ]

    found: list[tuple[str, str, int]] = []
    count = int(winmm.joyGetNumDevs())
    for device in range(max(0, count)):
        caps = JOYCAPS()
        if winmm.joyGetDevCapsW(device, ctypes.byref(caps), ctypes.sizeof(caps)) != 0:
            continue
        info = JOYINFOEX()
        info.dwSize = ctypes.sizeof(JOYINFOEX)
        info.dwFlags = 0x80
        if winmm.joyGetPosEx(device, ctypes.byref(info)) != 0:
            continue
        device_id = f"{int(caps.wMid):04x}:{int(caps.wPid):04x}"
        name = str(caps.szPname).strip() or f"Joystick {device + 1}"
        buttons = int(info.dwButtons)
        for index in range(32):
            if buttons & (1 << index):
                found.append((device_id, name, index))
    return found
