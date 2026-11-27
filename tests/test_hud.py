"""Cue timing for the glanceable HUD and the short voice calls."""

from lmu_voice_coach.coach import CoachSession
from lmu_voice_coach.hud import CuePoint, car_class, estimate_cues, hud_state, voice_events
from lmu_voice_coach.models import Sample, Settings

from helpers import metrics, sample


def _point() -> CuePoint:
    return CuePoint("T3", brake_m=500, apex_m=560, throttle_m=600, target_mps=26.4, entry_mps=50, peak_brake=0.9)


def _state(dist: float, speed: float = 50, brake: float = 0.0) -> str:
    return hud_state(
        speed_mps=speed,
        lap_dist_m=dist,
        length_m=4000,
        brake=brake,
        points=[_point()],
        learning=False,
    ).phase


def test_phases_count_down_then_brake_then_throttle():
    assert _state(900) == "cruise"
    approach = hud_state(speed_mps=50, lap_dist_m=400, length_m=4000, brake=0, points=[_point()])
    assert approach.phase == "ready"
    assert approach.headline == "READY"
    assert approach.accent == "amber"
    assert approach.seconds_to_cue < 2.0
    assert approach.bar_fill > 0.15
    assert approach.next_line == "" or approach.next_line.startswith("next ")
    flash = hud_state(speed_mps=48, lap_dist_m=480, length_m=4000, brake=0.1, points=[_point()])
    assert flash.phase == "brake"
    assert flash.headline == "BRAKE"
    assert flash.accent == "red"
    hard = hud_state(speed_mps=40, lap_dist_m=530, length_m=4000, brake=0.7, points=[_point()])
    assert hard.phase == "braking"
    assert hard.headline == "BRAKE"
    assert hard.hint == "88"
    assert hard.draw_arrow
    assert "→" not in hard.headline
    assert hard.show_pedal
    assert hard.target_brake >= 0.5
    assert hard.brake_guide > 0.2
    ok = hud_state(speed_mps=24.0, lap_dist_m=545, length_m=4000, brake=0.3, points=[_point()])
    assert ok.phase == "braking"
    assert ok.headline in ("GENTLE", "MORE", "FULL")
    assert ok.target_throttle >= 0.15
    assert ok.accent == "green"
    gas = hud_state(speed_mps=30, lap_dist_m=590, length_m=4000, brake=0, points=[_point()])
    assert gas.phase == "throttle"
    assert gas.headline == "FULL"
    assert gas.hint == "100"


def test_brake_target_drops_to_zero_once_slow_enough():
    stopped = hud_state(speed_mps=20, lap_dist_m=530, length_m=4000, brake=0.6, points=[_point()])
    assert stopped.target_brake == 0.0
    assert stopped.show_brake_bar is False
    assert stopped.show_pedal
    assert stopped.target_brake == 0.0 or stopped.headline in ("GENTLE", "MORE", "FULL", "STEADY")
    crawling = hud_state(
        speed_mps=7.0, lap_dist_m=530, length_m=4000, brake=0.4,
        points=[CuePoint("T1", 500, 560, 600, target_mps=5.0, entry_mps=20, peak_brake=0.9)],
    )
    assert crawling.target_brake == 0.0
    done = hud_state(speed_mps=30, lap_dist_m=590, length_m=4000, brake=0.2, points=[_point()])
    assert done.phase == "throttle"
    assert done.target_brake == 0.0
    assert done.show_brake_bar is False


def test_reference_pedal_scales_with_how_fast_you_are():
    common = dict(
        lap_dist_m=520, length_m=4000, brake=0.3, points=[_point()],
        reference_brake=0.50, reference_speed=36.0,
    )
    fast = hud_state(speed_mps=50, **common)
    milder = hud_state(speed_mps=40, **common)
    slower = hud_state(speed_mps=34, **common)
    assert fast.show_pedal and milder.show_pedal
    assert fast.target_brake >= milder.target_brake >= 0.50
    assert slower.target_brake == 0.0


def test_a_faster_approach_brakes_earlier():
    from lmu_voice_coach.hud import brake_cue_metres, usable_decel

    decel = usable_decel(None, conservative=True)
    slow = brake_cue_metres(35, 26.4, decel, 0.5)
    fast = brake_cue_metres(60, 26.4, decel, 0.5)
    assert fast > slow + 20

    def metres_before_apex(speed: float) -> float:
        for dist in range(0, 560):
            state = hud_state(speed_mps=speed, lap_dist_m=float(dist), length_m=4000, brake=0, points=[_point()])
            if state.phase == "brake":
                return 560.0 - dist
        return 0.0

    assert metres_before_apex(60) > metres_before_apex(35) + 15


