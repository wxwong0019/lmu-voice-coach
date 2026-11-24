"""Session state: record laps, keep a reference, speak one tip per corner."""

from __future__ import annotations

from dataclasses import dataclass, field

from .advice import choose_plan, compare_metrics, target_speed_phrase
from .beginner import BeginnerCoach
from .corners import detect_corners, measure_window, window_for
from .line import plot_points
from .models import (
    CornerAdvice,
    Sample,
    Settings,
    Tip,
    format_lap_time,
    lap_callout,
)
from .trace import FinishedLap, LapBuilder, LapTrace


@dataclass
class CornerStat:
    name: str
    losses: list[float] = field(default_factory=list)
    last_phrase: str = ""
    target_mps: float = 0.0

    @property
    def average_loss(self) -> float:
        if not self.losses:
            return 0.0
        return sum(self.losses) / len(self.losses)


@dataclass
class CoachSession:
    settings: Settings
    builder: LapBuilder = field(default_factory=LapBuilder)
    beginner: BeginnerCoach = field(default_factory=BeginnerCoach)
    reference: LapTrace | None = None
    reference_time_s: float | None = None
    corners: list = field(default_factory=list)
    plan: dict[int, Tip] = field(default_factory=dict)
    spoken: set[int] = field(default_factory=set)
    last_tip_t: float = -1e9
    last_tip: str = ""
    lap_seen: int | None = None
    laps_completed: int = 0
    valid_laps: int = 0
    best_time_s: float | None = None
    stats: dict[int, CornerStat] = field(default_factory=dict)
    last_advices: list[CornerAdvice] = field(default_factory=list)
    last_trace: LapTrace | None = None
    map_ref: list[tuple[float, float]] = field(default_factory=list)
    map_cur: list[tuple[float, float]] = field(default_factory=list)
    map_title: str = ""
    track: str = ""
    car: str = ""
    status_note: str = "Waiting for the first laps"
    phrases_spoken: list[str] = field(default_factory=list)

    def load_reference(self, trace: LapTrace, lap_time_s: float) -> None:
        self.reference = trace
        self.reference_time_s = lap_time_s
        self.best_time_s = lap_time_s
        self.corners = detect_corners(trace)
        self.track = trace.track
        self.car = trace.car
        self.status_note = f"Reference {format_lap_time(lap_time_s)}"
        self.plan = {}

    def feed(self, sample: Sample) -> list[str]:
        if not self.settings.coaching:
            return []
        if sample.track:
            if self.track and sample.track != self.track:
                self._switch_combo()
            self.track = sample.track
        if sample.car:
            self.car = sample.car
        if self.lap_seen is None:
            self.lap_seen = sample.lap_number
        elif sample.lap_number != self.lap_seen:
            self.spoken.clear()
            self.lap_seen = sample.lap_number

        phrases: list[str] = []
        finished = self.builder.push(sample)
        if finished is not None:
            phrases.extend(self._on_lap(finished))
        if self.reference is None:
            allow_intro = self.settings.verbosity != "quiet"
            phrases.extend(self.beginner.feed(sample, allow_intro, max(8.0, self.settings.cooldown_s)))
        else:
            tip = self._corner_tip(sample)
            if tip:
                phrases.append(tip)
        if phrases:
            self.last_tip = phrases[-1]
            self.phrases_spoken.extend(phrases)
        return phrases

    def _switch_combo(self) -> None:
        self.reference = None
        self.reference_time_s = None
        self.corners = []
        self.plan = {}
        self.stats = {}
        self.last_advices = []
        self.best_time_s = None
        self.status_note = "New car or track. Learning the first laps."

    def _on_lap(self, finished: FinishedLap) -> list[str]:
        self.laps_completed += 1
        phrases: list[str] = []
        if not finished.valid or finished.trace is None:
            if self.settings.verbosity != "quiet":
                phrases.append("that lap didn't count")
            self.status_note = finished.reason or "lap discarded"
            return phrases

        self.valid_laps += 1
        self.last_trace = finished.trace
        previous_best = self.best_time_s
        is_new_best = previous_best is None or finished.lap_time_s < previous_best - 0.01
        phrases.append(lap_callout(finished.lap_time_s, previous_best))

        if self.reference is None:
            self._adopt(finished)
            self.status_note = f"Reference {format_lap_time(finished.lap_time_s)}"
        else:
            advices = self._compare(finished.trace)
            self.last_advices = advices
            self._update_stats(advices)
            self._update_map(advices, finished.trace)
            self.plan = choose_plan(advices, self.settings)
            if is_new_best:
                self._adopt(finished)
                self.plan = {}
                self.status_note = f"New reference {format_lap_time(finished.lap_time_s)}"
            else:
                self.status_note = f"Reference {format_lap_time(self.reference_time_s or 0)}"
        if is_new_best:
            self.best_time_s = finished.lap_time_s
        return phrases

    def _adopt(self, finished: FinishedLap) -> None:
        assert finished.trace is not None
        self.reference = finished.trace
        self.reference_time_s = finished.lap_time_s
        self.corners = detect_corners(finished.trace)
        self.track = finished.trace.track
        self.car = finished.trace.car

    def _compare(self, trace: LapTrace) -> list[CornerAdvice]:
        assert self.reference is not None
        length = trace.track_length_m or self.reference.track_length_m
        advices: list[CornerAdvice] = []
        for corner in self.corners:
            start, end = window_for(self.corners, corner, length)
            # Measure both laps on the same window so a few metres of
            # detector jitter does not look like a driving error.
            reference = measure_window(
                self.reference,
                start,
                end,
                inside_sign=corner.inside_sign,
                name=corner.name,
                corner_index=corner.index,
            )
            current = measure_window(
                trace,
                start,
                end,
                inside_sign=corner.inside_sign,
                name=corner.name,
                corner_index=corner.index,
            )
            advices.append(compare_metrics(reference, current, length))
        return advices

    def _update_stats(self, advices: list[CornerAdvice]) -> None:
        for advice in advices:
            stat = self.stats.setdefault(advice.index, CornerStat(name=advice.name))
            if advice.rank_loss_s > 0.03:
                stat.losses.append(advice.rank_loss_s)
            if advice.tip is not None:
                stat.last_phrase = advice.tip.phrase
            stat.target_mps = advice.target_speed_mps

    def _update_map(self, advices: list[CornerAdvice], current: LapTrace) -> None:
        if self.reference is None or not advices:
            return
        worst = max(advices, key=lambda item: item.rank_loss_s)
        if worst.reference is None:
            return
        start = worst.reference.start_dist_m
        end = worst.reference.end_dist_m
        length = self.reference.track_length_m
        # Pad the drawing a little before the brake point.
        pad_start = (start - 40) % length if length else start
        self.map_ref = plot_points(self.reference, pad_start, end)
        self.map_cur = plot_points(current, pad_start, end)
        self.map_title = worst.name

    def _corner_tip(self, sample: Sample) -> str | None:
        if not self.plan or sample.track_length_m <= 100:
            return None
        if not _clear_to_talk(sample):
            return None
        if sample.t - self.last_tip_t < self.settings.cooldown_s:
            return None
        length = sample.track_length_m
        for corner in self.corners:
            tip = self.plan.get(corner.index)
            if tip is None or corner.index in self.spoken:
                continue
            ahead = (corner.brake_dist_m - sample.lap_dist_m) % length
            if 35.0 <= ahead <= 170.0 and sample.brake < 0.12 and abs(sample.steering) < 0.28:
                self.spoken.add(corner.index)
                self.last_tip_t = sample.t
                return tip.phrase
        return None

    def top_corners(self, limit: int = 3) -> list[CornerStat]:
        ranked = [stat for stat in self.stats.values() if stat.losses]
        ranked.sort(key=lambda stat: stat.average_loss, reverse=True)
        return ranked[:limit]

    def summary_dict(self) -> dict:
        rows = []
        for stat in self.top_corners(3):
            rows.append(
                {
                    "name": stat.name,
                    "average_loss_s": round(stat.average_loss, 3),
                    "tip": stat.last_phrase,
                    "target_speed": display_target(stat.target_mps, self.settings.speed_unit),
                    "unit": self.settings.speed_unit,
                }
            )
        return {
            "track": self.track,
            "car": self.car,
            "laps_completed": self.laps_completed,
            "valid_laps": self.valid_laps,
            "best_lap_s": self.best_time_s,
            "best_lap": format_lap_time(self.best_time_s) if self.best_time_s else "",
            "reference_lap_s": self.reference_time_s,
            "speed_unit": self.settings.speed_unit,
            "top_corners": rows,
            "phrases": list(self.phrases_spoken),
        }


def display_target(mps: float, unit: str) -> int:
    from .models import display_speed

    if mps <= 0:
        return 0
    return display_speed(mps, unit)


def _clear_to_talk(sample: Sample) -> bool:
    if sample.in_pits or sample.speed_mps < 12:
        return False
    if sample.brake > 0.22:
        return False
    if abs(sample.steering) > 0.30 and sample.speed_mps > 12:
        return False
    return True


def corner_tip_phrase(settings: Settings, advice: CornerAdvice) -> str | None:
    if advice.tip is not None:
        return advice.tip.phrase
    if settings.call_target_speed and advice.reference is not None:
        return target_speed_phrase(advice.name, advice.reference.min_speed_mps, settings.speed_unit)
    return None
