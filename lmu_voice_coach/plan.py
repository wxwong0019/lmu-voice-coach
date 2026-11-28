"""One signed pedal for the card, from a safe-speed curve along the lap.

The curve is curvature already driven, not one apex speed and not the speed
the car happened to be carrying. The pedal is the acceleration that curve
still requires, clipped by the traction circle. Lateral g already in use and
brake already applied both spend grip, so the pedal cannot sit on the throttle
side while the tyres are still braking.

The word is a label for that same pedal. READY is only the label for a real
brake point that is still ahead, and only while the car is above the curve.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

BIN_M = 10.0
# A chord looser than this is a straight. Tighter than this is a spin kink.
KAPPA_MIN = 0.0018
KAPPA_MAX = 0.045
# Below this gap the bend is not a stop. A fast kink lives inside it.
MIN_GAP_MPS = 4.0
# Below this required deceleration the bend is not worth a brake word.
MIN_DECEL = 1.6
# The pedal has to leave its current value by this much, and stay there.
HYSTERESIS = 0.10
HYSTERESIS_S = 0.12
# Brake pedal above this means the tyre is already braking. No throttle target.
BRAKE_IN_USE = 0.08
# A slide is wheelspin past this. Normal straight-line wheelspin is below it
# and does not shrink the throttle circle.
REAR_SLIP_SLIDE = 3.5
# Apex lock. The exit ceiling is a little throttle here, and full when the
# wheel is straight.
APEX_STEER = 0.55
# How fast the exit mark may rise, per second. Slow enough to walk
# GENTLE, then MORE, then FULL.
EXIT_RAMP_PER_S = 0.65
# Yaw, in rad/s, past the yaw the current lateral acceleration accounts for.
# A gripped car, wheel already opening, sits near zero. One lateral-g sample
# can cross this; the card waits SLIDE_HOLD_S before it treats that as a slide.
YAW_OVER_GRIP = 0.18
SLIDE_HOLD_S = 0.12


@dataclass
class SpeedCurve:
    """Learned curvature along the lap. Empty bins are not a limit yet."""

    length_m: float
    bin_m: float = BIN_M
    observations: list[list[float]] = field(default_factory=list)
    seen: int = 0
    last_dist: float | None = None
    recent: list = field(default_factory=list)

    def bins(self) -> int:
        if self.length_m <= 0:
            return 0
        return max(1, int(math.ceil(self.length_m / self.bin_m)))

    def _grow(self) -> None:
        count = self.bins()
        if len(self.observations) < count:
            self.observations.extend([] for _ in range(count - len(self.observations)))

    def add(self, dist_m: float, kappa: float) -> None:
        if self.length_m <= 0 or kappa <= 0:
            return
        self._grow()
        index = int(dist_m / self.bin_m) % self.bins()
        bucket = self.observations[index]
        bucket.append(kappa)
        if len(bucket) > 9:
            del bucket[:-9]

    def kappa_at(self, dist_m: float) -> float | None:
        """Median curvature of this metre and its neighbours. One noisy chord cannot win."""
        self._grow()
        count = self.bins()
        if count == 0 or len(self.observations) < count:
            return None
        index = int(dist_m / self.bin_m) % count
        centre = self.observations[index]
        samples: list[float] = []
        neighbour = False
        for step in (-1, 0, 1):
            bucket = self.observations[(index + step) % count]
            if step != 0 and bucket:
                neighbour = True
            samples.extend(bucket)
        # One chord in this bin is enough. A bin with nothing of its own needs
        # a neighbour on both sides, so a single spike does not paint the straight.
        if centre:
            pass
        elif neighbour and len(samples) >= 2:
            pass
        else:
            return None
        samples.sort()
        return samples[len(samples) // 2]

    def v_full(self, dist_m: float, lat_limit: float) -> float | None:
        """Safe speed at full aggression. None where the lap has not been learned."""
        kappa = self.kappa_at(dist_m)
        if kappa is None or kappa < KAPPA_MIN:
            return None
        return math.sqrt(max(lat_limit, 0.1) / kappa)

    def v_safe(self, dist_m: float, lat_limit: float, aggression: float) -> float | None:
        full = self.v_full(dist_m, lat_limit)
        if full is None:
            return None
        return full * math.sqrt(max(0.5, min(1.0, aggression)))


def curve_from_points(points, length_m: float, lat_limit: float) -> SpeedCurve:
    """A curve with one dip per saved corner, for callers that still pass apexes.

    The live card does not use this. It learns curvature from the driven line.
    """
    curve = SpeedCurve(length_m=length_m)
    if length_m <= 0:
        return curve
    for point in points:
        # Two neighbouring bins, so the median smoother still sees the dip.
        dist = point.apex_m % length_m
        speed = max(8.0, point.target_mps)
        kappa = lat_limit / (speed * speed)
        curve.add(dist, kappa)
        curve.add(dist, kappa)
    return curve


def learn_curve(curve: SpeedCurve | None, samples, lat_limit: float) -> SpeedCurve:
    """Fold new samples into the curve. A spin's kink is not a corner.

    Only the new tail is walked, so a long recording stays cheap and the
    corner is known as soon as its chord exists.
    """
    if curve is None:
        curve = SpeedCurve(length_m=0.0)
    if not samples:
        return curve
    curve.length_m = samples[-1].track_length_m or curve.length_m
    curve._grow()
    start = curve.seen
    for item in samples[start:]:
        if item.track_length_m <= 100 or item.in_pits:
            continue
        last = curve.last_dist
        if last is not None and item.lap_dist_m >= last and item.lap_dist_m - last < 8.0:
            continue
        curve.recent.append(item)
        curve.last_dist = item.lap_dist_m
        if len(curve.recent) > 3:
            del curve.recent[:-3]
        if len(curve.recent) < 3:
            continue
        before, here, after = curve.recent
        if _slipped(before) or _slipped(here) or _slipped(after) or here.speed_mps < 12.0:
            continue
        kappa = _kappa(before, here, after)
        if kappa is None or not (KAPPA_MIN < kappa < KAPPA_MAX):
            continue
        if here.speed_mps * here.speed_mps * kappa < lat_limit * 0.35:
            continue
        curve.add(here.lap_dist_m, kappa)
    curve.seen = len(samples)
    return curve


def _slipped(sample) -> bool:
    return abs(getattr(sample, "rear_slip", 0.0) or 0.0) > 3.5


def _kappa(before, here, after) -> float | None:
    ax, az = before.x, before.z
    bx, bz = here.x, here.z
    cx, cz = after.x, after.z
    a = math.hypot(bx - ax, bz - az)
    b = math.hypot(cx - bx, cz - bz)
    c = math.hypot(cx - ax, cz - az)
    if a < 1.0 or b < 1.0 or c < 1.0:
        return None
    area = abs((bx - ax) * (cz - az) - (cx - ax) * (bz - az)) * 0.5
    return 4.0 * area / (a * b * c)


@dataclass(frozen=True)
class Pedal:
    """The only number the card shows. Negative is brake, positive is throttle."""

    signed: float
    word: str
    reason: str
    above: bool
    real_brake: bool
    distance_m: float
    safe_mps: float


def pedal_target(
    *,
    speed_mps: float,
    dist_m: float,
    length_m: float,
    curve: SpeedCurve | None,
    brake: float,
    lat_g: float,
    slip: float,
    off_track: bool,
    aggression: float,
    lat_limit_g: float,
    decel_g: float,
    yaw_rate: float = 0.0,
    steer: float = 0.0,
    front_slip: float = 0.0,
    throttle: float = 0.0,
    slip_rising: bool = False,
    rear_loose: bool | None = None,
) -> Pedal:
    share = max(0.5, min(1.0, aggression))
    lat_limit = max(0.8, lat_limit_g) * 9.81
    long_max = max(0.8, decel_g) * share * 9.81
    # Throttle spends the cornering budget. Rear slip below a real slide does
    # not shrink it: that wheelspin is how a straight puts the power down.
    # The braking budget stays on the brake side.
    corner_budget = lat_limit * share
    circle = corner_budget
    # The slice is what lateral g has not used. The brake he is already
    # applying does not shrink the target: the target is the whole brake,
    # and the coast branch keeps it off the throttle while the pedal is down.
    long_left = math.sqrt(max(0.0, circle * circle - (abs(lat_g) * 9.81) ** 2)) if abs(lat_g) * 9.81 < circle else 0.0

    # Rising wheelspin is already in the circle above. It is not a second
    # slide rule: a tenth of a metre per frame of longitudinal slip is how a
    # normal exit puts the power down. Callers still pass the flag.
    del slip_rising
    # None means this one sample. The card passes the held answer, so a
    # single dip in lateral g cannot zero the throttle.
    if rear_loose is None:
        loose = slip > REAR_SLIP_SLIDE or yaw_ahead(steer, yaw_rate, speed_mps, lat_g)
    else:
        loose = rear_loose
    agree = yaw_agrees(steer, yaw_rate, speed_mps, lat_g) and not loose
    demand, distance, safe = _binding(
        speed_mps, dist_m, length_m, curve, lat_limit, share, long_max,
        yaw_rate=yaw_rate if agree else 0.0,
    )
    above = safe > 0.0 and speed_mps > safe + 1.0
    real = demand >= MIN_DECEL and above and speed_mps > safe + MIN_GAP_MPS
    push = front_push(steer, yaw_rate, speed_mps, front_slip, slip, lat_g) and real

    if off_track or slip > 6.0 or (loose and not push):
        # EASE is the only slide word. The mark stays in the centre.
        signed, kind = 0.0, "slide"
    elif real:
        # The brake cannot ask for more longitudinal grip than the circle
        # has left. A full circle is not a firm brake. It is still the stop:
        # zero would hide a car that is over the safe speed of a tighter
        # part, including a first sighting whose yaw is already too fast.
        # What fits is a light trail, on the brake side.
        signed = -min(demand, long_left) / max(long_max, 1.0)
        if signed > -0.05:
            signed, kind = -0.16, "brake"
        else:
            kind = "brake"
    elif brake >= BRAKE_IN_USE:
        signed, kind = 0.0, "coast"
    else:
        circle_frac = long_left / max(corner_budget, 1.0)
        signed = min(1.0, circle_frac, _exit_ceiling(steer))
        if signed < 0.14:
            signed, kind = 0.0, "grip"
        else:
            kind = "go"
    # READY is the last couple of seconds before the stop. A mild demand
    # further out is a lift, so the yellow word cannot sit there for a whole straight.
    label_distance = distance
    if speed_mps > 1.0 and distance > speed_mps * 2.6 and signed > -0.42:
        label_distance = 0.0
    word, reason = _label(signed, kind, real, above, label_distance)
    return Pedal(signed, word, reason, above, real, label_distance, safe)


def _binding(speed, dist, length, curve, lat_limit, share, long_max, yaw_rate=0.0):
    """Strongest deceleration the road ahead still requires, and where.

    Live yaw is one more sample of the same curve, at the radius the car is
    on now. It is not stored, and it is not a second brake rule.
    """
    if speed < 8.0 or length <= 0:
        return 0.0, 0.0, 0.0
    step = curve.bin_m if curve is not None else BIN_M
    look = min(450.0, (speed * speed) / max(4.0, long_max) + 60.0)
    best_a = 0.0
    best_d = 0.0
    best_v = 0.0
    # Only the bin under the car. A bin already behind him is the corner he
    # has left; treating it as 10 m ahead made BRAKE flicker back to FULL.
    if curve is not None:
        here = curve.v_safe(dist, lat_limit, share)
        if here is not None and speed > here + MIN_GAP_MPS:
            best_a = (speed * speed - here * here) / (2.0 * step)
            best_d = step
            best_v = here
    live = _yaw_speed(speed, yaw_rate, lat_limit, share)
    if live is not None and speed > live + MIN_GAP_MPS:
        ahead = max(18.0, min(40.0, speed * 0.45))
        needed = (speed * speed - live * live) / (2.0 * ahead)
        if needed > best_a:
            best_a = needed
            best_d = ahead
            best_v = live
    travelled = step
    while curve is not None and travelled <= look:
        safe = curve.v_safe((dist + travelled) % length, lat_limit, share)
        if safe is not None and speed > safe + MIN_GAP_MPS:
            needed = (speed * speed - safe * safe) / (2.0 * travelled)
            if needed > best_a:
                best_a = needed
                best_d = travelled
                best_v = safe
        travelled += step
    return best_a, best_d, best_v


def _yaw_speed(speed: float, yaw_rate: float, lat_limit: float, share: float) -> float | None:
    """Safe speed of the radius the car is rotating on, or nothing on a straight.

    A fast kink he is only a few km/h over does not qualify: the same gap the
    learned curve uses, and only once the yaw is a real bend.
    """
    # Under 35 m/s a small yaw is a hairpin he is already in, not the
    # fast kink a first sighting has to warn for. Those stay on the curve.
    if speed < 35.0 or abs(yaw_rate) < 0.22:
        return None
    kappa = abs(yaw_rate) / speed
    if not (KAPPA_MIN < kappa < KAPPA_MAX):
        return None
    return math.sqrt(max(lat_limit, 0.1) / kappa) * math.sqrt(max(0.5, min(1.0, share)))


def yaw_over_grip(speed: float, yaw: float, lat_g: float) -> float:
    """How far yaw is past the lateral acceleration the tyres are making.

    A car on its tyres has lateral acceleration about equal to speed times
    yaw, so this is near zero while the wheel is opening on exit. A rear
    that has let go keeps rotating after the lateral g falls away.
    """
    if speed < 8.0:
        return 0.0
    supported = abs(lat_g) * 9.81 / speed
    return abs(yaw) - supported


def _opposite_lock(steer: float, yaw: float) -> bool:
    """The wheel is against the rotation. That is the rear, not road noise."""
    return abs(steer) >= 0.05 and steer * yaw < 0.0 and abs(yaw) > 0.40


def yaw_ahead(steer: float, yaw: float, speed: float, lat_g: float = 0.0) -> bool:
    """This sample has the rear rotating past the grip it still has.

    A nearly straight wheel with a small yaw is road noise. Opposite lock
    counts once the yaw is real. Yaw merely larger than the steering does
    not: that is how a gripped exit looks.
    """
    if abs(yaw) < 0.30:
        return False
    if _opposite_lock(steer, yaw):
        return True
    return yaw_over_grip(speed, yaw, lat_g) > YAW_OVER_GRIP


def yaw_agrees(steer: float, yaw: float, speed: float, lat_g: float = 0.0) -> bool:
    """Live yaw may lower the safe speed while the rear is still holding.

    Agreeing means the same direction. It does not mean the yaw matches the
    wheel's magnitude: the wheel opens before the car does.
    """
    if abs(yaw) < 0.22 or abs(steer) < 0.08:
        return False
    if steer * yaw <= 0:
        return False
    if yaw_ahead(steer, yaw, speed, lat_g):
        return False
    return True


def front_push(
    steer: float,
    yaw: float,
    speed: float,
    front_slip: float,
    rear_slip: float,
    lat_g: float = 0.0,
) -> bool:
    """Fronts locking, rear still holding.

    front_slip is how far the front wheels are slower than the car, in m/s.
    It is lockup, not a lateral slip angle, and it is never negative.
    A front that only pushes sideways, with the wheels still rolling, is not
    this signal. That car is still gripped, so the brake comes from the
    safe speed on its own.
    """
    if rear_slip >= 2.0 or front_slip < 1.2:
        return False
    if yaw_ahead(steer, yaw, speed, lat_g):
        return False
    if abs(steer) < 0.12 or steer * yaw < 0.0:
        return False
    return True


class RearSlide:
    """Whether the card may treat the rear as loose.

    Wheelspin past the slide line, and opposite lock, are immediate. Yaw
    that merely exceeds the grip has to last a tenth of a second. One
    lateral-g sample dips that far on a car that is still on its tyres.
    The same timestamp returns the same answer, so the card and the glass agree.
    """

    def __init__(self) -> None:
        self.since: float | None = None
        self.active: bool = False
        self.seen_t: float | None = None

    def update(
        self,
        now_t: float | None,
        steer: float,
        yaw: float,
        speed: float,
        lat_g: float,
        slip: float,
    ) -> bool:
        if now_t is not None and self.seen_t is not None and now_t == self.seen_t:
            return self.active
        self.seen_t = now_t
        if slip > REAR_SLIP_SLIDE or _opposite_lock(steer, yaw):
            self.since = now_t
            self.active = True
            return True
        if yaw_ahead(steer, yaw, speed, lat_g):
            if self.since is None:
                self.since = now_t
            held = now_t is None or now_t - (self.since or now_t) >= SLIDE_HOLD_S
            self.active = bool(held)
            return self.active
        self.since = None
        self.active = False
        return False


def _label(signed: float, kind: str, real: bool, above: bool, distance: float) -> tuple[str, str]:
    """The word is this pedal. READY is a brake target whose point is still ahead."""
    if kind == "slide":
        return "EASE", "slide"
    if signed <= -0.05:
        # Any brake mark is a brake word. READY is the lighter one, and only
        # while a real stop is still ahead and the car is above the curve.
        if signed <= -0.42:
            return "BRAKE", ""
        if real and above and distance > 30.0 and signed <= -0.38:
            return "READY", ""
        return "LIFT", ""
    if signed >= 0.72:
        return "FULL", ""
    if signed >= 0.42:
        return "MORE", ""
    if signed >= 0.14:
        return "GENTLE", ""
    if kind == "grip":
        return "STEADY", "grip"
    if kind == "slide":
        return "STEADY", "slide"
    return "STEADY", ""


def hold_pedal(latch, now_t: float | None, raw: Pedal) -> Pedal:
    """One hysteresis. The mark and the word are this one pedal.

    The raw pedal has to leave the shown value and stay out before either changes.
    READY may become BRAKE as the point arrives, because both are the same brake pedal.
    A slide goes to the centre at once. Nothing here restores an older mark.
    """
    if latch is None or now_t is None:
        return raw
    shown = getattr(latch, "plan_pedal", None)
    # A computed brake replaces a throttle word at once. The warning has to
    # show while his foot is still on the power. Waiting the tenth kept MORE
    # up over a straight that was already too fast.
    if isinstance(shown, Pedal) and shown.signed > 0.05 and raw.signed < -0.05:
        latch.plan_pedal = raw
        latch.plan_pending_signed = None
        latch.plan_pending_t = None
        return raw
    sliding = raw.word == "EASE" or raw.reason == "slide"
    shown_sliding = isinstance(shown, Pedal) and (shown.word == "EASE" or shown.reason == "slide")
    # A circle that has just filled cannot keep showing the firm brake from
    # the frame before. The clip is the pedal now.
    if (
        isinstance(shown, Pedal)
        and shown.signed <= -0.42
        and raw.word == "LIFT"
        and -0.42 < raw.signed <= -0.05
    ):
        # The circle can only take a trail now. The firm mark does not sit
        # through the tenth while the tyres are already full.
        latch.plan_pedal = raw
        latch.plan_pending_signed = None
        latch.plan_pending_t = None
        return raw
    if (
        isinstance(shown, Pedal)
        and shown.signed <= -0.42
        and -0.05 < raw.signed < 0.14
        and raw.word in ("STEADY", "EASE")
    ):
        # The circle just filled, or the stop is over and the car is not
        # asking for throttle yet. A firm brake cannot stay up. A real
        # release onto the straight still eases through the hold.
        latch.plan_pedal = raw
        latch.plan_pending_signed = None
        latch.plan_pending_t = None
        return raw
    # A rear letting go replaces BRAKE at once. The hold must not keep a brake
    # word over a slide, and it must follow LIFT/STEADY/EASE as the throttle moves.
    if sliding and isinstance(shown, Pedal) and shown.reason == "slide" and {shown.word, raw.word} <= {"EASE", "LIFT"}:
        # Slip crossing the big-slide line is the same moment. Keep the word up.
        kept = Pedal(raw.signed, shown.word, "slide", raw.above, False, raw.distance_m, raw.safe_mps)
        latch.plan_pedal = kept
        latch.plan_pending_signed = None
        latch.plan_pending_t = None
        return kept
    if sliding and isinstance(shown, Pedal) and (shown.word != raw.word or shown.reason != "slide"):
        latch.plan_pedal = raw
        latch.plan_pending_signed = None
        latch.plan_pending_t = None
        return raw
    if sliding and not shown_sliding:
        latch.plan_pedal = raw
        latch.plan_pending_signed = None
        latch.plan_pending_t = None
        return raw
    if shown_sliding and sliding:
        # Stay on the slide word already showing. Slip wobble is not a new instruction.
        latch.plan_pedal = Pedal(0.0, shown.word, "slide", raw.above, False, raw.distance_m, raw.safe_mps)
        latch.plan_pending_signed = None
        latch.plan_pending_t = None
        return latch.plan_pedal
    if shown_sliding and not sliding:
        # Stay with the slide long enough that a corner sample cannot
        # rename it, and a slide sample cannot rename the corner, every frame.
        wait = 0.40
        pending = getattr(latch, "plan_pending_signed", None)
        if pending is None or (raw.signed <= -0.05) != (pending <= -0.05):
            latch.plan_pending_signed = raw.signed
            latch.plan_pending_t = now_t
            return shown
        if now_t - (latch.plan_pending_t or now_t) < wait:
            return shown
        latch.plan_pedal = raw
        latch.plan_pending_signed = None
        latch.plan_pending_t = None
        return raw
    if not isinstance(shown, Pedal):
        latch.plan_pedal = raw
        latch.plan_pending_signed = None
        latch.plan_pending_t = None
        return raw
    if abs(raw.signed - shown.signed) < HYSTERESIS:
        latch.plan_pending_signed = None
        latch.plan_pending_t = None
        word, reason = _label(shown.signed, _kind(shown), raw.real_brake, raw.above, raw.distance_m)
        # Leaving a full brake does not walk back through READY. READY is only the way in.
        if shown.word in ("BRAKE", "LIFT") and word == "READY":
            word, reason = "LIFT", ""
        updated = Pedal(shown.signed, word, reason, raw.above, raw.real_brake, raw.distance_m, raw.safe_mps)
        latch.plan_pedal = updated
        return updated
    pending = getattr(latch, "plan_pending_signed", None)
    same_brake = pending is not None and raw.signed <= -0.05 and pending <= -0.05
    if pending is None or (not same_brake and abs(raw.signed - pending) >= HYSTERESIS):
        latch.plan_pending_signed = raw.signed
        latch.plan_pending_t = now_t
        return shown
    started = getattr(latch, "plan_pending_t", None)
    if started is not None and now_t - started >= HYSTERESIS_S:
        chosen = _leaving_brake(shown, raw)
        latch.plan_pedal = chosen
        latch.plan_pending_signed = None
        latch.plan_pending_t = None
        return chosen
    return shown


def _leaving_brake(shown, raw: Pedal) -> Pedal:
    """READY is only the way into a stop. Leaving BRAKE does not walk back through it."""
    if isinstance(shown, Pedal) and shown.word in ("BRAKE", "LIFT") and raw.word == "READY":
        return Pedal(raw.signed, "LIFT", "", raw.above, raw.real_brake, raw.distance_m, raw.safe_mps)
    return raw


def _exit_ceiling(steer: float) -> float:
    """A little throttle at apex lock, full throttle once the wheel is opening.

    The falloff is steep only near full lock, so a tenth of steering on a
    fast exit does not hide the grip the circle still has.
    """
    lock = min(1.0, abs(steer) / APEX_STEER)
    return max(0.18, 1.0 - 0.82 * (lock ** 2.2))


def ramp_positive(latch, now_t: float | None, raw: Pedal, lat_g: float, steer: float) -> Pedal:
    """The exit mark rises at a followable rate and does not fall unless the rear slides.

    A straight with the car unloaded is the circle itself, so it is FULL
    rather than parked on MORE. A brake or a slide resets the rise.
    """
    if latch is None or now_t is None:
        return raw
    if getattr(latch, "_ramp_t", None) == now_t:
        return getattr(latch, "_ramp_pedal", raw)

    def remember(chosen: Pedal, mark: float, steer_min: float) -> Pedal:
        # Under the GENTLE line the word is STEADY, but the exit mark keeps
        # the fraction so the next frame can keep rising.
        if 0.0 < chosen.signed < 0.14:
            word, reason = _label(0.0, "grip", chosen.real_brake, chosen.above, chosen.distance_m)
            chosen = Pedal(0.0, word, reason, chosen.above, chosen.real_brake, chosen.distance_m, chosen.safe_mps)
        latch._exit_mark = mark
        latch._steer_min = steer_min
        latch._ramp_clock = now_t
        latch._ramp_t = now_t
        latch._ramp_pedal = chosen
        return chosen

    steer_abs = abs(steer)
    straight = steer_abs < 0.06 and abs(lat_g) < 0.5
    if straight:
        # Keep the full mark so a tenth of steering on the next frame
        # does not restart the rise from zero.
        latch._circle_dip_t = None
        return remember(raw, max(0.0, raw.signed), steer_abs)
    if raw.signed <= 0.0 or raw.word == "EASE":
        latch._circle_dip_t = None
        return remember(raw, 0.0, steer_abs)

    prev = float(getattr(latch, "_exit_mark", 0.0) or 0.0)
    prev_t = getattr(latch, "_ramp_clock", None)
    # The first sample of a moment shows the circle. The ramp starts after that,
    # so a one-frame call is not held at zero.
    if prev_t is None:
        return remember(raw, max(0.0, raw.signed), steer_abs)
    ref = float(getattr(latch, "_steer_min", steer_abs) or 0.0)
    dt = max(0.0, min(0.25, now_t - prev_t))
    opening = steer_abs + 0.008 < ref
    ceiling = _exit_ceiling(steer)
    # A one-frame dip in the circle keeps the mark. A corner that stays
    # loaded does not: the straight's FULL must not still be the target
    # once the tyres are full. That is the power-on spin.
    below = raw.signed + 0.15 < prev
    dip = getattr(latch, "_circle_dip_t", None)
    if below:
        if dip is None:
            latch._circle_dip_t = now_t
            dip = now_t
    else:
        latch._circle_dip_t = None
        dip = None
    dip_held = dip is not None and now_t - dip >= SLIDE_HOLD_S
    if opening and raw.signed + 1e-6 < prev and not dip_held:
        # The wheel is opening and the circle only dipped. Keep the mark.
        signed = prev
        ref = steer_abs
    elif opening and raw.signed + 1e-6 < prev:
        # Still opening, but the tyres have been short of this mark.
        # Come down toward the circle. One step stays inside the exit hold,
        # so a recorded gap cannot look like the mark fell off a cliff.
        signed = max(raw.signed, prev - min(0.06, EXIT_RAMP_PER_S * max(dt, 0.02)))
        ref = steer_abs
    elif (not opening) and ceiling < prev - 0.08 and raw.signed <= ceiling + 0.02:
        # More lock dropped the steering cap, and the circle agrees. A lateral-g
        # dip under a still-high cap does not pull the mark down.
        signed = raw.signed
        ref = max(ref, steer_abs)
    elif raw.signed + 1e-6 >= prev:
        signed = min(raw.signed, prev + EXIT_RAMP_PER_S * max(dt, 0.02))
        if opening or steer_abs > ref:
            ref = steer_abs
    elif dip_held:
        # Same wheel, and the circle has stayed below the mark. Follow it.
        signed = raw.signed
        if steer_abs > ref:
            ref = steer_abs
    else:
        signed = prev
        if steer_abs > ref:
            ref = steer_abs
    kind = "go" if signed >= 0.14 else "grip"
    word, reason = _label(signed, kind, raw.real_brake, raw.above, raw.distance_m)
    chosen = Pedal(signed, word, reason, raw.above, raw.real_brake, raw.distance_m, raw.safe_mps)
    return remember(chosen, max(0.0, signed), ref)


def _kind(pedal: Pedal) -> str:
    if pedal.word == "EASE":
        return "slide"
    if pedal.reason == "slide":
        return "steady-slide"
    if pedal.reason == "grip":
        return "grip"
    if pedal.signed < -0.05:
        return "brake"
    if pedal.signed > 0.05:
        return "go"
    return "coast"
