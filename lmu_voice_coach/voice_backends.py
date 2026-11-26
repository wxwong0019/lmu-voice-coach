"""Windows SAPI with a fallback chain. Errors are returned, not hidden.

Order: comtypes SAPI.SpVoice, pywin32 SAPI.SpVoice, then PowerShell System.Speech.
comtypes writes its generated wrappers under %APPDATA%\\LMUVoiceCoach\\comtypes_cache
so a frozen exe is not stuck with a read-only extraction directory.
"""

from __future__ import annotations

import subprocess
import sys
import types
from pathlib import Path

# COINIT_APARTMENTTHREADED. SAPI wants the thread that creates SpVoice to be initialised.
_COINIT_APARTMENTTHREADED = 0x2
_RPC_E_CHANGED_MODE = 0x80010106
_SVSFLAGS_ASYNC = 1
# SPERR_NOT_FOUND / no audio endpoint. Signed and unsigned forms of 0x8004503A.
_AUDIO_DEVICE_HR = (-2147200966, 2147766330, 0x8004503A)


class OpenedVoice:
    def __init__(self, name: str, speak, voices, close=None) -> None:
        self.name = name
        self._speak = speak
        self._voices = voices
        self._close = close

    def speak(self, text: str, rate: int, volume: float, voice_id: str) -> None:
        self._speak(text, rate, volume, voice_id)

    def voices(self) -> list[tuple[str, str]]:
        return list(self._voices)

    def close(self) -> None:
        if self._close is not None:
            self._close()


def sapi_rate(rate: int) -> int:
    """Map the app's 120–210 rate onto SAPI's -10..10 scale. 200 is neutral."""
    return max(-10, min(10, int(round((int(rate) - 200) / 10))))


def sapi_volume(volume: float) -> int:
    return max(0, min(100, int(round(float(volume) * 100))))


def _contains(value, targets) -> bool:
    if value in targets:
        return True
    if isinstance(value, (tuple, list)):
        return any(_contains(item, targets) for item in value)
    return False


def audio_device_error(exc: BaseException) -> bool:
    """True when SAPI itself started but the machine has no playback device."""
    text = str(exc).lower()
    if "audio device" in text or "8004503a" in text:
        return True
    return _contains(getattr(exc, "args", ()), _AUDIO_DEVICE_HR)


def co_initialize() -> str:
    """Initialise COM on this thread. Safe to call off Windows (returns 'skipped')."""
    if sys.platform != "win32":
        return "skipped"
    import ctypes

    ole32 = ctypes.WinDLL("ole32", use_last_error=True)
    ole32.CoInitializeEx.argtypes = (ctypes.c_void_p, ctypes.c_uint)
    ole32.CoInitializeEx.restype = ctypes.c_long
    hr = int(ole32.CoInitializeEx(None, _COINIT_APARTMENTTHREADED) & 0xFFFFFFFF)
    if hr == 0:
        return "ok"
    if hr == 1:
        return "already"
    if hr == _RPC_E_CHANGED_MODE:
        return "changed-mode"
    return f"hresult 0x{hr:08X}"


def comtypes_cache_dir(root: Path) -> Path:
    cache = Path(root) / "comtypes_cache"
    cache.mkdir(parents=True, exist_ok=True)
    return cache


def _apply_sapi(voice, text: str, rate: int, volume: float, voice_id: str) -> None:
    try:
        voice.Rate = sapi_rate(rate)
    except Exception as exc:
        raise RuntimeError(f"setting SAPI rate failed: {exc}") from exc
    try:
        voice.Volume = sapi_volume(volume)
    except Exception as exc:
        raise RuntimeError(f"setting SAPI volume failed: {exc}") from exc
    if voice_id:
        try:
            voice.Voice = voice.GetVoices(f"Name={voice_id}").Item(0)
        except Exception:
            # A bad voice id must not stop the line from being spoken.
            pass
    voice.Speak(text, _SVSFLAGS_ASYNC)
    done = voice.WaitUntilDone(8000)
    if done is False or done == 0:
        raise TimeoutError("SAPI Speak did not finish within 8 seconds")


