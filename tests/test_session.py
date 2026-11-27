import re
from pathlib import Path

from lmu_voice_coach.advice import compare_metrics
from lmu_voice_coach.beginner import INTRO, BrakeEvent, BeginnerCoach, classify_event
from lmu_voice_coach.coach import CoachSession
from lmu_voice_coach.models import Settings, Tip
from lmu_voice_coach.replay import beginner_samples, demo_samples, drive, low_peak_samples
from lmu_voice_coach.store import Store
from lmu_voice_coach.telemetry import DistanceSmoother, plugin_dll_warning

from helpers import metrics, sample


def test_demo_replay(tmp_path: Path):
    lines, session = drive(demo_samples(), Settings(verbosity="chatty", voice_calls=False), Store(tmp_path))
    hits = [line for line in lines if re.search(r"Turn 3: brake (\d+) metres later", line)]
    assert 1 <= len(hits) <= 4
    metres = int(re.search(r"brake (\d+) metres later", hits[0]).group(1))
    assert 8 <= metres <= 24
    assert any(line.startswith("new best") for line in lines)
    assert session.reference is not None
    assert len(session.top_corners(3)) >= 1
    summary = tmp_path / "sessions" / "replay" / "summary.txt"
    assert summary.exists()
    svg = tmp_path / "sessions" / "replay" / "corner.svg"
    assert svg.exists()
    text = svg.read_text(encoding="utf-8")
    assert "polyline" in text
    assert "amber reference" in text
    # The saved reference reloads.
    reloaded = Store(tmp_path).get_best(session.track, session.car)
    assert reloaded is not None
    _trace, lap_time = reloaded
    assert lap_time > 20


def test_does_not_talk_mid_corner_and_only_once():
    settings = Settings(cooldown_s=6, verbosity="chatty", voice_calls=False)
    session = CoachSession(settings=settings)
    session.reference = object()  # truthy so beginner mode stays off
    corner = metrics(index=3, name="Turn 3", brake_dist_m=2500)
    session.corners = [corner]
    session.plan = {
        3: Tip(kind="brake_later", phrase="Turn 3: brake 12 metres later", loss_s=0.3, corner="Turn 3", value=12)
    }
    # In the braking zone itself.
    mid = sample(t=10, lap_dist_m=2490, brake=0.8, steering=0.4, speed_mps=30, lap_number=2)
    assert session.feed(mid) == []
    # Approach, straight, clear to talk.
    approach = sample(t=20, lap_dist_m=2420, brake=0.0, steering=0.05, speed_mps=48, lap_number=2)
    assert [cue.text for cue in session.feed(approach)] == ["Turn 3: brake 12 metres later"]
    again = sample(t=40, lap_dist_m=2400, brake=0.0, steering=0.0, speed_mps=48, lap_number=2)
    assert session.feed(again) == []


def test_cooldown_blocks_a_second_corner():
    settings = Settings(cooldown_s=8, verbosity="chatty", voice_calls=False)
    session = CoachSession(settings=settings)
    session.reference = object()
    session.corners = [
        metrics(index=1, name="Turn 1", brake_dist_m=800),
        metrics(index=2, name="Turn 2", brake_dist_m=1600),
    ]
    session.plan = {
        1: Tip("brake_later", "Turn 1: brake 10 metres later", 0.2, "Turn 1", 10),
        2: Tip("wide_apex", "Turn 2: you're wide at the apex", 0.3, "Turn 2", 4),
    }
    first = sample(t=5, lap_dist_m=700, lap_number=3)
    second = sample(t=7, lap_dist_m=1500, lap_number=3)
    assert [cue.text for cue in session.feed(first)] == ["Turn 1: brake 10 metres later"]
    assert session.feed(second) == []
    later = sample(t=20, lap_dist_m=1480, lap_number=3)
    assert [cue.text for cue in session.feed(later)] == ["Turn 2: you're wide at the apex"]


def test_beginner_trail_brake_lesson():
    cliff = classify_event(
        BrakeEvent(
            start_t=0,
            start_speed=40,
            peak=0.95,
            peak_t=1.0,
            release_t=1.1,
            steer_at_release=0.02,
            samples=8,
            min_speed=25,
        )
    )
    assert cliff == "release the brake more smoothly"
    trail = classify_event(
        BrakeEvent(
            start_t=0,
            start_speed=40,
            peak=0.9,
            peak_t=1.0,
            release_t=1.35,
            steer_at_release=0.05,
            samples=12,
            min_speed=22,
            brake_at_min_speed=0.0,
        )
    )
    assert trail == "trail the brake into the turn"
    soft = classify_event(
        BrakeEvent(start_t=0, start_speed=40, peak=0.45, peak_t=1.2, release_t=2.0, steer_at_release=0.3, samples=10, min_speed=20)
    )
    assert soft == "brake harder at first"
    locked = classify_event(
        BrakeEvent(start_t=0, start_speed=40, peak=0.9, peak_t=1, release_t=1.5, samples=8, max_front_slip=12, min_speed=18)
    )
    assert locked == "ease the brake, the fronts are locking"
    held = classify_event(
        BrakeEvent(
            start_t=0,
            start_speed=40,
            peak=0.85,
            peak_t=1,
            release_t=2.2,
            steer_at_release=0.5,
            max_steer=0.62,
            brake_at_max_steer=0.7,
            samples=15,
            min_speed=20,
            brake_at_min_speed=0.05,
        )
    )
    assert held == "too much brake while turning"

    coach = BeginnerCoach()
    heard = []
    for item in beginner_samples():
        heard.extend(coach.feed(item, allow_intro=True, cooldown_s=4))
    assert INTRO in heard
    assert heard.count(INTRO) == 1
    assert "release the brake more smoothly" in heard

    soft_heard = []
    soft_coach = BeginnerCoach()
    for item in low_peak_samples():
        soft_heard.extend(soft_coach.feed(item, allow_intro=False, cooldown_s=2))
    assert "brake harder at first" not in soft_heard


def test_distance_smoother_walks_between_scoring_updates():
    smoother = DistanceSmoother()
    first = sample(t=1.0, lap_dist_m=100.0, speed_mps=20.0)
    second = sample(t=1.2, lap_dist_m=100.0, speed_mps=20.0)
    smoother.apply(first)
    moved = smoother.apply(second)
    assert moved.lap_dist_m == 104.0


def test_plugin_warning_lists_duplicate_dlls(tmp_path: Path):
    (tmp_path / "rFactor2SharedMemoryMapPlugin64.dll").write_bytes(b"")
    (tmp_path / "LMU.3.8.SharedMemoryMapPlugin.dll").write_bytes(b"")
    (tmp_path / "SomethingElse.dll").write_bytes(b"")
    text = plugin_dll_warning(str(tmp_path))
    assert "More than one" in text
    assert "rFactor2SharedMemoryMapPlugin64.dll" in text
    assert plugin_dll_warning(str(tmp_path / "missing")) == ""


def test_advice_carry_and_throttle_still_exist():
    slow = compare_metrics(metrics(min_speed_mps=30), metrics(min_speed_mps=24), 4000)
    assert slow.tip is not None and slow.tip.kind == "carry_speed"
    late = compare_metrics(metrics(throttle_dist_m=660), metrics(throttle_dist_m=700), 4000)
    assert late.tip is not None and late.tip.kind == "throttle_earlier"
