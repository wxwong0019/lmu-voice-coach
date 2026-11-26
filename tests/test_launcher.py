"""The frozen exe must enter through an absolute import, not package __main__."""

import sys
from pathlib import Path

import pytest

from lmu_voice_coach import __version__
import run_coach


def test_launcher_version_uses_absolute_import(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["LMUVoiceCoach", "--version"])
    with pytest.raises(SystemExit) as caught:
        run_coach.main()
    assert caught.value.code == 0
    assert f"LMU Voice Coach {__version__}" in capsys.readouterr().out


def test_launcher_version_when_stdio_is_missing(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["LMUVoiceCoach", "--version"])
    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(sys, "stderr", None)
    with pytest.raises(SystemExit) as caught:
        run_coach.main()
    assert caught.value.code == 0


def test_spec_entry_is_the_launcher():
    spec = Path(__file__).resolve().parents[1] / "LMUVoiceCoach.spec"
    text = spec.read_text(encoding="utf-8")
    assert '["run_coach.py"]' in text
    assert "lmu_voice_coach/__main__.py" not in text
    assert "collect_submodules" in text