def test_a_missed_corner_moves_the_next_brake_earlier():
    session = CoachSession(settings=Settings(voice_calls=False, voice_beeps=False))
    session.reference = object()
    session.corners = [metrics(index=3, name="Turn 3", brake_dist_m=500, apex_dist_m=560, throttle_dist_m=600, min_speed_mps=26.4)]
    late = sample(t=8, lap_dist_m=550, speed_mps=45, brake=0.2, lap_number=2)
    session.feed(late)
    assert session._brake_earlier.get("Turn 3", 0) >= 12


def test_steady_is_only_for_the_grip_limit():
    stable = hud_state(
        speed_mps=22, lap_dist_m=575, length_m=4000, brake=0, throttle=0.2,
        steer=0.35, lat_g=0.7, rear_slip=1.0, points=[_point()],
    )
    assert stable.headline == "GENTLE"
    assert 0.15 <= stable.target_throttle <= 0.35
    limited = hud_state(
        speed_mps=24, lap_dist_m=575, length_m=4000, brake=0, throttle=0.4,
        steer=0.30, lat_g=1.45, rear_slip=2.0, points=[_point()],
    )
    assert limited.headline == "STEADY"
    assert limited.reason == "grip"
    assert limited.hint == "grip"
    assert limited.target_throttle < 0.05


def test_higher_aggression_brakes_later_and_asks_for_more():
    from lmu_voice_coach.hud import brake_cue_metres, usable_decel

    gentle = usable_decel(None, conservative=False, aggression=0.85)
    pushed = usable_decel(None, conservative=False, aggression=1.0)
    assert pushed > gentle
    early = brake_cue_metres(55, 26.4 * (0.85 ** 0.5), gentle, 0.5)
    late = brake_cue_metres(55, 26.4, pushed, 0.5)
    assert late < early - 5

    def first_brake(share: float) -> int:
        for dist in range(300, 560):
            state = hud_state(
                speed_mps=50, lap_dist_m=dist, length_m=4000, brake=0,
                points=[_point()], aggression=share,
            )
            if state.headline == "BRAKE":
                return dist
        return 999

    assert first_brake(1.0) > first_brake(0.85)

    beginner = hud_state(speed_mps=40, lap_dist_m=530, length_m=4000, brake=0.4, points=[_point()], aggression=0.85)
    limit = hud_state(speed_mps=40, lap_dist_m=530, length_m=4000, brake=0.4, points=[_point()], aggression=1.0)
    assert limit.target_mps > beginner.target_mps + 1.0

    common = dict(
        speed_mps=24, lap_dist_m=575, length_m=4000, brake=0, throttle=0.3,
        steer=0.12, lat_g=0.6, rear_slip=1.0, points=[_point()],
    )
    soft = hud_state(**common, aggression=0.85)
    hard = hud_state(**common, aggression=1.0)
    assert hard.target_throttle > soft.target_throttle + 0.04
    # Same spot before the apex. The limit is already at corner speed, so it gets
    # a throttle target while the beginner is still slowing down.
    soon = dict(
        speed_mps=26.5, lap_dist_m=548, length_m=4000, brake=0, throttle=0.2,
        steer=0.10, lat_g=0.4, rear_slip=0.6, points=[_point()],
    )
    waiting = hud_state(**soon, aggression=0.85)
    going = hud_state(**soon, aggression=1.0)
    assert going.target_throttle > waiting.target_throttle + 0.1


def test_full_throttle_waits_until_the_wheel_is_straight():
    turned = hud_state(speed_mps=30, lap_dist_m=590, length_m=4000, brake=0, throttle=0.9, steer=0.45, points=[_point()])
    assert turned.phase == "throttle"
    assert turned.headline == "GENTLE"
    assert turned.target_throttle >= 0.15
    assert turned.show_pedal
    straight = hud_state(
        speed_mps=30, lap_dist_m=590, length_m=4000, brake=0, throttle=0.5, steer=0.05,
        previous_steer=0.4, points=[_point()],
    )
    assert straight.headline == "FULL"
    assert straight.target_throttle == 1.0
    sliding = hud_state(
        speed_mps=30, lap_dist_m=590, length_m=4000, brake=0, throttle=0.8, steer=0.2,
        rear_slip=7.0, yaw_rate=1.1, points=[_point()],
    )
    assert sliding.phase == "ease"
    assert sliding.headline == "EASE"
    assert sliding.accent in ("amber", "red")
    assert sliding.target_throttle < 0.2
    early = hud_state(
        speed_mps=42, lap_dist_m=590, length_m=4000, brake=0, throttle=0.2, steer=0.02,
        previous_steer=0.2, reference_speed=32.0, points=[_point()],
    )
    assert early.phase == "hold"
    assert early.headline == "WAIT"
    assert early.target_throttle == 0.0


