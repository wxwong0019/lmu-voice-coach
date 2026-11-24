"""Builders for synthetic traces and corner measurements."""

from __future__ import annotations

from lmu_voice_coach.models import CornerMetrics, Sample
from lmu_voice_coach.trace import LapTrace


def blank_trace(bins: int = 800, bin_m: float = 2.0, speed: float = 50.0) -> LapTrace:
    length = bins * bin_m
    return LapTrace(
        track="Test",
        car="Car",
        track_length_m=length,
        bin_m=bin_m,
        speed=[speed] * bins,
        throttle=[1.0] * bins,
        brake=[0.0] * bins,
        steer=[0.0] * bins,
        x=[index * bin_m for index in range(bins)],
        z=[0.0] * bins,
        lateral=[0.0] * bins,
        edge=[8.0] * bins,
        front_slip=[0.0] * bins,
        abs_on=[0.0] * bins,
        coverage=1.0,
    )


def fill(trace: LapTrace, start_m: float, end_m: float, **channels: float) -> None:
    index = trace.index_of(start_m)
    last = trace.index_of(end_m)
    n = trace.bin_count()
    for _ in range(n):
        for name, value in channels.items():
            getattr(trace, name)[index] = value
        if index == last:
            break
        index = (index + 1) % n


def metrics(**overrides) -> CornerMetrics:
    base = dict(
        index=1,
        name="Turn 1",
        brake_dist_m=500.0,
        brake_release_dist_m=620.0,
        min_speed_mps=95 / 3.6,
        min_speed_dist_m=640.0,
        entry_speed_mps=50.0,
        exit_speed_mps=42.0,
        throttle_dist_m=660.0,
        end_dist_m=760.0,
        start_dist_m=400.0,
        length_m=260.0,
        coast_m=40.0,
        peak_brake=0.92,
        time_to_peak_s=0.25,
        release_time_s=0.80,
        brake_at_turn_in=0.35,
        brake_at_apex=0.02,
        brake_while_turning=0.18,
        turn_in_dist_m=560.0,
        apex_dist_m=640.0,
        apex_inside_m=6.0,
        track_out_dist_m=730.0,
        track_out_m=4.0,
        inside_sign=-1.0,
        roughness=0.1,
        lock_fraction=0.0,
        used_lateral=True,
    )
    base.update(overrides)
    return CornerMetrics(**base)


def sample(**overrides) -> Sample:
    base = dict(
        t=0.0,
        lap_dist_m=0.0,
        track_length_m=4000.0,
        speed_mps=40.0,
        throttle=1.0,
        brake=0.0,
        steering=0.0,
        gear=4,
        rpm=6000.0,
        lap_number=1,
        sector=1,
        in_pits=False,
        last_lap_time_s=0.0,
        best_lap_time_s=0.0,
        lap_invalid=False,
        count_lap=2,
        track="Test",
        car="Car",
    )
    base.update(overrides)
    return Sample(**base)
