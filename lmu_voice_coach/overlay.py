"""What the track overlay shows. No window, no drawing.

The coaching loop only copies an OverlayInputs value. The window turns
that into an OverlayFrame on its own timer and skips the redraw when the
signature has not changed.
"""

from __future__ import annotations

import math
import time
from dataclasses import dataclass, replace

from .models import Settings, display_speed
from .trace import LapTrace, forward_m, signed_delta_m

# Bar runs from empty at this many metres out to full at the brake point.
LOOKAHEAD_M = 160.0
# Same phrase the voice uses, shown once the corner is this close.
APPROACH_M = 230.0
# Keep the marker full for a few metres after the brake point, then move on.
HOLD_PAST_M = 12.0
# How long the line the voice just spoke stays on the glass.
TIP_STICK_S = 4.0
MIN_SCALE = 0.6
MAX_SCALE = 2.0
MIN_OPACITY = 0.35
MAX_OPACITY = 1.0
DEFAULT_HOTKEY = "F8"
HOTKEYS = tuple(f"F{index}" for index in range(1, 13))


def clamp_scale(value: float) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return 1.0
    if math.isnan(number) or math.isinf(number):
        return 1.0
    return min(MAX_SCALE, max(MIN_SCALE, number))


def clamp_opacity(value: float) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return 0.88
    if math.isnan(number) or math.isinf(number):
        return 0.88
    return min(MAX_OPACITY, max(MIN_OPACITY, number))


def normalise_hotkey(value: object) -> str:
    text = str(value or "").strip().upper()
    if text in HOTKEYS:
        return text
    return DEFAULT_HOTKEY


def clamp_position(value: object, default: int = 80) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return min(10000, max(-200, number))


@dataclass(frozen=True, slots=True)
class OverlayInputs:
    """Plain numbers copied off the coaching thread. Immutable."""

    last_tip: str = ""
    last_tip_age_s: float | None = None
    plan_phrase: str = ""
    corner_name: str = ""
    target_speed_mps: float = 0.0
    distance_to_brake_m: float | None = None
    throttle: float = 0.0
    brake: float = 0.0
    lap_elapsed_s: float | None = None
    reference_elapsed_s: float | None = None
    speed_unit: str = "km/h"
    speed_mps: float = 0.0
    lap_dist_m: float = 0.0
    track_length_m: float = 0.0
    learning: bool = False
    phase: str = "learning"
    headline: str = ""
    hint: str = ""
    next_line: str = ""
    bar_fill: float = 0.0
    bar_label: str = ""
    brake_guide: float = 0.0
    accent: str = "neutral"
    live_brake: float = 0.0
    target_brake: float = 0.0
    brake_match: str = "dim"
    show_brake_bar: bool = False
    draw_arrow: bool = False
    live_throttle: float = 0.0
    target_throttle: float = 0.0
    show_throttle_bar: bool = False
    throttle_match: str = "dim"
    ahead_brake: float = 0.0
    ahead_throttle: float = 0.0
    pedal_match: str = "dim"
    show_pedal: bool = False
    reason: str = ""


@dataclass(frozen=True, slots=True)
class OverlayFrame:
    tip: str
    corner_name: str
    target_speed_text: str
    distance_m: float | None
    marker_fill: float
    marker_label: str
    throttle: float
    brake: float
    delta_s: float | None
    delta_text: str
    delta_kind: str  # ahead, behind, even, none


def cumulative_time(trace: LapTrace) -> list[float]:
    """Seconds to reach each distance bin, from the start line. Built once per lap."""
    count = trace.bin_count()
    elapsed = [0.0] * count
    if count == 0 or trace.bin_m <= 0:
        return elapsed
    total = 0.0
    step = trace.bin_m
    for index in range(count):
        elapsed[index] = total
        total += step / max(trace.speed[index], 1.0)
    return elapsed


def elapsed_at(cum: list[float], dist_m: float, bin_m: float, length: float) -> float:
    count = len(cum)
    if count == 0 or bin_m <= 0 or length <= 0:
        return 0.0
    pos = (dist_m % length) / bin_m
    if pos >= count:
        pos = count - 1e-6
    index = int(pos)
    if index >= count - 1:
        return cum[-1]
    frac = pos - index
    return cum[index] + (cum[index + 1] - cum[index]) * frac


