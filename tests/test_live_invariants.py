"""Invariant checks on a live engine replay of every recording.

The thresholds live in ``tests/live_replay.py`` and are the coach's own.
A recording that fails is listed in ``XFAIL`` with the reason. The check
itself is not relaxed, and ``strict=True`` means a recording that starts
passing has to come off that list.
"""

from pathlib import Path

import pytest

from lmu_voice_coach.models import Settings
from lmu_voice_coach.plan import WORD_HOLD_S
from lmu_voice_coach.racing_line import RED_ON

from tests.live_replay import (
    BRAKE_REMAIN,
    COMMITTED_BRAKE,
    MAX_WORD_CHANGES_PER_S,
    STOP_SPEED_MPS,
    ReplayReport,
    format_spans,
    recording_paths,
    replay,
)

# Failures measured on this head. The coach is left as it is.
# Blank: the card's reason is "clear", so the headline is empty, while the
# pedal is already past the committed-stop gate and the car is slowing.
# Lift: the latched mark is the trail mark (0.18, the LIFT band) while the
# speed still left against that corner's apex is still on the BRAKE side of
# 0.42 and a_req is at least 0.70 of a_max.
# Voice: feed still returns lap callouts and, once a reference exists,
# incident lines. The engine speaks every cue. voice_calls only gates the
# beginner lines and the short brake/throttle calls.
# Flicker: the clear path and BRAKE replace each other inside one second,
# faster than the 0.30 s readable-word hold.
XFAIL: dict[str, dict[str, str]] = {
    "Fuji_ELMS23.lmurec": {
        "lift": "Lap 4 1291-1300, 1402-1403 and 1941 m: LIFT mark 0.18 while 133-143 km/h is still above the 100-108 km/h apex and a_req is 1.2-1.35 of a_max. The trail mark is latched in the LIFT band.",
        "voice": "Speaks 'that lap didn't count'. Lap callouts are returned with voice off, and the engine says every cue.",
    },
    "Fuji_ELMS23_v025.lmurec": {
        "blank": "Lap 0 3360-3361 and 3664 m: bar reason clear, brake 0.23, still slowing, so the stop has no word.",
        "lift": "Lap 0 1631-1643 m: LIFT mark 0.18 at 154-158 km/h versus a 113-119 km/h apex, a_req about 1.5 of a_max. Trail mark, not the speed still left.",
        "voice": "Speaks 'that lap didn't count'. Lap callouts are returned with voice off, and the engine says every cue.",
    },
    "Fuji_v028_bar.lmurec": {
        "blank": "Lap 3 3380-3389 m: bar reason clear across 11 frames, brake 0.21 rising through 0.45, still slowing from about 106 km/h.",
        "lift": "Lap 3 3606-3608 m: LIFT mark 0.18 at 127-129 km/h versus a 90-93 km/h apex, a_req about 1.2 of a_max.",
    },
    "Fuji_v029.lmurec": {
        "blank": "Lap 5 1310-1325 m: bar reason clear, brake about 0.31-0.38, slowing from 120 km/h.",
        "voice": "Speaks 'that lap didn't count' and 'new best, 3:13.3'. Those cues are returned with voice off.",
    },
    "Fuji_v032_marks.lmurec": {
        "lift": "Lap 0 1767-1770 m: LIFT mark 0.18 at 136-140 km/h versus a 102-104 km/h apex, a_req about 1.3 of a_max, 18 m out.",
    },
    "Fuji_v032_slides.lmurec": {
        "lift": "Lap 0 1767-1770 m: LIFT mark 0.18 at 136-140 km/h versus a 102-104 km/h apex, a_req about 1.3 of a_max, 18 m out.",
    },
    "Fuji_v034_u22buq.lmurec": {
        "blank": "429 frames with reason clear during a real stop, including lap 1 2829-2835 m and longer runs on laps 2-6 (1935-1996, 3411-3436, 1903-1966, 3382-3420). The word is dropped while the pedal is down and the car is slowing.",
        "lift": "22 frames, mostly LIFT mark 0.18: lap 2 1604-1610 m at 152 km/h versus 106, and 3309-3322 m at 128 km/h versus 85 with the pedal at 0.56. a_req is 0.71-0.85 of a_max, so the word should be BRAKE.",
        "flicker": "Lap 1 at 1954 m: FULL, blank, BRAKE, FULL, blank, BRAKE inside one second. The clear path does not wait out the 0.30 s hold.",
        "voice": "Speaks the invalid-lap line, a new best, three off-track lines, and a lap delta. Incident and lap cues are not behind the voice-off gate.",
    },
    "Fuji_v035_13fva8.lmurec": {
        "blank": "71 frames with reason clear, including lap 4 2799-2849 m at brake 0.84-0.89 while slowing from 132 km/h, plus lighter stops at 3378-3390 and 3392-3396 m.",
        "lift": "59 frames of trail-mark LIFT while still well above the apex: lap 4 3319-3341 m at 115 km/h versus 68 (a_req above a_max), lap 6 3337-3362 m, and lap 7 3356-3361 m.",
        "voice": "Speaks the invalid-lap line, new bests, an off-track line, and 'ease the throttle, the rears are spinning'. Those cues ignore voice off.",
    },
    "Fuji_v036_f9.lmurec": {
        "blank": "Lap 1 595-764 m, 120 frames, reason clear, from 264 km/h with the brake up to 0.81. This is the stop that stays blank.",
        "voice": "Speaks 'that lap didn't count'. Lap callouts are returned with voice off.",
    },
    "j7g1hh.lmurec": {
        "blank": "59 frames with reason clear: lap 2 3309-3322 m, lap 3 1958-1972 m, 2303-2316 m, and 2847-2851 m at brake 0.75.",
        "lift": "Lap 1 3620-3643 m: LIFT mark 0.18 at 128 km/h versus a 74 km/h apex, 40 m out. Lap 3 1685-1691 m is the same trail mark at 155 versus 115 km/h.",
        "voice": "Speaks the invalid-lap line, a new best, off-track lines, and a lap delta. Those cues are not behind the voice-off gate.",
    },
    "v041_nocue.lmurec": {
        "voice": "Speaks 'new best, 1:49.1' and 'you went off track'. The lap callout and the incident line are returned with voice off.",
    },
}

