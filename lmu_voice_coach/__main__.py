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


def _replay_lmurec(path: Path) -> int:
    from .record import replay_recording

    summary = replay_recording(path)
    print(summary.text())
    print(path.with_suffix(".cues.csv"))
    return 0


def _replay_dir(folder: Path) -> int:
    from .record import replay_directory

    found = replay_directory(folder)
    if not found:
        print(f"no recordings in {folder}")
        return 0
    failed = 0
    for path, summary in found:
        print(f"{path.name}: {summary.text()}")
        if summary.stuck_ready_s or summary.throttle_during_slide:
            failed += 1
    return 1 if failed else 0


def run_text(samples, settings: Settings) -> list[str]:
    root = Path(tempfile.mkdtemp(prefix="lmu-coach-"))
    lines, _session = drive(samples, settings, Store(root))
    return lines


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="lmu-voice-coach", description="Spoken driving coach for Le Mans Ultimate.")
    parser.add_argument("--demo", action="store_true", help="Replay a synthetic reference-and-mistake session.")
    parser.add_argument("--demo-beginner", action="store_true", help="Replay a synthetic first-lap braking lesson.")
    parser.add_argument("--replay", type=Path, help="Replay a recorded telemetry JSON file or a .lmurec session.")
    parser.add_argument("--replay-dir", type=Path, help="Replay every .lmurec in a folder and print each summary.")
    parser.add_argument("--text-only", action="store_true", help="Print tips. Do not open the window.")
    parser.add_argument("--test-voice", action="store_true", help="Speak one line and print which voice backend worked.")
    parser.add_argument("--read-map", action="store_true", help="Read LMU_Data once and print the car speed.")
    parser.add_argument("--version", action="version", version=f"LMU Voice Coach {__version__}")
    args = parser.parse_args(argv)

    if args.test_voice:
        from .speech import run_voice_check

        return run_voice_check()

    if args.read_map:
        from .telemetry import LiveSource

        source = LiveSource()
        try:
            result = source.poll()
        finally:
            source.close()
        speed = result.sample.speed_mps if result.sample is not None else 0.0
        print(f"speed={speed:.3f}")
        print(result.detail)
        return 0 if result.sample is not None and speed > 0 else 1

    if args.replay_dir:
        return _replay_dir(args.replay_dir)
    if args.replay and str(args.replay).endswith(".lmurec"):
        return _replay_lmurec(args.replay)

    # --text-only prints and exits. Anything else opens the window, including
    # --demo, --demo-beginner and --replay so a file can play in the GUI.
    wants_window = not args.text_only
    if not wants_window:
        settings = Settings()
        demo_settings = Settings(verbosity="chatty")
        if args.demo_beginner:
            # This command is the lesson. The live default still has voice off.
            lines = run_text(beginner_samples(), Settings(voice_calls=True, voice_beeps=False))
            _print_lines(lines)
            return 0 if _beginner_ok(lines) else 1
        if args.replay:
            lines = run_text(load_replay(args.replay), settings)
            _print_lines(lines)
            return 0
        if args.demo:
            lines = run_text(demo_samples(), demo_settings)
            _print_lines(lines)
            return 0 if _demo_ok(lines) else 1
        parser.error("--text-only needs --demo, --demo-beginner, or --replay")

    from .gui import run_gui

    auto = None
    replay_path = None
    if args.demo:
        auto = "reference"
    elif args.demo_beginner:
        auto = "beginner"
    elif args.replay:
        replay_path = args.replay
    run_gui(auto_demo=auto, replay_path=replay_path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
