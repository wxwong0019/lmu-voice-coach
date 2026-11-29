"""Session state: record laps, keep a reference, speak one tip per corner."""

from __future__ import annotations

from dataclasses import dataclass, field

from .advice import choose_plan, compare_metrics, target_speed_phrase
from .beginner import BeginnerCoach
from .corners import detect_corners, measure_window, window_for
from .line import plot_points
from .models import (
    CornerAdvice,
    CornerMetrics,
    Cue,
    Sample,
    Settings,
    Tip,
    display_speed,
    format_lap_time,
    lap_callout,
)
from .trace import FinishedLap, LapBuilder, LapTrace, forward_m, signed_delta_m, trace_from_samples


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
    last_attempt: dict[int, CornerMetrics] = field(default_factory=dict)
    reviewed: set[int] = field(default_factory=set)
    spoken_kind: dict[int, str] = field(default_factory=dict)
    last_warning_t: float = -1e9
    _lock_seen: bool = False
    _spin_seen: bool = False
    _off_seen: bool = False
    _call_phase: str = ""
    _beep_mark: int | None = None
    _calls_done: set[str] = field(default_factory=set)
    _brake_earlier: dict[str, float] = field(default_factory=dict)
    _missed: set[str] = field(default_factory=set)
    _throttle_delay: dict[str, float] = field(default_factory=dict)
    _throttle_gentle: set[str] = field(default_factory=set)
    _last_steer: float = 0.0
    off_track: object = None
    finish_times: list[float] = field(default_factory=list)
    _rear_slip: float = 0.0
    _slip_t: float | None = None
    _slip_rise: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.off_track, OffTrack):
            self.off_track = OffTrack()

    def load_reference(self, trace: LapTrace, lap_time_s: float) -> None:
        self.reference = trace
        self.reference_time_s = lap_time_s
        self.best_time_s = lap_time_s
        self.corners = detect_corners(trace)
        self.track = trace.track
        self.car = trace.car
        self.status_note = f"Reference {format_lap_time(lap_time_s)}"
        self.plan = self._reference_plan()

    def feed(self, sample: Sample) -> list[Cue]:
        if not self.settings.coaching:
            return []
        changed = False
        if sample.track and self.track and sample.track != self.track:
            changed = True
        if sample.car and self.car and sample.car != self.car:
            changed = True
        if changed:
            self._switch_combo()
        if sample.track:
            self.track = sample.track
        if sample.car:
            self.car = sample.car
        if self.lap_seen is None:
            self.lap_seen = sample.lap_number
        elif sample.lap_number != self.lap_seen:
            self.spoken.clear()
            self.spoken_kind.clear()
            self.reviewed.clear()
            self._call_phase = ""
            self._beep_mark = None
            self._calls_done.clear()
            self.lap_seen = sample.lap_number

        cues: list[Cue] = []
        self.off_track.update(sample)
        finished = self.builder.push(sample)
        if finished is not None:
            self.finish_times.append(sample.t)
            cues.extend(self._on_lap(finished, sample))
        if self.reference is None:
            # Beginner lines are voice. With voice off, this lap stays quiet.
            # The incident path is the referenced coach, not a substitute.
            if self.settings.voice_calls or self.settings.voice_beeps:
                allow_intro = self.settings.verbosity != "quiet"
                for text in self.beginner.feed(sample, allow_intro, max(8.0, self.settings.cooldown_s)):
                    kind = "warning" if text.startswith("ease the brake") or text.startswith("ease the throttle") else "other"
                    cues.append(self._cue(text, kind, sample))
        else:
            warning = self._incident_cue(sample)
            if warning is not None:
                cues.append(warning)
            if isinstance(self.reference, LapTrace):
                review = self._review_previous(sample)
                if review is not None:
                    cues.append(review)
            tip = self._corner_tip(sample)
            if tip is not None:
                cues.append(tip)
        cues.extend(self._short_calls(sample))
        if cues:
            self.last_tip = cues[-1].text
            self.phrases_spoken.extend(cue.text for cue in cues)
        # Off track leaves the tip line as soon as he is back inside the width.
        if not self.off_track.active and self.last_tip == "you went off track":
            self.last_tip = ""
        return cues

    def _short_calls(self, sample: Sample) -> list[Cue]:
        """'Brake', the target speed, and 'throttle'. Long tips stay in chatty."""
        if sample.track_length_m <= 100:
            return []
        from .hud import CLASS_G, CueLatch, class_from_telemetry, hud_state, refresh_cues, voice_events

        points = refresh_cues(self, sample)
        from .hud import _active

        extra = 0.0
        off = self.off_track.active
        budget = class_from_telemetry(getattr(sample, "vehicle_class", ""), sample.car)[1]
        long_g, lat_g = CLASS_G[budget]
        if points:
            chosen, _to_brake, to_apex, _to_throttle = _active(points, sample.lap_dist_m, sample.track_length_m)
            extra = self._brake_earlier.get(chosen.name, 0.0)
            self._remember_miss(sample, chosen.name, chosen.target_mps, to_apex, off)
        latch = getattr(self, "_cue_latch", None)
        if not isinstance(latch, CueLatch):
            latch = CueLatch()
            self._cue_latch = latch
        ref_throttle = None
        ref_speed = None
        ref = self.reference
        if isinstance(ref, LapTrace):
            index = ref.index_of(sample.lap_dist_m)
            ref_throttle = float(ref.throttle[index])
            ref_speed = float(ref.speed[index])
        state = hud_state(
            speed_mps=sample.speed_mps,
            lap_dist_m=sample.lap_dist_m,
            length_m=sample.track_length_m,
            brake=sample.brake,
            points=points,
            unit=self.settings.speed_unit,
            learning=not points,
            lead_s=self.settings.brake_lead_s,
            extra_m=extra,
            throttle=sample.throttle,
            steer=sample.steering,
            previous_steer=self._last_steer,
            yaw_rate=sample.yaw_rate,
            rear_slip=sample.rear_slip,
            front_slip=sample.front_slip,
            lat_g=sample.lat_g,
            slip_rising=rear_slip_rising(self, sample),
            reference_throttle=ref_throttle,
            reference_speed=ref_speed,
            aggression=getattr(self.settings, "aggression", 0.85),
            lat_limit_g=lat_g,
            decel_g=long_g,
            curve=getattr(self, "_speed_curve", None),
            throttle_delay_m=self._throttle_delay.get(chosen.name, 0.0) if points else 0.0,
            force_gentle=bool(points and chosen.name in self._throttle_gentle),
            now_t=sample.t,
            latch=latch,
            in_pits=sample.in_pits,
            gear=sample.gear,
            off_track=off,
        )
        self._last_hud = state
        self._last_steer = sample.steering
        if state.phase == "ease" and state.corner_name:
            key = f"{sample.lap_number}:{state.corner_name}:thr"
            if key not in self._missed:
                self._missed.add(key)
                name = state.corner_name
                self._throttle_delay[name] = min(40.0, self._throttle_delay.get(name, 0.0) + 15.0)
                self._throttle_gentle.add(name)
        if not self.settings.voice_calls and not self.settings.voice_beeps:
            return []
        to_brake = 0.0
        if points and state.phase == "approach":
            from .hud import _active

            _point, to_brake, _apex, _throttle = _active(points, sample.lap_dist_m, sample.track_length_m)
        events, mark = voice_events(
            state,
            calls=self.settings.voice_calls,
            beeps=self.settings.voice_beeps,
            beep_mark=self._beep_mark,
            speed_mps=sample.speed_mps,
            to_brake_m=to_brake,
            spoken=self._calls_done,
        )
        self._call_phase = state.phase
        self._beep_mark = mark
        return [self._cue(text, kind, sample) for text, kind in events]

    def _remember_miss(self, sample: Sample, name: str, target_mps: float, to_apex: float, off_track: bool) -> None:
        """A late or off-track corner moves the next brake cue earlier."""
        if not name:
            return
        late = 0.0 <= to_apex < 18.0 and sample.speed_mps > target_mps + 8.0
        if not late and not off_track:
            return
        key = f"{sample.lap_number}:{name}"
        if key in self._missed:
            return
        self._missed.add(key)
        added = max(12.0, sample.speed_mps * 0.3)
        self._brake_earlier[name] = min(80.0, self._brake_earlier.get(name, 0.0) + added)

    def _switch_combo(self) -> None:
        self.reference = None
        self.reference_time_s = None
        self.corners = []
        self.plan = {}
        self.stats = {}
        self.last_advices = []
        self.last_attempt = {}
        self.reviewed.clear()
        self.spoken.clear()
        self.spoken_kind.clear()
        self.best_time_s = None
        self._lock_seen = False
        self._spin_seen = False
        self._off_seen = False
        self.builder.reset_lap()
        self._speed_curve = None
        self._curve_dirty = False
        self._racing_line = None
        self._line_dirty = False
        self.status_note = "New car or track. Learning the first laps."

    def _cue(self, text: str, kind: str, sample: Sample, corner: CornerMetrics | None = None, dist_m: float | None = None) -> Cue:
        return Cue(
            text=text,
            kind=kind,
            corner_index=None if corner is None else corner.index,
            corner_dist_m=dist_m if dist_m is not None else (None if corner is None else corner.brake_dist_m),
            queued_dist_m=sample.lap_dist_m,
            track_length_m=sample.track_length_m,
        )

    def _reference_plan(self) -> dict[int, Tip]:
        """Target speeds from the reference so the next lap is not silent."""
        if not self.corners:
            return {}
        chosen = list(self.corners)
        if self.settings.verbosity == "quiet":
            chosen = chosen[:1]
        elif self.settings.verbosity == "normal":
            chosen = chosen[:4]
        plan: dict[int, Tip] = {}
        for corner in chosen:
            speed = display_speed(corner.min_speed_mps, self.settings.speed_unit)
            plan[corner.index] = Tip(
                kind="target_speed",
                phrase=target_speed_phrase(corner.name, corner.min_speed_mps, self.settings.speed_unit),
                loss_s=0.04,
                corner=corner.name,
                value=float(speed),
            )
        return plan

    def _on_lap(self, finished: FinishedLap, sample: Sample) -> list[Cue]:
        self.laps_completed += 1
        cues: list[Cue] = []
        if not finished.valid or finished.trace is None:
            if self.settings.verbosity != "quiet":
                cues.append(self._cue("that lap didn't count", "lap", sample))
            self.status_note = finished.reason or "lap discarded"
            return cues

        self.valid_laps += 1
        self.last_trace = finished.trace
        previous_best = self.best_time_s
        is_new_best = previous_best is None or finished.lap_time_s < previous_best - 0.01
        cues.append(self._cue(lap_callout(finished.lap_time_s, previous_best), "lap", sample))

        if not isinstance(self.reference, LapTrace):
            self._adopt(finished)
            self.status_note = f"Reference {format_lap_time(finished.lap_time_s)}"
        else:
            advices = self._compare(finished.trace)
            self.last_advices = advices
            self._update_stats(advices)
            self._update_map(advices, finished.trace)
            for advice in advices:
                if advice.current is not None:
                    self.last_attempt[advice.index] = advice.current
            self.plan = choose_plan(advices, self.settings)
            if is_new_best:
                self._adopt(finished)
                self.status_note = f"New reference {format_lap_time(finished.lap_time_s)}"
            else:
                self.status_note = f"Reference {format_lap_time(self.reference_time_s or 0)}"
        if is_new_best:
            self.best_time_s = finished.lap_time_s
        return cues

    def _adopt(self, finished: FinishedLap) -> None:
        assert finished.trace is not None
        self.reference = finished.trace
        self.reference_time_s = finished.lap_time_s
        self.corners = detect_corners(finished.trace)
        self.track = finished.trace.track
        self.car = finished.trace.car
        self.last_attempt = {}
        self.plan = self._reference_plan()

    def _compare(self, trace: LapTrace) -> list[CornerAdvice]:
        assert isinstance(self.reference, LapTrace)
        length = trace.track_length_m or self.reference.track_length_m
        advices: list[CornerAdvice] = []
        for corner in self.corners:
            earlier = None
            previous = self.last_attempt.get(corner.index)
            if previous is not None:
                earlier = previous.brake_dist_m
            start, end = window_for(self.corners, corner, length, earlier_brake_m=earlier)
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
            advices.append(compare_metrics(reference, current, length, traces=(self.reference, trace)))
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

    def _anchor_brake(self, corner: CornerMetrics, length: float) -> float:
        anchor = corner.brake_dist_m
        last = self.last_attempt.get(corner.index)
        if last is not None and signed_delta_m(last.brake_dist_m, anchor, length) < 0:
            anchor = last.brake_dist_m
        return anchor

    def _approach_reach(self, corner: CornerMetrics, length: float) -> float:
        extra = 0.0
        last = self.last_attempt.get(corner.index)
        if last is not None:
            extra = max(0.0, -signed_delta_m(last.brake_dist_m, corner.brake_dist_m, length))
        return min(360.0, 230.0 + extra)

    def _corner_tip(self, sample: Sample) -> Cue | None:
        if self.settings.verbosity != "chatty":
            return None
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
            anchor = self._anchor_brake(corner, length)
            ahead = (anchor - sample.lap_dist_m) % length
            if 30.0 <= ahead <= self._approach_reach(corner, length) and sample.brake < 0.12 and abs(sample.steering) < 0.28:
                self.spoken.add(corner.index)
                self.spoken_kind[corner.index] = tip.kind
                self.last_tip_t = sample.t
                return self._cue(tip.phrase, "corner", sample, corner, dist_m=anchor)
        return None

    def _review_previous(self, sample: Sample) -> Cue | None:
        """Speak about the corner just exited, from this lap's own trace."""
        if self.settings.verbosity != "chatty":
            return None
        if not isinstance(self.reference, LapTrace) or not self.corners:
            return None
        if sample.track_length_m <= 100 or not _clear_to_talk(sample):
            return None
        length = sample.track_length_m
        for corner in self.corners:
            if corner.index in self.reviewed:
                continue
            passed = forward_m(corner.end_dist_m, sample.lap_dist_m, length)
            if not 12.0 <= passed <= 110.0:
                continue
            measured = self._measure_attempt(corner, sample)
            if measured is None:
                if passed > 80.0:
                    self.reviewed.add(corner.index)
                continue
            self.reviewed.add(corner.index)
            self.last_attempt[corner.index] = measured
            if self.spoken_kind.get(corner.index) not in (None, "target_speed"):
                continue
            start, end = window_for(
                self.corners,
                corner,
                length,
                earlier_brake_m=measured.brake_dist_m,
            )
            reference = measure_window(
                self.reference,
                start,
                end,
                inside_sign=corner.inside_sign,
                name=corner.name,
                corner_index=corner.index,
            )
            trace = self._partial_trace()
            if trace is None:
                continue
            advice = compare_metrics(reference, measured, length, traces=(self.reference, trace))
            if advice.tip is None or advice.rank_loss_s < self.settings.speak_loss_threshold():
                continue
            self.spoken.add(corner.index)
            self.spoken_kind[corner.index] = advice.tip.kind
            self.last_tip_t = sample.t
            return self._cue(advice.tip.phrase, "corner", sample, corner, dist_m=measured.brake_dist_m)
        return None

    def _partial_trace(self) -> LapTrace | None:
        samples = [item for item in self.builder.samples if not item.in_pits]
        if len(samples) < 10:
            return None
        return trace_from_samples(samples)

    def _measure_attempt(self, corner: CornerMetrics, sample: Sample) -> CornerMetrics | None:
        trace = self._partial_trace()
        if trace is None or not isinstance(self.reference, LapTrace):
            return None
        length = trace.track_length_m or sample.track_length_m
        earlier = corner.brake_dist_m
        last = self.last_attempt.get(corner.index)
        if last is not None:
            earlier = last.brake_dist_m
        start, end = window_for(self.corners, corner, length, earlier_brake_m=earlier)
        if not _samples_cover(self.builder.samples, start, end, length):
            return None
        return measure_window(
            trace,
            start,
            end,
            inside_sign=corner.inside_sign,
            name=corner.name,
            corner_index=corner.index,
        )

    def _incident_cue(self, sample: Sample) -> Cue | None:
        """Lockup, spin and off-track, spoken once the car is straight again."""
        if sample.front_slip > 8.0 and sample.brake > 0.25:
            self._lock_seen = True
        if sample.rear_slip > 6.0 and sample.speed_mps > 12:
            self._spin_seen = True
        # Only while he is still outside. Coming back inside drops the flag
        # so the line cannot fire, or stay, on the straight afterwards.
        if self.off_track.active:
            self._off_seen = True
        else:
            self._off_seen = False
        if not (self._lock_seen or self._spin_seen or self._off_seen):
            return None
        if not _clear_to_talk(sample):
            return None
        if sample.t - self.last_warning_t < 8.0:
            self._lock_seen = False
            self._spin_seen = False
            self._off_seen = False
            return None
        if self._lock_seen:
            text = "ease the brake, the fronts are locking"
        elif self._spin_seen:
            text = "ease the throttle, the rears are spinning"
        else:
            text = "you went off track"
        self._lock_seen = False
        self._spin_seen = False
        self._off_seen = False
        self.last_warning_t = sample.t
        return self._cue(text, "warning", sample)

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
    if mps <= 0:
        return 0
    return display_speed(mps, unit)