def marker_fill(distance_m: float, lookahead_m: float = LOOKAHEAD_M) -> float:
    if lookahead_m <= 0 or distance_m <= 0:
        return 1.0
    if distance_m >= lookahead_m:
        return 0.0
    return 1.0 - distance_m / lookahead_m


def choose_tip(
    last_tip: str,
    plan_phrase: str,
    distance_m: float | None,
    last_tip_age_s: float | None = None,
    approach_m: float = APPROACH_M,
    stick_s: float = TIP_STICK_S,
) -> str:
    """The line on the glass is the line the voice says.

    A tip spoken in the last few seconds stays up, because that is the current
    sentence. After it ages out, the approach shows the next planned phrase,
    which is the same sentence the voice will use.
    """
    if last_tip and last_tip_age_s is not None and 0.0 <= last_tip_age_s <= stick_s:
        return last_tip
    if plan_phrase and distance_m is not None and distance_m <= approach_m:
        return plan_phrase
    if last_tip:
        return last_tip
    return plan_phrase or ""


def live_delta_s(lap_elapsed_s: float | None, reference_elapsed_s: float | None) -> float | None:
    if lap_elapsed_s is None or reference_elapsed_s is None:
        return None
    if lap_elapsed_s < 0.3:
        return None
    return lap_elapsed_s - reference_elapsed_s


def format_delta(delta_s: float | None) -> str:
    if delta_s is None or math.isnan(delta_s) or math.isinf(delta_s):
        return "—"
    shown = max(-99.9, min(99.9, delta_s))
    return f"{shown:+.2f}"


def delta_kind(delta_s: float | None) -> str:
    if delta_s is None or math.isnan(delta_s) or math.isinf(delta_s):
        return "none"
    if delta_s > 0.02:
        return "behind"
    if delta_s < -0.02:
        return "ahead"
    return "even"


def _pedal(value: float) -> float:
    if value != value:  # NaN
        return 0.0
    return min(1.0, max(0.0, float(value)))


def frame_from_inputs(inputs: OverlayInputs) -> OverlayFrame:
    distance = inputs.distance_to_brake_m
    fill = 0.0 if distance is None else marker_fill(distance)
    if distance is None:
        label = ""
    elif distance <= 0.5:
        label = "now"
    else:
        label = f"{int(math.floor(distance + 0.5))} m"
    speed = ""
    if inputs.corner_name and inputs.target_speed_mps > 0:
        speed = f"{display_speed(inputs.target_speed_mps, inputs.speed_unit)} {inputs.speed_unit}"
    delta = live_delta_s(inputs.lap_elapsed_s, inputs.reference_elapsed_s)
    return OverlayFrame(
        tip=choose_tip(inputs.last_tip, inputs.plan_phrase, distance, inputs.last_tip_age_s),
        corner_name=inputs.corner_name,
        target_speed_text=speed,
        distance_m=distance,
        marker_fill=fill,
        marker_label=label,
        throttle=_pedal(inputs.throttle),
        brake=_pedal(inputs.brake),
        delta_s=delta,
        delta_text=format_delta(delta),
        delta_kind=delta_kind(delta),
    )


def frame_signature(frame: OverlayFrame) -> tuple:
    """Coarse enough that a 25 Hz poll does not redraw an unchanged panel."""
    return (
        frame.tip,
        frame.corner_name,
        frame.target_speed_text,
        frame.delta_text,
        round(frame.marker_fill, 2),
        frame.marker_label,
        round(frame.throttle, 2),
        round(frame.brake, 2),
    )


def select_brake(corners, lap_dist_m: float, length_m: float, hold_m: float = HOLD_PAST_M):
    """Next reference brake point, or the one just reached.

    Returns (corner, metres_until_it). Metres is 0 while the car is on the
    point and for a few metres after it. None when there is no corner.
    """
    if not corners or length_m <= 0:
        return None
    held = None
    upcoming = None
    for corner in corners:
        delta = signed_delta_m(corner.brake_dist_m, lap_dist_m, length_m)
        if -hold_m <= delta <= 0:
            if held is None or delta > held[0]:
                held = (delta, corner)
        elif delta > 0:
            if upcoming is None or delta < upcoming[0]:
                upcoming = (delta, corner)
    if held is not None:
        return held[1], 0.0
    if upcoming is not None:
        return upcoming[1], upcoming[0]
    corner = min(corners, key=lambda item: forward_m(lap_dist_m, item.brake_dist_m, length_m))
    return corner, forward_m(lap_dist_m, corner.brake_dist_m, length_m)


