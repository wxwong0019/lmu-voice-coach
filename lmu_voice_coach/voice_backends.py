"""Windows SAPI with a fallback chain. Errors are returned, not hidden.

Order: comtypes SAPI.SpVoice, pywin32 SAPI.SpVoice, then PowerShell System.Speech.
comtypes writes its generated wrappers under %APPDATA%\\LMUVoiceCoach\\comtypes_cache
so a frozen exe is not stuck with a read-only extraction directory.
"""

from __future__ import annotations

import subprocess
import sys
import tempfile
import time
import types
import wave
from dataclasses import dataclass
from pathlib import Path

# COINIT_APARTMENTTHREADED. SAPI wants the thread that creates SpVoice to be initialised.
_COINIT_APARTMENTTHREADED = 0x2
_RPC_E_CHANGED_MODE = 0x80010106
_SVSF_DEFAULT = 0
_SSFM_CREATE_FOR_WRITE = 3
TEST_PHRASE = (
    "Voice check. LMU Voice Coach is speaking a full sentence through the Windows voice."
)
# SPERR_NOT_FOUND / no audio endpoint. Signed and unsigned forms of 0x8004503A.
_AUDIO_DEVICE_HR = (-2147200966, 2147766330, 0x8004503A)


@dataclass
class SpeakResult:
    hresult: int
    chars: int
    elapsed_ms: int
    output: str
    rate: int = 0
    volume: int = 0


class OpenedVoice:
    def __init__(self, name: str, speak, voices, close=None) -> None:
        self.name = name
        self._speak = speak
        self._voices = voices
        self._close = close
        self.last_result: SpeakResult | None = None

    def speak(self, text: str, rate: int, volume: float, voice_id: str, allow_wav: bool = False) -> SpeakResult:
        result = self._speak(text, rate, volume, voice_id, allow_wav)
        if not isinstance(result, SpeakResult):
            result = SpeakResult(0, len(text), 0, "unknown")
        self.last_result = result
        return result

    def voices(self) -> list[tuple[str, str]]:
        return list(self._voices)

    def close(self) -> None:
        if self._close is not None:
            self._close()


def sapi_rate(rate: int) -> int:
    """SAPI Rate is -10..10. The UI stores pyttsx3 words per minute, usually 170."""
    value = int(rate)
    if -10 <= value <= 10:
        return value
    return max(-10, min(10, int(round((value - 200) / 10))))


def sapi_volume(volume: float) -> int:
    """SAPI Volume is 0..100. The app stores 0..1, but a raw UI value of 90 must not become 9000."""
    value = float(volume)
    if value > 1.0:
        return max(0, min(100, int(round(value))))
    return max(0, min(100, int(round(value * 100))))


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


def wav_duration_ms(path: Path) -> int:
    try:
        with wave.open(str(path), "rb") as handle:
            rate = handle.getframerate()
            frames = handle.getnframes()
    except (wave.Error, OSError):
        return 0
    if rate <= 0:
        return 0
    return int(frames / rate * 1000)


def _select_voice(voice, voice_id: str) -> str:
    """Prefer an explicit id, otherwise Microsoft David Desktop."""
    try:
        tokens = voice.GetVoices()
        count = int(tokens.Count)
    except Exception:
        return "default"
    david = None
    chosen = None
    label = "default"
    for index in range(count):
        token = tokens.Item(index)
        token_id = str(getattr(token, "Id", "") or "")
        try:
            desc = str(token.GetDescription())
        except Exception:
            desc = ""
        if voice_id and voice_id in (token_id, desc):
            chosen = token
            label = desc or token_id
            break
        if david is None and "David" in desc:
            david = token
            label = desc or "Microsoft David Desktop"
    pick = chosen or david
    if pick is not None:
        voice.Voice = pick
    return label


def _set_default_audio_output(voice) -> str:
    """Point SpVoice at the default SAPI audio output token."""
    try:
        import comtypes.client

        category = comtypes.client.CreateObject("SAPI.SpObjectTokenCategory")
        category.SetId(r"HKEY_LOCAL_MACHINE\SOFTWARE\Microsoft\Speech\AudioOutput", False)
        default = category.Default
        if default is not None:
            voice.AudioOutput = default
            return "SpObjectTokenCategory.Default"
    except Exception:
        pass
    try:
        outputs = voice.GetAudioOutputs()
        if int(outputs.Count) > 0:
            voice.AudioOutput = outputs.Item(0)
            return "GetAudioOutputs(0)"
    except Exception as exc:
        return f"audio-output-failed: {exc}"
    return "no-audio-output"


def _hresult(value) -> int:
    if value is None or value is True:
        return 0
    if value is False:
        return 1
    if isinstance(value, int):
        return int(value)
    return 0


def _speak_sync(voice, text: str) -> int:
    """Synchronous Speak on this STA thread. Async Speak needs a message pump and can return without audio."""
    return _hresult(voice.Speak(text, _SVSF_DEFAULT))


