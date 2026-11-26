"""Frozen-exe entry point.

PyInstaller must not use ``lmu_voice_coach/__main__.py`` as the script.
That file's relative imports have no parent package when it is the entry
script, so the exe dies on startup. This launcher imports the package by
its absolute name and then calls ``main``.
"""

from __future__ import annotations

import os
import sys


def _ensure_stdio() -> None:
    """A windowed exe has no console, so stdout and stderr start as None.

    ``--help`` and ``--version`` write to stdout. Without a stream they raise
    AttributeError and the process looks like the import crash it replaced.
    """
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8", errors="replace")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8", errors="replace")


def _dpi_aware() -> None:
    """Match the game's pixels before Tk creates a window."""
    if os.name != "nt":
        return
    import ctypes

    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            return


def main() -> int:
    _ensure_stdio()
    _dpi_aware()
    from lmu_voice_coach.__main__ import main as coach_main

    return coach_main()


if __name__ == "__main__":
    sys.exit(main())