def _lap_clock(samples, sample) -> tuple[float | None, float | None]:
    """Elapsed seconds and the distance where this lap's samples began.

    A lap joined in the middle has no honest delta, so the clock stays off
    until the trace includes the start line.
    """
    if sample is None or not samples:
        return None, None
    start = samples[0]
    if start.lap_dist_m > 80:
        return None, None
    elapsed = sample.t - start.t
    if elapsed < 0:
        return None, None
    if sample.lap_dist_m + 1 < start.lap_dist_m:
        return None, None
    return elapsed, start.lap_dist_m


def _corner_name(points, dist: float, length: float) -> str:
    if not points:
        return ""
    from .hud import _active

    chosen, _brake, _apex, _throttle = _active(points, dist, length)
    return chosen.name


def _throttle_delay(session, points, dist: float, length: float) -> float:
    return float(getattr(session, "_throttle_delay", {}).get(_corner_name(points, dist, length), 0.0))


def _force_gentle(session, points, dist: float, length: float) -> bool:
    return _corner_name(points, dist, length) in getattr(session, "_throttle_gentle", set())


def _slip_rising(session, sample) -> bool:
    from .coach import rear_slip_rising

    return rear_slip_rising(session, sample)


def _off_now(session, sample) -> bool:
    if sample is None:
        return False
    tracker = getattr(session, "off_track", None)
    if tracker is None or not hasattr(tracker, "update"):
        from .coach import past_the_edge

        return past_the_edge(sample)
    return bool(tracker.update(sample))


def _lead_extra(session, points, dist: float, length: float) -> float:
    if not points:
        return 0.0
    from .hud import _active

    chosen, _brake, _apex, _throttle = _active(points, dist, length)
    return float(getattr(session, "_brake_earlier", {}).get(chosen.name, 0.0))