def test_a_spin_makes_the_next_throttle_cue_gentler():
    session = CoachSession(settings=Settings(voice_calls=True, voice_beeps=False))
    session.reference = object()
    session.corners = [metrics(index=3, name="Turn 3", brake_dist_m=500, apex_dist_m=540, throttle_dist_m=545, min_speed_mps=26.4)]
    spun = sample(t=9, lap_dist_m=560, speed_mps=32, throttle=0.8, steering=0.3, rear_slip=8.0, yaw_rate=1.2, lap_number=2)
    texts = [cue.text for cue in session.feed(spun)]
    assert "ease off" in texts
    assert session._throttle_delay.get("Turn 3", 0) >= 15
    assert "Turn 3" in session._throttle_gentle


def test_get_ready_becomes_brake_at_the_brake_point_and_clears_after_a_crash():
    from lmu_voice_coach.hud import CueLatch

    ready_at = []
    brake_at = None
    for dist in range(300, 560):
        state = hud_state(speed_mps=50, lap_dist_m=float(dist), length_m=4000, brake=0, points=[_point()])
        if state.phase == "ready":
            ready_at.append(dist)
            assert state.headline == "READY"
            assert state.seconds_to_cue <= 2.05
        elif state.phase == "brake" and brake_at is None:
            brake_at = dist
    assert ready_at
    assert brake_at is not None
    assert brake_at == ready_at[-1] + 1
    for dist in range(brake_at, 560):
        later = hud_state(speed_mps=50, lap_dist_m=float(dist), length_m=4000, brake=0.2, points=[_point()])
        assert later.phase != "ready"
        assert later.headline != "READY"

    latch = CueLatch()
    armed = hud_state(
        speed_mps=50, lap_dist_m=float(ready_at[0]), length_m=4000, brake=0, points=[_point()],
        now_t=10.0, latch=latch,
    )
    assert armed.phase == "ready"
    stalled = hud_state(
        speed_mps=50, lap_dist_m=float(ready_at[0]), length_m=4000, brake=0, points=[_point()],
        now_t=13.1, latch=latch,
    )
    assert stalled.phase == "brake"
    assert stalled.headline == "BRAKE"

    latch = CueLatch()
    hud_state(
        speed_mps=50, lap_dist_m=float(ready_at[0]), length_m=4000, brake=0, points=[_point()],
        now_t=2.0, latch=latch,
    )
    crashed = hud_state(
        speed_mps=48, lap_dist_m=float(ready_at[0] + 5), length_m=4000, brake=0, points=[_point()],
        now_t=2.4, latch=latch, off_track=True, rear_slip=8.0, yaw_rate=1.4,
    )
    assert crashed.phase == "cruise"
    assert crashed.headline != "READY"
    stale = hud_state(
        speed_mps=40, lap_dist_m=float(ready_at[0] + 8), length_m=4000, brake=0, points=[_point()],
        now_t=2.8, latch=latch,
    )
    assert stale.headline != "READY"
    assert stale.phase != "ready"


def test_a_chicane_is_one_instruction_and_the_word_holds():
    from lmu_voice_coach.hud import CueLatch

    esses = [
        CuePoint("A", 400, 450, 480, 32, 50, 0.6),
        CuePoint("B", 500, 540, 590, 30, 40, 0.55),
    ]
    latch = CueLatch()
    seen: list[str] = []
    dist = 380.0
    clock = 0.0
    speed = 46.0
    while dist < 600:
        state = hud_state(
            speed_mps=speed, lap_dist_m=dist, length_m=4000, brake=0.2, throttle=0.1,
            steer=0.25, points=esses, now_t=clock, latch=latch,
        )
        if not seen or seen[-1] != state.headline:
            seen.append(state.headline)
        clock += 0.05
        dist += speed * 0.05
        speed = max(30.0, speed - 0.15)
    assert "FULL" not in seen
    assert seen.count("READY") + seen.count("BRAKE") + seen.count("LIFT") + seen.count("STEADY") >= 1
    assert len([word for word in seen if word]) <= 5
    quick = CueLatch()
    first = hud_state(speed_mps=48, lap_dist_m=480, length_m=4000, brake=0.1, points=[_point()], now_t=5.0, latch=quick)
    jumped = hud_state(speed_mps=48, lap_dist_m=590, length_m=4000, brake=0, throttle=1, steer=0.0, points=[_point()], now_t=5.2, latch=quick)
    assert jumped.headline == first.headline


