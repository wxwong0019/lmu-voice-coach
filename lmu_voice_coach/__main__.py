"""LMU Voice Coach.

    python -m lmu_voice_coach
    python -m lmu_voice_coach --demo --text-only
    python -m lmu_voice_coach --demo-beginner --text-only
    python -m lmu_voice_coach --replay laps.json --text-only
"""

from __future__ import annotations

import argparse
import re
import sys
import tempfile
from pathlib import Path

from . import __version__
from .models import Settings
from .replay import beginner_samples, demo_samples, drive, load_replay
from .store import Store


def _print_lines(lines: list[str]) -> None:
    if not lines:
        print("(no tips)")
        return
    for line in lines:
        print(line)


def _demo_ok(lines: list[str]) -> bool:
    return any(re.search(r"Turn 3: brake \d+ metres later", line) for line in lines)


def _beginner_ok(lines: list[str]) -> bool:
    wanted = (
        "release the brake more smoothly",
        "trail the brake into the turn",
        "brake harder at first",
        "too much brake while turning",
        "off the brake by the apex",
    )
    return any(any(phrase in line for phrase in wanted) for line in lines)


def run_text(samples, settings: Settings) -> list[str]:
    root = Path(tempfile.mkdtemp(prefix="lmu-coach-"))
    lines, _session = drive(samples, settings, Store(root))
    return lines


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="lmu-voice-coach", description="Spoken driving coach for Le Mans Ultimate.")
    parser.add_argument("--demo", action="store_true", help="Replay a synthetic reference-and-mistake session.")
    parser.add_argument("--demo-beginner", action="store_true", help="Replay a synthetic first-lap braking lesson.")
    parser.add_argument("--replay", type=Path, help="Replay a recorded telemetry JSON file.")
    parser.add_argument("--text-only", action="store_true", help="Print tips. Do not open the window.")
    parser.add_argument("--version", action="version", version=f"LMU Voice Coach {__version__}")
    args = parser.parse_args(argv)

    text = args.text_only or args.demo or args.demo_beginner or args.replay
    # A bare launch opens the window. Demos default to text when there is no display
    # request; pass neither --text-only nor a demo flag to get the window, and pass
    # --demo without --text-only to play the demo inside the window.
    wants_window = not args.text_only and not (args.demo_beginner and args.text_only)
    if args.text_only or (args.replay and args.text_only):
        wants_window = False
    if args.text_only:
        settings = Settings()
        if args.demo_beginner:
            lines = run_text(beginner_samples(), settings)
            _print_lines(lines)
            return 0 if _beginner_ok(lines) else 1
        if args.replay:
            lines = run_text(load_replay(args.replay), settings)
            _print_lines(lines)
            return 0
        if args.demo or True:
            # --text-only with no file is the reference demo.
            lines = run_text(demo_samples(), settings)
            _print_lines(lines)
            return 0 if _demo_ok(lines) else 1

    from .gui import run_gui

    auto = None
    if args.demo:
        auto = "reference"
    elif args.demo_beginner:
        auto = "beginner"
    elif args.replay:
        # Window replay uses the text path unless we are explicitly graphical.
        # Playing an arbitrary file in the window is the Demo button's job;
        # a file on the command line stays text so CI can run it headless.
        lines = run_text(load_replay(args.replay), Settings())
        _print_lines(lines)
        return 0
    run_gui(auto_demo=auto)
    return 0


if __name__ == "__main__":
    sys.exit(main())
