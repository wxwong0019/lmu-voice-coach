"""Offline speech. Windows speaks through SAPI. Everywhere else, log lines.

The queue keeps a lap callout and a corner tip together. A corner tip is
dropped only once that corner's brake point is behind the car.

Windows tries comtypes, then pywin32, then PowerShell System.Speech. A failed
backend is written to coach.log. It is not replaced by silence.
"""

from __future__ import annotations

import sys
import threading

from .log import log_line
from .models import Cue
from .store import default_data_dir
from .voice_backends import TEST_PHRASE, comtypes_cache_dir, open_speech_backend


_PRIORITY = {"call": -1, "beep": -1, "lap": 0, "warning": 1, "corner": 2, "other": 3}


def as_cue(text: Cue | str) -> Cue:
    if isinstance(text, Cue):
        return text
    return Cue(str(text))


def corner_has_passed(cue: Cue, car_dist_m: float) -> bool:
    """True when a corner tip was queued for a brake point the car is past."""
    if cue.kind != "corner" or cue.corner_dist_m is None:
        return False
    length = cue.track_length_m
    if length <= 100:
        return False
    to_corner = (cue.corner_dist_m - cue.queued_dist_m) % length
    # Queued after the brake point already went by: the forward distance is
    # most of a lap, well outside the approach window.
    if to_corner > 280.0 and to_corner > length * 0.5:
        return True
    moved = (car_dist_m - cue.queued_dist_m) % length
    return moved > to_corner + 12.0


class SpeechQueue:
    """Small priority queue shared by the Windows voice and the tests."""

    def __init__(self) -> None:
        self._items: list[tuple[int, int, Cue]] = []
        self._seq = 0
        self._dist = 0.0
        self._length = 0.0
        self._positioned = False
        self._closed = False
        self._cv = threading.Condition()

    @property
    def closed(self) -> bool:
        return self._closed

    def set_position(self, dist_m: float, length_m: float) -> None:
        with self._cv:
            self._dist = dist_m
            self._length = length_m
            self._positioned = True
            self._drop_stale()
            self._cv.notify_all()

    def push(self, text: Cue | str) -> None:
        cue = as_cue(text)
        if not cue.text:
            return
        with self._cv:
            if self._closed:
                return
            self._drop_stale()
            # A tip queued after its brake point, or already passed at the live position.
            if corner_has_passed(cue, cue.queued_dist_m):
                return
            if self._positioned and corner_has_passed(cue, self._dist):
                return
            self._items = [
                row
                for row in self._items
                if not (
                    cue.kind == "corner"
                    and row[2].kind == "corner"
                    and row[2].corner_index is not None
                    and row[2].corner_index == cue.corner_index
                )
            ]
            if cue.kind == "call":
                self._items = [row for row in self._items if row[2].kind not in ("other", "corner")]
            self._seq += 1
            priority = _PRIORITY.get(cue.kind, 3)
            self._items.append((priority, self._seq, cue))
            # Keep the queue short without throwing away a corner that is still ahead
            # or a lap callout. Extra low-priority "other" lines go first.
            if len(self._items) > 6:
                others = [row for row in self._items if row[2].kind == "other"]
                if others:
                    drop = min(others, key=lambda row: row[1])
                    self._items.remove(drop)
            self._cv.notify_all()

    def pending(self) -> list[Cue]:
        with self._cv:
            self._drop_stale()
            rows = sorted(self._items, key=lambda row: (row[0], row[1]))
            return [row[2] for row in rows]

    def pop(self) -> Cue | None:
        """Next line to speak, or None when the queue has been closed."""
        with self._cv:
            while True:
                self._drop_stale()
                if self._items:
                    self._items.sort(key=lambda row: (row[0], row[1]))
                    return self._items.pop(0)[2]
                if self._closed:
                    return None
                self._cv.wait(0.5)

    def close(self) -> None:
        with self._cv:
            self._closed = True
            self._items.clear()
            self._cv.notify_all()

    def _drop_stale(self) -> None:
        if not self._positioned:
            return
        dist = self._dist
        self._items = [row for row in self._items if not corner_has_passed(row[2], dist)]