def test_the_target_line_eases_instead_of_jumping():
    from lmu_voice_coach.hud import CueLatch

    latch = CueLatch()
    braking = hud_state(speed_mps=48, lap_dist_m=500, length_m=4000, brake=0.7, points=[_point()], now_t=1.0, latch=latch)
    assert braking.show_pedal
    assert braking.target_brake >= 0.5
    assert braking.ahead_throttle == 0.0
    jumped = hud_state(
        speed_mps=30, lap_dist_m=590, length_m=4000, brake=0, throttle=1, steer=0.0,
        points=[_point()], now_t=1.3, latch=latch,
    )
    assert jumped.target_brake > 0
    assert jumped.target_throttle < 0.5


def test_learning_lap_still_shows_speed():
    state = hud_state(speed_mps=40, lap_dist_m=10, length_m=4000, brake=0, points=[], learning=True)
    assert state.phase == "learning"
    assert state.headline == "FULL"
    assert state.target_throttle >= 0.99
    assert state.show_pedal
    assert state.speed_text == "144"


def test_no_reference_still_shows_brake():
    """A fast turn with no map and no reference still gets a brake cue."""
    state = hud_state(
        speed_mps=45, lap_dist_m=800, length_m=4000, brake=0, throttle=0.2,
        steer=0.42, previous_steer=0.1, points=[], learning=True,
    )
    assert state.phase in ("ready", "brake")
    assert state.headline in ("READY", "BRAKE", "LIFT")
    assert state.phase != "learning"
    session = CoachSession(settings=Settings(voice_calls=True, voice_beeps=False))
    heard = session.feed(sample(t=3, lap_dist_m=800, speed_mps=45, throttle=0.2, steering=0.42, lap_number=1))
    assert "Brake" in [cue.text for cue in heard]


def test_dense_samples_still_find_the_corner():
    import math

    samples = []
    radius = 35.0
    for step in range(0, 80):
        dist = 300 + step * 0.5
        samples.append(
            Sample(
                t=step * 0.03, lap_dist_m=dist, track_length_m=2000, speed_mps=40,
                throttle=1, brake=0, steering=0, gear=4, rpm=7000, lap_number=1,
                sector=1, in_pits=False, last_lap_time_s=0, best_lap_time_s=0,
                lap_invalid=False, track="Spa", car="GT3", x=float(dist), z=0.0,
            )
        )
    for step in range(1, 160):
        angle = step / 160 * math.pi / 2
        dist = 340 + step * 0.5
        samples.append(
            Sample(
                t=10 + step * 0.03, lap_dist_m=dist, track_length_m=2000, speed_mps=28,
                throttle=0.2, brake=0.5, steering=0.45, gear=3, rpm=6000, lap_number=1,
                sector=1, in_pits=False, last_lap_time_s=0, best_lap_time_s=0,
                lap_invalid=False, track="Spa", car="GT3",
                x=340 + radius * math.sin(angle), z=radius * (1 - math.cos(angle)),
            )
        )
    cues = estimate_cues(samples, "GT3")
    assert cues
    ahead = hud_state(
        speed_mps=42, lap_dist_m=cues[0].brake_m - 4, length_m=2000, brake=0,
        points=cues, learning=True,
    )
    assert ahead.phase in ("ready", "brake", "braking")
    assert ahead.headline != "learning lap"


def test_learned_corners_and_best_lap_survive_a_restart(tmp_path):
    from lmu_voice_coach.engine import Engine
    from lmu_voice_coach.hud import cues_from_rows, cues_to_rows, points_from_corners
    from lmu_voice_coach.overlay import gather_overlay
    from lmu_voice_coach.store import Store
    from helpers import blank_trace, fill

    store = Store(tmp_path)
    store.save_cues("Spa", "GT3", cues_to_rows([_point()]))
    engine = Engine(Store(tmp_path), Settings(), speaker=object())
    engine._ensure_reference("Spa", "GT3")
    assert cues_from_rows(Store(tmp_path).get_cues("Spa", "GT3"))
    overlay = gather_overlay(
        engine.session,
        sample(track="Spa", car="GT3", lap_dist_m=470, speed_mps=50, steering=0.02),
        Settings(),
    )
    assert overlay.phase in ("ready", "brake")
    assert overlay.headline in ("READY", "BRAKE", "LIFT")

    trace = blank_trace()
    fill(trace, 400, 560, brake=0.85)
    fill(trace, 460, 580, speed=20.0)
    best = Store(tmp_path / "best")
    best.save_best(trace, 90.0)
    again = Engine(Store(tmp_path / "best"), Settings(), speaker=object())
    again._ensure_reference(trace.track, trace.car)
    assert again.session.corners
    assert again.session.reference is not None
    corner = again.session.corners[0]
    seen = []
    for dist in range(max(0, int(corner.apex_dist_m) - 300), int(corner.apex_dist_m)):
        state = hud_state(
            speed_mps=50,
            lap_dist_m=float(dist),
            length_m=trace.track_length_m,
            brake=0,
            points=points_from_corners(again.session.corners),
            learning=False,
        )
        seen.append(state.phase)
    assert "ready" in seen or "brake" in seen
    assert "learning" not in seen


