"""Turn a reference corner and the current attempt into one tip.

Every candidate carries an estimated time loss. The spoken tip is the single
largest loss. Brake-point error and line error compete on that number, and
so do peak, release and trail-brake shape.
"""

from __future__ import annotations

from .models import CornerAdvice, CornerMetrics, Settings, Tip, display_speed
from .trace import signed_delta_m


def _tip(kind: str, corner: str, loss: float, value: float = 0.0, unit: str = "km/h") -> Tip:
    return Tip(kind=kind, phrase=phrase_for(kind, corner, value, unit), loss_s=loss, corner=corner, value=value)


def phrase_for(kind: str, corner: str, value: float, unit: str = "km/h") -> str:
    metres = int(math_round(value))
    if kind == "brake_later":
        return f"{corner}: brake {metres} metres later"
    if kind == "brake_earlier":
        return f"{corner}: brake {metres} metres earlier"
    if kind == "carry_speed":
        return f"{corner}: carry more speed"
    if kind == "throttle_earlier":
        return f"{corner}: get on throttle earlier"
    if kind == "smooth_brake":
        return f"{corner}: smooth on the brake"
    if kind == "turn_in_later":
        return f"{corner}: turn in later"
    if kind == "turn_in_earlier":
        return f"{corner}: turn in earlier"
    if kind == "apex_wait":
        return f"{corner}: apex is later, wait for it"
    if kind == "hug_inside":
        return f"{corner}: hug the inside at the apex"
    if kind == "wide_apex":
        return f"{corner}: you're wide at the apex"
    if kind == "track_out":
        return f"{corner}: use all the track on exit"
    if kind == "brake_harder":
        return f"{corner}: brake harder at first"
    if kind == "release_smooth":
        return f"{corner}: release the brake more smoothly"
    if kind == "trail_brake":
        return f"{corner}: trail the brake into the turn"
    if kind == "too_much_brake":
        return f"{corner}: too much brake while turning"
    if kind == "off_brake_apex":
        return f"{corner}: off the brake by the apex"
    if kind == "target_speed":
        return f"{corner}, about {int(math_round(value))}"
    return f"{corner}: smooth inputs"


def math_round(value: float) -> float:
    import math

    return math.floor(value + 0.5)


def target_speed_phrase(corner: str, min_speed_mps: float, unit: str) -> str:
    return phrase_for("target_speed", corner, display_speed(min_speed_mps, unit), unit)


