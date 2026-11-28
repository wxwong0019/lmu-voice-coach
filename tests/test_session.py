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


def _along(builder, *, start_t, start_dist, n, lap, last_lap, pits=0, invalid_at=-1, step=5.0):
    from lmu_voice_coach.trace import LapBuilder

    assert isinstance(builder, LapBuilder)
    for i in range(n):
        builder.push(
            sample(
                t=start_t + i * 0.05,
                lap_dist_m=start_dist + i * step,
                lap_number=lap,
                last_lap_time_s=last_lap,
                in_pits=i < pits,
                lap_invalid=i == invalid_at,
                track_length_m=4000.0,
                speed_mps=40.0,
            )
        )


def test_out_lap_and_invalid_lap_do_not_count_and_a_restart_does_not_join_them():
    """Pit, a game-invalid flag, and a session restart each close on their own.

    A restart used to leave the open lap in the builder. The next crossing
    then published one lap made of both sessions, and a clock that went
    backwards looked like the same crossing so the new finish was dropped.
    """
    from lmu_voice_coach.trace import LapBuilder

    pits = LapBuilder()
    _along(pits, start_t=1.0, start_dist=3000.0, n=6, lap=1, last_lap=0.0, pits=6)
    _along(pits, start_t=2.0, start_dist=3200.0, n=10, lap=1, last_lap=0.0)
    out = pits.push(sample(t=3.0, lap_dist_m=15.0, lap_number=2, last_lap_time_s=95.0, track_length_m=4000.0))
    assert out is not None
    assert out.valid is False
    assert out.reason == "out-lap"

    invalid = LapBuilder()
    _along(invalid, start_t=1.0, start_dist=3000.0, n=12, lap=1, last_lap=0.0, invalid_at=4)
    flagged = invalid.push(sample(t=3.0, lap_dist_m=15.0, lap_number=2, last_lap_time_s=95.0, track_length_m=4000.0))
    assert flagged is not None
    assert flagged.valid is False
    assert flagged.reason == "game-invalidated"

    # Clock rewinds in the first half of the lap. The open samples are not a finish.
    restarted = LapBuilder()
    _along(restarted, start_t=100.0, start_dist=1000.0, n=20, lap=2, last_lap=90.0)
    dropped = restarted.push(sample(t=0.2, lap_dist_m=0.0, lap_number=0, last_lap_time_s=0.0, track_length_m=4000.0))
    assert dropped is None
    _along(restarted, start_t=5.0, start_dist=3000.0, n=20, lap=1, last_lap=0.0)
    nxt = restarted.push(sample(t=7.0, lap_dist_m=20.0, lap_number=2, last_lap_time_s=80.0, track_length_m=4000.0))
    assert nxt is not None
    # Twenty samples cannot cover the lap, so it does not become a valid time.
    # What matters is that none of the pre-restart samples are in it.
    assert nxt.lap_time_s == 80.0
    assert nxt.samples[0].t < 1.0
    assert all(item.t < 20.0 for item in nxt.samples)

    # Lap counter back to 0 and the car sent to the line, clock still running.
    garage = LapBuilder()
    _along(garage, start_t=50.0, start_dist=1500.0, n=20, lap=3, last_lap=88.0)
    assert garage.push(sample(t=60.0, lap_dist_m=10.0, lap_number=0, last_lap_time_s=0.0, track_length_m=4000.0)) is None
    assert len(garage.samples) == 1

    # A lap that already crossed, still waiting on mLastLapTime, must not take
    # the next session's time. It is closed as restarted, on its own.
    waiting = LapBuilder()
    _along(waiting, start_t=10.0, start_dist=3000.0, n=20, lap=1, last_lap=90.0)
    assert waiting.push(sample(t=12.0, lap_dist_m=20.0, lap_number=2, last_lap_time_s=90.0, track_length_m=4000.0)) is None
    flushed = waiting.push(sample(t=0.4, lap_dist_m=0.0, lap_number=0, last_lap_time_s=0.0, track_length_m=4000.0))
    assert flushed is not None
    assert flushed.valid is False
    assert flushed.reason == "session restarted"
    later = waiting.push(sample(t=8.0, lap_dist_m=40.0, lap_number=1, last_lap_time_s=70.0, track_length_m=4000.0))
    assert later is None
    assert flushed.reason == "session restarted"
    assert flushed.lap_time_s != 70.0


def test_a_lap_counter_tick_in_the_pits_is_not_a_crossing():
    """The counter can move without the car crossing the line.

    Fuji_v035 does this after a stop: the lap number ticks while the car
    is sitting still, and that used to publish a second finish 18 s later.
    """
    from lmu_voice_coach.trace import LapBuilder

    builder = LapBuilder()
    _along(builder, start_t=10.0, start_dist=3000.0, n=20, lap=4, last_lap=90.0)
    crossed = builder.push(
        sample(t=12.0, lap_dist_m=20.0, lap_number=5, last_lap_time_s=110.0, track_length_m=4000.0)
    )
    assert crossed is not None
    # He drives on. The counter then ticks while he is still mid-lap.
    _along(builder, start_t=20.0, start_dist=700.0, n=20, lap=5, last_lap=110.0)
    phantom = builder.push(
        sample(
            t=25.0, lap_dist_m=820.0, lap_number=6, last_lap_time_s=110.0,
            in_pits=True, speed_mps=0.0, track_length_m=4000.0,
        )
    )
    assert phantom is None
