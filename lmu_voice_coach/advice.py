"""Turn a reference corner and the current attempt into one tip.

The spoken tip is the phase that lost the most time. Seconds come from the
delta-time trace: integrate ds/v on the reference and on the attempt over the
same brake, apex and exit distances, and keep the positive difference.
"""

from __future__ import annotations

from dataclasses import dataclass

from .models import CornerAdvice, CornerMetrics, Settings, Tip, display_speed
from .trace import LapTrace, forward_m, signed_delta_m, time_between


# Which distance band a phrase is blaming. Ranking uses that band's seconds.
PHASE = {
    "brake_later": "brake",
    "brake_earlier": "brake",
    "smooth_brake": "brake",
    "brake_harder": "brake",
    "release_smooth": "brake",
    "too_much_brake": "brake",
    "carry_speed": "apex",
    "trail_brake": "apex",
    "off_brake_apex": "apex",
    "turn_in_later": "apex",
    "turn_in_earlier": "apex",
    "apex_wait": "apex",
    "hug_inside": "apex",
    "wide_apex": "apex",
    "throttle_earlier": "exit",
    "track_out": "exit",
}


@dataclass(frozen=True)
class PhaseLoss:
    """Seconds the attempt was slower than the reference in each band."""

    brake_s: float = 0.0
    apex_s: float = 0.0
    exit_s: float = 0.0

    def seconds(self, kind: str) -> float:
        phase = PHASE.get(kind, "brake")
        return max(0.0, float(getattr(self, phase + "_s")))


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


def _segment_delta_s(reference: LapTrace, current: LapTrace, start_m: float, end_m: float) -> float:
    """Seconds current lost against reference between two lap distances.

    Positive means the attempt took longer. A backwards or huge span is not a
    corner phase and contributes nothing.
    """
    length = reference.track_length_m or current.track_length_m
    span = forward_m(start_m, end_m, length)
    if span < 1.0 or span > length * 0.45:
        return 0.0
    return time_between(current, start_m, end_m) - time_between(reference, start_m, end_m)


def _earlier_dist(left: float, right: float, length: float) -> float:
    """The brake point the car reaches first."""
    if signed_delta_m(left, right, length) < 0:
        return left
    return right


def phase_loss_from_traces(
    reference_trace: LapTrace,
    current_trace: LapTrace,
    reference: CornerMetrics,
    current: CornerMetrics,
) -> PhaseLoss:
    """Integrate the time gap on the brake, apex and exit bands."""
    length = reference_trace.track_length_m or current_trace.track_length_m
    brake_start = _earlier_dist(current.brake_dist_m, reference.brake_dist_m, length)
    turn = reference.turn_in_dist_m
    apex = reference.apex_dist_m
    end = reference.end_dist_m
    return PhaseLoss(
        brake_s=max(0.0, _segment_delta_s(reference_trace, current_trace, brake_start, turn)),
        apex_s=max(0.0, _segment_delta_s(reference_trace, current_trace, turn, apex)),
        exit_s=max(0.0, _segment_delta_s(reference_trace, current_trace, apex, end)),
    )


