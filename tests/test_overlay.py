"""Overlay state: what the glass shows. No window is opened."""

import json

from lmu_voice_coach.coach import CoachSession
from lmu_voice_coach.engine import Engine
from lmu_voice_coach.models import Settings, Tip
from lmu_voice_coach.overlay import (
    APPROACH_M,
    LOOKAHEAD_M,
    OverlayInputs,
    choose_tip,
    clamp_opacity,
    clamp_scale,
    cumulative_time,
    elapsed_at,
    format_delta,
    frame_from_inputs,
    frame_signature,
    gather_overlay,
    live_delta_s,
    marker_fill,
    normalise_hotkey,
    select_brake,
)
from lmu_voice_coach.store import Store

from helpers import blank_trace, metrics, sample


PHRASE = "Turn 3: brake 12 metres later"


def _session() -> CoachSession:
    session = CoachSession(settings=Settings())
    session.reference = blank_trace(bins=400, bin_m=2.0, speed=50.0)
    session.corners = [
        metrics(index=3, name="Turn 3", brake_dist_m=500.0, min_speed_mps=30.0),
        metrics(index=4, name="Turn 4", brake_dist_m=1500.0, min_speed_mps=25.0),
    ]
    session.plan = {
        3: Tip("brake_later", PHRASE, 0.3, "Turn 3", 12),
        4: Tip("wide_apex", "Turn 4: you're wide at the apex", 0.2, "Turn 4", 2),
    }
    session.last_tip = "new best, 1:40.0"
    session.last_tip_t = 0.0
    return session


def test_overlay_is_off_by_default_and_settings_roundtrip(tmp_path):
    fresh = Settings()
    assert fresh.overlay_enabled is False
    assert fresh.overlay_hotkey == "F8"
    assert fresh.overlay_scale == 1.0

    store = Store(tmp_path)
    store.settings_path.write_text(json.dumps({"muted": True, "verbosity": "quiet"}), encoding="utf-8")
    old = store.load_settings()
    assert old.overlay_enabled is False
    assert old.muted is True
    assert old.verbosity == "quiet"

    store.save_settings(
        Settings(
            overlay_enabled=True,
            overlay_x=320,
            overlay_y=-20,
            overlay_scale=1.4,
            overlay_opacity=0.5,
            overlay_hotkey="f9",
        )
    )
    loaded = store.load_settings()
    assert loaded.overlay_enabled is True
    assert loaded.overlay_x == 320
    assert loaded.overlay_y == -20
    assert loaded.overlay_scale == 1.4
    assert loaded.overlay_opacity == 0.5
    assert loaded.overlay_hotkey == "F9"


def test_bad_overlay_settings_are_clamped(tmp_path):
    store = Store(tmp_path)
    store.settings_path.write_text(
        json.dumps(
            {
                "overlay_enabled": "yes",
                "overlay_scale": 9,
                "overlay_opacity": 0,
                "overlay_hotkey": "Ctrl+F8",
                "overlay_x": "nope",
                "overlay_y": 80000,
            }
        ),
        encoding="utf-8",
    )
    loaded = store.load_settings()
    assert loaded.overlay_enabled is False
    assert loaded.overlay_scale == clamp_scale(9) == 2.0
    assert loaded.overlay_opacity == clamp_opacity(0) == 0.35
    assert loaded.overlay_hotkey == normalise_hotkey("Ctrl+F8") == "F8"
    assert loaded.overlay_x == 80
    assert loaded.overlay_y == 10000
    assert normalise_hotkey(" F12 ") == "F12"
    assert clamp_scale(float("nan")) == 1.0


def test_brake_marker_picks_the_point_ahead_and_holds_it():
    corners = [
        metrics(index=3, name="Turn 3", brake_dist_m=500.0),
        metrics(index=4, name="Turn 4", brake_dist_m=1500.0),
    ]
    far, distance = select_brake(corners, 100.0, 4000.0)
    assert far.name == "Turn 3"
    assert distance == 400.0
    assert marker_fill(distance) == 0.0

    close, distance = select_brake(corners, 420.0, 4000.0)
    assert close.name == "Turn 3"
    assert distance == 80.0
    assert abs(marker_fill(distance) - (1.0 - 80.0 / LOOKAHEAD_M)) < 1e-9

    on_it, distance = select_brake(corners, 505.0, 4000.0)
    assert on_it.name == "Turn 3"
    assert distance == 0.0
    assert marker_fill(distance) == 1.0

    nxt, distance = select_brake(corners, 520.0, 4000.0)
    assert nxt.name == "Turn 4"
    assert distance == 980.0

    wrapped, distance = select_brake([metrics(brake_dist_m=100.0, name="Turn 1")], 3900.0, 4000.0)
    assert wrapped.name == "Turn 1"
    assert distance == 200.0
    assert select_brake([], 10.0, 4000.0) is None


