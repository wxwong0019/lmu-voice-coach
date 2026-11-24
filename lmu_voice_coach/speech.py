"""Offline speech. Windows uses SAPI through pyttsx3. Everywhere else, log lines."""

from __future__ import annotations

import queue
import sys
import threading


class LogSpeaker:
    """Keeps the lines that would have been spoken. Used off Windows and in tests."""

    def __init__(self) -> None:
        self.lines: list[str] = []
        self.volume = 0.9
        self.rate = 170
        self.voice_id = ""
        self.voices = [("", "Default")]

    def say(self, text: str) -> None:
        if text:
            self.lines.append(text)

    def set_volume(self, volume: float) -> None:
        self.volume = volume

    def set_rate(self, rate: int) -> None:
        self.rate = rate

    def set_voice(self, voice_id: str) -> None:
        self.voice_id = voice_id

    def stop(self) -> None:
        return None


class SapiSpeaker:
    """Windows SAPI voice on a background thread so the 20 Hz poll never waits."""

    def __init__(self) -> None:
        self.volume = 0.9
        self.rate = 170
        self.voice_id = ""
        self.voices: list[tuple[str, str]] = []
        self._queue: queue.Queue[str | None] = queue.Queue()
        self._ready = threading.Event()
        self._error = ""
        self._thread = threading.Thread(target=self._run, name="lmu-voice", daemon=True)
        self._thread.start()
        self._ready.wait(timeout=8.0)
        if self._error:
            raise RuntimeError(self._error)

    def say(self, text: str) -> None:
        if not text:
            return
        # Drop anything still waiting so a late tip never talks over the next corner.
        while not self._queue.empty():
            try:
                self._queue.get_nowait()
            except queue.Empty:
                break
        self._queue.put(text)

    def set_volume(self, volume: float) -> None:
        self.volume = max(0.0, min(1.0, volume))

    def set_rate(self, rate: int) -> None:
        self.rate = int(rate)

    def set_voice(self, voice_id: str) -> None:
        self.voice_id = voice_id

    def stop(self) -> None:
        self._queue.put(None)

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
            text = self._queue.get()
            if text is None:
                break
            try:
                engine.setProperty("volume", self.volume)
                engine.setProperty("rate", self.rate)
                if self.voice_id:
                    engine.setProperty("voice", self.voice_id)
                engine.say(text)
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
