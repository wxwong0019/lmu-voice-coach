"""Glanceable brake and throttle cues. No window and no drawing.

The overlay and the short voice calls both use ``hud_state``. Before a
reference lap exists, corners are estimated from the driven path.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, replace

from .models import display_speed
from .trace import signed_delta_m

APPROACH_M = 250.0
BRAKE_FLASH_M = 12.0
# Amber warning is a short beat before the brake point, not a long approach.
READY_S = 1.8
READY_MAX_S = 3.0
HOLD_S = 0.7
COMPLEX_M = 120.0
SLIP_ON_S = 0.30
SLIP_OFF_S = 0.45
DEFAULT_LEAD_S = 0.5
BEGINNER_DECEL = 0.85
# Share of estimated grip the coach is willing to use. 85% is the beginner default.
AGGRESSION_DEFAULT = 0.85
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


@dataclass
class CueLatch:
    """Remembers the live cue so GET READY cannot stick after the brake point or a crash."""

    corner: str = ""
    ready_t: float | None = None
    brake_latched: bool = False
    suppressed: str = ""
    speed_t: float = -1e9
    speed: float = 0.0
    applied_t: float | None = None
    shown_word: str = ""
    shown_phase: str = ""
    shown_hint: str = ""
    shown_accent: str = "neutral"
    shown_t: float = -1e9
    shown_tb: float = 0.0
    shown_tt: float = 0.0
    shown_reason: str = ""
    full_locked: bool = False
    gas_word: str = ""
    slip_since: float | None = None
    slip_clear_t: float | None = None
    ease_on: bool = False
    over_since: float | None = None
    frame_t: float | None = None
    cached: object = None
    mark_brake: float = 0.0
    mark_throttle: float = 0.0
    smooth_pedal: float = 0.0
    mark_t: float = -1e9

    def reset(self) -> None:
        self.corner = ""
        self.ready_t = None
        self.brake_latched = False
        self.suppressed = ""
        self.shown_word = ""
        self.shown_t = -1e9
        self.ease_on = False
        self.slip_since = None
        self.over_since = None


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
    ahead_brake: float = 0.0
    ahead_throttle: float = 0.0
    pedal_match: str = "dim"
    show_pedal: bool = False
    reason: str = ""


def _ahead(target: float, car: float, length: float) -> float:
    """Signed metres from the car to ``target``. Positive means still ahead."""
    if length <= 0:
        return target - car
    return signed_delta_m(target, car, length)


def _clamp01(value: float) -> float:
    if value != value:
        return 0.0
    return min(1.0, max(0.0, value))


def clamp_aggression(value: object) -> float:
    """Grip share from 80% to 100%. A percent such as 85 is accepted too."""
    try:
        number = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return AGGRESSION_DEFAULT
    if not math.isfinite(number):
        return AGGRESSION_DEFAULT
    if number > 1.5:
        number = number / 100.0
    return min(1.0, max(0.80, number))


def aggression_label(value: object) -> str:
    """Beginner 85%, Intermediate 92%, Limit 100%."""
    share = clamp_aggression(value)
    percent = int(round(share * 100))
    if share >= 0.97:
        name = "Limit"
    elif share >= 0.89:
        name = "Intermediate"
    else:
        name = "Beginner"
    return f"{name} {percent}%"


def ease_slip(aggression: object) -> float:
    """Rear slip that means EASE OFF. Higher aggression tolerates more."""
    return 4.0 * clamp_aggression(aggression) / AGGRESSION_DEFAULT


def clamp_lead(value: object) -> float:
    """Seconds of warning before the car must already be braking. Default is beginner-friendly."""
    try:
        number = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return DEFAULT_LEAD_S
    if not math.isfinite(number):
        return DEFAULT_LEAD_S
    return min(1.2, max(0.2, number))


def grip_speed(speed_mps: float, yaw_rate: float, kappa: float, lat_limit: float) -> float:
    """Fastest speed this bend can hold. One formula for the driven line and for live yaw.

    Path curvature and yaw/speed are the same kappa. The limit is sqrt(a / kappa).
    This is the corner's speed, not the speed the car happened to be doing.
    """
    safe = max(0.0, lat_limit)
    caps: list[float] = []
    if kappa > 1e-4:
        caps.append(math.sqrt(safe / kappa))
    # Below ~12 m/s a small yaw wobble is a huge kappa. Ignore it.
    if abs(yaw_rate) > 0.12 and speed_mps > 12.0:
        caps.append(math.sqrt(safe * speed_mps / abs(yaw_rate)))
    if not caps:
        return max(8.0, speed_mps)
    return max(8.0, min(caps))


def speed_over_radius(speed_mps: float, yaw_rate: float, aggression: float = AGGRESSION_DEFAULT, lat_limit_g: float = CLASS_G["gt3"][1]) -> bool:
    """True when this yaw radius cannot hold the current speed at the allowed lateral g.

    A fast sweeper that is still inside that limit is not a brake. The check
    fires only once the car is already a few metres per second over it.
    """
    # 25 m/s and 0.12 rad/s keep a slow crawl, and a one-sample yaw wobble
    # on a straight, out of this check. The caller still waits a tenth
    # before the word changes, so a single spike cannot latch BRAKE.
    if speed_mps < 25.0 or abs(yaw_rate) < 0.12:
        return False
    radius = speed_mps / abs(yaw_rate)
    allowed = max(0.8, lat_limit_g) * clamp_aggression(aggression) * 9.81
    limit = math.sqrt(max(1.0, allowed * radius))
    return speed_mps > limit + 3.0


def _radius_confirmed(latch: CueLatch | None, now_t: float | None, hot: bool) -> bool:
    """A live brake from yaw has to last a tenth. One noisy sample must not stick."""
    if not hot:
        if latch is not None:
            latch.over_since = None
        return False
    if latch is None or now_t is None:
        return True
    if latch.over_since is None:
        latch.over_since = now_t
    return now_t - latch.over_since >= 0.12


def usable_decel(max_decel: float | None, *, conservative: bool, aggression: float | None = None) -> float:
    """Braking grip the cue is allowed to use. Higher aggression brakes later."""
    capable = max_decel if max_decel and max_decel > 6.0 else CLASS_G["gt3"][0] * 9.81
    if aggression is None:
        return capable * BEGINNER_DECEL if conservative else capable
    return capable * clamp_aggression(aggression)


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
    aggression: float = AGGRESSION_DEFAULT,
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
    capable = usable_decel(max_decel, conservative=False, aggression=aggression)
    return _clamp01(required / capable)


def oversteer(
    steer: float,
    yaw_rate: float,
    speed_mps: float,
    rear_slip: float,
    lat_g: float,
    aggression: float = AGGRESSION_DEFAULT,
) -> bool:
    """Rear slip, or yaw spinning faster than the wheel and speed would suggest."""
    if rear_slip > ease_slip(aggression):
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
    aggression: float = AGGRESSION_DEFAULT,
) -> tuple[str, float, str]:
    """Stage, target pedal, colour. Full only when the wheel is nearly straight and unwinding."""
    if oversteer(steer, yaw_rate, speed_mps, rear_slip, lat_g, aggression):
        hot = rear_slip > ease_slip(aggression) * 1.5 or abs(yaw_rate) > 0.8
        return "ease", 0.0, "red" if hot else "amber"
    if reference_speed is not None and speed_mps > reference_speed + 2.0:
        return "wait", 0.0, "amber"
    if delay_m > 0 and to_throttle > -delay_m:
        return "gentle", 0.30, "green"
    lock = abs(steer)
    unwinding = previous_steer is None or lock <= abs(previous_steer) + 0.015
    if lock >= 0.32:
        return "steady", 0.0, "green"
    if force_gentle or lock >= 0.20 or not unwinding:
        return "gentle", 0.30, "green"
    if lock >= 0.08:
        return "more", 0.60, "green"
    return "full", 1.0, "green"


def _incident(
    latch: CueLatch | None,
    *,
    now_t: float,
    speed_mps: float,
    in_pits: bool,
    gear: int,
    off_track: bool,
    rear_slip: float,
    yaw_rate: float,
) -> str:
    """Why the cue should drop. Empty when the car is still in a normal approach."""
    if in_pits:
        return "pit"
    if gear < 0:
        return "reverse"
    if off_track:
        return "off"
    if rear_slip > 6.0 or abs(yaw_rate) > 1.0:
        return "spin"
    if latch is None:
        return ""
    if latch.applied_t == now_t:
        return ""
    if latch.speed_t < -1e8:
        latch.speed_t = now_t
        latch.speed = speed_mps
        return ""
    elapsed = now_t - latch.speed_t
    if elapsed >= 0.55:
        drop = latch.speed - speed_mps
        latch.speed_t = now_t
        latch.speed = speed_mps
        if drop >= 18.0 and latch.speed + drop > 20.0:
            return "drop"
    return ""


def _settle_ready(
    zone: str,
    latch: CueLatch | None,
    *,
    corner: str,
    to_cue: float,
    to_apex: float,
    to_throttle: float,
    now_t: float | None,
    incident: str,
) -> str:
    """GET READY ends at the brake point. A crash, spin, or timeout clears it."""
    passed = to_apex < -8.0 or (to_apex <= 0.0 and to_throttle < -25.0)
    if latch is None:
        if zone == "ready" and to_cue <= 0.0:
            return "brake"
        return zone
    clock = 0.0 if now_t is None else now_t
    fresh = latch.applied_t != clock
    if fresh:
        latch.applied_t = clock
    if incident and zone != "throttle":
        latch.suppressed = corner
        latch.ready_t = None
        latch.brake_latched = False
        latch.corner = ""
        latch.shown_word = ""
        latch.shown_t = -1e9
        return "cruise"
    if passed and latch.suppressed == corner:
        latch.suppressed = ""
        latch.corner = ""
        latch.ready_t = None
        latch.brake_latched = False
    if latch.suppressed == corner and not passed:
        if zone in ("ready", "brake"):
            latch.shown_word = ""
            latch.shown_t = -1e9
            return "cruise"
        return zone
    if latch.corner != corner:
        # A chicane renames itself as corners collapse. That must not restart the 3s cap.
        latch.corner = corner
        latch.brake_latched = False
    if to_cue <= 0.0 and to_apex > 0.0 and zone in ("ready", "brake", "braking"):
        latch.brake_latched = True
        latch.ready_t = None
        if zone == "ready":
            zone = "brake"
    if latch.brake_latched and zone == "ready":
        return "brake"
    if zone == "ready":
        if latch.ready_t is None and fresh:
            latch.ready_t = clock
        if latch.ready_t is not None and clock - latch.ready_t >= READY_MAX_S:
            latch.brake_latched = True
            latch.ready_t = None
            return "brake"
    elif fresh and zone != "brake":
        latch.ready_t = None
    return zone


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
    reference_throttle: float | None = None,
    force_gentle: bool = False,
    now_t: float | None = None,
    latch: CueLatch | None = None,
    in_pits: bool = False,
    gear: int = 1,
    off_track: bool = False,
    aggression: float = AGGRESSION_DEFAULT,
    lat_limit_g: float = CLASS_G["gt3"][1],
) -> HudState:
    """One frame of the HUD. Always includes the current speed.

    A missing reference does not hide the cue. Known corners come from the
    caller; a fast turn with nothing mapped still gets a live brake point.
    """
    speed_text = str(display_speed(max(0.0, speed_mps), unit))
    if latch is not None and now_t is not None and latch.frame_t == now_t and latch.cached is not None:
        return latch.cached  # type: ignore[return-value]
    raw_over = speed_over_radius(speed_mps, yaw_rate, aggression, lat_limit_g) and not off_track and rear_slip < 4.0
    preview = reactive_point(
        speed_mps=speed_mps,
        lap_dist_m=lap_dist_m,
        length_m=length_m,
        steer=steer,
        previous_steer=previous_steer,
        yaw_rate=yaw_rate,
        lat_g=lat_g,
        brake=brake,
        lat_limit_g=lat_limit_g,
    )
    # Curvature has to be there for a tenth before it becomes a word. A
    # single yaw spike on a straight used to latch BRAKE for the whole hold.
    # A big steering input is the driver committing to the corner, and it is
    # not the noisy channel. Yaw still has to hold for a tenth.
    solid_steer = abs(steer) >= 0.28 and preview is not None
    confirmed = solid_steer or _radius_confirmed(latch, now_t, raw_over or preview is not None)
    over_radius = raw_over and confirmed
    points = collapse_complex(
        _cover_unmapped(
            points,
            speed_mps=speed_mps,
            lap_dist_m=lap_dist_m,
            length_m=length_m,
            steer=steer,
            previous_steer=previous_steer,
            yaw_rate=yaw_rate,
            lat_g=lat_g,
            brake=brake,
            allow_live=confirmed,
            lat_limit_g=lat_limit_g,
        ),
        length_m,
    )
    if (not points or length_m <= 100) and over_radius:
        return _present(
            _ensure_target(
                HudState(
                    phase="brake",
                    speed_mps=speed_mps,
                    speed_text=speed_text,
                    headline="BRAKE",
                    hint="",
                    next_line="",
                    bar_fill=1.0,
                    bar_label="",
                    brake_guide=0.0,
                    accent="red",
                    target_mps=0.0,
                    corner_name="",
                    draw_arrow=True,
                ),
                steer, rear_slip, lat_g, off_track, throttle, 0.0, speed_mps,
                reference_throttle, reference_speed, latch, aggression, lat_limit_g,
            ),
            latch, now_t,
        )
    if not points or length_m <= 100:
        return _present(
            _ensure_target(
                HudState(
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
                    live_brake=_clamp01(brake),
                ),
                steer, rear_slip, lat_g, off_track, throttle, 0.0, speed_mps,
                reference_throttle, reference_speed, latch, aggression, lat_limit_g,
            ),
            latch, now_t,
        )
    point, to_brake, to_apex, to_throttle = _active(points, lap_dist_m, length_m)
    share = clamp_aggression(aggression)
    # Lateral grip sets corner speed with the square root. 85% grip is about 92% speed.
    point = replace(point, target_mps=point.target_mps * math.sqrt(share))
    target_text = str(display_speed(point.target_mps, unit))
    follower = _next_after(points, point, length_m)
    preview = ""
    if follower is not None and follower.name != point.name:
        gap = _ahead(follower.apex_m, point.apex_m, length_m)
        if 0 < gap < 220:
            preview = "next " + str(display_speed(follower.target_mps * math.sqrt(share), unit))
    decel = usable_decel(max_decel, conservative=False, aggression=share)
    already_slow = speed_mps <= point.target_mps + SPEED_MARGIN_MPS or speed_mps < SLOW_MPS
    cue_m = 0.0 if already_slow else brake_cue_metres(speed_mps, point.target_mps, decel, lead_s, extra_m)
    physics_m = stopping_metres(speed_mps, point.target_mps, decel)
    # to_cue is how far the BRAKE flash still is. It shrinks as speed rises.
    to_cue = to_apex - cue_m
    lookout = max(8.0, speed_mps * READY_S)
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
    zone = _settle_ready(
        zone,
        latch,
        corner=point.name,
        to_cue=to_cue,
        to_apex=to_apex,
        to_throttle=to_throttle,
        now_t=now_t,
        incident=_incident(
            latch,
            now_t=now_t if now_t is not None else 0.0,
            speed_mps=speed_mps,
            in_pits=in_pits,
            gear=gear,
            off_track=off_track,
            rear_slip=rear_slip,
            yaw_rate=yaw_rate,
        ),
    )
    # Already past the radius the tyres can hold, and not yet a spin. A slide
    # (big rear slip or off the track) keeps the ease / reset behaviour.
    if over_radius and not off_track and rear_slip < 4.0:
        zone = "brake"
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
        aggression=share,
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

    def show(built: HudState) -> HudState:
        built = _ensure_target(
            built, steer, rear_slip, lat_g, off_track, throttle, to_apex, point.target_mps,
            reference_throttle, reference_speed, latch, share, lat_limit_g,
        )
        built = _attach_pedal(built, steer, rear_slip, off_track, latch, now_t, share)
        return _present(built, latch, now_t)

    if zone == "cruise":
        return show(HudState(
            "cruise", speed_mps, speed_text, "", "", "",
            0.0, "", accent="neutral", target_mps=point.target_mps, corner_name=point.name,
            seconds_to_cue=seconds, **pedal,
        ))
    if zone == "ready":
        fill = 1.0 - _clamp01(to_cue / lookout)
        return show(HudState(
            "ready", speed_mps, speed_text, "READY", target_text,
            preview, fill, target_text, pedal["brake_guide"], "amber", point.target_mps, point.name,
            seconds_to_cue=seconds,
            **{key: pedal[key] for key in ("live_brake", "target_brake", "brake_match", "show_brake_bar")},
        ))
    if zone == "brake":
        word = "BRAKE" if over_radius else _slow_word(speed_mps, point.target_mps, target_pedal)
        return show(HudState(
            "brake", speed_mps, speed_text, word, target_text,
            preview, 1.0, target_text, pedal["brake_guide"], _word_color(word), point.target_mps, point.name,
            draw_arrow=True, seconds_to_cue=0.0,
            **{key: pedal[key] for key in ("live_brake", "target_brake", "brake_match", "show_brake_bar")},
        ))
    if to_apex > 0:
        span = max(1.0, point.entry_mps - point.target_mps)
        remain = speed_mps - point.target_mps
        fill = _clamp01(remain / span)
        word = _slow_word(speed_mps, point.target_mps, target_pedal)
        return show(HudState(
            "braking", speed_mps, speed_text, word, target_text, preview,
            fill, target_text, pedal["brake_guide"], _word_color(word), point.target_mps, point.name,
            draw_arrow=True,
            **{key: pedal[key] for key in ("live_brake", "target_brake", "brake_match", "show_brake_bar")},
        ))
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
            aggression=share,
        )
        severe = rear_slip > ease_slip(share) * 1.5 or abs(yaw_rate) > 0.8
        if style == "ease" and not severe and not _slip_held(latch, now_t, True):
            style, target_thr, colour = "gentle", min(target_thr, 0.35), "green"
        elif style == "ease":
            _slip_held(latch, now_t, True)
        else:
            _slip_held(latch, now_t, False)
            if rear_slip > ease_slip(share) and style == "full":
                style, target_thr = "gentle", min(target_thr, 0.35)
        live_thr = _clamp01(throttle)
        show_thr = style != "wait"
        thr_match = "red" if style == "ease" and colour == "red" else "amber" if style in ("ease", "wait") else brake_match(live_thr, target_thr)
        thr = dict(
            live_brake=live,
            live_throttle=live_thr,
            target_throttle=target_thr if show_thr else 0.0,
            show_throttle_bar=show_thr,
            throttle_match=thr_match,
        )
        if style == "ease":
            return show(HudState(
                "ease", speed_mps, speed_text, "EASE", "", "",
                0.0, "", 0.0, colour, point.target_mps, point.name, **thr,
            ))
        if style == "wait":
            return show(HudState(
                "hold", speed_mps, speed_text, "WAIT", "", "",
                0.0, "", 0.0, "amber", point.target_mps, point.name, **thr,
            ))
        word = {"full": "FULL", "more": "MORE", "steady": "STEADY"}.get(style, "GENTLE")
        return show(HudState(
            "throttle", speed_mps, speed_text, word, str(int(round(target_thr * 100))), "",
            1.0, word, 0.0, "green", point.target_mps, point.name, **thr,
        ))
    return show(HudState(
        "cruise", speed_mps, speed_text, "", "", "",
        0.0, "", 0.0, "neutral", point.target_mps, point.name,
    ))


def _coast_reason(
    steer: float,
    slip: float,
    lat_g: float,
    off: bool,
    speed: float,
    target: float,
    to_apex: float,
    aggression: float = AGGRESSION_DEFAULT,
    lat_limit_g: float = CLASS_G["gt3"][1],
) -> str:
    """Why the car should stay off the throttle. Empty when a positive target is safe.

    Higher aggression waits until the car is closer to the estimated grip limit.
    """
    del steer
    share = clamp_aggression(aggression)
    if off or slip > ease_slip(share):
        return "slide"
    if abs(lat_g) >= max(0.8, lat_limit_g) * share:
        return "grip"
    return ""


def _throttle_ramp(
    steer: float,
    slip: float,
    lat_g: float,
    speed: float,
    reference_throttle: float | None,
    reference_speed: float | None,
    aggression: float = AGGRESSION_DEFAULT,
) -> float:
    """Continuous throttle from steering unwind, grip left, and how hard the driver asked to push."""
    share = clamp_aggression(aggression)
    # Limit uses more of the same unwind. Beginner stays on the gentler curve.
    boost = share / AGGRESSION_DEFAULT
    unwind = max(0.0, 1.0 - abs(steer) / 0.50)
    grip = 1.0
    lat_start = 0.85 * boost
    if abs(lat_g) > lat_start:
        grip = max(0.45, 1.0 - (abs(lat_g) - lat_start) / 0.85)
    slip_start = 3.2 * boost
    if slip > slip_start:
        grip *= max(0.35, 1.0 - (slip - slip_start) / 3.0)
    physics = min(1.0, (0.15 + 0.85 * unwind * grip) * boost)
    if abs(steer) < 0.08 and slip < 3.4 * boost and abs(lat_g) < 0.55 * boost:
        physics = 1.0
    floor = min(0.28, 0.18 * boost)
    if reference_throttle is None:
        if unwind > 0.25 and slip < 3.0 * boost and abs(lat_g) < 1.15 * boost:
            physics = max(physics, floor)
        return min(1.0, physics)
    scale = 1.0
    if reference_speed and speed > reference_speed + 1.5:
        scale = max(0.45, reference_speed / max(speed, 1.0))
    blended = 0.75 * min(1.0, max(0.0, reference_throttle) * scale) + 0.25 * physics
    if unwind > 0.25 and slip < 3.0 * boost and abs(lat_g) < 1.15 * boost:
        blended = max(blended, floor)
    return min(1.0, blended)


def _gas_label(thr: float, previous: str, slip: float = 0.0) -> str:
    """Word from the continuous target, with a gap so MORE and FULL do not chatter."""
    if slip > 4.0:
        previous = ""
    if previous == "FULL" and thr >= 0.78:
        return "FULL"
    if previous == "MORE" and 0.40 <= thr < 0.90:
        return "MORE"
    if previous == "GENTLE" and 0.12 <= thr < 0.55:
        return "GENTLE"
    if thr >= 0.90:
        return "FULL"
    if thr >= 0.45:
        return "MORE"
    if thr >= 0.10:
        return "GENTLE"
    return "STEADY"


def _ensure_target(
    state: HudState,
    steer: float,
    slip: float,
    lat_g: float,
    off: bool,
    live_throttle: float,
    to_apex: float,
    corner_target: float,
    reference_throttle: float | None,
    reference_speed: float | None,
    latch: CueLatch | None,
    aggression: float = AGGRESSION_DEFAULT,
    lat_limit_g: float = CLASS_G["gt3"][1],
    keep_headline: bool = False,
) -> HudState:
    """A pedal target on every on-track frame. Coast only at the grip limit.

    Priority, in order: a slide, a stop already in progress, then a planned
    brake, then coast at the limit, then throttle. A stop is never rewritten
    into a throttle word.
    """
    live_throttle = _clamp01(live_throttle)
    brake = state.target_brake
    headline, hint, accent = state.headline, state.hint, state.accent
    reason = ""
    share = clamp_aggression(aggression)
    if state.live_brake >= 0.25 and state.speed_mps > 30 and slip < 4.0 and not off:
        # A stop already in progress. Throttle must not replace it, and a light
        # lift becomes a full brake once the pedal and the speed are both high.
        want = "BRAKE" if state.speed_mps > 35 and state.live_brake >= 0.35 else "LIFT"
        if headline not in ("BRAKE", "READY", "EASE", "WAIT") and not (headline == "LIFT" and want == "LIFT"):
            headline = want
            accent = "red" if headline == "BRAKE" else "amber"
            if latch is not None:
                latch.full_locked = False
            return replace(
                state,
                headline=headline,
                hint=hint,
                accent=accent,
                live_throttle=live_throttle,
                target_throttle=0.0,
                target_brake=max(brake, state.live_brake),
                show_pedal=True,
                reason="",
            )
    braking_word = headline in ("BRAKE", "READY", "LIFT") or state.phase in ("ready", "brake")
    if brake >= 0.12 or braking_word or headline in ("EASE", "WAIT"):
        thr = 0.0 if brake >= 0.12 or braking_word else _cap_throttle(state.target_throttle, steer, slip, off, share)
        if latch is not None and braking_word:
            latch.full_locked = False
        if headline == "STEADY":
            reason = _coast_reason(
                steer, slip, lat_g, off, state.speed_mps, corner_target, to_apex, share, lat_limit_g,
            )
            if reason:
                hint = reason
    else:
        reason = _coast_reason(
            steer, slip, lat_g, off, state.speed_mps, corner_target, to_apex, share, lat_limit_g,
        )
        if reason:
            thr = 0.0
            headline, hint, accent = "STEADY", reason, "green"
        else:
            thr = _throttle_ramp(
                steer, slip, lat_g, state.speed_mps, reference_throttle, reference_speed, share,
            )
            if latch is not None:
                if off or abs(steer) > 0.16 or slip > 3.8 or brake > 0.2:
                    latch.full_locked = False
                elif thr >= 0.90 and abs(steer) < 0.08 and slip < 3.5:
                    latch.full_locked = True
                if latch.full_locked and abs(steer) < 0.12 and slip < 3.8 and not off:
                    thr = 1.0
            word = _gas_label(thr, latch.gas_word if latch is not None else "", slip)
            if latch is not None and word in ("FULL", "MORE", "GENTLE", "STEADY"):
                latch.gas_word = word
            if word == "STEADY":
                headline, hint, accent, reason = "STEADY", "grip", "green", "grip"
                thr = 0.0
            else:
                headline, hint, accent = word, str(int(round(thr * 100))), "green"
                reason = ""
    if keep_headline:
        headline, hint, accent = state.headline, state.hint, state.accent
    return replace(
        state,
        headline=headline,
        hint=hint,
        accent=accent,
        live_throttle=live_throttle,
        target_throttle=thr,
        target_brake=brake,
        show_pedal=True,
        reason=reason,
    )


def _cap_throttle(
    value: float,
    steer: float,
    rear_slip: float,
    off_track: bool,
    aggression: float = AGGRESSION_DEFAULT,
) -> float:
    """Full throttle only with the wheel nearly straight. A stable corner keeps a little throttle."""
    boost = clamp_aggression(aggression) / AGGRESSION_DEFAULT
    if off_track or rear_slip > 4.5 * boost:
        return 0.0
    if abs(steer) >= 0.32:
        return min(value, 0.25 * boost)
    if abs(steer) >= 0.18:
        return min(value, 0.45 * boost)
    if abs(steer) >= 0.08:
        return min(value, min(1.0, 0.75 * boost))
    return value


def _smooth_target(latch: CueLatch | None, now_t: float | None, brake: float, throttle: float) -> tuple[float, float]:
    """Ease the white line toward the target. The first frame snaps so it is not stuck at center."""
    requested = throttle if throttle >= brake else -brake
    if latch is None or now_t is None:
        shown = requested
    elif latch.mark_t < -1e8:
        latch.smooth_pedal = requested
        latch.mark_t = now_t
        shown = requested
    elif getattr(latch, "_smooth_at", None) == now_t:
        shown = latch.smooth_pedal
    else:
        latch.smooth_pedal += (requested - latch.smooth_pedal) * 0.35
        latch.mark_t = now_t
        latch._smooth_at = now_t
        shown = latch.smooth_pedal
    if shown >= 0:
        return 0.0, min(1.0, shown)
    return min(1.0, -shown), 0.0


def _attach_pedal(state, steer, slip, off, latch, now_t, aggression: float = AGGRESSION_DEFAULT) -> HudState:
    """Live fill is immediate. The white target line eases so it does not jitter."""
    brake = _clamp01(state.target_brake)
    throttle = _cap_throttle(state.target_throttle, steer, slip, off, aggression)
    if brake > 0 and throttle > 0:
        throttle = 0.0
    brake, throttle = _smooth_target(latch, now_t, brake, throttle)
    live = state.live_brake if state.live_brake >= state.live_throttle else state.live_throttle
    target = brake if brake >= throttle else throttle
    if target < 0.05 and live < 0.08:
        match = "good"
    elif abs(live - target) <= 0.10:
        match = "good"
    else:
        match = "amber"
    return HudState(
        state.phase, state.speed_mps, state.speed_text, state.headline, state.hint, state.next_line,
        state.bar_fill, state.bar_label, state.brake_guide, state.accent, state.target_mps, state.corner_name,
        live_brake=state.live_brake, target_brake=brake, brake_match=match, show_brake_bar=False,
        draw_arrow=state.draw_arrow, seconds_to_cue=state.seconds_to_cue,
        live_throttle=state.live_throttle, target_throttle=throttle, show_throttle_bar=False, throttle_match=match,
        ahead_brake=0.0, ahead_throttle=0.0, pedal_match=match, show_pedal=True,
        reason=state.reason,
    )


def _slow_word(speed_mps: float, target_mps: float, pedal: float) -> str:
    """One word for a stop. A small gap is a lift, not a full brake cue."""
    if speed_mps <= target_mps + 2.0:
        return "STEADY"
    if speed_mps - target_mps < 8.0:
        return "LIFT"
    return "BRAKE"


def _word_color(word: str) -> str:
    if word == "BRAKE":
        return "red"
    if word in ("LIFT", "READY", "WAIT"):
        return "amber"
    if word == "EASE":
        return "amber"
    return "green"


def _can_cut(previous: str, word: str) -> bool:
    """A brake warning replaces a throttle word at once. READY may become BRAKE at once."""
    if previous not in ("READY", "BRAKE", "LIFT", "STEADY", "GENTLE", "MORE", "FULL", "EASE", "WAIT"):
        return True
    if word in ("READY", "BRAKE", "LIFT") and previous in ("FULL", "MORE", "GENTLE", "STEADY"):
        return True
    if previous == "READY" and word in ("BRAKE", "LIFT"):
        return True
    if previous == "LIFT" and word == "BRAKE":
        return True
    if previous == "FULL" and word in ("GENTLE", "MORE", "EASE", "LIFT", "BRAKE", "STEADY"):
        return True
    return word == "EASE"


def _present(state: HudState, latch: CueLatch | None, now_t: float | None) -> HudState:
    """Keep one instruction on the card for at least HOLD_S. The speed readout still moves."""
    if latch is None or now_t is None:
        return state
    if latch.frame_t == now_t and isinstance(latch.cached, HudState):
        return latch.cached
    word = state.headline
    age = now_t - latch.shown_t
    if latch.shown_word and word != latch.shown_word and age < HOLD_S and not _can_cut(latch.shown_word, word):
        state = HudState(
            latch.shown_phase or state.phase,
            state.speed_mps,
            state.speed_text,
            latch.shown_word,
            latch.shown_hint,
            state.next_line if latch.shown_word else "",
            state.bar_fill,
            latch.shown_hint,
            state.brake_guide,
            latch.shown_accent,
            state.target_mps,
            state.corner_name,
            live_brake=state.live_brake,
            target_brake=latch.shown_tb,
            brake_match=state.brake_match,
            show_brake_bar=state.show_brake_bar,
            draw_arrow=state.draw_arrow,
            seconds_to_cue=state.seconds_to_cue,
            live_throttle=state.live_throttle,
            target_throttle=latch.shown_tt,
            show_throttle_bar=state.show_throttle_bar,
            throttle_match=state.throttle_match,
            ahead_brake=state.ahead_brake,
            ahead_throttle=state.ahead_throttle,
            pedal_match=state.pedal_match,
            show_pedal=state.show_pedal,
            reason=latch.shown_reason,
        )
        word = state.headline
    if word != latch.shown_word:
        latch.shown_word = word
        latch.shown_phase = state.phase
        latch.shown_hint = state.hint
        latch.shown_accent = state.accent
        latch.shown_tb = state.target_brake
        latch.shown_tt = state.target_throttle
        latch.shown_reason = state.reason or (state.hint if state.hint in ("grip", "too fast", "slide") else "")
        latch.shown_t = now_t
    if state.headline == "STEADY" and state.reason not in ("grip", "too fast", "slide"):
        fallback = state.hint if state.hint in ("grip", "too fast", "slide") else latch.shown_reason or "grip"
        state = replace(state, reason=fallback, hint=fallback)
    latch.frame_t = now_t
    latch.cached = state
    return state


def _slip_held(latch: CueLatch | None, now_t: float | None, hot: bool) -> bool:
    """EASE waits until the slide has lasted a few tenths, then stays up briefly."""
    if latch is None or now_t is None:
        return hot
    if latch.frame_t == now_t and latch.cached is not None:
        return latch.ease_on
    if hot:
        latch.slip_clear_t = None
        if latch.slip_since is None:
            latch.slip_since = now_t
        if now_t - latch.slip_since >= SLIP_ON_S:
            latch.ease_on = True
    else:
        latch.slip_since = None
        if latch.ease_on:
            if latch.slip_clear_t is None:
                latch.slip_clear_t = now_t
            elif now_t - latch.slip_clear_t >= SLIP_OFF_S:
                latch.ease_on = False
                latch.slip_clear_t = None
    return latch.ease_on


def collapse_complex(points: list[CuePoint], length: float) -> list[CuePoint]:
    """Turn a chicane or esses into one corner so the card does not cycle between them."""
    if length <= 100 or len(points) < 2:
        return points
    ordered = sorted(points, key=lambda point: point.apex_m % length)
    groups: list[list[CuePoint]] = [[ordered[0]]]
    for point in ordered[1:]:
        gap = _ahead(point.apex_m, groups[-1][-1].apex_m, length)
        if 0 < gap <= COMPLEX_M:
            groups[-1].append(point)
        else:
            groups.append([point])
    if len(groups) > 1:
        wrap = _ahead(groups[0][0].apex_m, groups[-1][-1].apex_m, length)
        if 0 < wrap <= COMPLEX_M:
            groups[0] = groups[-1] + groups[0]
            groups.pop()
    merged: list[CuePoint] = []
    for index, group in enumerate(groups, start=1):
        if len(group) == 1:
            merged.append(group[0])
            continue
        slow = min(group, key=lambda point: point.target_mps)
        first_apex = group[0].apex_m

        def _before(point: CuePoint) -> float:
            gap = _ahead(first_apex, point.brake_m, length)
            return gap if gap >= 0 else -1.0

        lead = max(group, key=_before)
        last = group[-1]
        # The slow speed belongs at the corner that is actually slow. Using the
        # last apex made the brake zone start after the first corner of a complex.
        merged.append(
            CuePoint(
                name=f"CX{index}",
                brake_m=lead.brake_m,
                apex_m=slow.apex_m % length,
                throttle_m=last.throttle_m % length,
                target_mps=slow.target_mps,
                entry_mps=max(point.entry_mps for point in group),
                peak_brake=min(0.85, max(point.peak_brake for point in group)),
            )
        )
    return merged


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


def _spaced_indices(usable, chord: float = 6.0) -> list[int]:
    """Samples at least ``chord`` metres apart.

    A 30 Hz trace is under a metre per frame in a slow corner. Neighbouring
    points then look straight, so the bend the driver just took never becomes
    a brake point.
    """
    picked = [0]
    for index in range(1, len(usable)):
        prev = usable[picked[-1]]
        current = usable[index]
        moved = math.hypot(current.x - prev.x, current.z - prev.z)
        along = current.lap_dist_m - prev.lap_dist_m
        if along < 0:
            along += max(current.track_length_m, 0.0)
        if moved >= chord or along >= chord:
            picked.append(index)
    return picked


def _cue_at(number: int, apex_m: float, target: float, entry: float, length: float, decel: float) -> CuePoint:
    target = max(12.0, target)
    entry = max(entry, target + 8.0)
    needed = max(0.0, entry * entry - target * target) / (2.0 * max(decel, 1.0))
    brake_m = (apex_m - max(25.0, needed)) % length
    return CuePoint(
        name=f"T{number}",
        brake_m=brake_m,
        apex_m=apex_m % length,
        throttle_m=(apex_m + 35.0) % length,
        target_mps=min(target, entry),
        entry_mps=entry,
        peak_brake=0.8,
    )


def estimate_cues(samples, car: str = "") -> list[CuePoint]:
    """Conservative corners from the driven path. Empty until a real bend.

    Uses the x/z line when it has shape, and steering plus a speed drop when
    the coordinates are flat. No reference lap is required.
    """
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
    spaced = _spaced_indices(usable)
    curve: list[tuple[float, float, float, float, float]] = []
    for slot in range(1, len(spaced) - 1):
        i0, i1, i2 = spaced[slot - 1], spaced[slot], spaced[slot + 1]
        x0, z0 = usable[i0].x, usable[i0].z
        x1, z1 = usable[i1].x, usable[i1].z
        x2, z2 = usable[i2].x, usable[i2].z
        a = math.hypot(x1 - x0, z1 - z0)
        b = math.hypot(x2 - x1, z2 - z1)
        c = math.hypot(x2 - x0, z2 - z0)
        if a < 1.0 or b < 1.0 or c < 1.0:
            continue
        area = abs((x1 - x0) * (z2 - z0) - (x2 - x0) * (z1 - z0)) * 0.5
        kappa = 4.0 * area / (a * b * c)
        here = usable[i1]
        speed = here.speed_mps
        yaw = abs(getattr(here, "yaw_rate", 0.0) or 0.0)
        slip = abs(getattr(here, "rear_slip", 0.0) or 0.0)

        def _slipped(point) -> bool:
            return abs(getattr(point, "rear_slip", 0.0) or 0.0) > 3.5

        # A spin's path is a kink of a few metres, not a corner. Radius under
        # about 22 m is that kink. A gentle sweeper (radius over 250 m) is
        # not a brake corner either. The kink shows up in the neighbours.
        if _slipped(usable[i0]) or _slipped(here) or _slipped(usable[i2]):
            continue
        if speed < 10.0 or not (0.004 < kappa < 0.045):
            continue
        if speed * speed * kappa <= lat_limit * 0.45:
            continue
        curve.append((here.lap_dist_m, kappa, speed, yaw, slip))
    apexes: list[tuple[float, float, float]] = []
    if curve:
        groups: list[list[tuple[float, float, float, float, float]]] = [[curve[0]]]
        for item in curve[1:]:
            # One corner, not the first mild chord. A bend can run ~80 m.
            if 0 <= item[0] - groups[-1][-1][0] < 45:
                groups[-1].append(item)
            else:
                groups.append([item])
        for group in groups:
            _apex_m, kappa, speed, yaw, slip = max(group, key=lambda row: row[1])
            # Where the bend becomes this tight, not the noisiest sample in it.
            # A constant-radius corner then starts at its entry, which is where
            # the car has to already be at the safe speed.
            opened = next(row for row in group if row[1] >= kappa * 0.75)
            apex_m, _kappa, speed, yaw, slip = opened
            kappa = max(row[1] for row in group)
            target = math.sqrt(lat_limit / kappa)
            # Yaw can see a kink the 6 m chord still averages out, but only
            # while the car is following the line. A slide's yaw is not the corner.
            if slip < 2.5 and 0.12 < yaw < 0.9 and speed > 12.0:
                target = min(target, math.sqrt(lat_limit * speed / yaw))
            target = max(8.0, target)
            apexes.append((apex_m, target, max(speed, target + 8.0)))
    # The driven line wins. A steer-only guess is used where x/z had no bend,
    # and it must not replace a tighter (or a looser) measured apex nearby.
    kept: list[tuple[float, float, float]] = []
    for apex_m, target, entry in apexes:
        if kept and 0 <= apex_m - kept[-1][0] < 55:
            if target < kept[-1][1]:
                kept[-1] = (apex_m, target, max(entry, kept[-1][2]))
            continue
        kept.append((apex_m, target, entry))
    for apex_m, target, entry in _steer_apexes(usable, lat_limit):
        if any(abs(apex_m - item[0]) < 55 for item in kept):
            continue
        kept.append((apex_m, target, entry))
    kept.sort(key=lambda row: row[0])
    return [_cue_at(number, apex_m, target, entry, length, decel) for number, (apex_m, target, entry) in enumerate(kept, start=1)]


def _steer_apexes(usable, lat_limit: float) -> list[tuple[float, float, float]]:
    """Corners from the wheel and yaw, when the position trace has no bend."""
    found: list[tuple[float, float, float]] = []
    index = 0
    count = len(usable)
    while index < count:
        item = usable[index]
        if abs(item.steering) < 0.18 and item.brake < 0.2:
            index += 1
            continue
        start = index
        entry = item.speed_mps
        peak_steer = abs(item.steering)
        slowest = item
        while index < count:
            step = usable[index]
            along = step.lap_dist_m - usable[start].lap_dist_m
            if along < 0:
                along += step.track_length_m
            if along > 140:
                break
            peak_steer = max(peak_steer, abs(step.steering))
            if step.speed_mps < slowest.speed_mps:
                slowest = step
            leaving = abs(step.steering) < 0.1 and step.brake < 0.05 and index > start + 4
            if leaving:
                break
            index += 1
        drop = entry - slowest.speed_mps
        slip = abs(getattr(slowest, "rear_slip", 0.0) or 0.0)
        if peak_steer >= 0.22 and drop >= 6.0 and entry > 18.0 and slip < 4.5:
            yaw = abs(getattr(slowest, "yaw_rate", 0.0) or 0.0)
            if yaw > 0.12 and slowest.speed_mps > 12.0:
                target = max(8.0, math.sqrt(lat_limit * slowest.speed_mps / yaw))
            else:
                # No position and no yaw: the only evidence is the speed he held.
                target = max(8.0, slowest.speed_mps)
            found.append((slowest.lap_dist_m, target, entry))
        index += 1
    return found


def reactive_point(
    *,
    speed_mps: float,
    lap_dist_m: float,
    length_m: float,
    steer: float,
    previous_steer: float | None,
    yaw_rate: float,
    lat_g: float,
    brake: float = 0.0,
    lat_limit_g: float = CLASS_G["gt3"][1],
) -> CuePoint | None:
    """A brake point just ahead when curvature is building and nothing is mapped.

    Lap 1 has no corner behind the car yet. Yaw is the curvature. Steering
    stands in until the car rotates. The word is BRAKE only when this speed
    is already over the limit that curvature can hold.
    """
    del lat_g, brake
    if length_m <= 100 or speed_mps < 18.0:
        return None
    lock = abs(steer)
    previous = 0.0 if previous_steer is None else abs(previous_steer)
    turning = lock >= 0.18 and (lock >= 0.28 or lock >= previous + 0.03)
    yawing = abs(yaw_rate) > 0.12 and speed_mps > 18.0
    if not turning and not yawing:
        return None
    lat_cap = max(0.8, lat_limit_g) * 9.81
    if abs(yaw_rate) > 0.12 and speed_mps > 12.0:
        target = math.sqrt(lat_cap * speed_mps / abs(yaw_rate))
    elif turning:
        target = math.sqrt(lat_cap * (14.0 / max(lock, 0.18)))
    else:
        return None
    target = max(8.0, target)
    if speed_mps < target + 3.0:
        return None
    decel = CLASS_G["gt3"][0] * 9.81 * BEGINNER_DECEL
    needed = stopping_metres(speed_mps, target, decel)
    apex_ahead = max(needed + 15.0, 28.0)
    apex_m = (lap_dist_m + apex_ahead) % length_m
    # One stable name so GET READY's 3s cap is not reset every few metres.
    name = "ahead"
    return CuePoint(
        name=name,
        brake_m=(apex_m - needed) % length_m,
        apex_m=apex_m,
        throttle_m=(apex_m + 30.0) % length_m,
        target_mps=target,
        entry_mps=speed_mps,
        peak_brake=0.85,
    )


def _cover_unmapped(
    points: list[CuePoint],
    *,
    speed_mps: float,
    lap_dist_m: float,
    length_m: float,
    steer: float,
    previous_steer: float | None,
    yaw_rate: float,
    lat_g: float,
    brake: float = 0.0,
    allow_live: bool = True,
    lat_limit_g: float = CLASS_G["gt3"][1],
) -> list[CuePoint]:
    """Keep a mapped corner. Add a live one only when nothing is coming up."""
    if length_m <= 100 or not allow_live:
        return points
    if points:
        _point, _to_brake, to_apex, to_throttle = _active(points, lap_dist_m, length_m)
        in_corner = to_throttle >= -30.0 and to_apex <= 45.0
        approaching = 0.0 < to_apex <= 220.0
        if in_corner or approaching:
            return points
    live = reactive_point(
        speed_mps=speed_mps,
        lap_dist_m=lap_dist_m,
        length_m=length_m,
        steer=steer,
        previous_steer=previous_steer,
        yaw_rate=yaw_rate,
        lat_g=lat_g,
        brake=brake,
        lat_limit_g=lat_limit_g,
    )
    if live is None:
        return points
    return [*points, live]


def merge_cues(existing: list[CuePoint], fresh: list[CuePoint]) -> list[CuePoint]:
    """One corner per apex. A later, tighter safe speed replaces the earlier one."""
    merged = list(existing)
    for point in fresh:
        match = next((kept for kept in merged if abs(point.apex_m - kept.apex_m) < 55), None)
        if match is None:
            merged.append(point)
            continue
        # The first chord of a bend is the mild one. Keep the tighter apex.
        if point.target_mps < match.target_mps - 2.0:
            merged = [item for item in merged if item is not match]
            merged.append(replace(point, name=match.name))
    merged.sort(key=lambda item: item.apex_m)
    return merged


def cues_to_rows(points: list[CuePoint]) -> list[dict]:
    return [
        {
            "name": point.name,
            "brake_m": round(point.brake_m, 2),
            "apex_m": round(point.apex_m, 2),
            "throttle_m": round(point.throttle_m, 2),
            "target_mps": round(point.target_mps, 2),
            "entry_mps": round(point.entry_mps, 2),
            "peak_brake": round(point.peak_brake, 3),
        }
        for point in points
    ]


def cues_from_rows(rows: list) -> list[CuePoint]:
    found: list[CuePoint] = []
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        try:
            found.append(
                CuePoint(
                    name=str(row.get("name") or "T"),
                    brake_m=float(row["brake_m"]),
                    apex_m=float(row["apex_m"]),
                    throttle_m=float(row["throttle_m"]),
                    target_mps=float(row["target_mps"]),
                    entry_mps=float(row["entry_mps"]),
                    peak_brake=float(row.get("peak_brake") or 0.85),
                )
            )
        except (KeyError, TypeError, ValueError):
            continue
    return found


def refresh_cues(session, sample) -> list[CuePoint]:
    """Corners for the card, from the driven line.

    A finished lap still fills ``session.corners`` for the spoken review.
    Those corners are "how slow he went", so they only drive the card when
    nothing has been measured from the position trace yet.
    """
    base = list(getattr(session, "_persistent_cues", []) or [])
    if sample is not None:
        samples = getattr(getattr(session, "builder", None), "samples", []) or []
        count = len(samples)
        if count - getattr(session, "_hud_count", -1) >= 8 or not getattr(session, "_hud_scanned", False):
            session._hud_count = count
            session._hud_scanned = True
            fresh = estimate_cues(samples, getattr(sample, "car", ""))
            if fresh:
                merged = merge_cues(base, fresh)
                session._persistent_cues = merged
                if [item.apex_m for item in merged] != [item.apex_m for item in base]:
                    session._cues_dirty = True
                base = merged
    if not base and getattr(session, "corners", None):
        base = points_from_corners(session.corners)
    session._hud_points = base
    return base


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
        elif state.phase == "throttle" and state.headline != "WAIT" and f"{state.corner_name}:throttle" not in spoken:
            spoken.add(f"{state.corner_name}:throttle")
            say = "throttle" if state.headline in ("FULL", "THROTTLE") else state.headline.lower()
            events.append((say or "throttle", "call"))
    return events, mark
