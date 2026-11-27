"""Covers the fixes from the code review."""

import inspect
import time
from pathlib import Path

import pytest

from lmu_voice_coach.advice import compare_metrics, phase_loss_from_traces
from lmu_voice_coach.coach import CoachSession
from lmu_voice_coach.corners import window_for
from lmu_voice_coach.engine import Engine
from lmu_voice_coach.line import align_line_to_reference
from lmu_voice_coach.models import Cue, Settings, Tip
from lmu_voice_coach.replay import demo_samples
from lmu_voice_coach.speech import LogSpeaker, SapiSpeaker, SpeechQueue
from lmu_voice_coach.store import Store
from lmu_voice_coach.telemetry import LiveSource, MapProbe, layout_smaller_message, rest_api_is_up
from lmu_voice_coach.__main__ import main

from helpers import blank_trace, fill, metrics, sample


def test_car_change_reloads_that_cars_reference(tmp_path: Path):
    store = Store(tmp_path)
    oreca = blank_trace()
    oreca.track = "Spa"
    oreca.car = "Oreca"
    ferrari = blank_trace()
    ferrari.track = "Spa"
    ferrari.car = "Ferrari"
    ferrari.speed[0] = 11.0
    store.save_best(oreca, 100.0)
    store.save_best(ferrari, 110.0)
    engine = Engine(store, Settings(), LogSpeaker())

    engine._ensure_reference("Spa", "Oreca")
    assert engine.session.reference is not None
    assert engine.session.reference.car == "Oreca"
    assert engine.session.reference_time_s == 100.0

    engine._ensure_reference("Spa", "Ferrari")
    assert engine.session.reference.car == "Ferrari"
    assert engine.session.reference_time_s == 110.0
    assert engine.session.reference.speed[0] == 11.0

    engine._ensure_reference("Spa", "NoLap")
    assert engine.session.reference is None
    assert engine.session.track == "Spa"
    assert engine.session.car == "NoLap"


def test_session_drops_reference_when_the_car_changes_on_the_same_track():
    session = CoachSession(settings=Settings())
    trace = blank_trace()
    trace.track = "Spa"
    trace.car = "Oreca"
    session.load_reference(trace, 100.0)
    session.feed(sample(t=1, lap_dist_m=20, track="Spa", car="Ferrari", speed_mps=40))
    assert session.reference is None
    assert session.car == "Ferrari"
    assert session.track == "Spa"


def test_speech_queue_keeps_lap_and_corner_and_drops_passed_corners():
    queue = SpeechQueue()
    queue.set_position(1000, 4000)
    queue.push(Cue("new best, 1:52.3", kind="lap", queued_dist_m=1000, track_length_m=4000))
    queue.push(
        Cue(
            "Turn 1: brake 10 metres later",
            kind="corner",
            corner_index=1,
            corner_dist_m=1400,
            queued_dist_m=1000,
            track_length_m=4000,
        )
    )
    assert [cue.text for cue in queue.pending()] == [
        "new best, 1:52.3",
        "Turn 1: brake 10 metres later",
    ]
    # A new line must not wipe the lap callout, and the corner is still ahead.
    queue.push(Cue("ease the brake, the fronts are locking", kind="warning", queued_dist_m=1100, track_length_m=4000))
    texts = [cue.text for cue in queue.pending()]
    assert texts[0] == "new best, 1:52.3"
    assert "Turn 1: brake 10 metres later" in texts
    assert any("fronts are locking" in text for text in texts)

    queue.set_position(1600, 4000)
    assert [cue.text for cue in queue.pending()] == [
        "new best, 1:52.3",
        "ease the brake, the fronts are locking",
    ]
    queue.push(
        Cue(
            "Turn 2: hug the inside at the apex",
            kind="corner",
            corner_index=2,
            corner_dist_m=2000,
            queued_dist_m=1600,
            track_length_m=4000,
        )
    )
    queue.push(
        Cue(
            "Turn 9: brake 10 metres later",
            kind="corner",
            corner_index=9,
            corner_dist_m=1100,
            queued_dist_m=1600,
            track_length_m=4000,
        )
    )
    texts = [cue.text for cue in queue.pending()]
    assert "Turn 2: hug the inside at the apex" in texts
    assert "Turn 9: brake 10 metres later" not in texts
    assert "new best, 1:52.3" in texts


