"""Offline speech. Windows uses SAPI through pyttsx3. Everywhere else, log lines.

The queue keeps a lap callout and a corner tip together. A corner tip is
dropped only once that corner's brake point is behind the car.
"""

from __future__ import annotations

import sys
import threading

from .models import Cue


_PRIORITY = {"lap": 0, "warning": 1, "corner": 2, "other": 3}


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

    def __init__(self) -> None:
        self.lines: list[str] = []
        self.volume = 0.9
        self.rate = 170
        self.voice_id = ""
        self.voices = [("", "Default")]
        self.queue = SpeechQueue()

    def say(self, text: Cue | str) -> None:
        cue = as_cue(text)
        if not cue.text:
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
        self.voices: list[tuple[str, str]] = []
        self.queue = SpeechQueue()
        self._ready = threading.Event()
        self._error = ""
        self._thread = threading.Thread(target=self._run, name="lmu-voice", daemon=True)
        self._thread.start()
        self._ready.wait(timeout=8.0)
        if self._error:
            raise RuntimeError(self._error)

    def say(self, text: Cue | str) -> None:
        self.queue.push(text)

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
        try:
            import pyttsx3

            engine = pyttsx3.init()
            found = []
            for voice in engine.getProperty("voices") or []:
                found.append((getattr(voice, "id", ""), getattr(voice, "name", "Voice")))
            self.voices = found or [("", "Default")]
        except Exception as exc:  # pragma: no cover - depends on the Windows SAPI install
            self._error = str(exc)
            self.voices = [("", "Default")]
            self._ready.set()
            return
        self._ready.set()
        while True:
            cue = self.queue.pop()
            if cue is None:
                break
            try:
                engine.setProperty("volume", self.volume)
                engine.setProperty("rate", self.rate)
                if self.voice_id:
                    engine.setProperty("voice", self.voice_id)
                engine.say(cue.text)
                engine.runAndWait()
            except Exception:
                continue


def make_speaker():
    if sys.platform == "win32":
        try:
            return SapiSpeaker()
        except Exception:
            return LogSpeaker()
    return LogSpeaker()