def _samples_cover(samples: list[Sample], start_m: float, end_m: float, length: float) -> bool:
    if length <= 0:
        return False
    span = forward_m(start_m, end_m, length)
    if span <= 0 or span > length * 0.5:
        return False
    hits = 0
    for item in samples:
        if item.in_pits:
            continue
        along = forward_m(start_m, item.lap_dist_m, length)
        if along <= span:
            hits += 1
            if hits >= 5:
                return True
    return False


EDGE_MARGIN_M = 1.5
EDGE_HOLD_S = 0.30


def past_the_edge(sample: Sample) -> bool:
    """True when the car is past the painted edge on either side.

    A negative mTrackEdge is the boundary on the other side of the centre
    line, not an off-track flag. Kerbs sit inside the margin.
    """
    edge = abs(sample.track_edge_m)
    if edge < 0.5:
        return False
    return abs(sample.lateral_m) > edge + EDGE_MARGIN_M


class OffTrack:
    """Off track only after the car has been past the edge for a few tenths."""

    def __init__(self) -> None:
        self.since: float | None = None
        self.active: bool = False
        self.seen_t: float | None = None

    def update(self, sample: Sample) -> bool:
        if self.seen_t is not None and sample.t == self.seen_t:
            return self.active
        self.seen_t = sample.t
        if past_the_edge(sample):
            if self.since is None:
                self.since = sample.t
            self.active = sample.t - self.since >= EDGE_HOLD_S
        else:
            self.since = None
            self.active = False
        return self.active


def rear_slip_rising(session, sample: Sample) -> bool:
    """True when rear slip is climbing while the wheel is still turned.

    Repeated calls on the same timestamp return the same answer, so the card
    and the glass agree.
    """
    if getattr(session, "_slip_t", None) == sample.t:
        return bool(getattr(session, "_slip_rise", False))
    previous = float(getattr(session, "_rear_slip", 0.0) or 0.0)
    rising = sample.rear_slip >= 1.5 and sample.rear_slip > previous + 0.35 and abs(sample.steering) > 0.12
    session._rear_slip = sample.rear_slip
    session._slip_t = sample.t
    session._slip_rise = rising
    return rising


def _off_track(sample: Sample) -> bool:
    """Instant edge test. The spoken line and the pedal use OffTrack.active."""
    return past_the_edge(sample)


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