def test_sapi_speaker_uses_the_queue_instead_of_wiping_it():
    source = inspect.getsource(SapiSpeaker.say)
    assert "queue.push" in source
    assert "get_nowait" not in source


def test_log_speaker_records_lap_and_corner_together():
    speaker = LogSpeaker()
    speaker.set_position(1000, 4000)
    speaker.say(Cue("new best, 1:52.3", kind="lap", queued_dist_m=1000, track_length_m=4000))
    speaker.say(
        Cue(
            "Turn 1: brake 10 metres later",
            kind="corner",
            corner_index=1,
            corner_dist_m=1400,
            queued_dist_m=1000,
            track_length_m=4000,
        )
    )
    assert speaker.lines == ["new best, 1:52.3", "Turn 1: brake 10 metres later"]


def test_new_best_rebuilds_a_plan_from_the_reference():
    samples = demo_samples()
    session = CoachSession(settings=Settings())
    first_of_next = next(item for item in samples if item.lap_number == 2)
    for item in samples:
        session.feed(item)
        if item is first_of_next:
            break
    assert session.reference is not None
    assert session.plan
    assert all(tip.kind == "target_speed" for tip in session.plan.values())
    assert any("about" in tip.phrase for tip in session.plan.values())


def test_early_braker_is_called_from_the_last_brake_point():
    session = CoachSession(settings=Settings(cooldown_s=0, verbosity="chatty", voice_calls=False))
    session.reference = object()
    corner = metrics(index=1, name="Turn 1", brake_dist_m=2500, end_dist_m=2700)
    session.corners = [corner]
    session.plan = {1: Tip("brake_later", "Turn 1: brake 20 metres later", 0.4, "Turn 1", 20)}
    session.last_attempt[1] = metrics(index=1, name="Turn 1", brake_dist_m=2300)
    # 250 m before the reference brake, only 50 m before the early one.
    heard = session.feed(sample(t=5, lap_dist_m=2250, brake=0.0, steering=0.05, speed_mps=48, lap_number=2))
    assert [cue.text for cue in heard] == ["Turn 1: brake 20 metres later"]


def test_measure_window_includes_an_earlier_brake_point():
    corner = metrics(index=1, name="Turn 1", brake_dist_m=2500, end_dist_m=2700)
    start, _end = window_for([corner], corner, 4000, earlier_brake_m=2300)
    from lmu_voice_coach.trace import forward_m

    assert forward_m(start, 2300, 4000) > 20