def gather_overlay(session, sample, settings: Settings, cumtime: list[float] | None = None) -> OverlayInputs:
    """Read the session once. Call this from the paint step, not from feed()."""
    from .hud import CLASS_G, class_from_telemetry, hud_state, learned_max_decel, refresh_cues

    last_tip = session.last_tip or ""
    age = None
    if sample is not None and last_tip:
        age = sample.t - session.last_tip_t
    unit = settings.speed_unit if settings.speed_unit in ("km/h", "mph") else "km/h"
    speed = 0.0 if sample is None else sample.speed_mps
    dist = 0.0 if sample is None else sample.lap_dist_m
    length = 0.0 if sample is None else sample.track_length_m
    points = refresh_cues(session, sample)
    learning = sample is not None and not session.corners and not points
    reference_brake = None
    reference_speed = None
    reference_throttle = None
    max_decel = None
    ref = getattr(session, "reference", None)
    if sample is not None and ref is not None and getattr(ref, "brake", None) and getattr(ref, "speed", None):
        index = ref.index_of(sample.lap_dist_m)
        reference_brake = float(ref.brake[index])
        reference_speed = float(ref.speed[index])
        if getattr(ref, "throttle", None):
            reference_throttle = float(ref.throttle[index])
        max_decel = learned_max_decel(ref.speed, ref.brake, ref.bin_m)
    state = hud_state(
        speed_mps=speed,
        lap_dist_m=dist,
        length_m=length,
        brake=0.0 if sample is None else sample.brake,
        points=points,
        unit=unit,
        learning=learning or not points,
        reference_brake=reference_brake,
        reference_speed=reference_speed,
        reference_throttle=reference_throttle,
        max_decel=max_decel,
        lead_s=getattr(settings, "brake_lead_s", 0.5),
        aggression=getattr(settings, "aggression", 0.85),
        lat_limit_g=CLASS_G[class_from_telemetry("" if sample is None else getattr(sample, "vehicle_class", ""), "" if sample is None else sample.car)[1]][1],
        decel_g=CLASS_G[class_from_telemetry("" if sample is None else getattr(sample, "vehicle_class", ""), "" if sample is None else sample.car)[1]][0],
        curve=getattr(session, "_speed_curve", None),
        extra_m=_lead_extra(session, points, dist, length),
        throttle=0.0 if sample is None else sample.throttle,
        steer=0.0 if sample is None else sample.steering,
        previous_steer=getattr(session, "_last_steer", None),
        yaw_rate=0.0 if sample is None else sample.yaw_rate,
        rear_slip=0.0 if sample is None else sample.rear_slip,
        front_slip=0.0 if sample is None else sample.front_slip,
        lat_g=0.0 if sample is None else sample.lat_g,
        slip_rising=False if sample is None else _slip_rising(session, sample),
        throttle_delay_m=_throttle_delay(session, points, dist, length),
        force_gentle=_force_gentle(session, points, dist, length),
        now_t=None if sample is None else sample.t,
        latch=getattr(session, "_cue_latch", None),
        in_pits=False if sample is None else sample.in_pits,
        gear=1 if sample is None else sample.gear,
        off_track=_off_now(session, sample),
    )
    if time.monotonic() < float(getattr(session, "_mark_until", 0) or 0):
        state = replace(state, headline="MARKED", hint="", accent="amber", next_line="")
    hud_fields = dict(
        speed_mps=speed,
        lap_dist_m=dist,
        track_length_m=length,
        learning=learning or not points,
        phase=state.phase,
        headline=state.headline,
        hint=state.hint,
        next_line=state.next_line,
        bar_fill=state.bar_fill,
        bar_label=state.bar_label,
        brake_guide=state.brake_guide,
        accent=state.accent,
        live_brake=state.live_brake,
        target_brake=state.target_brake,
        brake_match=state.brake_match,
        show_brake_bar=state.show_brake_bar,
        draw_arrow=state.draw_arrow,
        live_throttle=state.live_throttle,
        target_throttle=state.target_throttle,
        show_throttle_bar=state.show_throttle_bar,
        throttle_match=state.throttle_match,
        ahead_brake=state.ahead_brake,
        ahead_throttle=state.ahead_throttle,
        pedal_match=state.pedal_match,
        show_pedal=state.show_pedal,
        reason=state.reason,
    )
    if sample is None or sample.track_length_m <= 100 or not points:
        return OverlayInputs(
            last_tip=last_tip,
            last_tip_age_s=age,
            throttle=0.0 if sample is None else sample.throttle,
            brake=0.0 if sample is None else sample.brake,
            speed_unit=unit,
            **hud_fields,
        )
    picked = select_brake(session.corners, sample.lap_dist_m, sample.track_length_m) if session.corners else None
    if picked is None:
        point = points[0]
        return OverlayInputs(
            last_tip=last_tip,
            last_tip_age_s=age,
            corner_name=point.name,
            target_speed_mps=point.target_mps,
            throttle=sample.throttle,
            brake=sample.brake,
            speed_unit=unit,
            **hud_fields,
        )
    corner, distance = picked
    plan = session.plan.get(corner.index) if session.plan else None
    phrase = plan.phrase if plan is not None else ""
    lap_elapsed, start_dist = _lap_clock(session.builder.samples, sample)
    reference_elapsed = None
    ref = session.reference
    if (
        lap_elapsed is not None
        and start_dist is not None
        and cumtime
        and isinstance(ref, LapTrace)
    ):
        now = elapsed_at(cumtime, sample.lap_dist_m, ref.bin_m, ref.track_length_m)
        started = elapsed_at(cumtime, start_dist, ref.bin_m, ref.track_length_m)
        reference_elapsed = max(0.0, now - started)
    return OverlayInputs(
        last_tip=last_tip,
        last_tip_age_s=age,
        plan_phrase=phrase,
        corner_name=corner.name,
        target_speed_mps=corner.min_speed_mps,
        distance_to_brake_m=distance,
        throttle=sample.throttle,
        brake=sample.brake,
        lap_elapsed_s=lap_elapsed,
        reference_elapsed_s=reference_elapsed,
        speed_unit=unit,
        **hud_fields,
    )
