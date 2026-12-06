"""Background poll loop shared by the window and the text demo."""

from __future__ import annotations

import threading
import time
import traceback
from dataclasses import dataclass, field, replace

from .coach import CoachSession
from .maps import write_corner_svg
from .models import Cue, Settings, display_speed
from .log import log_line
from .overlay import OverlayInputs, cumulative_time, gather_overlay
from .replay import ReplayClock, beginner_samples, reference_demo_parts
from .store import Store
from .telemetry import FAILED_TO_INIT, LiveSource
from .trace import LapTrace, trace_from_samples


@dataclass
class Snapshot:
    status: str = "Waiting for Le Mans Ultimate"
    connected: bool = False
    speed_mps: float = 0.0
    gear: str = "-"
    rpm: float = 0.0
    throttle: float = 0.0
    brake: float = 0.0
    steer: float = 0.0
    track: str = ""
    car: str = ""
    lap: int = 0
    best: str = ""
    note: str = "Coaching starts on the first full lap."
    last_tip: str = "Tips show up here."
    summary_lines: list[str] = field(default_factory=list)
    map_ref: list[tuple[float, float]] = field(default_factory=list)
    map_cur: list[tuple[float, float]] = field(default_factory=list)
    map_title: str = ""
    coaching: bool = True
    muted: bool = False
    replay: bool = False
    summary_path: str = ""
    overlay: OverlayInputs = field(default_factory=OverlayInputs)
    line: object = None
    diagnostics: str = "Connecting to Le Mans Ultimate. The live loop retries every 2 seconds."
    voice_line: str = "Voice: starting"


def _gear_label(gear: int) -> str:
    if gear < 0:
        return "R"
    if gear == 0:
        return "N"
    return str(gear)