def test_lockup_spin_and_off_track_are_spoken_with_a_reference():
    session = CoachSession(settings=Settings())
    session.reference = object()
    session.feed(sample(t=1, lap_dist_m=100, brake=0.9, steering=0.1, speed_mps=40, front_slip=12, lap_number=2))
    heard = session.feed(sample(t=3, lap_dist_m=180, brake=0.0, steering=0.05, speed_mps=30, lap_number=2))
    assert [cue.text for cue in heard] == ["ease the brake, the fronts are locking"]
    # Rate limit: a second lockup inside 8 seconds stays quiet.
    session.feed(sample(t=4, lap_dist_m=200, brake=0.9, speed_mps=28, front_slip=12, lap_number=2))
    again = session.feed(sample(t=6, lap_dist_m=260, brake=0.0, steering=0.0, speed_mps=30, lap_number=2))
    assert again == []

    spin = CoachSession(settings=Settings())
    spin.reference = object()
    spin.feed(sample(t=1, lap_dist_m=100, throttle=0.9, rear_slip=9, speed_mps=30, brake=0.6, lap_number=2))
    heard = spin.feed(sample(t=3, lap_dist_m=180, throttle=0.2, rear_slip=0, brake=0, steering=0.05, speed_mps=28, lap_number=2))
    assert any("spinning" in cue.text for cue in heard)

    off = CoachSession(settings=Settings())
    off.reference = object()
    # A negative edge with the car still inside the width is not off track.
    off.feed(sample(t=1, lap_dist_m=100, track_edge_m=-6.0, lateral_m=-0.6, speed_mps=40, brake=0.0, steering=0.0, lap_number=2))
    quiet = off.feed(sample(t=1.4, lap_dist_m=120, track_edge_m=-6.0, lateral_m=-0.6, speed_mps=40, brake=0.0, steering=0.0, lap_number=2))
    assert quiet == []
    # Past the edge and held. One sample would not count. He is still
    # braking, so the line waits until the wheel is straight.
    for step in range(8):
        off.feed(sample(
            t=2.0 + step * 0.05,
            lap_dist_m=140 + step,
            track_edge_m=8.0,
            lateral_m=12.0,
            speed_mps=30,
            brake=0.8,
            steering=0.4,
            lap_number=2,
        ))
    heard = off.feed(sample(
        t=2.5, lap_dist_m=160, track_edge_m=8.0, lateral_m=12.0,
        speed_mps=30, brake=0.0, steering=0.0, lap_number=2,
    ))
    assert [cue.text for cue in heard] == ["you went off track"]
    back = off.feed(sample(
        t=3.0, lap_dist_m=200, track_edge_m=8.0, lateral_m=1.0,
        speed_mps=32, brake=0.0, steering=0.0, lap_number=2,
    ))
    assert back == []
    assert off.last_tip != "you went off track"


def test_align_line_flips_track_out_into_the_reference_frame():
    current = {
        "inside_sign": 1.0,
        "apex_inside_m": 4.0,
        "track_out_m": 2.0,
        "turn_in_dist_m": 10.0,
        "apex_dist_m": 20.0,
        "track_out_dist_m": 30.0,
    }
    flipped = align_line_to_reference(current, -1.0)
    assert flipped["inside_sign"] == -1.0
    assert flipped["apex_inside_m"] == -4.0
    assert flipped["track_out_m"] == 4.0
    assert align_line_to_reference(current, 1.0) is current


def test_time_loss_ranking_uses_the_slower_segment():
    ref = blank_trace(bins=800, bin_m=2.0, speed=40)
    cur = blank_trace(bins=800, bin_m=2.0, speed=40)
    fill(cur, 560, 640, speed=20)
    reference = metrics(brake_dist_m=500, apex_inside_m=6.0, turn_in_dist_m=560, apex_dist_m=640, end_dist_m=760)
    current = metrics(brake_dist_m=490, apex_inside_m=0.5, turn_in_dist_m=560, apex_dist_m=640, end_dist_m=760)
    loss = phase_loss_from_traces(ref, cur, reference, current)
    advice = compare_metrics(reference, current, ref.track_length_m, traces=(ref, cur))
    assert loss.apex_s > loss.brake_s
    assert loss.apex_s > 0.5
    assert advice.tip is not None
    assert advice.tip.kind == "wide_apex"
    assert advice.rank_loss_s == pytest.approx(loss.apex_s, abs=0.05)

    ref_brake = blank_trace(bins=800, bin_m=2.0, speed=40)
    cur_brake = blank_trace(bins=800, bin_m=2.0, speed=40)
    fill(cur_brake, 400, 560, speed=25)
    reference = metrics(brake_dist_m=500, apex_inside_m=6.0, turn_in_dist_m=560, apex_dist_m=640)
    current = metrics(brake_dist_m=460, apex_inside_m=5.7, turn_in_dist_m=560, apex_dist_m=640)
    advice = compare_metrics(reference, current, ref_brake.track_length_m, traces=(ref_brake, cur_brake))
    assert advice.tip is not None
    assert advice.tip.kind == "brake_later"
    assert advice.rank_loss_s > 0.4


def test_text_only_needs_a_source():
    with pytest.raises(SystemExit) as caught:
        main(["--text-only"])
    assert caught.value.code == 2