def test_tip_matches_the_voice_then_the_next_phrase():
    assert choose_tip("ease the brake, the fronts are locking", PHRASE, 80.0, last_tip_age_s=0.4) == (
        "ease the brake, the fronts are locking"
    )
    assert choose_tip("new best, 1:40.0", PHRASE, 80.0, last_tip_age_s=30.0) == PHRASE
    assert choose_tip("new best, 1:40.0", PHRASE, APPROACH_M + 50, last_tip_age_s=30.0) == "new best, 1:40.0"
    assert choose_tip("", PHRASE, 1000.0, last_tip_age_s=None) == PHRASE
    assert choose_tip("", "", None) == ""


def test_live_delta_and_frame_use_the_reference_clock():
    session = _session()
    cum = cumulative_time(session.reference)
    assert cum[0] == 0.0
    assert abs(elapsed_at(cum, 200.0, 2.0, 800.0) - 4.0) < 1e-6

    start = sample(t=0.0, lap_dist_m=0.0, throttle=0.2, brake=0.0)
    now = sample(t=8.4, lap_dist_m=400.0, throttle=0.15, brake=0.62)
    session.builder.samples = [start, now]
    session.last_tip_t = 0.0
    frame = frame_from_inputs(gather_overlay(session, now, Settings(), cum))
    expected = live_delta_s(8.4, elapsed_at(cum, 400.0, 2.0, 800.0))
    assert frame.delta_s == expected
    assert frame.delta_text == format_delta(expected)
    assert frame.delta_kind == "behind"
    assert frame.tip == PHRASE
    assert frame.corner_name == "Turn 3"
    assert frame.target_speed_text == "108 km/h"
    assert frame.marker_label == "100 m"
    assert abs(frame.marker_fill - marker_fill(100.0)) < 1e-9
    assert frame.brake == 0.62
    assert frame.throttle == 0.15

    session.last_tip = "ease the brake, the fronts are locking"
    session.last_tip_t = 8.0
    warning = frame_from_inputs(gather_overlay(session, now, Settings(), cum))
    assert warning.tip == "ease the brake, the fronts are locking"

    session.builder.samples = [sample(t=0.0, lap_dist_m=200.0), now]
    missed = frame_from_inputs(gather_overlay(session, now, Settings(speed_unit="mph"), cum))
    assert missed.delta_s is None
    assert missed.delta_text == "—"
    assert missed.delta_kind == "none"
    assert missed.target_speed_text.endswith("mph")


def test_redraw_signature_ignores_tiny_pedal_noise():
    left = frame_from_inputs(OverlayInputs(last_tip=PHRASE, throttle=0.501, brake=0.204, last_tip_age_s=1.0))
    right = frame_from_inputs(OverlayInputs(last_tip=PHRASE, throttle=0.504, brake=0.196, last_tip_age_s=1.0))
    moved = frame_from_inputs(OverlayInputs(last_tip=PHRASE, throttle=0.56, brake=0.204, last_tip_age_s=1.0))
    assert frame_signature(left) == frame_signature(right)
    assert frame_signature(left) != frame_signature(moved)
    assert frame_from_inputs(OverlayInputs(throttle=1.4, brake=-0.2)).throttle == 1.0
    assert frame_from_inputs(OverlayInputs(throttle=1.4, brake=-0.2)).brake == 0.0


def test_engine_builds_overlay_state_only_while_enabled(tmp_path):
    engine = Engine(Store(tmp_path), Settings(), object())
    engine.session = _session()
    now = sample(t=4.5, lap_dist_m=400.0, throttle=0.4, brake=0.1)
    engine.session.builder.samples = [sample(t=0.0, lap_dist_m=0.0), now]
    engine._paint(now, "live", True, [])
    assert engine.copy_overlay().corner_name == ""
    assert engine.copy_overlay().plan_phrase == ""

    engine.settings.overlay_enabled = True
    engine._paint(now, "live", True, [])
    overlay = engine.copy_overlay()
    assert overlay.plan_phrase == PHRASE
    assert overlay.corner_name == "Turn 3"
    assert overlay.distance_to_brake_m == 100.0
    again = engine._reference_cumtime()
    assert again is engine._reference_cumtime()
    assert engine.copy_snapshot().overlay is overlay