class LogSpeaker:
    """Keeps the lines that would have been spoken. Used off Windows and in tests."""

    backend_name = "log"
    last_error = ""

    def __init__(self) -> None:
        self.lines: list[str] = []
        self.volume = 0.9
        self.rate = 170
        self.voice_id = ""
        self.voices = [("", "Default")]
        self.queue = SpeechQueue()

    def test(self) -> str:
        self.say("Voice check. LMU Voice Coach.")
        line = "speech backend: log"
        log_line(line)
        return line

    def say(self, text: Cue | str) -> None:
        cue = as_cue(text)
        if not cue.text:
            return
        if cue.kind == "beep":
            self.lines.append("beep")
            return
        # The log has no audio delay, so the line is spoken as it is queued.
        # The queue is still updated so tests can see what Windows would hold.
        self.queue.push(cue)
        if any(item.text == cue.text and item.kind == cue.kind for item in self.queue.pending()):
            self.lines.append(cue.text)

    def set_position(self, dist_m: float, length_m: float) -> None:
        self.queue.set_position(dist_m, length_m)

    def set_volume(self, volume: float) -> None:
        self.volume = volume

    def set_rate(self, rate: int) -> None:
        self.rate = rate

    def set_voice(self, voice_id: str) -> None:
        self.voice_id = voice_id

    def stop(self) -> None:
        self.queue.close()