def compare_metrics(
    reference: CornerMetrics,
    current: CornerMetrics,
    length_m: float,
) -> CornerAdvice:
    tips: list[Tip] = []
    name = reference.name or current.name
    entry = max(reference.entry_speed_mps, 18.0)

    brake_delta = signed_delta_m(current.brake_dist_m, reference.brake_dist_m, length_m)
    if brake_delta <= -8.0:
        metres = -brake_delta
        tips.append(_tip("brake_later", name, metres / entry, metres))
    elif brake_delta >= 8.0 and current.min_speed_mps < reference.min_speed_mps - 1.5:
        tips.append(_tip("brake_earlier", name, brake_delta / entry * 0.65, brake_delta))

    speed_delta = current.min_speed_mps - reference.min_speed_mps
    if speed_delta <= -1.3 and brake_delta > -8.0 and reference.min_speed_mps > 8:
        fraction = -speed_delta / reference.min_speed_mps
        tips.append(_tip("carry_speed", name, fraction * 0.45, -speed_delta))

    throttle_delta = signed_delta_m(current.throttle_dist_m, reference.throttle_dist_m, length_m)
    if throttle_delta >= 10.0:
        tips.append(
            _tip(
                "throttle_earlier",
                name,
                throttle_delta / max(current.min_speed_mps, 15.0) * 0.55,
                throttle_delta,
            )
        )

    if current.roughness > max(0.55, reference.roughness * 2.0) and abs(brake_delta) < 8:
        tips.append(_tip("smooth_brake", name, min(0.28, 0.08 + current.roughness * 0.05), current.roughness))

    # Brake shape. Losses are sized so a clear shape error can beat a small
    # brake-point miss, and a large brake-point miss still wins.
    peak_gap = reference.peak_brake - current.peak_brake
    if peak_gap >= 0.18 and reference.peak_brake >= 0.55:
        tips.append(_tip("brake_harder", name, peak_gap * 0.85, peak_gap))
    elif current.time_to_peak_s > reference.time_to_peak_s + 0.35 and current.peak_brake + 0.1 >= reference.peak_brake:
        late = current.time_to_peak_s - reference.time_to_peak_s
        tips.append(_tip("brake_harder", name, min(0.35, late * 0.4), late))

    release_gap = reference.release_time_s - current.release_time_s
    abrupt = current.release_time_s < 0.30 and release_gap > 0.28 and reference.peak_brake > 0.4
    if abrupt:
        tips.append(_tip("release_smooth", name, 0.16 + min(0.20, release_gap * 0.25), release_gap))

    if (
        reference.brake_at_turn_in >= 0.18
        and current.brake_at_turn_in <= 0.06
        and not abrupt
    ):
        gap = reference.brake_at_turn_in - current.brake_at_turn_in
        tips.append(_tip("trail_brake", name, 0.12 + gap * 0.35, gap))

    turning_gap = current.brake_while_turning - reference.brake_while_turning
    if (turning_gap >= 0.22 and current.brake_while_turning >= 0.42) or current.lock_fraction >= 0.35:
        loss = max(turning_gap, current.lock_fraction) * 0.55
        tips.append(_tip("too_much_brake", name, max(0.12, loss), turning_gap))

    apex_brake_gap = current.brake_at_apex - reference.brake_at_apex
    if current.brake_at_apex >= 0.15 and apex_brake_gap >= 0.10:
        tips.append(_tip("off_brake_apex", name, apex_brake_gap * 0.6, apex_brake_gap))

    turn_delta = signed_delta_m(current.turn_in_dist_m, reference.turn_in_dist_m, length_m)
    if turn_delta <= -8.0:
        metres = -turn_delta
        tips.append(_tip("turn_in_later", name, metres / entry * 0.75, metres))
    elif turn_delta >= 8.0:
        tips.append(_tip("turn_in_earlier", name, turn_delta / entry * 0.7, turn_delta))

    apex_delta = signed_delta_m(current.apex_dist_m, reference.apex_dist_m, length_m)
    if apex_delta <= -8.0:
        metres = -apex_delta
        tips.append(_tip("apex_wait", name, metres / max(reference.min_speed_mps, 12.0) * 0.7, metres))

    inside_miss = reference.apex_inside_m - current.apex_inside_m
    if inside_miss >= 3.4:
        tips.append(_tip("wide_apex", name, (inside_miss - 0.4) * 0.075, inside_miss))
    elif inside_miss >= 1.4:
        tips.append(_tip("hug_inside", name, (inside_miss - 0.3) * 0.07, inside_miss))

    short_exit = reference.track_out_m - current.track_out_m
    if short_exit >= 1.6 and reference.track_out_m >= 1.5:
        tips.append(_tip("track_out", name, (short_exit - 0.4) * 0.065, short_exit))

    usable = [tip for tip in tips if tip.loss_s >= 0.05]
    best = max(usable, key=lambda tip: tip.loss_s) if usable else None
    rank = best.loss_s if best else 0.0
    return CornerAdvice(
        index=reference.index,
        name=name,
        rank_loss_s=rank,
        tip=best,
        components=usable,
        reference=reference,
        current=current,
    )


def choose_plan(advices: list[CornerAdvice], settings: Settings) -> dict[int, Tip]:
    """Which corners get a spoken tip on the next lap."""
    ranked = sorted(advices, key=lambda item: item.rank_loss_s, reverse=True)
    plan: dict[int, Tip] = {}
    if not ranked:
        return plan
    primary = settings.speak_loss_threshold()
    extra = settings.extra_corner_threshold()

    def maybe_add(advice: CornerAdvice, threshold: float, allow_speed: bool) -> None:
        if advice.tip is not None and advice.rank_loss_s >= threshold:
            plan[advice.index] = advice.tip
            return
        if allow_speed and settings.call_target_speed and advice.reference is not None:
            if advice.tip is None or advice.rank_loss_s < threshold:
                speed = display_speed(advice.reference.min_speed_mps, settings.speed_unit)
                plan[advice.index] = Tip(
                    kind="target_speed",
                    phrase=target_speed_phrase(advice.name, advice.reference.min_speed_mps, settings.speed_unit),
                    loss_s=0.04,
                    corner=advice.name,
                    value=float(speed),
                )

    # Quiet: only the worst corner. Normal: worst, plus any other big loss.
    # Chatty: every corner that clears the lower bar. Target-speed callouts
    # fill a corner only when nothing more important qualified.
    if settings.verbosity == "quiet":
        maybe_add(ranked[0], primary, allow_speed=True)
        return plan
    maybe_add(ranked[0], primary, allow_speed=True)
    for advice in ranked[1:]:
        maybe_add(advice, extra, allow_speed=settings.verbosity == "chatty")
    if settings.verbosity == "chatty" and settings.call_target_speed:
        for advice in ranked:
            maybe_add(advice, extra, allow_speed=True)
    return plan