def _voice_tokens(voice) -> list[tuple[str, str]]:
    try:
        tokens = voice.GetVoices()
        count = int(tokens.Count)
    except Exception as exc:
        raise RuntimeError(f"listing SAPI voices failed: {exc}") from exc
    found = []
    for index in range(count):
        token = tokens.Item(index)
        token_id = str(getattr(token, "Id", "") or "")
        try:
            name = str(token.GetDescription())
        except Exception:
            name = token_id or "Voice"
        found.append((token_id, name))
    return found or [("", "Default")]


def _install_comtypes_gen(cache: Path) -> None:
    """Point comtypes at a writable cache. Frozen builds have no real comtypes.gen package."""
    import comtypes
    import comtypes.client

    comtypes.client.gen_dir = str(cache)
    gen = sys.modules.get("comtypes.gen")
    if gen is None:
        gen = types.ModuleType("comtypes.gen")
        gen.__path__ = [str(cache)]  # type: ignore[attr-defined]
        sys.modules["comtypes.gen"] = gen
        comtypes.gen = gen
    else:
        path = list(getattr(gen, "__path__", []))
        if str(cache) not in path:
            path.append(str(cache))
            gen.__path__ = path  # type: ignore[attr-defined]


def _comtypes_backend(cache: Path) -> OpenedVoice:
    _install_comtypes_gen(cache)
    import comtypes.client

    voice = comtypes.client.CreateObject("SAPI.SpVoice")
    try:
        listed = _voice_tokens(voice)
    except Exception:
        listed = [("", "Default")]
    return OpenedVoice("comtypes", lambda text, rate, volume, voice_id: _apply_sapi(voice, text, rate, volume, voice_id), listed)


def _pywin32_backend(_cache: Path) -> OpenedVoice:
    import pythoncom
    import win32com.client

    pythoncom.CoInitialize()
    voice = win32com.client.Dispatch("SAPI.SpVoice")
    try:
        listed = _voice_tokens(voice)
    except Exception:
        listed = [("", "Default")]
    return OpenedVoice("pywin32", lambda text, rate, volume, voice_id: _apply_sapi(voice, text, rate, volume, voice_id), listed)


def _powershell_speak(text: str, rate: int, volume: float, voice_id: str) -> None:
    safe = text.replace("'", "''")
    rate_arg = sapi_rate(rate)
    volume_arg = sapi_volume(volume)
    voice_line = ""
    if voice_id:
        safe_id = voice_id.replace("'", "''")
        voice_line = f"try {{ $s.SelectVoice('{safe_id}') }} catch {{ }}"
    script = (
        "Add-Type -AssemblyName System.Speech; "
        "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
        f"$s.Rate = {rate_arg}; $s.Volume = {volume_arg}; {voice_line}"
        f"$s.Speak('{safe}');"
    )
    completed = subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout or "").strip()
        raise RuntimeError(detail or f"powershell exited {completed.returncode}")


def _powershell_backend(_cache: Path) -> OpenedVoice:
    return OpenedVoice("powershell", _powershell_speak, [("", "Windows System.Speech")])


BUILDERS = {
    "comtypes": _comtypes_backend,
    "pywin32": _pywin32_backend,
    "powershell": _powershell_backend,
}
BACKEND_ORDER = ("comtypes", "pywin32", "powershell")


def open_speech_backend(cache: Path, log, speak_check: str | None = None) -> OpenedVoice:
    """Open the first backend that initialises. ``speak_check`` is spoken as the proof."""
    note = co_initialize()
    log(f"COM CoInitialize: {note}")
    errors: list[str] = []
    for name in BACKEND_ORDER:
        builder = BUILDERS[name]
        voice = None
        try:
            voice = builder(cache)
            if speak_check:
                try:
                    voice.speak(speak_check, 170, 0.9, "")
                except Exception as exc:
                    if not audio_device_error(exc):
                        raise
                    log(f"speech backend: {name}")
                    log(f"speech speak failed ({name}): {exc}")
                    return voice
            log(f"speech backend: {name}")
            return voice
        except Exception as exc:
            if voice is not None:
                try:
                    voice.close()
                except Exception:
                    pass
            message = f"{name} failed: {exc}"
            errors.append(message)
            log(message)
    raise RuntimeError(" | ".join(errors) if errors else "no speech backend")