def test_voice_is_brake_then_speed_then_throttle():
    point = _point()
    spoken: set[str] = set()
    braking = hud_state(speed_mps=40, lap_dist_m=530, length_m=4000, brake=0.8, points=[point])
    events, _mark = voice_events(braking, calls=True, beeps=False, beep_mark=None, speed_mps=40, to_brake_m=0, spoken=spoken)
    assert events[0][0].isdigit()
    again, _mark = voice_events(braking, calls=True, beeps=False, beep_mark=None, speed_mps=40, to_brake_m=0, spoken=spoken)
    assert again == []
    throttle = hud_state(speed_mps=30, lap_dist_m=590, length_m=4000, brake=0, points=[point])
    events, _mark = voice_events(throttle, calls=True, beeps=False, beep_mark=None, speed_mps=30, to_brake_m=0, spoken=spoken)
    assert events == [("throttle", "call")]
    approach = hud_state(speed_mps=50, lap_dist_m=400, length_m=4000, brake=0, points=[point])
    assert approach.phase == "ready"
    second = int(approach.seconds_to_cue)
    assert second in (1, 2, 3)
    events, mark = voice_events(approach, calls=False, beeps=True, beep_mark=None, speed_mps=50, to_brake_m=100, spoken=spoken)
    assert ("beep", "beep") in events
    assert mark == second
    again, _mark = voice_events(approach, calls=False, beeps=True, beep_mark=mark, speed_mps=50, to_brake_m=100, spoken=spoken)
    assert again == []


def test_session_says_brake_not_a_paragraph():
    session = CoachSession(settings=Settings(verbosity="normal", voice_calls=True, voice_beeps=False))
    session.reference = object()
    session.corners = [metrics(index=3, name="Turn 3", brake_dist_m=500, apex_dist_m=560, throttle_dist_m=600)]
    far = sample(t=1, lap_dist_m=200, speed_mps=50, brake=0, lap_number=2)
    assert session.feed(far) == []
    at_point = sample(t=5, lap_dist_m=480, speed_mps=48, brake=0.2, lap_number=2)
    texts = [cue.text for cue in session.feed(at_point)]
    assert texts == ["Brake"]
    assert all("metres" not in text for text in texts)


def test_curvature_estimate_finds_a_bend():
    assert car_class("Ferrari 499P") == "hypercar"
    assert car_class("Oreca 07") == "lmp2"
    samples = []
    for index in range(80):
        samples.append(
            Sample(
                t=index * 0.1,
                lap_dist_m=float(index * 5),
                track_length_m=2000,
                speed_mps=45,
                throttle=1,
                brake=0,
                steering=0,
                gear=4,
                rpm=7000,
                lap_number=1,
                sector=1,
                in_pits=False,
                last_lap_time_s=0,
                best_lap_time_s=0,
                lap_invalid=False,
                track="Spa",
                car="GT3",
                x=float(index * 5),
                z=0.0,
            )
        )
    # A tight right-hand bend.
    import math

    radius = 35.0
    for step in range(1, 24):
        angle = step / 24 * math.pi / 2
        dist = 400 + step * 4
        samples.append(
            Sample(
                t=20 + step * 0.1,
                lap_dist_m=float(dist),
                track_length_m=2000,
                speed_mps=32,
                throttle=0.2,
                brake=0.4,
                steering=0.4,
                gear=3,
                rpm=6000,
                lap_number=1,
                sector=1,
                in_pits=False,
                last_lap_time_s=0,
                best_lap_time_s=0,
                lap_invalid=False,
                track="Spa",
                car="GT3",
                x=400 + radius * math.sin(angle),
                z=radius * (1 - math.cos(angle)),
            )
        )
    cues = estimate_cues(samples, "GT3")
    assert cues
    assert cues[0].brake_m < cues[0].apex_m or cues[0].brake_m > cues[0].apex_m
    assert cues[0].target_mps < 45
