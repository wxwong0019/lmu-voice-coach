"""Small always-on window. Tk only, so the install stays light."""

from __future__ import annotations

import os
import time
import tkinter as tk
from tkinter import ttk

from .engine import Engine
from .hud import aggression_label, clamp_aggression
from .log import open_folder
from .maps import normalise
from .models import display_speed
from .overlay import HOTKEYS, clamp_opacity, clamp_position, clamp_scale, normalise_hotkey
from .markers import GlobalKeyWatcher
from .line_window import LineWindow
from .overlay_window import GlobalHotkey, OverlayWindow
from .speech import make_speaker
from .store import Store


BG = "#121418"
PANEL = "#1c2128"
TEXT = "#f2efe6"
MUTED = "#9aa3ad"
AMBER = "#f0b429"
GREEN = "#7dcea0"
BRAKE = "#e07a5f"
BAR_BG = "#2a3038"


class CoachApp:
    def __init__(self, engine: Engine) -> None:
        self.engine = engine
        self.root = tk.Tk()
        self.root.title("LMU Voice Coach")
        self.root.configure(bg=BG)
        self.root.geometry("500x1040")
        self.root.minsize(420, 760)
        self._hotkey_at = 0.0
        self._build()
        self.overlay_win = OverlayWindow(
            self.root,
            get_settings=lambda: self.engine.settings,
            get_inputs=self.engine.copy_overlay,
            get_adjust=lambda: bool(self.overlay_move.get()),
            on_move=self._overlay_moved,
            on_scale=self._overlay_scaled,
        )
        self.line_win = LineWindow(
            self.root,
            get_settings=lambda: self.engine.settings,
            get_frame=self.engine.copy_line,
            get_adjust=lambda: bool(self.overlay_move.get()),
            on_move=self._line_moved,
        )
        self.hotkey = GlobalHotkey(self.root, self._on_hotkey, 1)
        self.mark_hotkey = GlobalKeyWatcher(self._on_mark)
        self.root.protocol("WM_DELETE_WINDOW", self._close)
        self.mark_hotkey.start(self.engine.settings.mark_hotkey)
        self._ui_ready = True
        self.hotkey.start(self.engine.settings.overlay_hotkey)
        self._sync_overlay()
        self._tick()

    def _build(self) -> None:
        outer = tk.Frame(self.root, bg=BG, padx=14, pady=12)
        outer.pack(fill="both", expand=True)

        tk.Label(outer, text="LMU Voice Coach", bg=BG, fg=TEXT, font=("Segoe UI", 16, "bold")).pack(anchor="w")
        diag_box = tk.Frame(outer, bg=BG)
        diag_box.pack(fill="x", pady=(6, 8))
        tk.Label(diag_box, text="Diagnostics", bg=BG, fg=AMBER, font=("Segoe UI", 10, "bold")).pack(anchor="w")
        diag_row = tk.Frame(diag_box, bg=PANEL, highlightbackground=AMBER, highlightthickness=1)
        diag_row.pack(fill="x")
        scroll = tk.Scrollbar(diag_row)
        scroll.pack(side="right", fill="y")
        self.diag = tk.Text(
            diag_row, height=9, bg=PANEL, fg=TEXT, font=("Consolas", 8),
            wrap="word", relief="flat", highlightthickness=0, yscrollcommand=scroll.set,
        )
        self.diag.pack(side="left", fill="both", expand=True)
        scroll.configure(command=self.diag.yview)
        self.diag.insert(
            "1.0",
            "Connecting to Le Mans Ultimate…\n"
            "The live connection loop starts on launch and retries every 2 seconds.\n"
            "Each map attempt is listed here and in coach.log.",
        )
        self.diag.configure(state="disabled")
        self._diag_shown = ""
        self.status = tk.Label(outer, text="", bg=BG, fg=MUTED, font=("Segoe UI", 9), wraplength=460, justify="left")
        self.status.pack(anchor="w", pady=(2, 4))

        board = tk.Frame(outer, bg=PANEL, padx=12, pady=10)
        board.pack(fill="x")
        self.speed = tk.Label(board, text="0", bg=PANEL, fg=TEXT, font=("Segoe UI", 28, "bold"))
        self.speed.grid(row=0, column=0, sticky="w")
        self.unit = tk.Label(board, text="km/h", bg=PANEL, fg=MUTED, font=("Segoe UI", 10))
        self.unit.grid(row=0, column=1, sticky="sw", padx=(4, 16), pady=(0, 6))
        self.gear = tk.Label(board, text="-", bg=PANEL, fg=AMBER, font=("Segoe UI", 20, "bold"))
        self.gear.grid(row=0, column=2, sticky="w")
        self.rpm = tk.Label(board, text="", bg=PANEL, fg=MUTED, font=("Segoe UI", 10))
        self.rpm.grid(row=0, column=3, sticky="w", padx=(8, 0))
        self.bars = tk.Canvas(board, width=400, height=28, bg=PANEL, highlightthickness=0)
        self.bars.grid(row=1, column=0, columnspan=4, sticky="ew", pady=(8, 0))
        self.where = tk.Label(board, text="No car yet", bg=PANEL, fg=TEXT, font=("Segoe UI", 10))
        self.where.grid(row=2, column=0, columnspan=4, sticky="w", pady=(6, 0))

        buttons = tk.Frame(outer, bg=BG)
        buttons.pack(fill="x", pady=(10, 4))
        self.start_btn = tk.Button(buttons, text="Stop", command=self._toggle_run, bg=PANEL, fg=TEXT, relief="flat", padx=10)
        self.start_btn.pack(side="left")
        self.mute_btn = tk.Button(buttons, text="Mute", command=self._toggle_mute, bg=PANEL, fg=TEXT, relief="flat", padx=10)
        self.mute_btn.pack(side="left", padx=6)
        tk.Button(buttons, text="Demo", command=lambda: self.engine.play_demo("reference", 40), bg=PANEL, fg=TEXT, relief="flat", padx=10).pack(side="left")
        tk.Button(buttons, text="Beginner demo", command=lambda: self.engine.play_demo("beginner", 8), bg=PANEL, fg=TEXT, relief="flat", padx=8).pack(side="left", padx=6)
        tk.Button(buttons, text="Test voice", command=self._test_voice, bg=PANEL, fg=TEXT, relief="flat", padx=8).pack(side="left")
        tk.Button(buttons, text="Open log folder", command=self._open_log, bg=PANEL, fg=TEXT, relief="flat", padx=8).pack(side="left", padx=6)
        tk.Button(buttons, text="Open recordings folder", command=self._open_recordings, bg=PANEL, fg=TEXT, relief="flat", padx=8).pack(side="left")
        tk.Button(buttons, text="Import reference lap", command=self._import_lap, bg=PANEL, fg=TEXT, relief="flat", padx=8).pack(side="left", padx=6)
        tk.Button(buttons, text="Export my best", command=self._export_lap, bg=PANEL, fg=TEXT, relief="flat", padx=8).pack(side="left")

        opts = tk.Frame(outer, bg=BG)
        opts.pack(fill="x", pady=(4, 4))
        tk.Label(opts, text="Verbosity", bg=BG, fg=MUTED, font=("Segoe UI", 9)).grid(row=0, column=0, sticky="w")
        self.verbosity = tk.StringVar(value=self.engine.settings.verbosity)
        for column, value in enumerate(("quiet", "normal", "chatty"), start=1):
            tk.Radiobutton(
                opts, text=value, variable=self.verbosity, value=value, command=self._apply_settings,
                bg=BG, fg=TEXT, selectcolor=PANEL, activebackground=BG, activeforeground=TEXT,
            ).grid(row=0, column=column, sticky="w")

        tk.Label(opts, text="Reference", bg=BG, fg=MUTED, font=("Segoe UI", 9)).grid(row=2, column=0, sticky="w")
        self.reference_mode = tk.StringVar(value="pro" if self.engine.settings.reference_mode == "pro" else "best")
        tk.Radiobutton(
            opts, text="Pro", variable=self.reference_mode, value="pro", command=self._apply_reference,
            bg=BG, fg=TEXT, selectcolor=PANEL, activebackground=BG, activeforeground=TEXT,
        ).grid(row=2, column=1, sticky="w")
        tk.Radiobutton(
            opts, text="My best", variable=self.reference_mode, value="best", command=self._apply_reference,
            bg=BG, fg=TEXT, selectcolor=PANEL, activebackground=BG, activeforeground=TEXT,
        ).grid(row=2, column=2, sticky="w")

        tk.Label(opts, text="Speed unit", bg=BG, fg=MUTED, font=("Segoe UI", 9)).grid(row=1, column=0, sticky="w")
        self.unit_var = tk.StringVar(value=self.engine.settings.speed_unit)
        for column, value in enumerate(("km/h", "mph"), start=1):
            tk.Radiobutton(
                opts, text=value, variable=self.unit_var, value=value, command=self._apply_settings,
                bg=BG, fg=TEXT, selectcolor=PANEL, activebackground=BG, activeforeground=TEXT,
            ).grid(row=1, column=column, sticky="w")

        self.call_speed = tk.BooleanVar(value=self.engine.settings.call_target_speed)
        tk.Checkbutton(
            opts, text="Call target corner speed", variable=self.call_speed, command=self._apply_settings,
            bg=BG, fg=TEXT, selectcolor=PANEL, activebackground=BG, activeforeground=TEXT,
        ).grid(row=3, column=0, columnspan=4, sticky="w", pady=(2, 0))
        tk.Label(opts, text="Brake lead", bg=BG, fg=MUTED, font=("Segoe UI", 9)).grid(row=4, column=0, sticky="w")
        self.brake_lead = tk.Scale(
            opts, from_=2, to=12, orient="horizontal", bg=BG, fg=TEXT, highlightthickness=0,
            troughcolor=BAR_BG, command=lambda _v: self._apply_settings(), length=140, showvalue=False,
        )
        self.brake_lead.set(int(round(self.engine.settings.brake_lead_s * 10)))
        self.brake_lead.grid(row=4, column=1, columnspan=2, sticky="w")
        tk.Label(opts, text="Aggression", bg=BG, fg=MUTED, font=("Segoe UI", 9)).grid(row=5, column=0, sticky="w")
        self.aggression = tk.Scale(
            opts, from_=80, to=100, orient="horizontal", bg=BG, fg=TEXT, highlightthickness=0,
            troughcolor=BAR_BG, command=lambda _v: self._apply_settings(), length=140, showvalue=False,
        )
        self.aggression.set(int(round(clamp_aggression(self.engine.settings.aggression) * 100)))
        self.aggression.grid(row=5, column=1, sticky="w")
        self.aggression_label = tk.Label(
            opts, text=aggression_label(self.engine.settings.aggression), bg=BG, fg=TEXT, font=("Segoe UI", 9),
        )
        self.aggression_label.grid(row=5, column=2, columnspan=2, sticky="w")
        tk.Label(
            opts, text="Beginner 85%    Intermediate 92%    Limit 100%",
            bg=BG, fg=MUTED, font=("Segoe UI", 8),
        ).grid(row=6, column=0, columnspan=4, sticky="w")

        voice_row = tk.Frame(outer, bg=BG)
        voice_row.pack(fill="x", pady=(2, 2))
        tk.Label(voice_row, text="Voice", bg=BG, fg=MUTED, font=("Segoe UI", 9)).pack(side="left")
        self.voice = ttk.Combobox(voice_row, state="readonly", width=28)
        names = [name for _id, name in self.engine.speaker.voices] or ["Default"]
        self.voice["values"] = names
        if names:
            self.voice.current(0)
        self.voice.pack(side="left", padx=8)
        self.voice.bind("<<ComboboxSelected>>", lambda _e: self._apply_settings())

        scales = tk.Frame(outer, bg=BG)
        scales.pack(fill="x")
        tk.Label(scales, text="Rate", bg=BG, fg=MUTED, font=("Segoe UI", 9)).pack(side="left")
        self.rate = tk.Scale(scales, from_=120, to=210, orient="horizontal", bg=BG, fg=TEXT, highlightthickness=0, troughcolor=BAR_BG, command=lambda _v: self._apply_settings(), length=120)
        self.rate.set(self.engine.settings.rate)
        self.rate.pack(side="left")
        tk.Label(scales, text="Volume", bg=BG, fg=MUTED, font=("Segoe UI", 9)).pack(side="left", padx=(8, 0))
        self.volume = tk.Scale(scales, from_=0, to=100, orient="horizontal", bg=BG, fg=TEXT, highlightthickness=0, troughcolor=BAR_BG, command=lambda _v: self._apply_settings(), length=120)
        self.volume.set(int(self.engine.settings.volume * 100))
        self.volume.pack(side="left")

        glass = tk.Frame(outer, bg=BG)
        glass.pack(fill="x", pady=(6, 2))
        self.overlay_on = tk.BooleanVar(value=self.engine.settings.overlay_enabled)
        self.overlay_check = tk.Checkbutton(
            glass, text=f"Track overlay ({self.engine.settings.overlay_hotkey})",
            variable=self.overlay_on, command=self._apply_settings,
            bg=BG, fg=TEXT, selectcolor=PANEL, activebackground=BG, activeforeground=TEXT,
        )
        self.overlay_check.grid(row=0, column=0, columnspan=2, sticky="w")
        self.voice_calls = tk.BooleanVar(value=self.engine.settings.voice_calls)
        self.voice_beeps = tk.BooleanVar(value=self.engine.settings.voice_beeps)
        tk.Checkbutton(
            glass, text="Voice calls", variable=self.voice_calls, command=self._apply_settings,
            bg=BG, fg=TEXT, selectcolor=PANEL, activebackground=BG, activeforeground=TEXT,
        ).grid(row=4, column=0, sticky="w")
        tk.Checkbutton(
            glass, text="3-2-1 beeps", variable=self.voice_beeps, command=self._apply_settings,
            bg=BG, fg=TEXT, selectcolor=PANEL, activebackground=BG, activeforeground=TEXT,
        ).grid(row=4, column=1, sticky="w")
        self.record_on = tk.BooleanVar(value=bool(self.engine.settings.record_session))
        tk.Checkbutton(
            glass, text="Record session", variable=self.record_on, command=self._apply_settings,
            bg=BG, fg=TEXT, selectcolor=PANEL, activebackground=BG, activeforeground=TEXT,
        ).grid(row=5, column=0, sticky="w")
        tk.Label(glass, text="Mark issue", bg=BG, fg=MUTED, font=("Segoe UI", 9)).grid(row=5, column=1, sticky="e")
        self.mark_var = tk.StringVar(value=self.engine.settings.mark_hotkey)
        self.mark_box = ttk.Combobox(glass, textvariable=self.mark_var, values=HOTKEYS, width=5, state="readonly")
        self.mark_box.grid(row=5, column=2, sticky="w")
        self.mark_box.bind("<<ComboboxSelected>>", lambda _e: self._apply_settings())
        tk.Button(
            glass, text="Bind wheel button", command=self._bind_wheel, bg=PANEL, fg=TEXT, relief="flat", padx=8,
        ).grid(row=6, column=0, sticky="w", pady=(4, 0))
        self.wheel_label = tk.Label(glass, text=self.engine.wheel.label(), bg=BG, fg=TEXT, font=("Segoe UI", 9))
        self.wheel_label.grid(row=6, column=1, sticky="w", pady=(4, 0))
        tk.Button(
            glass, text="Clear", command=self._clear_wheel, bg=PANEL, fg=TEXT, relief="flat", padx=8,
        ).grid(row=6, column=2, sticky="w", pady=(4, 0))
        self.overlay_move = tk.BooleanVar(value=False)
        tk.Checkbutton(
            glass, text="Move overlay", variable=self.overlay_move, command=self._sync_overlay,
            bg=BG, fg=TEXT, selectcolor=PANEL, activebackground=BG, activeforeground=TEXT,
        ).grid(row=0, column=2, sticky="w", padx=(8, 0))
        tk.Label(glass, text="Key", bg=BG, fg=MUTED, font=("Segoe UI", 9)).grid(row=1, column=0, sticky="w")
        self.hotkey_var = tk.StringVar(value=self.engine.settings.overlay_hotkey)
        self.hotkey_box = ttk.Combobox(glass, textvariable=self.hotkey_var, values=HOTKEYS, width=5, state="readonly")
        self.hotkey_box.grid(row=1, column=1, sticky="w")
        self.hotkey_box.bind("<<ComboboxSelected>>", lambda _e: self._apply_settings())
        tk.Label(glass, text="Opacity", bg=BG, fg=MUTED, font=("Segoe UI", 9)).grid(row=2, column=0, sticky="w")
        self.overlay_opacity = tk.Scale(
            glass, from_=35, to=100, orient="horizontal", bg=BG, fg=TEXT, highlightthickness=0,
            troughcolor=BAR_BG, command=lambda _v: self._apply_settings(), length=140, showvalue=False,
        )
        self.overlay_opacity.set(int(self.engine.settings.overlay_opacity * 100))
        self.overlay_opacity.grid(row=2, column=1, columnspan=2, sticky="w")
        tk.Label(glass, text="Size", bg=BG, fg=MUTED, font=("Segoe UI", 9)).grid(row=3, column=0, sticky="w")
        self.overlay_size = tk.Scale(
            glass, from_=60, to=200, orient="horizontal", bg=BG, fg=TEXT, highlightthickness=0,
            troughcolor=BAR_BG, command=lambda _v: self._apply_settings(), length=140, showvalue=False,
        )
        self.overlay_size.set(int(self.engine.settings.overlay_scale * 100))
        self.overlay_size.grid(row=3, column=1, columnspan=2, sticky="w")

        self.tip = tk.Label(outer, text="", bg=BG, fg=AMBER, font=("Segoe UI", 12, "bold"), wraplength=420, justify="left")
        self.tip.pack(anchor="w", pady=(8, 2))
        self.note = tk.Label(outer, text="", bg=BG, fg=MUTED, font=("Segoe UI", 9))
        self.note.pack(anchor="w")

        lower = tk.Frame(outer, bg=BG)
        lower.pack(fill="both", expand=True, pady=(8, 0))
        self.summary = tk.Label(lower, text="", bg=BG, fg=TEXT, font=("Segoe UI", 9), justify="left", anchor="nw")
        self.summary.pack(side="left", anchor="n")
        self.map = tk.Canvas(lower, width=210, height=150, bg=PANEL, highlightthickness=0)
        self.map.pack(side="right", anchor="n")
        self.path_label = tk.Label(outer, text="", bg=BG, fg=MUTED, font=("Segoe UI", 8), wraplength=420, justify="left")
        self.path_label.pack(anchor="w", pady=(6, 0))

    def _apply_settings(self) -> None:
        if not getattr(self, "_ui_ready", False):
            return
        settings = self.engine.settings
        settings.verbosity = self.verbosity.get()
        settings.speed_unit = self.unit_var.get()
        settings.call_target_speed = bool(self.call_speed.get())
        settings.rate = int(self.rate.get())
        settings.volume = int(self.volume.get()) / 100.0
        settings.brake_lead_s = max(0.2, min(1.2, int(self.brake_lead.get()) / 10.0))
        settings.aggression = clamp_aggression(int(self.aggression.get()) / 100.0)
        self.aggression_label.configure(text=aggression_label(settings.aggression))
        settings.voice_calls = bool(self.voice_calls.get())
        settings.voice_beeps = bool(self.voice_beeps.get())
        settings.overlay_enabled = bool(self.overlay_on.get())
        settings.overlay_opacity = clamp_opacity(int(self.overlay_opacity.get()) / 100.0)
        settings.overlay_scale = clamp_scale(int(self.overlay_size.get()) / 100.0)
        settings.overlay_hotkey = normalise_hotkey(self.hotkey_var.get())
        self.overlay_check.configure(text=f"Track overlay ({settings.overlay_hotkey})")
        self.hotkey.rebind(settings.overlay_hotkey)
        settings.record_session = bool(self.record_on.get())
        settings.mark_hotkey = normalise_hotkey(self.mark_var.get() or "F9")
        self.engine.set_recording(settings.record_session)
        self.mark_hotkey.rebind(settings.mark_hotkey)
        self._sync_overlay()
        self.engine.speaker.set_rate(settings.rate)
        self.engine.speaker.set_volume(settings.volume)
        names = list(self.voice["values"])
        choice = self.voice.get()
        if choice in names:
            index = names.index(choice)
            if index < len(self.engine.speaker.voices):
                settings.voice_id = self.engine.speaker.voices[index][0]
                self.engine.speaker.set_voice(settings.voice_id)
        self.engine.store.save_settings(settings)

    def _sync_overlay(self) -> None:
        if not getattr(self, "_ui_ready", False):
            return
        shown = bool(self.engine.settings.overlay_enabled)
        self.overlay_win.set_visible(shown)
        self.line_win.set_visible(shown)

    def _on_hotkey(self) -> None:
        now = time.monotonic()
        if now - self._hotkey_at < 0.35:
            return
        self._hotkey_at = now
        self.overlay_on.set(not self.overlay_on.get())
        self._apply_settings()

    def _overlay_moved(self, x: int, y: int) -> None:
        settings = self.engine.settings
        settings.overlay_x = clamp_position(x, settings.overlay_x)
        settings.overlay_y = clamp_position(y, settings.overlay_y)
        self.engine.store.save_settings(settings)

    def _line_moved(self, x: int, y: int) -> None:
        settings = self.engine.settings
        settings.line_x = clamp_position(x, settings.line_x)
        settings.line_y = clamp_position(y, settings.line_y)
        settings.line_placed = True
        self.engine.store.save_settings(settings)

    def _overlay_scaled(self, scale: float) -> None:
        self.overlay_size.set(int(round(clamp_scale(scale) * 100)))

    def _apply_reference(self) -> None:
        self.engine.use_reference(self.reference_mode.get())

    def _import_lap(self) -> None:
        from tkinter import filedialog, messagebox

        path = filedialog.askopenfilename(
            parent=self.root,
            title="Import reference lap",
            filetypes=[("Lap CSV", "*.csv"), ("All files", "*.*")],
        )
        if not path:
            return
        try:
            note = self.engine.import_reference_lap(path)
        except Exception as exc:
            messagebox.showerror("Import reference lap", str(exc), parent=self.root)
            return
        self.reference_mode.set("pro")
        self.status.configure(text=note)

    def _export_lap(self) -> None:
        from tkinter import filedialog, messagebox

        path = filedialog.asksaveasfilename(
            parent=self.root,
            title="Export my best lap",
            defaultextension=".csv",
            filetypes=[("Lap CSV", "*.csv")],
        )
        if not path:
            return
        try:
            saved = self.engine.export_best_lap(path)
        except Exception as exc:
            messagebox.showerror("Export my best", str(exc), parent=self.root)
            return
        self.status.configure(text=f"Exported {saved}")

    def _test_voice(self) -> None:
        line = self.engine.speaker.test()
        self.status.configure(text=line)

    def _open_log(self) -> None:
        open_folder(self.engine.store.root)

    def _open_recordings(self) -> None:
        from .record import recordings_dir

        open_folder(recordings_dir(self.engine.store.root))

    def _on_mark(self) -> None:
        self.engine.mark_issue()
        try:
            self.status.configure(text="Marked an issue in the recording and the log")
        except tk.TclError:
            return

    def _bind_wheel(self) -> None:
        self.engine.arm_wheel_capture()
        self.wheel_label.configure(text="Press a wheel button…")
        self._watch_wheel()

    def _watch_wheel(self) -> None:
        if self.engine.wheel.capturing(time.monotonic()):
            self.root.after(200, self._watch_wheel)
            return
        self.wheel_label.configure(text=self.engine.wheel.label())

    def _clear_wheel(self) -> None:
        self.engine.clear_wheel_button()
        self.wheel_label.configure(text="No wheel button")

    def _show_diagnostics(self, text: str) -> None:
        if text == self._diag_shown:
            return
        self._diag_shown = text
        self.diag.configure(state="normal")
        self.diag.delete("1.0", "end")
        self.diag.insert("1.0", text)
        self.diag.configure(state="disabled")

    def _toggle_run(self) -> None:
        self.engine.settings.coaching = not self.engine.settings.coaching
        self.start_btn.configure(text="Start" if not self.engine.settings.coaching else "Stop")
        self.engine.store.save_settings(self.engine.settings)

    def _toggle_mute(self) -> None:
        self.engine.settings.muted = not self.engine.settings.muted
        self.mute_btn.configure(text="Unmute" if self.engine.settings.muted else "Mute")
        self.engine.store.save_settings(self.engine.settings)

    def _tick(self) -> None:
        snap = self.engine.copy_snapshot()
        unit = self.engine.settings.speed_unit
        self.status.configure(text=snap.status)
        self._show_diagnostics((snap.voice_line + "\n" + snap.diagnostics).strip())
        self.speed.configure(text=str(display_speed(snap.speed_mps, unit)))
        self.unit.configure(text=unit)
        self.gear.configure(text=snap.gear)
        self.rpm.configure(text=f"{snap.rpm:.0f} rpm" if snap.rpm else "")
        place = "  ".join(part for part in (snap.track, snap.car, f"Lap {snap.lap}" if snap.lap else "", f"Best {snap.best}" if snap.best else "") if part)
        self.where.configure(text=place or "No car yet")
        self.tip.configure(text=snap.last_tip)
        self.note.configure(text=snap.note)
        lines = snap.summary_lines or ["No compared laps yet."]
        self.summary.configure(text="This session\n" + "\n".join(lines))
        self.path_label.configure(text=snap.summary_path)
        self._draw_bars(snap.throttle, snap.brake)
        self._draw_map(snap.map_ref, snap.map_cur, snap.map_title)
        self.root.after(100, self._tick)

    def _draw_bars(self, throttle: float, brake: float) -> None:
        canvas = self.bars
        canvas.delete("all")
        width = 400
        canvas.create_rectangle(0, 4, width * 0.48, 14, fill=BAR_BG, outline="")
        canvas.create_rectangle(0, 4, width * 0.48 * max(0.0, min(1.0, throttle)), 14, fill=GREEN, outline="")
        canvas.create_text(4, 20, anchor="w", fill=MUTED, text="throttle", font=("Segoe UI", 8))
        left = width * 0.52
        canvas.create_rectangle(left, 4, width, 14, fill=BAR_BG, outline="")
        canvas.create_rectangle(left, 4, left + (width - left) * max(0.0, min(1.0, brake)), 14, fill=BRAKE, outline="")
        canvas.create_text(left + 4, 20, anchor="w", fill=MUTED, text="brake", font=("Segoe UI", 8))

    def _draw_map(self, ref, current, title: str) -> None:
        canvas = self.map
        canvas.delete("all")
        canvas.create_text(8, 8, anchor="nw", fill=MUTED, text=title or "Corner map", font=("Segoe UI", 8))
        ref_n, cur_n = normalise(ref, current, width=210, height=150, pad=18)
        if len(ref_n) < 2:
            canvas.create_text(105, 80, fill=MUTED, text="After a compared lap", font=("Segoe UI", 8))
            return

        def line(points, color, width):
            flat = [coord for point in points for coord in point]
            canvas.create_line(*flat, fill=color, width=width, smooth=True)

        line(ref_n, AMBER, 3)
        if len(cur_n) >= 2:
            line(cur_n, GREEN, 2)

    def _close(self) -> None:
        self.hotkey.stop()
        self.mark_hotkey.stop()
        self.overlay_win.close()
        self.line_win.close()
        self.engine.stop()
        self.root.destroy()

    def run(self) -> None:
        self.engine.start()
        self.root.mainloop()


def _dpi_aware() -> None:
    if os.name != "nt":
        return
    import ctypes

    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            return


def run_gui(store: Store | None = None, settings=None, auto_demo: str | None = None, replay_path=None) -> None:
    _dpi_aware()
    store = store or Store()
    settings = settings or store.load_settings()
    speaker = make_speaker()
    speaker.set_volume(settings.volume)
    speaker.set_rate(settings.rate)
    if settings.voice_id:
        speaker.set_voice(settings.voice_id)
    engine = Engine(store, settings, speaker)
    if replay_path is not None:
        from .replay import load_replay

        engine.play_samples(load_replay(replay_path), 30)
    elif auto_demo:
        engine.play_demo(auto_demo, 40 if auto_demo == "reference" else 8)
    CoachApp(engine).run()
