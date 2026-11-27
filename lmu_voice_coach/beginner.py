"""Tips before a reference lap exists.

The default lesson is trail braking: a firm peak near 80-100% at the start
of the stop, then a smooth release while the wheel turns. Lockups, spins and
staying flat are still called when they show up.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .models import Sample


INTRO = "Hit the brake firmly, about eighty to full, then ease off as you turn."


@dataclass
class BrakeEvent:
    start_t: float
    start_speed: float
    peak: float = 0.0
    peak_t: float = 0.0
    release_t: float | None = None
    steer_at_release: float = 0.0
    max_steer: float = 0.0
    brake_at_max_steer: float = 0.0
    min_speed: float = 1e9
    brake_at_min_speed: float = 0.0
    max_front_slip: float = 0.0
    max_rear_slip: float = 0.0
    max_steer_rate: float = 0.0
    max_brake_rate: float = 0.0
    samples: int = 0


def classify_event(event: BrakeEvent) -> str | None:
    """One phrase for a finished braking event, or None if it looked fine."""
    if event.start_speed < 22.0 or event.samples < 2:
        return None
    release_time = None
    if event.release_t is not None and event.peak_t:
        release_time = event.release_t - event.peak_t

    duration = None
    if event.release_t is not None:
        duration = event.release_t - event.start_t
    # A long stop is an early brake that was held, not a timid one.
    long_stop = duration is not None and duration >= 2.5
    if event.max_front_slip > 8.0 and event.peak > 0.4:
        return "ease the brake, the fronts are locking"
    if event.brake_at_max_steer > 0.60 and event.max_steer > 0.50:
        return "too much brake while turning"
    if event.peak < 0.60 and not long_stop:
        return "brake harder at first"
    abrupt = release_time is not None and release_time < 0.22 and event.steer_at_release < 0.20
    if abrupt:
        return "release the brake more smoothly"
    if event.peak >= 0.75 and event.steer_at_release < 0.18 and release_time is not None and release_time < 0.45:
        return "trail the brake into the turn"
    if event.peak < 0.78 and not long_stop:
        return "brake harder at first"
    if event.brake_at_min_speed > 0.25 and event.min_speed < event.start_speed - 8:
        return "off the brake by the apex"
    return None


@dataclass
class BeginnerCoach:
    intro_sent: bool = False
    last_tip_t: float = -1e9
    deferred: str | None = None
    deferred_until: float = 0.0
    active: BrakeEvent | None = None
    last_steer: float = 0.0
    last_brake: float = 0.0
    last_t: float | None = None
    flat_throttle_since: float | None = None
    history: list[Sample] = field(default_factory=list)

    def reset(self) -> None:
        self.active = None
        self.deferred = None

    def feed(self, sample: Sample, allow_intro: bool, cooldown_s: float) -> list[str]:
        phrases: list[str] = []
        if self.deferred and self._clear(sample) and sample.t <= self.deferred_until:
            if sample.t - self.last_tip_t >= cooldown_s:
                phrases.append(self.deferred)
                self.last_tip_t = sample.t
                self.deferred = None
        elif self.deferred and sample.t > self.deferred_until:
            self.deferred = None

        event_phrase = self._track_brake(sample)
        if event_phrase:
            self._offer(sample, event_phrase, cooldown_s, phrases)

        other = self._other_inputs(sample)
        if other:
            self._offer(sample, other, cooldown_s, phrases)

        if allow_intro and not self.intro_sent and self._clear(sample) and sample.speed_mps > 18:
            if sample.t - self.last_tip_t >= 1.0:
                phrases.append(INTRO)
                self.last_tip_t = sample.t
                self.intro_sent = True

        self.last_steer = sample.steering
        self.last_brake = sample.brake
        self.last_t = sample.t
        return phrases[:1] if len(phrases) > 1 else phrases

    def _offer(self, sample: Sample, text: str, cooldown_s: float, phrases: list[str]) -> None:
        if phrases:
            return
        if not self._clear(sample):
            if self.deferred is None:
                self.deferred = text
                self.deferred_until = sample.t + 6.0
            return
        if sample.t - self.last_tip_t < cooldown_s:
            return
        phrases.append(text)
        self.last_tip_t = sample.t

    def _clear(self, sample: Sample) -> bool:
        if sample.in_pits or sample.speed_mps < 10:
            return False
        if sample.brake > 0.22:
            return False
        if abs(sample.steering) > 0.30:
            return False
        return True

    def _track_brake(self, sample: Sample) -> str | None:
        braking = sample.brake >= 0.12
        if braking and self.active is None:
            self.active = BrakeEvent(start_t=sample.t, start_speed=sample.speed_mps, min_speed=sample.speed_mps)
        event = self.active
        if event is None:
            return None
        event.samples += 1
        if sample.brake >= event.peak:
            event.peak = sample.brake
            event.peak_t = sample.t
        if sample.speed_mps < event.min_speed:
            event.min_speed = sample.speed_mps
            event.brake_at_min_speed = sample.brake
        if abs(sample.steering) >= event.max_steer:
            event.max_steer = abs(sample.steering)
            event.brake_at_max_steer = sample.brake
        event.max_front_slip = max(event.max_front_slip, sample.front_slip)
        event.max_rear_slip = max(event.max_rear_slip, sample.rear_slip)
        if self.last_t is not None:
            dt = sample.t - self.last_t
            if dt > 0.01:
                event.max_steer_rate = max(event.max_steer_rate, abs(sample.steering - self.last_steer) / dt)
                event.max_brake_rate = max(event.max_brake_rate, abs(sample.brake - self.last_brake) / dt)
        if event.release_t is None and event.peak > 0.2 and sample.brake < 0.08:
            event.release_t = sample.t
            event.steer_at_release = abs(sample.steering)
        if not braking and event.peak >= 0.2 and event.samples > 2 and sample.brake < 0.08:
            phrase = classify_event(event)
            self.active = None
            return phrase
        return None

    def _other_inputs(self, sample: Sample) -> str | None:
        if sample.rear_slip > 6.0 and sample.throttle > 0.7 and sample.speed_mps > 12:
            return "ease the throttle, the rears are spinning"
        if self.last_t is not None:
            dt = sample.t - self.last_t
            if dt > 0.02 and abs(sample.steering - self.last_steer) / dt > 3.2 and abs(sample.steering) > 0.35:
                return "smoother on the inputs"
        if sample.throttle > 0.95:
            if self.flat_throttle_since is None:
                self.flat_throttle_since = sample.t
        else:
            self.flat_throttle_since = None
        # Stayed on the power while the car was already slowing and turning.
        if (
            sample.throttle > 0.9
            and abs(sample.steering) > 0.28
            and self.history
            and self.history[0].speed_mps - sample.speed_mps > 8
            and sample.brake < 0.1
        ):
            return "lift before a corner that fast"
        self.history.append(sample)
        self.history = [item for item in self.history if sample.t - item.t < 1.2]
        return None