def _speak_wav(voice, text: str, rate_value: int, volume_value: int) -> SpeakResult:
    import comtypes.client

    path = Path(tempfile.mktemp(suffix=".wav"))
    stream = comtypes.client.CreateObject("SAPI.SpFileStream")
    stream.Open(str(path), _SSFM_CREATE_FOR_WRITE, False)
    voice.AudioOutputStream = stream
    started = time.perf_counter()
    try:
        hr = _speak_sync(voice, text)
    finally:
        try:
            stream.Close()
        except Exception:
            pass
    wall_ms = int((time.perf_counter() - started) * 1000)
    audio_ms = wav_duration_ms(path)
    try:
        path.unlink()
    except OSError:
        pass
    return SpeakResult(hr, len(text), max(wall_ms, audio_ms), "wav", rate=rate_value, volume=volume_value)


def _apply_sapi(voice, text: str, rate: int, volume: float, voice_id: str, allow_wav: bool = False) -> SpeakResult:
    rate_value = sapi_rate(rate)
    volume_value = sapi_volume(volume)
    try:
        voice.Rate = rate_value
    except Exception as exc:
        raise RuntimeError(f"setting SAPI rate {rate_value} failed: {exc}") from exc
    try:
        voice.Volume = volume_value
    except Exception as exc:
        raise RuntimeError(f"setting SAPI volume {volume_value} failed: {exc}") from exc
    _select_voice(voice, voice_id)
    output = _set_default_audio_output(voice)
    started = time.perf_counter()
    try:
        hr = _speak_sync(voice, text)
    except Exception as exc:
        if allow_wav and audio_device_error(exc):
            return _speak_wav(voice, text, rate_value, volume_value)
        raise RuntimeError(f"Speak failed ({output}, rate={rate_value}, volume={volume_value}): {exc}") from exc
    elapsed_ms = int((time.perf_counter() - started) * 1000)
    return SpeakResult(hr, len(text), elapsed_ms, output, rate=rate_value, volume=volume_value)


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
    return OpenedVoice(
        "comtypes",
        lambda text, rate, volume, voice_id, allow_wav=False: _apply_sapi(voice, text, rate, volume, voice_id, allow_wav),
        listed,
    )


def _pywin32_backend(_cache: Path) -> OpenedVoice:
    import pythoncom
    import win32com.client

    pythoncom.CoInitialize()
    voice = win32com.client.Dispatch("SAPI.SpVoice")
    try:
        listed = _voice_tokens(voice)
    except Exception:
        listed = [("", "Default")]
    return OpenedVoice(
        "pywin32",
        lambda text, rate, volume, voice_id, allow_wav=False: _apply_sapi(voice, text, rate, volume, voice_id, allow_wav),
        listed,
    )


def _powershell_speak(text: str, rate: int, volume: float, voice_id: str, allow_wav: bool = False) -> SpeakResult:
    safe = text.replace("'", "''")
    rate_arg = sapi_rate(rate)
    volume_arg = sapi_volume(volume)
    voice_line = "try { $s.SelectVoice('Microsoft David Desktop') } catch { }"
    if voice_id:
        safe_id = voice_id.replace("'", "''")
        voice_line = f"try {{ $s.SelectVoice('{safe_id}') }} catch {{ {voice_line} }}"
    wav_path = Path(tempfile.mktemp(suffix=".wav"))
    device_script = (
        "Add-Type -AssemblyName System.Speech; "
        "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
        f"$s.Rate = {rate_arg}; $s.Volume = {volume_arg}; {voice_line}; "
        f"$s.Speak('{safe}');"
    )
    wav_script = (
        "Add-Type -AssemblyName System.Speech; "
        "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
        f"$s.Rate = {rate_arg}; $s.Volume = {volume_arg}; {voice_line}; "
        f"$s.SetOutputToWaveFile('{str(wav_path).replace(chr(39), chr(39)+chr(39))}'); "
        f"$s.Speak('{safe}'); $s.Dispose();"
    )
    started = time.perf_counter()
    completed = subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", device_script],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout or "").strip()
        error = RuntimeError(detail or f"powershell exited {completed.returncode}")
        if not (allow_wav and audio_device_error(error)):
            raise error
        started = time.perf_counter()
        completed = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", wav_script],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        if completed.returncode != 0:
            detail = (completed.stderr or completed.stdout or "").strip()
            raise RuntimeError(detail or f"powershell wav exited {completed.returncode}")
        wall_ms = int((time.perf_counter() - started) * 1000)
        elapsed = max(wall_ms, wav_duration_ms(wav_path))
        try:
            wav_path.unlink()
        except OSError:
            pass
        return SpeakResult(0, len(text), elapsed, "wav", rate=rate_arg, volume=volume_arg)
    elapsed = int((time.perf_counter() - started) * 1000)
    return SpeakResult(0, len(text), elapsed, "powershell", rate=rate_arg, volume=volume_arg)


def _powershell_backend(_cache: Path) -> OpenedVoice:
    return OpenedVoice("powershell", _powershell_speak, [("", "Microsoft David Desktop")])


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
                    result = voice.speak(speak_check, 170, 0.9, "", allow_wav=True)
                except Exception as exc:
                    if not audio_device_error(exc):
                        raise
                    log(f"speech backend: {name}")
                    log(f"speech speak failed ({name}): {exc}")
                    return voice
                log(
                    f"Speak returned {result.hresult} rate={result.rate} volume={result.volume} "
                    f"spoke {result.chars} chars in {result.elapsed_ms} ms output={result.output}"
                )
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
