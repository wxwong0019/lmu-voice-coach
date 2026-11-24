import re

from lmu_voice_coach.advice import PhaseLoss, compare_metrics, choose_plan, phrase_for
from lmu_voice_coach.models import Settings, display_speed, lap_callout

from helpers import metrics


def test_brake_later_phrase():
    advice = compare_metrics(metrics(brake_dist_m=500), metrics(brake_dist_m=490), 4000)
    assert advice.tip is not None
    assert advice.tip.kind == "brake_later"
    assert advice.tip.phrase == "Turn 1: brake 10 metres later"


def test_brake_earlier_when_it_costs_speed():
    advice = compare_metrics(
        metrics(brake_dist_m=500, min_speed_mps=30),
        metrics(brake_dist_m=520, min_speed_mps=24),
        4000,
    )
    assert advice.tip is not None
    assert advice.tip.kind == "brake_earlier"
    assert "earlier" in advice.tip.phrase


def test_line_wide_beats_a_small_brake_miss_when_the_apex_lost_more_time():
    # The apex phase is where the time went, so the line is the tip even though
    # the brake point is also a few metres off.
    advice = compare_metrics(
        metrics(brake_dist_m=500, apex_inside_m=6.0),
        metrics(brake_dist_m=490, apex_inside_m=0.5),
        4000,
        phase_loss=PhaseLoss(brake_s=0.12, apex_s=0.45),
    )
    assert advice.tip is not None
    assert advice.tip.kind == "wide_apex"
    assert advice.tip.phrase == "Turn 1: you're wide at the apex"
    assert advice.rank_loss_s == 0.45


def test_brake_point_beats_a_small_line_miss():
    advice = compare_metrics(
        metrics(brake_dist_m=500, apex_inside_m=6.0),
        metrics(brake_dist_m=460, apex_inside_m=4.0),
        4000,
    )
    assert advice.tip is not None
    assert advice.tip.kind == "brake_later"


def test_hug_inside_and_track_out_and_turn_in_and_apex():
    hug = compare_metrics(
        metrics(apex_inside_m=6),
        metrics(apex_inside_m=4.2),
        4000,
        phase_loss=PhaseLoss(apex_s=0.22),
    )
    assert hug.tip is not None and hug.tip.phrase == "Turn 1: hug the inside at the apex"

    out = compare_metrics(
        metrics(track_out_m=5.0),
        metrics(track_out_m=1.0),
        4000,
        phase_loss=PhaseLoss(exit_s=0.22),
    )
    assert out.tip is not None and out.tip.phrase == "Turn 1: use all the track on exit"

    early = compare_metrics(metrics(turn_in_dist_m=560), metrics(turn_in_dist_m=540), 4000)
    assert early.tip is not None and early.tip.phrase == "Turn 1: turn in later"

    late = compare_metrics(metrics(turn_in_dist_m=560), metrics(turn_in_dist_m=580), 4000)
    assert late.tip is not None and late.tip.phrase == "Turn 1: turn in earlier"

    apex = compare_metrics(metrics(apex_dist_m=640), metrics(apex_dist_m=610), 4000)
    assert apex.tip is not None and apex.tip.phrase == "Turn 1: apex is later, wait for it"


def test_brake_shape_tips():
    brake_time = PhaseLoss(brake_s=0.30)
    harder = compare_metrics(metrics(peak_brake=0.95), metrics(peak_brake=0.50), 4000, phase_loss=brake_time)
    assert harder.tip is not None and harder.tip.phrase == "Turn 1: brake harder at first"

    smooth = compare_metrics(metrics(release_time_s=0.90), metrics(release_time_s=0.15), 4000)
    assert smooth.tip is not None and smooth.tip.phrase == "Turn 1: release the brake more smoothly"

    trail = compare_metrics(
        metrics(release_time_s=0.70, brake_at_turn_in=0.40),
        metrics(release_time_s=0.55, brake_at_turn_in=0.02),
        4000,
        phase_loss=PhaseLoss(apex_s=0.25),
    )
    assert trail.tip is not None and trail.tip.phrase == "Turn 1: trail the brake into the turn"

    turning = compare_metrics(
        metrics(brake_while_turning=0.15),
        metrics(brake_while_turning=0.70),
        4000,
        phase_loss=brake_time,
    )
    assert turning.tip is not None and turning.tip.phrase == "Turn 1: too much brake while turning"

    apex = compare_metrics(
        metrics(brake_at_apex=0.02),
        metrics(brake_at_apex=0.40),
        4000,
        phase_loss=PhaseLoss(apex_s=0.25),
    )
    assert apex.tip is not None and apex.tip.phrase == "Turn 1: off the brake by the apex"


def test_one_tip_is_the_biggest_loss():
    # The 10 m brake-point error is 0.2 s. The softer peak has no time of its
    # own, so it does not outrank the brake point.
    advice = compare_metrics(
        metrics(peak_brake=0.95, apex_inside_m=6.0, brake_dist_m=500),
        metrics(peak_brake=0.40, apex_inside_m=5.0, brake_dist_m=490),
        4000,
    )
    assert advice.tip is not None
    assert advice.tip.kind == "brake_later"
    assert len([tip for tip in advice.components if tip.kind == advice.tip.kind]) == 1


def test_target_speed_callout_and_units():
    assert display_speed(95 / 3.6, "km/h") == 95
    assert display_speed(95 / 3.6, "mph") == 59
    clean = compare_metrics(metrics(), metrics(), 4000)
    assert clean.tip is None
    plan = choose_plan([clean], Settings(call_target_speed=True, verbosity="normal"))
    assert plan[1].phrase == "Turn 1, about 95"
    plan_mph = choose_plan([clean], Settings(call_target_speed=True, verbosity="quiet", speed_unit="mph"))
    assert plan_mph[1].phrase == "Turn 1, about 59"
    # A real mistake replaces the speed callout.
    mistake = compare_metrics(metrics(brake_dist_m=500), metrics(brake_dist_m=480), 4000)
    plan_mistake = choose_plan([mistake], Settings(call_target_speed=True))
    assert plan_mistake[1].kind == "brake_later"


def test_quiet_plan_keeps_only_the_worst_corner():
    big = compare_metrics(metrics(name="Turn 2", index=2, brake_dist_m=800), metrics(name="Turn 2", index=2, brake_dist_m=760), 4000)
    small = compare_metrics(metrics(brake_dist_m=500), metrics(brake_dist_m=488), 4000)
    plan = choose_plan([small, big], Settings(verbosity="quiet"))
    assert set(plan) == {2}
    assert "Turn 2" in plan[2].phrase


def test_lap_callouts():
    assert lap_callout(112.3, None) == "new best, 1:52.3"
    assert lap_callout(112.1, 112.3) == "new best, 1:52.1"
    assert lap_callout(112.5, 112.3) == "two tenths off"
    assert lap_callout(112.8, 112.3) == "half a second off"


def test_phrase_examples_match_the_brief():
    assert phrase_for("brake_later", "Turn 3", 10, "km/h") == "Turn 3: brake 10 metres later"
    assert phrase_for("carry_speed", "Turn 3", 0, "km/h") == "Turn 3: carry more speed"
    assert phrase_for("throttle_earlier", "Turn 3", 0, "km/h") == "Turn 3: get on throttle earlier"
    assert re.search(r"metres", phrase_for("brake_earlier", "Turn 4", 12, "km/h"))