def phase_loss_from_metrics(reference: CornerMetrics, current: CornerMetrics, length_m: float) -> PhaseLoss:
    """Seconds implied by the corner numbers when no trace is available.

    Distance over speed, and time gaps that were already measured in seconds.
    A line or pedal-shape fault with no slower segment does not invent time.
    """
    entry = max(reference.entry_speed_mps, 18.0)
    brake_delta = signed_delta_m(current.brake_dist_m, reference.brake_dist_m, length_m)
    brake_s = 0.0
    if brake_delta <= -8.0:
        brake_s = (-brake_delta) / entry
    elif brake_delta >= 8.0 and current.min_speed_mps < reference.min_speed_mps - 1.5:
        brake_s = brake_delta / entry
    release_gap = reference.release_time_s - current.release_time_s
    if current.release_time_s < 0.30 and release_gap > 0.28 and reference.peak_brake > 0.4:
        brake_s = max(brake_s, release_gap)
    late_peak = current.time_to_peak_s - reference.time_to_peak_s
    if late_peak > 0.35 and current.peak_brake + 0.1 >= reference.peak_brake:
        brake_s = max(brake_s, late_peak)

    apex_s = 0.0
    speed_delta = current.min_speed_mps - reference.min_speed_mps
    if speed_delta <= -1.3 and -8.0 < brake_delta < 8.0 and reference.min_speed_mps > 8 and current.min_speed_mps > 1:
        span = max(30.0, abs(signed_delta_m(reference.apex_dist_m, reference.turn_in_dist_m, length_m)))
        apex_s = span * (1.0 / current.min_speed_mps - 1.0 / reference.min_speed_mps)
    turn_delta = signed_delta_m(current.turn_in_dist_m, reference.turn_in_dist_m, length_m)
    if abs(turn_delta) >= 8.0:
        apex_s = max(apex_s, abs(turn_delta) / entry)
    apex_delta = signed_delta_m(current.apex_dist_m, reference.apex_dist_m, length_m)
    if apex_delta <= -8.0:
        apex_s = max(apex_s, (-apex_delta) / max(reference.min_speed_mps, 12.0))

    exit_s = 0.0
    throttle_delta = signed_delta_m(current.throttle_dist_m, reference.throttle_dist_m, length_m)
    if throttle_delta >= 10.0:
        exit_s = throttle_delta / max(current.min_speed_mps, 15.0)
    return PhaseLoss(brake_s=max(0.0, brake_s), apex_s=max(0.0, apex_s), exit_s=max(0.0, exit_s))


