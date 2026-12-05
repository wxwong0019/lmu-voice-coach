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

# Telemetry strings, longest first so LMGT3 is not read as GT3.
_CLASS_FIELD = (
    ("lmgt3", "LMGT3", "gt3"),
    ("lmdh", "LMDh", "hypercar"),
    ("lmh", "LMH", "hypercar"),
    ("hypercar", "Hypercar", "hypercar"),
    ("lmp2", "LMP2", "lmp2"),
    ("lmp3", "LMP3", "lmp2"),
    ("gte", "GTE", "gte"),
    ("gt3", "GT3", "gt3"),
)


def car_class(name: str) -> str:
    """Budget key from the car name, used only when telemetry has no class."""
    text = (name or "").lower()
    if any(token in text for token in ("hyper", "499", "963", "9x8", "v-series", "lmdh", "lmh")):
        return "hypercar"
    if any(token in text for token in ("lmp2", "lmp3", "oreca")):
        return "lmp2"
    if "gte" in text:
        return "gte"
    return "gt3"


def class_from_telemetry(vehicle_class: str, car_name: str = "") -> tuple[str, str]:
    """(label, budget key). The shared-memory class wins. An empty field uses the name.

    LMGT3 uses the GT3 braking budget. The label stays LMGT3 so the log shows
    what the game said.
    """
    field = (vehicle_class or "").strip().lower().replace(" ", "").replace("-", "").replace("_", "")
    if field:
        for token, label, budget in _CLASS_FIELD:
            if token in field:
                return label, budget
    budget = car_class(car_name)
    label = {"hypercar": "Hypercar", "lmp2": "LMP2", "gte": "GTE", "gt3": "GT3"}[budget]
    return label, budget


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
    # The trail of the stop now under the car. The bar stays up, including at 0.
    in_stop: bool = False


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
    front_slip: float = 0.0,
    slip_rising: bool = False,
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
    decel_g: float = CLASS_G["gt3"][0],
    curve=None,
) -> HudState:
    """One frame of the card. The word is a label for one signed pedal.

    The pedal comes from the safe-speed curve. Callers that only have saved
    apexes get a curve built from those apexes. There is no zone clock, no
    second brake rule, and no mark remembered from an older word.
    """
    del reference_brake, max_decel, lead_s, extra_m, previous_steer
    del throttle_delay_m, reference_throttle, force_gentle, gear
    from .plan import Pedal, RearSlide, curve_from_points, pedal_target, ramp_positive, steady_pedal

    speed_text = str(display_speed(max(0.0, speed_mps), unit))
    if latch is not None and now_t is not None and latch.frame_t == now_t and isinstance(latch.cached, HudState):
        return latch.cached
    share = clamp_aggression(aggression)
    # Apexes alone are a known corner. Dropping them made a saved stop list
    # invisible until a curvature bin happened to be filled.
    # A curve the car is actually driving is the learning lap, even before
    # the first chord. A saved empty curve still falls back to the cue list.
    driven = curve is not None and (
        curve.seen > 0 or any(curve.observations) or bool(curve.apexes)
    )
    env = curve if driven else None
    if env is None and points and length_m > 100:
        env = curve_from_points(points, length_m, max(0.8, lat_limit_g) * 9.81)
    corner = ""
    near_apex = False
    if points and length_m > 100:
        chosen, _to_brake, to_apex, _to_throttle = _active(points, lap_dist_m, length_m)
        near_apex = abs(to_apex) < 90.0
        if near_apex:
            corner = chosen.name
    rear_loose = None
    if latch is not None:
        tracker = getattr(latch, "rear_slide", None)
        if not isinstance(tracker, RearSlide):
            tracker = RearSlide()
            latch.rear_slide = tracker
        rear_loose = tracker.update(now_t, steer, yaw_rate, speed_mps, lat_g, rear_slip)
    if in_pits:
        plan_signed, word, reason = 0.0, "STEADY", ""
        phase = "cruise"
        distance = 0.0
        safe = 0.0
        in_stop = False
    else:
        accel = None
        closed = None
        committed = None
        if latch is not None and now_t is not None:
            prev_v = getattr(latch, "_speed", None)
            prev_t = getattr(latch, "_speed_t", None)
            if prev_v is not None and prev_t is not None and now_t > prev_t + 1e-4:
                dt = min(0.25, now_t - prev_t)
                if dt >= 0.02:
                    accel = (speed_mps - prev_v) / dt / 9.81
            latch._speed = speed_mps
            latch._speed_t = now_t
            closed = getattr(latch, "_closed_dist", None)
            committed = getattr(latch, "_committed_m", None)
            if closed is not None and length_m > 100:
                raw_ahead = (float(closed) - lap_dist_m) % length_m
                signed = raw_ahead if raw_ahead <= length_m * 0.5 else raw_ahead - length_m
                # Still in this corner: keep it closed. Well past it, or
                # round to where it is ahead again, and the next pass may brake.
                if signed < -40.0 or signed > 150.0:
                    latch._closed_dist = None
                    closed = None
        raw = pedal_target(
            speed_mps=speed_mps,
            dist_m=lap_dist_m,
            length_m=length_m,
            curve=env,
            brake=brake,
            lat_g=lat_g,
            slip=rear_slip,
            off_track=off_track,
            aggression=share,
            lat_limit_g=lat_limit_g,
            decel_g=decel_g,
            yaw_rate=yaw_rate,
            steer=steer,
            accel_g=accel,
            closed_dist=closed,
            committed_m=committed,
            front_slip=front_slip,
            throttle=throttle,
            slip_rising=slip_rising,
            rear_loose=rear_loose,
        )
        if latch is not None:
            latch._ahead = raw.distance_m
            latch._here = lap_dist_m
            latch._length = length_m
            latch._brake_now = brake
            if raw.bound and raw.distance_m > 1.0 and length_m > 100:
                latch._committed_m = (lap_dist_m + raw.distance_m) % length_m
            elif brake < 0.08:
                latch._committed_m = None
        raw = ramp_positive(latch, now_t, raw, lat_g, steer)
        if brake >= 0.08 and raw.word not in ("BRAKE", "LIFT", "EASE", "READY"):
            # Not a brake word, and his foot is down. The dwell drops power.
            raw = Pedal(0.0, "", "clear", raw.above, False, raw.distance_m, raw.safe_mps, bound=raw.bound)
        shown = steady_pedal(latch, now_t, raw)
        plan_signed, word, reason = shown.signed, shown.word, shown.reason
        # The walked mark can cross the BRAKE line one frame before the word.
        # A BRAKE whose mark is already in the lift band is LIFT.
        if word == "BRAKE" and plan_signed > -0.42:
            word = "LIFT"
            reason = ""
            # The state machine still says BRAKE. The card says LIFT, so the
            # readable-word timer has to start now or the next BRAKE is short.
            if latch is not None and getattr(latch, "_sm_word", None) != "LIFT":
                latch._sm_word = "LIFT"
                latch._sm_word_t = now_t
                latch._sm_phase = "lift"
        # A loaded tyre, or a one-frame g spike, is not a full brake.
        if word == "BRAKE" and abs(lat_g) >= 1.32 and -plan_signed >= 0.75:
            plan_signed = -0.74
        distance = shown.distance_m
        safe = shown.safe_mps
        in_stop = bool(getattr(shown, "bound", False))
        if points and length_m > 100 and word in ("READY", "BRAKE", "LIFT", "EASE"):
            corner = chosen.name
        phase = _phase_for(word, learning=learning and env is None and not points)
    target_brake = max(0.0, -plan_signed)
    target_throttle = max(0.0, plan_signed)
    hint = reason or (str(display_speed(safe, unit)) if word in ("READY", "BRAKE", "LIFT") and safe > 0 else "")
    if word in ("FULL", "MORE", "GENTLE"):
        hint = str(int(round(target_throttle * 100)))
    seconds = distance / max(speed_mps, 1.0) if word == "READY" and speed_mps > 1 else 0.0
    state = HudState(
        phase=phase,
        speed_mps=speed_mps,
        speed_text=speed_text,
        headline=word,
        hint=hint,
        next_line="",
        bar_fill=1.0 if word in ("BRAKE", "READY", "LIFT") else 0.0,
        bar_label=hint if word in ("READY", "BRAKE") else "",
        brake_guide=target_brake,
        accent=_word_color(word),
        target_mps=safe,
        corner_name=corner,
        live_brake=_clamp01(brake),
        target_brake=target_brake,
        brake_match="good",
        show_brake_bar=False,
        draw_arrow=word in ("BRAKE", "LIFT"),
        seconds_to_cue=seconds,
        live_throttle=_clamp01(throttle),
        target_throttle=target_throttle,
        show_throttle_bar=False,
        throttle_match="good",
        show_pedal=bool(word) or in_stop,
        reason=reason,
        in_stop=in_stop,
    )
    if latch is not None and now_t is not None:
        latch.frame_t = now_t
        latch.cached = state
    return state


