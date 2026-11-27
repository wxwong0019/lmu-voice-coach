"""Adversarial checks the safe-speed cue did not have.

A straight, a noisy yaw spike, a slow class, a first lap with no map,
and the same corner on the next lap.
"""

import math

from lmu_voice_coach.coach import CoachSession
from lmu_voice_coach.hud import (
    CLASS_G,
    CueLatch,
    car_class,
    estimate_cues,
    grip_speed,
    hud_state,
    merge_cues,
    speed_over_radius,
)
from lmu_voice_coach.hud import CuePoint
from lmu_voice_coach.models import Sample, Settings

from helpers import sample


RADIUS = 80.0
CORNER_AT = 400.0
LENGTH = 2000.0
LAT = CLASS_G["gt3"][1] * 9.81


def _frame(dist, speed, lap, t, yaw=0.0, steer=0.0, slip=0.0, brake=0.0, car="GT3"):
    if dist <= CORNER_AT:
        x, z = dist, 0.0
    else:
        angle = (dist - CORNER_AT) / RADIUS
        x = CORNER_AT + RADIUS * math.sin(angle)
        z = RADIUS * (1.0 - math.cos(angle))
    return sample(
        t=t,
        lap_dist_m=dist,
        track_length_m=LENGTH,
        speed_mps=speed,
        throttle=0.8 if brake < 0.05 else 0.0,
        brake=brake,
        steering=steer,
        lap_number=lap,
        track="Fuji",
        car=car,
        x=x,
        z=z,
        yaw_rate=yaw,
        rear_slip=slip,
        lat_g=(speed * yaw) / 9.81,
    )


def _lap(lap, speed, start_t):
    frames = []
    dist = 20.0
    t = start_t
    while dist < 620:
        on_arc = dist > CORNER_AT
        yaw = (speed / RADIUS) if on_arc else 0.0
        steer = 0.35 if on_arc else 0.0
        frames.append(_frame(dist, speed, lap, t, yaw=yaw, steer=steer))
        dist += 4.0
        t += 4.0 / speed
    return frames


def _words(frames):
    session = CoachSession(settings=Settings())
    out = []
    for frame in frames:
        session.feed(frame)
        state = session._last_hud
        out.append("" if state is None else state.headline)
    return out, session


def test_straight_and_a_low_speed_wobble_are_not_a_brake():
    straight = [
        sample(
            t=i * 0.05, lap_dist_m=i * 2.0, speed_mps=55, x=i * 2.0, z=0.0,
            yaw_rate=0.02 * math.sin(i), track_length_m=LENGTH, car="GT3",
        )
        for i in range(80)
    ]
    assert estimate_cues(straight, "GT3") == []
    # Crawling with a big yaw is a tight radius at a speed that does not need a brake.
    state = hud_state(
        speed_mps=10, lap_dist_m=100, length_m=LENGTH, brake=0, points=[],
        yaw_rate=1.5, steer=0.4, lat_g=1.2, learning=True,
    )
    assert state.headline not in ("BRAKE", "READY", "LIFT")
    assert speed_over_radius(10, 1.5) is False


def test_one_yaw_spike_does_not_latch_brake():
    latch = CueLatch()
    words = []
    for i in range(12):
        yaw = 0.55 if i == 4 else 0.02
        state = hud_state(
            speed_mps=50, lap_dist_m=100 + i * 2.5, length_m=LENGTH, brake=0,
            throttle=0.9, steer=0.02, yaw_rate=yaw, lat_g=0.2, points=[],
            now_t=i * 0.05, latch=latch, learning=True,
        )
        words.append(state.headline)
    assert "BRAKE" not in words
    assert "READY" not in words


def test_safe_speed_is_the_radius_not_the_speed_he_carried():
    limit = math.sqrt(LAT * RADIUS)
    # He was well under the limit. The corner is still the limit, not his speed.
    assert abs(grip_speed(20.0, 0.0, 1.0 / RADIUS, LAT) - limit) < 0.5
    # He was over it. The stored speed is the limit, not the speed he was sliding at.
    assert abs(grip_speed(55.0, 0.0, 1.0 / RADIUS, LAT) - limit) < 0.5


def test_a_spin_does_not_replace_the_corner_with_the_crash_speed():
    frames = _lap(0, 50.0, 0.0)
    # A spin kink a little after the real apex. Huge yaw, the car leaves the arc.
    spin = sample(
        t=30, lap_dist_m=560, track_length_m=LENGTH, speed_mps=12, brake=0,
        steering=0.6, lap_number=0, track="Fuji", car="GT3",
        x=CORNER_AT + 30, z=80, yaw_rate=2.4, rear_slip=12, lat_g=3.0,
    )
    clean = estimate_cues(frames, "GT3")
    cues = estimate_cues(frames + [spin], "GT3")
    assert clean and cues
    # The crash sample must not pull the corner down to the speed he spun at.
    assert min(point.target_mps for point in cues) > 15
    assert abs(min(point.target_mps for point in cues) - min(point.target_mps for point in clean)) < 3
    poisoned = CuePoint("T", 500, 520, 560, target_mps=30, entry_mps=50)
    tighter = CuePoint("T", 530, 560, 600, target_mps=22, entry_mps=50)
    merged = merge_cues([poisoned], [tighter])
    assert len(merged) == 1
    assert merged[0].target_mps == 22
    assert merged[0].apex_m == 560


def test_slow_class_is_slower_than_a_hypercar_on_the_same_bend():
    frames = _lap(0, 40.0, 0.0)
    gte = estimate_cues(frames, "Aston Martin GTE")
    hyper = estimate_cues(frames, "Ferrari 499P")
    assert car_class("Aston Martin GTE") == "gte"
    assert car_class("Ferrari 499P") == "hypercar"
    assert gte and hyper
    assert gte[0].target_mps < hyper[0].target_mps * 0.9
    # 160 m radius at 50 m/s. A slow car is over that; a hypercar still has margin.
    yaw = 50.0 / 160.0
    assert speed_over_radius(50, yaw, lat_limit_g=1.05) is True
    assert speed_over_radius(50, yaw, lat_limit_g=CLASS_G["hypercar"][1]) is False


def test_first_lap_warns_when_curvature_builds_and_lap_two_warns_early():
    lap1 = _lap(0, 50.0, 0.0)
    words, session = _words(lap1)
    assert not session.corners
    # Nothing on the straight. Once he is on the arc at this speed the
    # required lateral g fills the circle, so the card does not say BRAKE
    # there. The corner is still learned, and the next lap warns on the
    # straight, before the pedal.
    straight = [word for frame, word in zip(lap1, words) if frame.lap_dist_m < CORNER_AT - 10]
    assert "BRAKE" not in straight and "READY" not in straight and "LIFT" not in straight
    on_arc = [
        word
        for frame, word in zip(lap1, words)
        if frame.lap_dist_m >= CORNER_AT
    ]
    assert on_arc
    assert "BRAKE" not in on_arc
    assert session._persistent_cues

    lap2 = _lap(1, 50.0, 40.0)
    words2, session2 = _words(lap1 + lap2)
    learned = session2._persistent_cues
    assert learned
    limit = math.sqrt(LAT * RADIUS)
    assert min(point.target_mps for point in learned) < limit * 1.25
    early = [
        frame.lap_dist_m
        for frame, word in zip(lap2, words2[len(lap1):])
        if word in ("BRAKE", "READY", "LIFT") and frame.brake < 0.05
    ]
    assert early, "lap 2 had no brake word before the pedal"
    # Ahead of the corner, with the pedal still up. A cue at the arc is too late.
    assert min(early) < CORNER_AT - 15
