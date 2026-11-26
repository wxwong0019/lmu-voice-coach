"""One coach log at %APPDATA%\\LMUVoiceCoach\\coach.log."""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

from .store import default_data_dir


def coach_log_path(root: Path | None = None) -> Path:
    folder = Path(root) if root is not None else default_data_dir()
    folder.mkdir(parents=True, exist_ok=True)
    return folder / "coach.log"


def log_line(text: str, root: Path | None = None) -> None:
    stamp = time.strftime("%H:%M:%S")
    line = f"{stamp} {text}\n"
    try:
        with coach_log_path(root).open("a", encoding="utf-8") as handle:
            handle.write(line)
    except OSError as exc:
        print(f"coach log write failed: {exc}: {text}", file=sys.stderr)


def open_folder(folder: Path) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    path = str(folder)
    if sys.platform == "win32":
        os.startfile(path)  # type: ignore[attr-defined]
        return
    command = ["open", path] if sys.platform == "darwin" else ["xdg-open", path]
    subprocess.Popen(command)