def compare_metrics(
    reference: CornerMetrics,
    current: CornerMetrics,
    length_m: float,
    *,
    phase_loss: PhaseLoss | None = None,
    traces: tuple[LapTrace, LapTrace] | None = None,
) -> CornerAdvice:
    """Pick the one phrase whose phase lost the most seconds.

    ``traces`` integrates the real laps. ``phase_loss`` overrides that for a
    test that already knows the seconds. With neither, the corner numbers are
    turned into seconds by distance/speed.
    """
    found: list[tuple[str, float, float]] = []
    name = reference.name or current.name
    entry = max(reference.entry_speed_mps, 18.0)

    def add(kind: str, explain: float, value: float) -> None:
        found.append((kind, max(0.0, explain), value))

    brake_delta = signed_delta_m(current.brake_dist_m, reference.brake_dist_m, length_m)
    if brake_delta <= -8.0:
        metres = -brake_delta
        add("brake_later", metres / entry, metres)
    elif brake_delta >= 8.0 and current.min_speed_mps < reference.min_speed_mps - 1.5:
        add("brake_earlier", brake_delta / entry, brake_delta)

    speed_delta = current.min_speed_mps - reference.min_speed_mps
    # An early brake already explains a low minimum. Don't also call it "carry speed".
    if speed_delta <= -1.3 and -8.0 < brake_delta < 8.0 and reference.min_speed_mps > 8 and current.min_speed_mps > 1:
        span = max(30.0, abs(signed_delta_m(reference.apex_dist_m, reference.turn_in_dist_m, length_m)))
        add("carry_speed", span * (1.0 / current.min_speed_mps - 1.0 / reference.min_speed_mps), -speed_delta)

    throttle_delta = signed_delta_m(current.throttle_dist_m, reference.throttle_dist_m, length_m)
    if throttle_delta >= 10.0:
        add("throttle_earlier", throttle_delta / max(current.min_speed_mps, 15.0), throttle_delta)

    if current.roughness > max(0.55, reference.roughness * 2.0) and abs(brake_delta) < 8:
        add("smooth_brake", 0.01, current.roughness)

    peak_gap = reference.peak_brake - current.peak_brake
    early_or_long = brake_delta <= -8.0 or current.release_time_s > reference.release_time_s + 0.45
    if not early_or_long and peak_gap >= 0.18 and reference.peak_brake >= 0.55:
        add("brake_harder", 0.01, peak_gap)
    elif not early_or_long and current.time_to_peak_s > reference.time_to_peak_s + 0.35 and current.peak_brake + 0.1 >= reference.peak_brake:
        late = current.time_to_peak_s - reference.time_to_peak_s
        add("brake_harder", late, late)

    release_gap = reference.release_time_s - current.release_time_s
    abrupt = current.release_time_s < 0.30 and release_gap > 0.28 and reference.peak_brake > 0.4
    if abrupt:
        add("release_smooth", release_gap, release_gap)

    if reference.brake_at_turn_in >= 0.18 and current.brake_at_turn_in <= 0.06 and not abrupt:
        gap = reference.brake_at_turn_in - current.brake_at_turn_in
        add("trail_brake", 0.01, gap)

    turning_gap = current.brake_while_turning - reference.brake_while_turning
    if (turning_gap >= 0.22 and current.brake_while_turning >= 0.42) or current.lock_fraction >= 0.35:
        add("too_much_brake", 0.01, turning_gap)

    apex_brake_gap = current.brake_at_apex - reference.brake_at_apex
    if current.brake_at_apex >= 0.15 and apex_brake_gap >= 0.10:
        add("off_brake_apex", 0.01, apex_brake_gap)

    turn_delta = signed_delta_m(current.turn_in_dist_m, reference.turn_in_dist_m, length_m)
    if turn_delta <= -8.0:
        metres = -turn_delta
        add("turn_in_later", metres / entry, metres)
    elif turn_delta >= 8.0:
        add("turn_in_earlier", turn_delta / entry, turn_delta)

    apex_delta = signed_delta_m(current.apex_dist_m, reference.apex_dist_m, length_m)
    if apex_delta <= -8.0:
        metres = -apex_delta
        add("apex_wait", metres / max(reference.min_speed_mps, 12.0), metres)

    inside_miss = reference.apex_inside_m - current.apex_inside_m
    if inside_miss >= 3.4:
        add("wide_apex", 0.01, inside_miss)
    elif inside_miss >= 1.4:
        add("hug_inside", 0.01, inside_miss)

    short_exit = reference.track_out_m - current.track_out_m
    if short_exit >= 1.6 and reference.track_out_m >= 1.5:
        add("track_out", 0.01, short_exit)

    if traces is not None and phase_loss is None:
        phase_loss = phase_loss_from_traces(traces[0], traces[1], reference, current)
    if phase_loss is None:
        phase_loss = phase_loss_from_metrics(reference, current, length_m)

    # A phase under 0.05 s is not worth naming. When only one phase clears that
    # bar, the corner's whole time gap belongs to that fault: an early brake
    # also makes the apex a little slower, and that time should count.
    live: list[tuple[str, float, float, float]] = []
    for kind, explain, value in found:
        own = phase_loss.seconds(kind)
        if own >= 0.05:
            live.append((kind, explain, value, own))
    if len({PHASE.get(kind, "brake") for kind, _e, _v, _s in live}) == 1:
        total = phase_loss.brake_s + phase_loss.apex_s + phase_loss.exit_s
        live = [(kind, explain, value, total) for kind, explain, value, _own in live]
    ranked: list[tuple[float, float, Tip]] = []
    for kind, explain, value, seconds in live:
        if seconds < 0.05:
            continue
        ranked.append((seconds, explain, _tip(kind, name, seconds, value)))
    ranked.sort(key=lambda item: (item[0], item[1]), reverse=True)
    best = ranked[0][2] if ranked else None
    rank = ranked[0][0] if ranked else 0.0
    return CornerAdvice(
        index=reference.index,
        name=name,
        rank_loss_s=rank,
        tip=best,
        components=[item[2] for item in ranked],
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