class Engine:
    def __init__(self, store: Store, settings: Settings, speaker) -> None:
        self.store = store
        self.settings = settings
        self.speaker = speaker
        self.session = CoachSession(settings=settings)
        self.source = LiveSource()
        self.snapshot = Snapshot(coaching=settings.coaching, muted=settings.muted)
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._replay: ReplayClock | None = None
        self._loaded_key = ""
        self._class_logged = ""
        self._saved_laps = -1
        self._last_status = ""
        self._last_diagnostics = ""
        self._cum_id: int | None = None
        self._cum: list[float] | None = None
        self._demo_total = 0
        self._demo_fed = 0
        self._demo_logged = 0.0
        self._loop_error = ""
        self._loop_error_at = 0.0
        self._last_sample = None
        from .record import SessionRecorder

        self.recorder = SessionRecorder(store.root)
        from .markers import WheelBinder

        self.wheel = WheelBinder()
        self.wheel.configure(settings.wheel_id, settings.wheel_name, settings.wheel_button)
        self.session_dir = store.sessions / time.strftime("%Y%m%d_%H%M%S")

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="lmu-coach", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        thread = self._thread
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join()
        # The poll thread has left the mapping before it is unmapped.
        self.source.close()
        self.recorder.close()
        from .racing_line import finish_open_line

        finish_open_line(getattr(self.session, "_racing_line", None))
        self._flush_summary()
        self.speaker.stop()

    def play_demo(self, kind: str = "reference", rate: float = 30.0) -> None:
        if kind == "beginner":
            self.play_samples(beginner_samples(), rate, reference=None)
            return
        reference, playback = reference_demo_parts()
        self.play_samples(playback, rate, reference=reference)

    def play_samples(self, samples, rate: float = 30.0, reference=None) -> None:
        """Start a demo on the same feed/speak path as a live lap.

        The first sample is copied onto the snapshot here, and "Demo started"
        is queued before the poll thread has to notice. A live telemetry read
        can be stuck; it must not be what makes the button look idle.
        """
        samples = list(samples)
        with self._lock:
            # The coaching toggle pauses live advice. Pressing Demo still speaks.
            self.session = CoachSession(settings=replace(self.settings, coaching=True))
            self._loaded_key = ""
            primed = self._prime_reference(reference)
            self._replay = ReplayClock(samples, rate)
            self._demo_total = len(samples)
            self._demo_fed = 0
            self._demo_logged = 0.0
            self.snapshot.replay = True
            self.snapshot.status = "Demo playing."
            self.snapshot.last_tip = "Demo started"
            self.snapshot.note = self.session.status_note
            if samples:
                self._copy_sample(samples[0])
        kind = "reference" if reference else "samples"
        self._log(
            f"demo started: {len(samples)} samples, rate {rate:g}, "
            f"reference {'yes' if primed else 'no'}, kind {kind}"
        )
        self.speaker.say("Demo started")
        if self._thread is None or not self._thread.is_alive():
            self.start()

    def _loop(self) -> None:
        self._log("live connection loop started")
        while not self._stop.is_set():
            started = time.perf_counter()
            try:
                self._tick()
            except Exception:
                tb = traceback.format_exc()
                now = time.monotonic()
                if tb != self._loop_error or now - self._loop_error_at >= 30.0:
                    self._loop_error = tb
                    self._loop_error_at = now
                    self._log("live connection loop failed:\n" + tb)
            elapsed = time.perf_counter() - started
            if self._stop.wait(max(0.0, 0.03 - elapsed)):
                break

    def _tick(self) -> None:
        with self._lock:
            coaching = self.settings.coaching
        sample = None
        status = ""
        connected = False
        playing_demo = False
        phrases: list[Cue] = []
        with self._lock:
            replay = self._replay
            session = self.session
        if replay is not None:
            playing_demo = True
            due = replay.poll_due()
            connected = True
            status = "Demo playing."
            flush = False
            with self._lock:
                if self._stop.is_set():
                    return
                # play_demo may have swapped the session while we were outside the lock.
                if self._replay is not replay or self.session is not session:
                    return
                for item in due:
                    phrases.extend(self.session.feed(item))
                sample = due[-1] if due else None
                self._note_demo_progress(due)
                if replay.finished:
                    self._replay = None
                    flush = True
                    self.snapshot.replay = False
            if flush:
                self._log(f"demo finished: {self._demo_fed}/{self._demo_total} samples")
                self._flush_summary()
        else:
            live = self.source.poll(self._stop)
            if self._stop.is_set():
                return
            connected = live.connected
            status = live.detail or FAILED_TO_INIT
            sample = live.sample
            with self._lock:
                if self._replay is not None or self.session is not session:
                    return
                if sample is not None and self.settings.coaching:
                    self._ensure_reference(sample.track, sample.car)
                    self._note_class(sample)
                    phrases = self.session.feed(sample)
                    self._store_cues(sample)
                    self._store_curve(sample)
                    self._record(sample)
        if coaching or playing_demo:
            self._speak(phrases, sample)
        elif phrases:
            for phrase in phrases:
                self._log(phrase.text)
        if status and status != self._last_status:
            self._last_status = status
            self._log(status)
        self._paint(sample, status, connected, phrases)
        for line in getattr(self.source, "consume_log_lines", lambda: [])():
            self._log(line)
        self._log_diagnostics()
        with self._lock:
            completed = self.session.laps_completed
        if completed != self._saved_laps:
            self._saved_laps = completed
            self._flush_summary()
        self._poll_wheel()

    def _prime_reference(self, reference) -> bool:
        if not reference:
            return False
        trace = trace_from_samples(list(reference))
        if trace is None:
            return False
        lap_time = max(0.1, reference[-1].t - reference[0].t)
        self.session.load_reference(trace, lap_time)
        return True

    def _copy_sample(self, sample) -> None:
        snap = self.snapshot
        snap.speed_mps = sample.speed_mps
        snap.gear = _gear_label(sample.gear)
        snap.rpm = sample.rpm
        snap.throttle = sample.throttle
        snap.brake = sample.brake
        snap.steer = sample.steering
        snap.track = sample.track
        snap.car = sample.car
        snap.lap = sample.lap_number

    def _note_demo_progress(self, due: list) -> None:
        if not due:
            return
        self._demo_fed += len(due)
        now = time.monotonic()
        if now - self._demo_logged < 0.5 and self._demo_fed < self._demo_total:
            return
        self._demo_logged = now
        sample = due[-1]
        self._log(
            f"demo samples: {self._demo_fed}/{self._demo_total} "
            f"speed={sample.speed_mps:.1f} dist={sample.lap_dist_m:.0f}"
        )

    def _speak(self, phrases: list[Cue], sample) -> None:
        if sample is not None and hasattr(self.speaker, "set_position"):
            self.speaker.set_position(sample.lap_dist_m, sample.track_length_m)
        if not phrases:
            return
        if not self.settings.muted:
            for phrase in phrases:
                self.speaker.say(phrase)
        for phrase in phrases:
            self._log(phrase.text)

    def _ensure_reference(self, track: str, car: str) -> None:
        """Load the saved lap for this track and car, and drop any other combo."""
        if not track or not car:
            return
        key = self.store.key(track, car)
        if key == self._loaded_key:
            return
        self._loaded_key = key
        switched = (self.session.track and self.session.track != track) or (self.session.car and self.session.car != car)
        if switched:
            self.session._switch_combo()
        self.session.track = track
        self.session.car = car
        # The brake card reads the safe-speed map, not the spoken reference.
        # Load it even when a best lap exists, and even when this lap is the first.
        saved_curve = self.store.get_curve(track, car)
        if saved_curve is not None:
            self.session._speed_curve = saved_curve
        saved_line = self.store.get_line(track, car)
        if saved_line is not None:
            self.session._racing_line = saved_line
        from .hud import cues_from_rows

        learned = cues_from_rows(self.store.get_cues(track, car))
        if learned:
            self.session._persistent_cues = learned
            self.session._hud_points = learned
        pro = self.store.get_pro(track, car) if self.settings.reference_mode == "pro" else None
        loaded = pro if pro is not None else self.store.get_best(track, car)
        if saved_curve is None and loaded is not None:
            # best_laps.json is the lap they already drove. Build the brake map
            # from it once, so the first start of this version is not blank.
            from .hud import CLASS_G, class_from_telemetry
            from .plan import curve_from_trace

            trace, lap_time = loaded
            seeded = curve_from_trace(trace, CLASS_G[class_from_telemetry("", car)[1]][1] * 9.81)
            if seeded is not None:
                seeded.best_time = lap_time
                saved_curve = seeded
                self.session._speed_curve = seeded
                if getattr(self.store, "_curves_readable", True):
                    self.store.save_curve(track, car, seeded)
        if loaded is None:
            if saved_curve is not None or learned:
                self.session.status_note = "Corners from the last session on this track."
            else:
                self.session.status_note = "New car or track. Learning the first laps."
            return
        trace, lap_time = loaded
        self.session.load_reference(trace, lap_time)
        if pro is not None:
            self.session.status_note = f"Pro reference {self.session.status_note}"
        elif self.settings.reference_mode == "pro":
            self.session.status_note = "No pro lap for this car. Using your best. " + self.session.status_note

    def _record(self, sample) -> None:
        self._last_sample = sample
        if not getattr(self.settings, "record_session", False) or sample is None:
            return
        hud = getattr(self.session, "_last_hud", None)
        mark = None
        if hud is not None:
            mark = float(getattr(hud, "target_throttle", 0.0)) - float(getattr(hud, "target_brake", 0.0))
        self.recorder.write_sample(
            sample,
            getattr(hud, "phase", ""),
            getattr(hud, "headline", ""),
            aggression=getattr(self.settings, "aggression", 0.85),
            mark=mark,
        )

    def mark_issue(self) -> None:
        with self._lock:
            sample = self._last_sample
            if getattr(self.settings, "record_session", False) and not self.recorder.active and sample is not None:
                self.recorder.open(sample.track, sample.car, aggression=getattr(self.settings, "aggression", 0.85))
            self.recorder.mark(sample, "issue")
            self.session._mark_until = time.monotonic() + 0.8
        where = "no sample yet" if sample is None else f"{sample.lap_dist_m:.0f} m"
        self._log(f"mark issue {where}")
        self._marker_beep()

    def _marker_beep(self) -> None:
        def play() -> None:
            try:
                import winsound

                winsound.Beep(988, 90)
            except Exception:
                return

        threading.Thread(target=play, name="lmu-mark-beep", daemon=True).start()

    def arm_wheel_capture(self) -> None:
        from .markers import poll_wheel_buttons

        self.wheel.arm(time.monotonic(), poll_wheel_buttons())

    def clear_wheel_button(self) -> None:
        self.wheel.configure("", "", -1)
        self.settings.wheel_id = ""
        self.settings.wheel_name = ""
        self.settings.wheel_button = -1
        self.store.save_settings(self.settings)

    def _poll_wheel(self) -> None:
        from .markers import poll_wheel_buttons

        try:
            downs = poll_wheel_buttons()
        except Exception:
            return
        status = self.wheel.note(downs, time.monotonic(), self.mark_issue)
        if status and self.wheel.button >= 0 and not self.wheel.capturing(time.monotonic()):
            self.settings.wheel_id = self.wheel.device_id
            self.settings.wheel_name = self.wheel.name
            self.settings.wheel_button = self.wheel.button
            self.store.save_settings(self.settings)
            self._log(f"wheel button bound {self.wheel.label()}")

    def set_recording(self, enabled: bool) -> None:
        self.settings.record_session = bool(enabled)
        if not enabled:
            self.recorder.close()
        self.store.save_settings(self.settings)

    def _store_curve(self, sample) -> None:
        """Keep the map on disk so the next session already knows these corners."""
        if not getattr(self.session, "_curve_dirty", False):
            return
        if sample is None or not sample.track or not sample.car:
            return
        now = time.monotonic()
        if now - getattr(self, "_curve_saved", 0.0) < 2.0:
            return
        self._curve_saved = now
        self.store.save_curve(sample.track, sample.car, getattr(self.session, "_speed_curve", None))
        self.session._curve_dirty = False
        if getattr(self.session, "_line_dirty", False):
            self.store.save_line(sample.track, sample.car, getattr(self.session, "_racing_line", None))
            self.session._line_dirty = False

    def _store_cues(self, sample) -> None:
        if not getattr(self.session, "_cues_dirty", False):
            return
        if not sample.track or not sample.car:
            return
        from .hud import cues_to_rows

        self.session._cues_dirty = False
        self.store.save_cues(sample.track, sample.car, cues_to_rows(self.session._persistent_cues))

    def use_reference(self, mode: str) -> None:
        self.settings.reference_mode = "pro" if mode == "pro" else "best"
        self._loaded_key = ""
        self.store.save_settings(self.settings)

    def import_reference_lap(self, path) -> str:
        from pathlib import Path

        from .reference_lap import import_reference_file

        hint = 0.0
        track = self.session.track
        car = self.session.car
        if self.session.builder.samples:
            hint = self.session.builder.samples[-1].track_length_m
            track = track or self.session.builder.samples[-1].track
            car = car or self.session.builder.samples[-1].car
        trace, lap_time = import_reference_file(Path(path), hint or None, track, car)
        self.store.save_pro(trace, lap_time)
        self.settings.reference_mode = "pro"
        self._loaded_key = ""
        self._ensure_reference(trace.track, trace.car)
        self.store.save_settings(self.settings)
        self._log(f"imported pro reference: {trace.track} / {trace.car} {lap_time:.1f}s")
        return f"Pro lap loaded: {trace.track} / {trace.car}"

    def export_best_lap(self, path) -> str:
        from pathlib import Path

        from .reference_lap import export_reference_csv

        loaded = self.store.get_best(self.session.track, self.session.car)
        if loaded is None and self.session.reference is not None and self.session.reference_time_s:
            loaded = (self.session.reference, self.session.reference_time_s)
        if loaded is None:
            raise ValueError("No best lap to export yet.")
        trace, lap_time = loaded
        Path(path).write_text(export_reference_csv(trace, lap_time), encoding="utf-8")
        self._log(f"exported best lap: {path}")
        return str(path)

    def _paint(self, sample, status: str, connected: bool, phrases: list[Cue]) -> None:
        with self._lock:
            summary = []
            for stat in self.session.top_corners(3):
                target = display_speed(stat.target_mps, self.settings.speed_unit) if stat.target_mps else 0
                summary.append(
                    f"{stat.name}  {stat.average_loss:.2f}s  {stat.last_phrase}  target {target} {self.settings.speed_unit}"
                )
            best = ""
            if self.session.best_time_s:
                from .models import format_lap_time

                best = format_lap_time(self.session.best_time_s)
            snap = self.snapshot
            snap.status = status
            snap.connected = connected
            snap.coaching = self.settings.coaching
            snap.muted = self.settings.muted
            snap.best = best
            snap.note = self.session.status_note
            snap.summary_lines = summary
            snap.map_ref = list(self.session.map_ref)
            snap.map_cur = list(self.session.map_cur)
            snap.map_title = self.session.map_title
            snap.summary_path = str(self.session_dir / "summary.txt")
            snap.diagnostics = self.source.diagnostic_text()
            snap.voice_line = self._voice_line()
            if phrases:
                snap.last_tip = phrases[-1].text
            elif self.session.last_tip == "" and snap.last_tip == "you went off track":
                snap.last_tip = ""
            if sample is None and self.settings.overlay_enabled:
                snap.overlay = OverlayInputs(last_tip=status or "Waiting for a driving sample")
            if sample is not None:
                snap.speed_mps = sample.speed_mps
                snap.gear = _gear_label(sample.gear)
                snap.rpm = sample.rpm
                snap.throttle = sample.throttle
                snap.brake = sample.brake
                snap.steer = sample.steering
                snap.track = sample.track
                snap.car = sample.car
                snap.lap = sample.lap_number
                snap.replay = self._replay is not None
                # Skipped while the overlay is off, so the 20 Hz loop stays as it was.
                if self.settings.overlay_enabled:
                    snap.overlay = gather_overlay(self.session, sample, self.settings, self._reference_cumtime())
                    snap.line = self._line_view(sample)

    def _paint_idle(self) -> None:
        with self._lock:
            self.snapshot.coaching = False
            self.snapshot.status = "Coaching is stopped. Telemetry is paused."

    def copy_snapshot(self) -> Snapshot:
        with self._lock:
            snap = self.snapshot
            return Snapshot(
                status=snap.status,
                connected=snap.connected,
                speed_mps=snap.speed_mps,
                gear=snap.gear,
                rpm=snap.rpm,
                throttle=snap.throttle,
                brake=snap.brake,
                steer=snap.steer,
                track=snap.track,
                car=snap.car,
                lap=snap.lap,
                best=snap.best,
                note=snap.note,
                last_tip=snap.last_tip,
                summary_lines=list(snap.summary_lines),
                map_ref=list(snap.map_ref),
                map_cur=list(snap.map_cur),
                map_title=snap.map_title,
                coaching=snap.coaching,
                muted=snap.muted,
                replay=snap.replay,
                summary_path=snap.summary_path,
                overlay=snap.overlay,
                line=snap.line,
                diagnostics=snap.diagnostics,
                voice_line=snap.voice_line,
            )

    def _voice_line(self) -> str:
        name = getattr(self.speaker, "backend_name", "log")
        error = getattr(self.speaker, "last_error", "")
        if error:
            return f"Voice: {name} — {error}"
        return f"Voice: {name}"

    def _log_diagnostics(self) -> None:
        text = self.snapshot.voice_line + "\n" + self.snapshot.diagnostics
        if text == self._last_diagnostics:
            return
        self._last_diagnostics = text
        self._log(text.replace("\n", " | "))

    def copy_overlay(self) -> OverlayInputs:
        """The overlay polls this on its own timer. It does not copy the map."""
        with self._lock:
            return self.snapshot.overlay

    def copy_line(self):
        """The look-ahead window polls this on its own timer."""
        with self._lock:
            return self.snapshot.line

    def _line_view(self, sample):
        from .hud import CLASS_G, class_from_telemetry
        from .racing_line import LineView, build_line_view

        budget = class_from_telemetry(getattr(sample, "vehicle_class", ""), sample.car)[1]
        decel_g, lat_g = CLASS_G[budget]
        latch = getattr(self.session, "_cue_latch", None)
        previous = getattr(self, "_line_nose", "")
        accel = None
        if latch is not None:
            prev_v = getattr(latch, "_speed", None)
            prev_t = getattr(latch, "_speed_t", None)
            if prev_v is not None and prev_t is not None and sample.t > prev_t + 1e-4:
                dt = min(0.25, sample.t - prev_t)
                if dt >= 0.02:
                    accel = (sample.speed_mps - prev_v) / dt / 9.81
        hud = getattr(self.session, "_last_hud", None)
        shown_word = None
        shown_signed = None
        if hud is not None:
            # The card for this frame. The nose paints this word and mark,
            # not a second pedal calculated beside it.
            shown_word = getattr(hud, "headline", "") or ""
            if shown_word in ("BRAKE", "LIFT"):
                shown_signed = -float(getattr(hud, "target_brake", 0.0) or 0.0)
            else:
                shown_signed = float(getattr(hud, "target_throttle", 0.0) or 0.0)
        view, nose = build_line_view(
            sample,
            getattr(self, "_line_prev", None),
            getattr(self.session, "_racing_line", None),
            getattr(self.session, "_speed_curve", None),
            float(getattr(self.settings, "aggression", 0.85)),
            lat_g,
            decel_g,
            previous,
            closed_dist=getattr(latch, "_closed_dist", None) if latch is not None else None,
            committed_m=getattr(latch, "_committed_m", None) if latch is not None else None,
            accel_g=accel,
            shown_word=shown_word,
            shown_signed=shown_signed,
            hold_apex=float(getattr(self, "_line_hold", -1.0) or -1.0),
            closed_apex=float(getattr(self, "_line_closed", -1.0) or -1.0),
        )
        self._line_nose = nose
        self._line_hold = float(getattr(view, "hold_apex", -1.0) or -1.0)
        self._line_closed = float(getattr(view, "closed_apex", -1.0) or -1.0)
        self._line_prev = sample
        return view if isinstance(view, LineView) else LineView()

    def _reference_cumtime(self) -> list[float] | None:
        ref = self.session.reference
        if not isinstance(ref, LapTrace):
            self._cum_id = None
            self._cum = None
            return None
        identity = id(ref)
        if identity != self._cum_id or self._cum is None:
            self._cum_id = identity
            self._cum = cumulative_time(ref)
        return self._cum

    def _note_class(self, sample) -> None:
        """Log the class the game reported. The name is only used when that field is empty."""
        from .hud import class_from_telemetry

        label, budget = class_from_telemetry(getattr(sample, "vehicle_class", ""), sample.car)
        if label == self._class_logged:
            return
        self._class_logged = label
        self._log(f"Car class {label}, braking budget {budget}.")

    def _log(self, text: str) -> None:
        log_line(text, self.store.root)

    def _flush_summary(self) -> None:
        with self._lock:
            self._flush_summary_locked()

    def _flush_summary_locked(self) -> None:
        if self.session.reference is not None and self.session.reference_time_s:
            self.store.save_best(self.session.reference, self.session.reference_time_s)
        curve = getattr(self.session, "_speed_curve", None)
        if curve is not None and self.session.track and self.session.car:
            self.store.save_curve(self.session.track, self.session.car, curve)
            self.session._curve_dirty = False
            self._curve_saved = time.monotonic()
        line = getattr(self.session, "_racing_line", None)
        if line is not None and self.session.track and self.session.car:
            self.store.save_line(self.session.track, self.session.car, line)
            self.session._line_dirty = False
        maps = {}
        if self.session.map_ref and self.session.map_cur:
            filename = (self.session.map_title or "corner").replace(" ", "_").lower() + ".svg"
            path = write_corner_svg(
                self.session_dir / filename,
                self.session.map_ref,
                self.session.map_cur,
                self.session.map_title or "Corner",
            )
            maps[self.session.map_title or "Corner"] = str(path)
        self.store.write_summary(self.session_dir, self.session.summary_dict(), maps)
        self.store.save_settings(self.settings)
