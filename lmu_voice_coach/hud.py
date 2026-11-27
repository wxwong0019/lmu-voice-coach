"""Glanceable brake and throttle cues. No window and no drawing.

The overlay and the short voice calls both use ``hud_state``. Before a
reference lap exists, corners are estimated from the driven path.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from .models import display_speed
from .trace import signed_delta_m

APPROACH_M = 250.0
BRAKE_FLASH_M = 12.0
READY_S = 3.0
DEFAULT_LEAD_S = 0.5
BEGINNER_DECEL = 0.85
# Below this the car is crawling; never keep a brake target.
SLOW_MPS = 30.0 / 3.6
SPEED_MARGIN_MPS = 1.0
# Class defaults: longitudinal g, lateral g. Conservative, not a setup sheet.
CLASS_G = {
    "hypercar": (2.3, 2.2),
    "lmp2": (2.0, 1.9),
    "gte": (1.55, 1.45),
    "gt3": (1.65, 1.55),
}


def car_class(name: str) -> str:
    text = (name or "").lower()
    if any(token in text for token in ("hyper", "499", "963", "9x8", "v-series")):
        return "hypercar"
    if any(token in text for token in ("lmp2", "oreca")):
        return "lmp2"
    if "gte" in text:
        return "gte"
    return "gt3"


@dataclass(frozen=True, slots=True)
class CuePoint:
    name: str
    brake_m: float
    apex_m: float
    throttle_m: float
    target_mps: float
    entry_mps: float
    peak_brake: float = 0.85


@dataclass(frozen=True, slots=True)
class HudState:
    phase: str
    speed_mps: float
    speed_text: str
    headline: str
    hint: str
    next_line: str
    bar_fill: float
    bar_label: str
    brake_guide: float
    accent: str  # red, green, amber, neutral
    target_mps: float
    corner_name: str
    live_brake: float = 0.0
    target_brake: float = 0.0
    brake_match: str = "dim"  # red under, amber over, green within 10%, dim hidden
    show_brake_bar: bool = False
    draw_arrow: bool = False
    seconds_to_cue: float = 0.0
    live_throttle: float = 0.0
    target_throttle: float = 0.0
    show_throttle_bar: bool = False
    throttle_match: str = "dim"


def _ahead(target: float, car: float, length: float) -> float:
    """Signed metres from the car to ``target``. Positive means still ahead."""
    if length <= 0:
        return target - car
    return signed_delta_m(target, car, length)


def _clamp01(value: float) -> float:
    if value != value:
        return 0.0
    return min(1.0, max(0.0, value))


def clamp_lead(value: object) -> float:
    """Seconds of warning before the car must already be braking. Default is beginner-friendly."""
    try:
        number = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return DEFAULT_LEAD_S
    if not math.isfinite(number):
        return DEFAULT_LEAD_S
    return min(1.2, max(0.2, number))


def usable_decel(max_decel: float | None, *, conservative: bool) -> float:
    capable = max_decel if max_decel and max_decel > 6.0 else CLASS_G["gt3"][0] * 9.81
    if conservative:
        return capable * BEGINNER_DECEL
    return capable


def stopping_metres(speed_mps: float, target_mps: float, decel: float) -> float:
    """Distance needed to slow from v to vt. Faster v needs more metres."""
    if speed_mps <= target_mps or decel <= 0.5:
        return 0.0
    return (speed_mps * speed_mps - target_mps * target_mps) / (2.0 * decel)


def brake_cue_metres(speed_mps: float, target_mps: float, decel: float, lead_s: float, extra_m: float = 0.0) -> float:
    """Metres before the apex where BRAKE appears. Grows with speed and reaction time."""
    return stopping_metres(speed_mps, target_mps, decel) + max(0.0, speed_mps) * clamp_lead(lead_s) + max(0.0, extra_m)


def brake_match(live: float, target: float) -> str:
    """Red when the pedal is more than 10% under the target, amber when over, green inside."""
    live = _clamp01(live)
    target = _clamp01(target)
    if live < target - 0.10:
        return "red"
    if live > target + 0.10:
        return "amber"
    return "green"


def learned_max_decel(speed: list[float], brake: list[float], bin_m: float) -> float | None:
    """Peak deceleration per unit of brake, from a reference trace. m/s^2 at full pedal."""
    if bin_m <= 0 or len(speed) < 3 or len(brake) != len(speed):
        return None
    best = 0.0
    for index in range(len(speed) - 1):
        pressed = brake[index]
        if pressed < 0.25:
            continue
        before = speed[index]
        after = speed[index + 1]
        if after >= before - 0.15:
            continue
        decel = (before * before - after * after) / (2.0 * bin_m)
        best = max(best, decel / pressed)
    return best if best > 6.0 else None


def target_brake_pressure(
    *,
    phase: str,
    to_brake: float,
    to_apex: float,
    speed_mps: float,
    target_mps: float,
    entry_mps: float,
    peak: float,
    reference_brake: float | None = None,
    reference_speed: float | None = None,
    max_decel: float | None = None,
) -> float:
    """Pedal required to arrive at vt, closed on current speed.

    a_req = (v^2 - vt^2) / (2d). A reference trace scales that demand against
    the reference speed at this distance; it is not replayed as a raw percentage.
    """
    del entry_mps, peak  # the closed loop uses speed and distance, not a fixed peak
    if phase not in ("ready", "approach", "brake", "braking"):
        return 0.0
    if speed_mps <= target_mps + SPEED_MARGIN_MPS or speed_mps < SLOW_MPS:
        return 0.0
    distance = to_apex if to_apex > 1.0 else max(to_brake, 1.0)
    distance = max(4.0, distance)
    required = max(0.0, (speed_mps * speed_mps - target_mps * target_mps) / (2.0 * distance))
    if required <= 0.4:
        return 0.0
    if reference_brake is not None and reference_speed is not None and reference_speed > target_mps + SPEED_MARGIN_MPS:
        # Already slower than the reference car was here: stop asking for brake.
        if speed_mps <= reference_speed:
            return 0.0
        reference_need = max(0.5, (reference_speed * reference_speed - target_mps * target_mps) / (2.0 * distance))
        return _clamp01(float(reference_brake) * required / reference_need)
    capable = usable_decel(max_decel, conservative=reference_brake is None)
    return _clamp01(required / capable)


def oversteer(steer: float, yaw_rate: float, speed_mps: float, rear_slip: float, lat_g: float) -> bool:
    """Rear slip, or yaw spinning faster than the wheel and speed would suggest."""
    if rear_slip > 4.0:
        return True
    expected = steer * min(1.0, max(speed_mps, 0.0) / 20.0)
    excess = abs(yaw_rate) - abs(expected)
    same_way = yaw_rate * steer >= 0 or abs(steer) < 0.08
    if excess > 0.35 and abs(yaw_rate) > 0.45 and same_way:
        return True
    return abs(lat_g) > 1.5 and rear_slip > 2.5


def throttle_advice(
    *,
    steer: float,
    previous_steer: float | None,
    yaw_rate: float,
    speed_mps: float,
    rear_slip: float,
    lat_g: float,
    reference_speed: float | None,
    to_throttle: float,
    delay_m: float,
    force_gentle: bool,
) -> tuple[str, float, str]:
    """Stage, target pedal, colour. Full only when the wheel is nearly straight and unwinding."""
    if oversteer(steer, yaw_rate, speed_mps, rear_slip, lat_g):
        hot = rear_slip > 6.0 or abs(yaw_rate) > 0.8
        return "ease", 0.12, "red" if hot else "amber"
    if reference_speed is not None and speed_mps > reference_speed + 2.0:
        return "wait", 0.0, "amber"
    if delay_m > 0 and to_throttle > -delay_m:
        return "gentle", 0.30, "green"
    lock = abs(steer)
    unwinding = previous_steer is None or lock <= abs(previous_steer) + 0.015
    if force_gentle or lock >= 0.20 or not unwinding:
        span = min(0.45, max(0.0, lock - 0.15))
        return "gentle", max(0.20, 0.40 - span), "green"
    if lock >= 0.15:
        return "more", 0.65, "green"
    return "full", 1.0, "green"


def hud_state(
    *,
    speed_mps: float,
    lap_dist_m: float,
    length_m: float,
    brake: float,
    points: list[CuePoint],
    unit: str = "km/h",
    learning: bool = False,
    reference_brake: float | None = None,
    reference_speed: float | None = None,
    max_decel: float | None = None,
    lead_s: float = DEFAULT_LEAD_S,
    extra_m: float = 0.0,
    throttle: float = 0.0,
    steer: float = 0.0,
    previous_steer: float | None = None,
    yaw_rate: float = 0.0,
    rear_slip: float = 0.0,
    lat_g: float = 0.0,
    throttle_delay_m: float = 0.0,
    force_gentle: bool = False,
) -> HudState:
    """One frame of the HUD. Always includes the current speed."""
    speed_text = str(display_speed(max(0.0, speed_mps), unit))
    if not points or length_m <= 100:
        return HudState(
            phase="learning",
            speed_mps=speed_mps,
            speed_text=speed_text,
            headline="learning lap" if learning or not points else speed_text,
            hint="speed",
            next_line="",
            bar_fill=0.0,
            bar_label="",
            brake_guide=0.0,
            accent="neutral",
            target_mps=0.0,
            corner_name="",
        )
    point, to_brake, to_apex, to_throttle = _active(points, lap_dist_m, length_m)
    target_text = str(display_speed(point.target_mps, unit))
    next_line = f"next: {point.name} in {max(0, int(to_apex))} m, brake at {max(0, int(to_brake))} m"
    decel = usable_decel(max_decel, conservative=reference_brake is None and reference_speed is None)
    already_slow = speed_mps <= point.target_mps + SPEED_MARGIN_MPS or speed_mps < SLOW_MPS
    cue_m = 0.0 if already_slow else brake_cue_metres(speed_mps, point.target_mps, decel, lead_s, extra_m)
    physics_m = stopping_metres(speed_mps, point.target_mps, decel)
    # to_cue is how far the BRAKE flash still is. It shrinks as speed rises.
    to_cue = to_apex - cue_m
    lookout = max(APPROACH_M, speed_mps * READY_S)
    zone = "cruise"
    if already_slow and to_apex > 0:
        zone = "braking"
    elif to_throttle > -25.0 and to_apex <= 0:
        zone = "throttle"
    elif to_apex <= 0:
        zone = "cruise"
    elif to_cue > lookout:
        zone = "cruise"
    elif to_cue > 0:
        zone = "ready"
    elif to_apex > physics_m:
        zone = "brake"
    else:
        zone = "braking"
    live = _clamp01(brake)
    target_pedal = target_brake_pressure(
        phase=zone,
        to_brake=to_brake,
        to_apex=to_apex,
        speed_mps=speed_mps,
        target_mps=point.target_mps,
        entry_mps=point.entry_mps,
        peak=point.peak_brake,
        reference_brake=reference_brake,
        reference_speed=reference_speed,
        max_decel=max_decel,
    )
    show_bar = zone in ("ready", "brake", "braking") and target_pedal > 0.04
    match = brake_match(live, target_pedal) if show_bar else "dim"
    pedal = dict(
        live_brake=live,
        target_brake=target_pedal if show_bar else 0.0,
        brake_match=match,
        show_brake_bar=show_bar,
        brake_guide=target_pedal if show_bar else 0.0,
    )
    seconds = max(0.0, to_cue) / max(speed_mps, 1.0)
    if zone == "cruise":
        return HudState(
            "cruise", speed_mps, speed_text, speed_text, "speed", next_line,
            0.0, "", accent="neutral", target_mps=point.target_mps, corner_name=point.name,
            seconds_to_cue=seconds, **pedal,
        )
    if zone == "ready":
        fill = 1.0 - _clamp01(to_cue / lookout)
        return HudState(
            "ready", speed_mps, speed_text, "GET READY", f"{max(0, int(to_cue))} m",
            next_line, fill, f"{max(0, int(to_cue))} m", pedal["brake_guide"], "amber", point.target_mps, point.name,
            seconds_to_cue=seconds,
            **{key: pedal[key] for key in ("live_brake", "target_brake", "brake_match", "show_brake_bar")},
        )
    if zone == "brake":
        return HudState(
            "brake", speed_mps, speed_text, "BRAKE", target_text,
            "", 1.0, "BRAKE", pedal["brake_guide"], "red", point.target_mps, point.name,
            draw_arrow=True, seconds_to_cue=0.0,
            **{key: pedal[key] for key in ("live_brake", "target_brake", "brake_match", "show_brake_bar")},
        )
    if to_apex > 0:
        span = max(1.0, point.entry_mps - point.target_mps)
        remain = speed_mps - point.target_mps
        fill = _clamp01(remain / span)
        if target_pedal <= 0.02:
            hint, headline = "OK - turn in", target_text
        elif speed_mps > point.target_mps + 1.5:
            hint, headline = "brake harder", target_text
        elif brake > 0.25 and speed_mps < point.target_mps - 2.0:
            hint, headline = "release", target_text
        else:
            hint, headline = "OK - turn in", target_text
        return HudState(
            "braking", speed_mps, speed_text, headline, hint, "",
            fill, hint, pedal["brake_guide"], "green" if hint == "OK - turn in" else "red" if hint == "brake harder" else "amber", point.target_mps, point.name,
            draw_arrow=True,
            **{key: pedal[key] for key in ("live_brake", "target_brake", "brake_match", "show_brake_bar")},
        )
    if to_throttle > -25.0:
        style, target_thr, colour = throttle_advice(
            steer=steer,
            previous_steer=previous_steer,
            yaw_rate=yaw_rate,
            speed_mps=speed_mps,
            rear_slip=rear_slip,
            lat_g=lat_g,
            reference_speed=reference_speed,
            to_throttle=to_throttle,
            delay_m=throttle_delay_m,
            force_gentle=force_gentle,
        )
        live_thr = _clamp01(throttle)
        show_thr = style != "wait"
        thr_match = "red" if style == "ease" and colour == "red" else "amber" if style in ("ease", "wait") else brake_match(live_thr, target_thr)
        thr = dict(live_throttle=live_thr, target_throttle=target_thr if show_thr else 0.0, show_throttle_bar=show_thr, throttle_match=thr_match)
        if style == "ease":
            return HudState(
                "ease", speed_mps, speed_text, "EASE OFF", "rear sliding", "",
                0.0, "", 0.0, colour, point.target_mps, point.name, **thr,
            )
        if style == "wait":
            return HudState(
                "hold", speed_mps, speed_text, "WAIT", "too fast", "",
                0.0, "", 0.0, "amber", point.target_mps, point.name, **thr,
            )
        return HudState(
            "throttle", speed_mps, speed_text, "THROTTLE", style, "",
            1.0, style, 0.0, "green", point.target_mps, point.name, **thr,
        )
    return HudState(
        "cruise", speed_mps, speed_text, speed_text, "speed", next_line,
        0.0, "", 0.0, "neutral", point.target_mps, point.name,
    )


def _active(points: list[CuePoint], dist: float, length: float):
    """The corner we are in, else the next brake point ahead."""
    inside = []
    ahead = []
    for point in points:
        to_brake = _ahead(point.brake_m, dist, length)
        to_apex = _ahead(point.apex_m, dist, length)
        to_throttle = _ahead(point.throttle_m, dist, length)
        row = (point, to_brake, to_apex, to_throttle)
        if to_brake <= BRAKE_FLASH_M and to_throttle >= -25.0:
            inside.append(row)
        elif to_brake > 0:
            ahead.append(row)
    if inside:
        return min(inside, key=lambda row: abs(row[1]))
    if ahead:
        return min(ahead, key=lambda row: row[1])
    point = points[0]
    return (
        point,
        _ahead(point.brake_m, dist, length),
        _ahead(point.apex_m, dist, length),
        _ahead(point.throttle_m, dist, length),
    )


def _next_after(points: list[CuePoint], current: CuePoint, length: float) -> CuePoint | None:
    ahead = [item for item in points if item is not current and _ahead(item.brake_m, current.throttle_m, length) > 5]
    if not ahead:
        return None
    return min(ahead, key=lambda item: _ahead(item.brake_m, current.throttle_m, length))


def points_from_corners(corners) -> list[CuePoint]:
    found = []
    for corner in corners:
        found.append(
            CuePoint(
                name=corner.name,
                brake_m=float(corner.brake_dist_m),
                apex_m=float(corner.apex_dist_m),
                throttle_m=float(corner.throttle_dist_m),
                target_mps=float(corner.min_speed_mps),
                entry_mps=float(corner.entry_speed_mps) or float(corner.min_speed_mps) + 15.0,
                peak_brake=float(corner.peak_brake) or 0.85,
            )
        )
    return found


def estimate_cues(samples, car: str = "") -> list[CuePoint]:
    """Conservative corners from the x/z path. Empty until the lap has a real bend."""
    usable = [item for item in samples if item.track_length_m > 100 and not item.in_pits]
    if len(usable) < 12:
        return []
    length = usable[-1].track_length_m
    decel_g, lat_g = CLASS_G[car_class(car or usable[-1].car)]
    decel = decel_g * 9.81 * BEGINNER_DECEL
    lat_limit = lat_g * 9.81
    observed = 0.0
    for earlier, later in zip(usable, usable[1:]):
        gap = later.lap_dist_m - earlier.lap_dist_m
        drop = earlier.speed_mps - later.speed_mps
        if gap > 0.8 and drop > 0:
            observed = max(observed, drop / gap)
    if observed > 1.0:
        decel = max(decel, min(observed, 30.0))
    curve: list[tuple[float, float, float]] = []
    for index in range(1, len(usable) - 1):
        x0, z0 = usable[index - 1].x, usable[index - 1].z
        x1, z1 = usable[index].x, usable[index].z
        x2, z2 = usable[index + 1].x, usable[index + 1].z
        a = math.hypot(x1 - x0, z1 - z0)
        b = math.hypot(x2 - x1, z2 - z1)
        c = math.hypot(x2 - x0, z2 - z0)
        if a < 1.0 or b < 1.0 or c < 1.0:
            continue
        area = abs((x1 - x0) * (z2 - z0) - (x2 - x0) * (z1 - z0)) * 0.5
        kappa = 4.0 * area / (a * b * c)
        speed = usable[index].speed_mps
        if speed * speed * kappa > lat_limit * 0.55 and kappa > 0.004:
            curve.append((usable[index].lap_dist_m, kappa, speed))
    if not curve:
        return []
    groups: list[list[tuple[float, float, float]]] = [[curve[0]]]
    for item in curve[1:]:
        if item[0] - groups[-1][-1][0] < 40:
            groups[-1].append(item)
        else:
            groups.append([item])
    cues: list[CuePoint] = []
    for number, group in enumerate(groups, start=1):
        apex_m, kappa, speed = max(group, key=lambda row: row[1])
        target = min(speed, math.sqrt(lat_limit / max(kappa, 1e-4)))
        target = max(12.0, min(target, speed))
        entry = max(speed, target + 8.0)
        needed = max(0.0, entry * entry - target * target) / (2.0 * decel)
        brake_m = (apex_m - max(25.0, needed)) % length
        throttle_m = (apex_m + 35.0) % length
        cues.append(
            CuePoint(
                name=f"T{number}",
                brake_m=brake_m,
                apex_m=apex_m % length,
                throttle_m=throttle_m,
                target_mps=target,
                entry_mps=entry,
                peak_brake=0.8,
            )
        )
    return cues


def voice_events(
    state: HudState,
    *,
    calls: bool,
    beeps: bool,
    beep_mark: int | None,
    speed_mps: float,
    to_brake_m: float,
    spoken: set[str],
) -> tuple[list[tuple[str, str]], int | None]:
    """One Brake, one target speed, and one throttle per corner, plus optional 3-2-1 beeps."""
    events: list[tuple[str, str]] = []
    mark = beep_mark
    if beeps and state.phase == "ready" and speed_mps > 8 and state.seconds_to_cue > 0:
        seconds = int(state.seconds_to_cue)
        beep_key = f"{state.corner_name}:beep:{seconds}"
        if seconds in (1, 2, 3) and beep_key not in spoken:
            spoken.add(beep_key)
            events.append(("beep", "beep"))
            mark = seconds
    elif state.phase != "ready":
        mark = None
    if beeps and state.phase == "brake" and f"{state.corner_name}:beep:now" not in spoken:
        spoken.add(f"{state.corner_name}:beep:now")
        events.append(("beep", "beep"))
    if calls and state.corner_name:
        if state.phase == "brake" and f"{state.corner_name}:brake" not in spoken:
            spoken.add(f"{state.corner_name}:brake")
            events.append(("Brake", "call"))
        elif state.phase == "braking" and f"{state.corner_name}:speed" not in spoken:
            spoken.add(f"{state.corner_name}:speed")
            number = state.headline if state.headline.replace(" ", "").isdigit() else state.speed_text
            events.append((number, "call"))
        elif state.phase == "ease" and f"{state.corner_name}:ease" not in spoken:
            spoken.add(f"{state.corner_name}:ease")
            events.append(("ease off", "call"))
        elif state.phase == "throttle" and state.hint != "wait" and f"{state.corner_name}:throttle" not in spoken:
            spoken.add(f"{state.corner_name}:throttle")
            events.append(("throttle" if state.hint == "full" else state.hint, "call"))
    return events, mark