_CACHE: dict[str, ReplayReport] = {}


def _report(path: Path) -> ReplayReport:
    key = str(path)
    if key not in _CACHE:
        _CACHE[key] = replay(path)
    return _CACHE[key]


def _params(check: str):
    found = []
    for path in recording_paths():
        reason = XFAIL.get(path.name, {}).get(check)
        marks = [pytest.mark.xfail(strict=True, reason=reason)] if reason else []
        found.append(pytest.param(path, id=path.stem, marks=marks))
    return found


def test_thresholds_are_the_coachs_own():
    assert COMMITTED_BRAKE == 0.20
    assert STOP_SPEED_MPS == 15.0
    assert BRAKE_REMAIN == 0.42
    assert RED_ON == 0.70
    assert MAX_WORD_CHANGES_PER_S == int(1.0 / WORD_HOLD_S) + 1
    assert Settings().voice_calls is False
    assert Settings().voice_beeps is False


@pytest.mark.parametrize("path", _params("blank"))
def test_no_blank_bar_during_a_hard_stop(path):
    report = _report(path)
    assert not report.blanks, format_spans(report.blanks)


@pytest.mark.parametrize("path", _params("lift"))
def test_no_lift_when_the_corner_still_needs_brake(path):
    report = _report(path)
    assert not report.early_lifts, format_spans(report.early_lifts)


@pytest.mark.parametrize("path", _params("nose"))
def test_bar_and_nose_agree(path):
    report = _report(path)
    assert not report.nose_mismatches, format_spans(report.nose_mismatches)


@pytest.mark.parametrize("path", _params("flicker"))
def test_the_word_does_not_flicker(path):
    report = _report(path)
    assert not report.flickers, format_spans(report.flickers)


@pytest.mark.parametrize("path", _params("voice"))
def test_live_replay_never_speaks(path):
    report = _report(path)
    assert not report.spoken, "; ".join(report.spoken[:8])


@pytest.mark.parametrize("path", _params("saved"))
def test_offs_stalls_and_slow_laps_are_not_saved(path):
    report = _report(path)
    assert not report.saved_offs, "; ".join(report.saved_offs[:8])