def test_demo_text_does_not_open_a_window(monkeypatch):
    def fail(**_kwargs):
        raise AssertionError("window should stay closed")

    monkeypatch.setattr("lmu_voice_coach.gui.run_gui", fail)
    assert main(["--demo", "--text-only"]) == 0


def test_demo_and_replay_open_the_window(monkeypatch, tmp_path: Path):
    called = {}

    def fake(auto_demo=None, replay_path=None, **_kwargs):
        called["auto"] = auto_demo
        called["replay"] = replay_path

    monkeypatch.setattr("lmu_voice_coach.gui.run_gui", fake)
    assert main(["--demo"]) == 0
    assert called["auto"] == "reference"
    assert called["replay"] is None

    path = tmp_path / "laps.json"
    path.write_text('{"track":"T","car":"C","track_length_m":1000,"samples":[]}', encoding="utf-8")
    assert main(["--replay", str(path)]) == 0
    assert called["auto"] is None
    assert Path(called["replay"]) == path


def test_live_source_missing_and_short_map(monkeypatch):
    import lmu_voice_coach.telemetry as telemetry

    monkeypatch.setattr(telemetry, "probe_named_mapping", lambda _name, _expected: MapProbe(None, 0, "missing"))
    monkeypatch.setattr(telemetry, "rest_api_is_up", lambda timeout=0.12, budget=0.28: False)
    missing = LiveSource()
    result = missing.poll()
    assert result.connected is False
    assert result.sample is None
    assert "Waiting for LMU_Data" in result.detail
    assert "normal" in result.detail
    missing.close()

    def short(_name, _expected):
        return MapProbe(None, 128, "short")

    monkeypatch.setattr(telemetry, "probe_named_mapping", short)
    source = LiveSource()
    result = source.poll()
    assert result.sample is None
    assert "smaller than expected" in result.detail
    assert "128" in result.detail
    assert layout_smaller_message(128).startswith("LMU_Data is open but the layout is smaller than expected")
    source.close()


def test_rest_probe_returns_quickly():
    started = time.perf_counter()
    rest_api_is_up()
    assert time.perf_counter() - started < 1.0


def test_stop_unmaps_only_after_the_poll_thread_exits(tmp_path: Path):
    engine = Engine(Store(tmp_path), Settings(), LogSpeaker())
    seen = {}

    def close():
        seen["alive"] = bool(engine._thread and engine._thread.is_alive())

    engine.source.close = close
    engine.start()
    engine.stop()
    assert seen["alive"] is False


def test_a_parse_error_does_not_stop_the_loop(tmp_path: Path):
    engine = Engine(Store(tmp_path), Settings(), LogSpeaker())
    calls = {"n": 0}

    def boom(_stop=None):
        calls["n"] += 1
        raise NotImplementedError("memoryview: unsupported format <B")

    engine.source.poll = boom
    engine.start()
    time.sleep(0.35)
    engine.stop()
    text = (tmp_path / "coach.log").read_text(encoding="utf-8")
    assert calls["n"] >= 3
    assert text.count("live connection loop failed") == 1
    assert "unsupported format <B" in text


def test_play_demo_and_stop_are_safe(tmp_path: Path):
    engine = Engine(Store(tmp_path), Settings(), LogSpeaker())
    engine.start()
    engine.play_demo("beginner", rate=80)
    time.sleep(0.15)
    engine.stop()


def test_demo_queues_a_spoken_line(tmp_path: Path):
    """Headless demo: samples move the snapshot and at least one line is queued."""
    engine = Engine(Store(tmp_path), Settings(coaching=False), LogSpeaker())
    engine.start()
    engine.play_demo("reference", rate=80)
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline and len(engine.speaker.lines) < 2:
        time.sleep(0.05)
    snap = engine.copy_snapshot()
    fed = engine._demo_fed
    engine.stop()
    assert engine.speaker.lines, "demo queued no speech"
    assert "Demo started" in engine.speaker.lines
    assert snap.speed_mps > 0
    assert snap.track
    assert fed > 0
    log = (tmp_path / "coach.log").read_text(encoding="utf-8")
    assert "demo started:" in log
    assert "demo samples:" in log
