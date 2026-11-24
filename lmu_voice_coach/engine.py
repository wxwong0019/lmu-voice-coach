"""Background poll loop shared by the window and the text demo."""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field

from .coach import CoachSession
from .maps import write_corner_svg
from .models import Settings, display_speed
from .replay import ReplayClock, beginner_samples, demo_samples
from .store import Store
from .telemetry import FAILED_TO_INIT, LiveSource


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
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._replay: ReplayClock | None = None
        self._loaded_key = ""
        self._saved_laps = -1
        self._last_status = ""
        self.session_dir = store.sessions / time.strftime("%Y%m%d_%H%M%S")

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="lmu-coach", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0)
        self.source.close()
        self._flush_summary()
        self.speaker.stop()

    def play_demo(self, kind: str = "reference", rate: float = 30.0) -> None:
        samples = demo_samples() if kind == "reference" else beginner_samples()
        self.session = CoachSession(settings=self.settings)
        self._loaded_key = ""
        self._replay = ReplayClock(samples, rate)
        with self._lock:
            self.snapshot.replay = True
            self.snapshot.last_tip = "Playing a recorded demo."

    def _loop(self) -> None:
        while not self._stop.is_set():
            started = time.perf_counter()
            if not self.settings.coaching:
                self._paint_idle()
                time.sleep(0.1)
                continue
            sample = None
            status = ""
            connected = False
            phrases: list[str] = []
            if self._replay is not None:
                due = self._replay.poll_due()
                connected = True
                status = "Replay. No game needed."
                for item in due:
                    phrases.extend(self.session.feed(item))
                sample = due[-1] if due else None
                if self._replay.finished:
                    self._replay = None
                    self._flush_summary()
                    with self._lock:
                        self.snapshot.replay = False
            else:
                live = self.source.poll()
                connected = live.connected
                status = live.detail or FAILED_TO_INIT
                sample = live.sample
                if sample is not None:
                    self._ensure_reference(sample.track, sample.car)
                    if self.settings.coaching:
                        phrases = self.session.feed(sample)
            if phrases:
                if not self.settings.muted:
                    for phrase in phrases:
                        self.speaker.say(phrase)
                for phrase in phrases:
                    self._log(phrase)
            if status and status != self._last_status:
                self._last_status = status
                self._log(status)
            self._paint(sample, status, connected, phrases)
            if self.session.laps_completed != self._saved_laps:
                self._saved_laps = self.session.laps_completed
                self._flush_summary()
            elapsed = time.perf_counter() - started
            time.sleep(max(0.0, 0.05 - elapsed))

    def _ensure_reference(self, track: str, car: str) -> None:
        key = f"{track}|{car}"
        if not track or key == self._loaded_key:
            return
        self._loaded_key = key
        loaded = self.store.get_best(track, car)
        if loaded is None:
            return
        trace, lap_time = loaded
        if self.session.reference is None or (self.session.track == track and self.session.car == car):
            self.session.load_reference(trace, lap_time)

    def _paint(self, sample, status: str, connected: bool, phrases: list[str]) -> None:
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
        with self._lock:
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
            if phrases:
                snap.last_tip = phrases[-1]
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
            )

    def _log(self, text: str) -> None:
        try:
            path = self.store.root / "coach.log"
            with path.open("a", encoding="utf-8") as handle:
                handle.write(time.strftime("%H:%M:%S") + " " + text + "\n")
        except OSError:
            return

    def _flush_summary(self) -> None:
        if self.session.reference is not None and self.session.reference_time_s:
            self.store.save_best(self.session.reference, self.session.reference_time_s)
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
