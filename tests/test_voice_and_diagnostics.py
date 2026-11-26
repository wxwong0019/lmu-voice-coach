"""Voice fallback reporting and the shared-memory diagnostics panel."""

from pathlib import Path

import pytest

from lmu_voice_coach.install_info import describe_plugin_file, steam_library_paths
from lmu_voice_coach.speech import run_voice_check
from lmu_voice_coach.telemetry import (
    LMU_SIZE,
    format_diagnostics,
    lmu_map_candidates,
    read_lmu_counters,
    rf2_map_pairs,
)
from lmu_voice_coach import voice_backends


def test_map_names_include_local_and_global_namespaces():
    names = lmu_map_candidates()
    assert names[0] == "LMU_Data"
    assert r"Local\LMU_Data" in names
    assert r"Global\LMU_Data" in names
    pairs = rf2_map_pairs()
    assert (r"$rFactor2SMMP_Telemetry$", r"$rFactor2SMMP_Scoring$") in pairs
    assert (r"Local\$rFactor2SMMP_Telemetry$", r"Local\$rFactor2SMMP_Scoring$") in pairs
    assert (r"Global\$rFactor2SMMP_Telemetry$", r"Global\$rFactor2SMMP_Scoring$") in pairs


def test_diagnostics_tell_the_user_when_the_game_is_up_but_the_map_is_not():
    text = format_diagnostics(
        rest=True,
        elevated=False,
        attempts=[
            ("LMU_Data", "missing", 0, 2),
            (r"Local\LMU_Data", "denied", 0, 5),
            (r"Global\LMU_Data", "missing", 0, 2),
        ],
        version=None,
        scoring_updates=None,
        telemetry_updates=None,
        scoring_changing=False,
        telemetry_changing=False,
        install_path=r"C:\Steam\steamapps\common\Le Mans Ultimate",
        plugins="Plugins: SharedMemoryMapPlugin.dll: Enabled=0",
    )
    assert "REST API port 6397: yes" in text
    assert "Elevated: no" in text
    assert "Windows error 2 (FILE_NOT_FOUND)" in text
    assert "Windows error 5 (ACCESS_DENIED)" in text
    assert "Enable Plugins" in text
    assert "Enabled=0" in text
    assert "no driving map is open" in text


def test_update_counters_round_trip_a_zero_map():
    version, scoring, telemetry = read_lmu_counters(bytes(LMU_SIZE))
    assert version == 0
    assert scoring == 0
    assert telemetry == 0


def test_steam_vdf_and_plugin_enable_flag(tmp_path: Path):
    vdf = '"libraryfolders"\n{\n"0"\n{\n"path"\t\t"C:\\\\Steam"\n}\n}\n'
    assert steam_library_paths(vdf) == [Path("C:\\Steam")]
    plugin = tmp_path / "CustomPluginVariables.json"
    plugin.write_text('{"LMU.SharedMemoryMapPlugin.dll": {" Enabled": 1}}', encoding="utf-8")
    text = describe_plugin_file(plugin)
    assert "Enabled=1" in text
    assert "LMU.SharedMemoryMapPlugin.dll" in text


def test_com_is_initialized_before_a_backend_and_failures_are_kept(tmp_path: Path, monkeypatch):
    order = []

    def co_init():
        order.append("com")
        return "ok"

    def fail(name):
        def builder(_cache):
            order.append(name)
            raise RuntimeError(f"{name} boom")

        return builder

    monkeypatch.setattr(voice_backends, "co_initialize", co_init)
    monkeypatch.setattr(voice_backends, "BUILDERS", {name: fail(name) for name in voice_backends.BACKEND_ORDER})
    with pytest.raises(RuntimeError) as caught:
        voice_backends.open_speech_backend(tmp_path, order.append)
    assert order[0] == "com"
    assert "comtypes failed: comtypes boom" in order
    assert "pywin32 failed: pywin32 boom" in order
    assert "powershell failed: powershell boom" in order
    assert "comtypes boom" in str(caught.value)


def test_no_audio_device_still_counts_as_a_working_backend(tmp_path: Path, monkeypatch):
    class Fake:
        name = "comtypes"

        def speak(self, *_args):
            raise OSError((-2147200966, None, (None, None, None, 0, None)))

        def close(self):
            return None

    monkeypatch.setattr(voice_backends, "co_initialize", lambda: "ok")
    monkeypatch.setattr(voice_backends, "BUILDERS", {"comtypes": lambda _cache: Fake(), "pywin32": lambda _cache: Fake(), "powershell": lambda _cache: Fake()})
    notes = []
    voice = voice_backends.open_speech_backend(tmp_path, notes.append, speak_check="Voice check")
    assert voice.name == "comtypes"
    assert "speech backend: comtypes" in notes
    assert any("speak failed" in note for note in notes)


def test_voice_check_records_the_backend(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    monkeypatch.setenv("APPDATA", str(tmp_path))

    class Fake:
        name = "comtypes"

        def close(self):
            return None

    def open_backend(_cache, log, speak_check=None):
        assert speak_check
        log("speech backend: comtypes")
        return Fake()

    monkeypatch.setattr("lmu_voice_coach.speech.open_speech_backend", open_backend)
    assert run_voice_check() == 0
    assert "speech backend: comtypes" in capsys.readouterr().out
    log = (tmp_path / "LMUVoiceCoach" / "coach.log").read_text(encoding="utf-8")
    assert "speech backend: comtypes" in log