def _phase_for(word: str, *, learning: bool) -> str:
    if not word:
        return "neutral"
    if learning and word in ("FULL", "MORE", "GENTLE", "STEADY"):
        return "learning"
    if word == "READY":
        return "ready"
    if word in ("BRAKE", "LIFT"):
        return "brake"
    if word == "EASE":
        return "ease"
    if word == "WAIT":
        return "hold"
    return "throttle"


def _word_color(word: str) -> str:
    if not word:
        return "neutral"
    if word == "BRAKE":
        return "red"
    if word in ("LIFT", "READY", "WAIT"):
        return "amber"
    if word == "EASE":
        return "amber"
    return "green"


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
    decel_g, lat_g = CLASS_G[class_from_telemetry(getattr(usable[-1], "vehicle_class", ""), car or usable[-1].car)[1]]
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
        from .plan import learn_curve, learn_stops

        session._speed_curve = learn_curve(
            getattr(session, "_speed_curve", None),
            samples,
            CLASS_G[class_from_telemetry(getattr(sample, "vehicle_class", ""), getattr(sample, "car", ""))[1]][1] * 9.81,
        )
        session._speed_curve = learn_stops(session._speed_curve, samples)
        session._curve_dirty = True
        from .racing_line import learn_line

        session._racing_line = learn_line(getattr(session, "_racing_line", None), samples)
        session._line_dirty = True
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