class SapiSpeaker:
    """Windows SAPI voice on a background thread so the 20 Hz poll never waits."""

    def __init__(self) -> None:
        self.volume = 0.9
        self.rate = 170
        self.voice_id = ""
        self.voices: list[tuple[str, str]] = [("", "Default")]
        self.queue = SpeechQueue()
        self.backend_name = "none"
        self.last_error = ""
        self._backend = None
        self._ready = threading.Event()
        self._sync_event: threading.Event | None = None
        self._sync_phrase = ""
        self._sync_line = ""
        self._thread = threading.Thread(target=self._run, name="lmu-voice", daemon=True)
        self._thread.start()
        self._ready.wait(timeout=15.0)
        if not self._ready.is_set() and not self.last_error:
            self.last_error = "speech init has not finished"
            log_line(self.last_error)

    def say(self, text: Cue | str) -> None:
        cue = as_cue(text)
        if cue.kind == "beep":
            def _chirp() -> None:
                try:
                    import winsound

                    winsound.Beep(880, 60)
                except Exception:
                    log_line("beep")

            threading.Thread(target=_chirp, name="lmu-beep", daemon=True).start()
            return
        self.queue.push(cue)

    def test(self) -> str:
        """Speak one line on the speech thread and wait until Speak returns."""
        if self._backend is None:
            line = f"speech backend: none ({self.last_error or 'not ready'})"
            log_line(line)
            return line
        event = threading.Event()
        self._sync_line = ""
        self._sync_phrase = TEST_PHRASE
        self._sync_event = event
        self.say(TEST_PHRASE)
        if not event.wait(20):
            line = "speech speak failed: timed out waiting for Speak to return"
            log_line(line)
            self._sync_event = None
            return line
        return self._sync_line or f"speech backend: {self.backend_name}"

    def set_position(self, dist_m: float, length_m: float) -> None:
        self.queue.set_position(dist_m, length_m)

    def set_volume(self, volume: float) -> None:
        self.volume = max(0.0, min(1.0, volume))

    def set_rate(self, rate: int) -> None:
        self.rate = int(rate)

    def set_voice(self, voice_id: str) -> None:
        self.voice_id = voice_id

    def stop(self) -> None:
        self.queue.close()

    def _run(self) -> None:
        cache = comtypes_cache_dir(default_data_dir())
        try:
            self._backend = open_speech_backend(cache, log_line)
            self.backend_name = self._backend.name
            self.voices = self._backend.voices() or [("", "Default")]
            self.last_error = ""
        except Exception as exc:
            self._backend = None
            self.backend_name = "none"
            self.last_error = str(exc)
            self.voices = [("", "Default")]
            log_line(f"speech init failed: {exc}")
        self._ready.set()
        if self._backend is None:
            return
        while True:
            cue = self.queue.pop()
            if cue is None:
                break
            self._speak(cue.text)

    def _speak(self, text: str) -> None:
        if self._backend is None:
            log_line(f"speech speak failed: no backend ({self.last_error})")
            self._finish_sync(text, f"speech backend: none ({self.last_error})")
            return
        try:
            result = self._backend.speak(text, self.rate, self.volume, self.voice_id)
            self.last_error = ""
            line = (
                f"Speak returned {result.hresult} rate={result.rate} volume={result.volume} "
                f"output={result.output} spoke {result.chars} chars in {result.elapsed_ms} ms"
            )
            log_line(line)
            self._finish_sync(text, f"speech backend: {self.backend_name}; {line}")
        except Exception as exc:
            self.last_error = str(exc)
            log_line(f"speech speak failed ({self.backend_name}): {exc}")
            self._try_later_backends(text)
            if self.last_error:
                self._finish_sync(text, f"speech speak failed ({self.backend_name}): {self.last_error}")
            else:
                result = getattr(self._backend, "last_result", None)
                if result is not None:
                    line = (
                        f"Speak returned {result.hresult} rate={result.rate} volume={result.volume} "
                        f"output={result.output} spoke {result.chars} chars in {result.elapsed_ms} ms"
                    )
                    log_line(line)
                    self._finish_sync(text, f"speech backend: {self.backend_name}; {line}")
                else:
                    self._finish_sync(text, f"speech backend: {self.backend_name}")

    def _finish_sync(self, text: str, line: str) -> None:
        if self._sync_event is not None and text == self._sync_phrase:
            self._sync_line = line
            self._sync_event.set()
            self._sync_event = None

    def _try_later_backends(self, text: str) -> None:
        from .voice_backends import BACKEND_ORDER, BUILDERS

        if self.backend_name not in BACKEND_ORDER:
            return
        start = BACKEND_ORDER.index(self.backend_name) + 1
        cache = comtypes_cache_dir(default_data_dir())
        for name in BACKEND_ORDER[start:]:
            try:
                voice = BUILDERS[name](cache)
                voice.speak(text, self.rate, self.volume, self.voice_id)
            except Exception as exc:
                log_line(f"{name} failed: {exc}")
                continue
            self._backend = voice
            self.backend_name = name
            self.voices = voice.voices() or self.voices
            self.last_error = ""
            log_line(f"speech backend: {name}")
            return


def make_speaker():
    if sys.platform == "win32":
        return SapiSpeaker()
    return LogSpeaker()


def run_voice_check() -> int:
    """Speak one line synchronously and print which backend worked.

    Exit 1 when every backend fails, or when Speak returns without a real
    duration (the smoke test requires more than 300 ms).
    """
    cache = comtypes_cache_dir(default_data_dir())
    try:
        voice = open_speech_backend(cache, log_line, speak_check=TEST_PHRASE)
    except Exception as exc:
        line = f"speech backend: none ({exc})"
        log_line(line)
        print(line)
        return 1
    result = voice.last_result
    print(f"speech backend: {voice.name}")
    if result is None:
        print("Speak returned none")
        voice.close()
        return 1
    line = f"spoke {result.chars} chars in {result.elapsed_ms} ms"
    print(f"Speak returned {result.hresult}")
    print(line)
    log_line(line)
    voice.close()
    return 0 if result.elapsed_ms > 300 else 1
