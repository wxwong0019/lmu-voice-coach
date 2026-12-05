"""Shared data the coach passes around. No I/O."""

from __future__ import annotations

import math
from dataclasses import dataclass, field


def display_speed(mps: float, unit: str) -> int:
    """Nearest whole number in km/h or mph."""
    if unit == "mph":
        value = mps * 2.2369362920544
    else:
        value = mps * 3.6
    return int(math.floor(value + 0.5))


def format_lap_time(seconds: float) -> str:
    if seconds <= 0 or seconds > 60 * 60:
        return "0:00.0"
    minutes = int(seconds // 60)
    rest = seconds - minutes * 60
    return f"{minutes}:{rest:04.1f}"


def lap_callout(lap_time_s: float, previous_best_s: float | None) -> str:
    shown = format_lap_time(lap_time_s)
    if previous_best_s is None or lap_time_s < previous_best_s - 0.01:
        return f"new best, {shown}"
    delta = lap_time_s - previous_best_s
    if delta < 0.15:
        return f"matched your best, {shown}"
    tenths = int(math.floor(delta * 10 + 0.5))
    words = {
        1: "one tenth off",
        2: "two tenths off",
        3: "three tenths off",
        4: "four tenths off",
        5: "half a second off",
        6: "six tenths off",
        7: "seven tenths off",
        8: "eight tenths off",
        9: "nine tenths off",
    }
    if tenths in words and delta < 1.05:
        return words[tenths]
    if delta < 10:
        return f"{delta:.1f} seconds off"
    return f"{shown}, well off your best"


@dataclass(slots=True)
class Sample:
    t: float
    lap_dist_m: float
    track_length_m: float
    speed_mps: float
    throttle: float
    brake: float
    steering: float
    gear: int
    rpm: float
    lap_number: int
    sector: int
    in_pits: bool
    last_lap_time_s: float
    best_lap_time_s: float
    lap_invalid: bool
    track: str
    car: str
    count_lap: int = 2
    x: float = 0.0
    y: float = 0.0
    z: float = 0.0
    lateral_m: float = 0.0
    track_edge_m: float = 0.0
    front_slip: float = 0.0
    rear_slip: float = 0.0
    yaw_rate: float = 0.0
    lat_g: float = 0.0
    abs_active: bool = False
    source: str = ""
    # Signed mark the card was showing when this sample was written. Empty on older files.
    shown_mark: float | None = None
    # Scoring vehicle class, for example LMGT3. Empty on older files and on rF2.
    vehicle_class: str = ""
    # Heading from mOri, radians, atan2(forward x, forward z). Empty when the
    # frame has no orientation. Recorded yaw is a rate and is not this.
    heading: float | None = None


@dataclass(slots=True)
class Settings:
    muted: bool = False
    coaching: bool = True
    verbosity: str = "normal"  # quiet, normal, chatty
    volume: float = 0.9
    rate: int = 170
    voice_id: str = ""
    speed_unit: str = "km/h"
    call_target_speed: bool = False
    cooldown_s: float = 6.0
    voice_calls: bool = False
    voice_beeps: bool = False
    reference_mode: str = "best"  # best or pro
    brake_lead_s: float = 0.5
    # Share of estimated grip. 0.85 beginner, about 0.92 intermediate, 1.0 the limit.
    aggression: float = 0.85
    # Track overlay. Off until the driver turns it on. A normal always-on-top
    # window: no game hook, no injected DLL.
    overlay_enabled: bool = False
    overlay_x: int = 80
    overlay_y: int = 80
    overlay_scale: float = 1.0
    overlay_opacity: float = 0.88
    overlay_hotkey: str = "F8"
    overlay_placed: bool = False
    record_session: bool = False
    mark_hotkey: str = "F9"
    wheel_id: str = ""
    wheel_name: str = ""
    wheel_button: int = -1
    # Look-ahead window, to the right of the pedal bar until he drags it.
    line_x: int = 680
    line_y: int = 80
    line_placed: bool = False

    def speak_loss_threshold(self) -> float:
        if self.verbosity == "quiet":
            return 0.18
        if self.verbosity == "chatty":
            return 0.08
        return 0.10

    def extra_corner_threshold(self) -> float:
        """Other corners besides the worst one."""
        if self.verbosity == "quiet":
            return 99.0
        if self.verbosity == "chatty":
            return 0.08
        return 0.30


@dataclass(frozen=True, slots=True)
class Cue:
    """One line for the speaker, with enough context to drop it if it goes stale."""

    text: str
    kind: str = "other"  # lap, warning, corner, other
    corner_index: int | None = None
    corner_dist_m: float | None = None
    queued_dist_m: float = 0.0
    track_length_m: float = 0.0


@dataclass(frozen=True, slots=True)
class Tip:
    kind: str
    phrase: str
    loss_s: float
    corner: str
    value: float = 0.0


@dataclass
class CornerMetrics:
    index: int
    name: str
    brake_dist_m: float
    brake_release_dist_m: float
    min_speed_mps: float
    min_speed_dist_m: float
    entry_speed_mps: float
    exit_speed_mps: float
    throttle_dist_m: float
    end_dist_m: float
    start_dist_m: float
    length_m: float
    coast_m: float
    peak_brake: float
    time_to_peak_s: float
    release_time_s: float
    brake_at_turn_in: float
    brake_at_apex: float
    brake_while_turning: float
    turn_in_dist_m: float
    apex_dist_m: float
    apex_inside_m: float
    track_out_dist_m: float
    track_out_m: float
    inside_sign: float
    roughness: float
    lock_fraction: float
    used_lateral: bool


@dataclass
class CornerAdvice:
    index: int
    name: str
    rank_loss_s: float
    tip: Tip | None
    components: list[Tip] = field(default_factory=list)
    reference: CornerMetrics | None = None
    current: CornerMetrics | None = None

    @property
    def target_speed_mps(self) -> float:
        if self.reference is None:
            return 0.0
        return self.reference.min_speed_mps
