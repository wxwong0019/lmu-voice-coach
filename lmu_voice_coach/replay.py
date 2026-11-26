"""Synthetic laps and file replay. No game required."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from .coach import CoachSession
from .models import Sample, Settings
from .store import Store

TRACK = "Demo Circuit"
CAR = "GT Beginner"
LENGTH = 4000.0
STEP = 1.0


@dataclass
class CornerShape:
    brake_at: float
    peak_at: float
    release_at: float
    peak: float
    turn_in: float
    apex: float
    end: float
    throttle_at: float
    entry: float
    min_speed: float
    exit_speed: float
    lat_brake: float
    lat_apex: float
    lat_exit: float
    steer_sign: float = 1.0


def _lerp(a: float, b: float, u: float) -> float:
    return a + (b - a) * max(0.0, min(1.0, u))


def default_shapes() -> list[CornerShape]:
    def corner(brake_at: float, sign: float) -> CornerShape:
        peak_at = brake_at + 12.0
        turn_in = brake_at + 48.0
        release_at = turn_in + 70.0
        apex = release_at + 18.0
        throttle_at = apex + 12.0
        end = apex + 130.0
        return CornerShape(
            brake_at=brake_at,
            peak_at=peak_at,
            release_at=release_at,
            peak=0.92,
            turn_in=turn_in,
            apex=apex,
            end=end,
            throttle_at=throttle_at,
            entry=52.0,
            min_speed=26.4,  # 95 km/h
            exit_speed=46.0,
            lat_brake=3.0 * sign,
            lat_apex=-6.0 * sign,
            lat_exit=4.0 * sign,
            steer_sign=sign,
        )

    return [corner(720, 1), corner(1600, -1), corner(2500, 1), corner(3350, -1)]


def shift_brake(shape: CornerShape, metres: float) -> CornerShape:
    """Move only the start of the brake application. The apex stays put."""
    return CornerShape(
        brake_at=shape.brake_at + metres,
        peak_at=shape.peak_at + metres,
        release_at=shape.release_at,
        peak=shape.peak,
        turn_in=shape.turn_in,
        apex=shape.apex,
        end=shape.end,
        throttle_at=shape.throttle_at,
        entry=shape.entry,
        min_speed=shape.min_speed,
        exit_speed=shape.exit_speed,
        lat_brake=shape.lat_brake,
        lat_apex=shape.lat_apex,
        lat_exit=shape.lat_exit,
        steer_sign=shape.steer_sign,
    )


def _active(shapes: list[CornerShape], dist: float) -> CornerShape | None:
    for shape in shapes:
        if shape.brake_at - 30 <= dist <= shape.end + 70:
            return shape
    return None


def _brake(dist: float, shape: CornerShape | None) -> float:
    if shape is None or dist < shape.brake_at or dist > shape.release_at:
        return 0.0
    if dist <= shape.peak_at:
        return shape.peak * _lerp(0.0, 1.0, (dist - shape.brake_at) / max(1.0, shape.peak_at - shape.brake_at))
    return shape.peak * (1.0 - (dist - shape.peak_at) / max(1.0, shape.release_at - shape.peak_at))


def _speed(dist: float, shape: CornerShape | None, cruise: float = 52.0) -> float:
    if shape is None or dist < shape.brake_at or dist > shape.end:
        return cruise
    if dist < shape.apex:
        u = (dist - shape.brake_at) / max(1.0, shape.apex - shape.brake_at)
        return _lerp(shape.entry, shape.min_speed, u)
    u = (dist - shape.apex) / max(1.0, shape.end - shape.apex)
    return _lerp(shape.min_speed, shape.exit_speed, u)


def _throttle(dist: float, shape: CornerShape | None, brake: float) -> float:
    if brake > 0.05:
        return 0.0
    if shape is None:
        return 1.0
    if shape.brake_at <= dist < shape.throttle_at:
        return 0.0
    if shape.throttle_at <= dist <= shape.end:
        return _lerp(0.2, 1.0, (dist - shape.throttle_at) / max(1.0, shape.end - shape.throttle_at))
    return 1.0


def _steer(dist: float, shape: CornerShape | None) -> float:
    if shape is None or dist < shape.turn_in or dist > shape.end:
        return 0.0
    if dist < shape.apex:
        u = (dist - shape.turn_in) / max(1.0, shape.apex - shape.turn_in)
        return shape.steer_sign * 0.48 * u
    u = (dist - shape.apex) / max(1.0, shape.end - shape.apex)
    return shape.steer_sign * 0.48 * (1.0 - u)


def _lateral(dist: float, shape: CornerShape | None) -> float:
    if shape is None:
        return 0.0
    if dist < shape.turn_in:
        if dist > shape.turn_in - 40:
            u = (dist - (shape.turn_in - 40)) / 40.0
            return _lerp(0.0, shape.lat_brake, u)
        return 0.0
    if dist < shape.apex:
        u = (dist - shape.turn_in) / max(1.0, shape.apex - shape.turn_in)
        return _lerp(shape.lat_brake, shape.lat_apex, u)
    if dist < shape.end:
        u = (dist - shape.apex) / max(1.0, shape.end - shape.apex)
        return _lerp(shape.lat_apex, shape.lat_exit, u)
    if dist < shape.end + 50:
        u = (dist - shape.end) / 50.0
        return _lerp(shape.lat_exit, 0.0, u)
    return 0.0


def build_lap(
    shapes: list[CornerShape],
    lap_number: int,
    t0: float,
    previous_lap_time: float,
    track: str = TRACK,
    car: str = CAR,
    length: float = LENGTH,
) -> tuple[list[Sample], float, float]:
    samples: list[Sample] = []
    t = t0
    dist = 0.0
    while dist < length - 0.1:
        shape = _active(shapes, dist)
        brake = _brake(dist, shape)
        speed = max(8.0, _speed(dist, shape))
        lateral = _lateral(dist, shape)
        sample = Sample(
            t=t,
            lap_dist_m=dist,
            track_length_m=length,
            speed_mps=speed,
            throttle=_throttle(dist, shape, brake),
            brake=brake,
            steering=_steer(dist, shape),
            gear=5 if speed > 40 else 3,
            rpm=4200.0 + speed * 70.0,
            lap_number=lap_number,
            sector=1 if dist < length / 3 else 2 if dist < 2 * length / 3 else 3,
            in_pits=False,
            last_lap_time_s=previous_lap_time,
            best_lap_time_s=0.0,
            lap_invalid=False,
            count_lap=2,
            track=track,
            car=car,
            x=dist,
            y=0.5,
            z=lateral,
            lateral_m=lateral,
            track_edge_m=8.0,
        )
        samples.append(sample)
        t += STEP / speed
        dist += STEP
    return samples, t, t - t0


def demo_samples() -> list[Sample]:
    """Three laps. Lap 1 is the reference. Laps 2 and 3 brake early into turn 3."""
    clean = default_shapes()
    early = list(clean)
    early[2] = shift_brake(clean[2], -15.0)
    all_samples: list[Sample] = []
    t = 10.0
    previous = 0.0
    for lap_number, shapes in enumerate((clean, early, early), start=1):
        lap, t, elapsed = build_lap(shapes, lap_number, t, previous)
        all_samples.extend(lap)
        previous = elapsed
    return all_samples


def reference_demo_parts() -> tuple[list[Sample], list[Sample]]:
    """First lap is the reference. Playback is the next lap, so tips start immediately."""
    samples = demo_samples()
    if not samples:
        return [], []
    first = samples[0].lap_number
    reference = [sample for sample in samples if sample.lap_number == first]
    later = [sample for sample in samples if sample.lap_number != first]
    if not later:
        return [], samples
    second = later[0].lap_number
    playback = [sample for sample in later if sample.lap_number == second]
    return reference, playback


def beginner_samples() -> list[Sample]:
    """One big stop: full pedal, then the brake is dumped before the wheel turns."""
    samples: list[Sample] = []
    t = 0.0
    dist = 0.0
    length = 1200.0
    while dist < length:
        speed = 45.0
        brake = 0.0
        steer = 0.0
        throttle = 1.0
        if 400 <= dist < 430:
            brake = 0.95
            throttle = 0.0
            speed = 45.0 - (dist - 400) * 0.6
        elif 430 <= dist < 445:
            # Cliff to zero while still straight.
            brake = 0.0
            throttle = 0.0
            speed = 27.0
        elif 445 <= dist < 520:
            steer = 0.55 * ((dist - 445) / 75.0)
            throttle = 0.3
            speed = 24.0
        sample = Sample(
            t=t,
            lap_dist_m=dist,
            track_length_m=length,
            speed_mps=speed,
            throttle=throttle,
            brake=brake,
            steering=steer,
            gear=4,
            rpm=6000,
            lap_number=1,
            sector=1,
            in_pits=False,
            last_lap_time_s=0.0,
            best_lap_time_s=0.0,
            lap_invalid=False,
            count_lap=2,
            track="Lesson",
            car="GT Beginner",
            x=dist,
            z=0.0,
        )
        samples.append(sample)
        t += STEP / speed
        dist += STEP
    return samples


def low_peak_samples() -> list[Sample]:
    """A fast stop where the pedal never passes about half."""
    samples: list[Sample] = []
    t = 0.0
    dist = 0.0
    while dist < 800:
        brake = 0.0
        throttle = 1.0
        steer = 0.0
        speed = 42.0
        if 300 <= dist < 430:
            brake = 0.45
            throttle = 0.0
            speed = 42.0 - (dist - 300) * 0.25
            if dist > 380:
                steer = 0.2
        sample = Sample(
            t=t,
            lap_dist_m=dist,
            track_length_m=800,
            speed_mps=max(18.0, speed),
            throttle=throttle,
            brake=brake,
            steering=steer,
            gear=4,
            rpm=5500,
            lap_number=1,
            sector=1,
            in_pits=False,
            last_lap_time_s=0.0,
            best_lap_time_s=0.0,
            lap_invalid=False,
            count_lap=2,
            track="Lesson",
            car="GT Beginner",
            x=dist,
        )
        samples.append(sample)
        t += 1.0 / 30.0
        dist += 1.0
    return samples


def drive(samples: list[Sample], settings: Settings, store: Store | None = None) -> tuple[list[str], CoachSession]:
    session = CoachSession(settings=settings)
    if store is not None and samples:
        loaded = store.get_best(samples[0].track, samples[0].car)
        if loaded is not None:
            trace, lap_time = loaded
            session.load_reference(trace, lap_time)
    spoken: list[str] = []
    for sample in samples:
        for cue in session.feed(sample):
            spoken.append(cue.text)
    if store is not None and session.reference is not None and session.reference_time_s:
        store.save_best(session.reference, session.reference_time_s)
        session_dir = store.sessions / "replay"
        from .maps import write_corner_svg

        maps = {}
        if session.map_ref and session.map_cur:
            svg = write_corner_svg(session_dir / "corner.svg", session.map_ref, session.map_cur, session.map_title or "Corner")
            maps[session.map_title or "Corner"] = str(svg)
        store.write_summary(session_dir, session.summary_dict(), maps)
    return spoken, session


def samples_to_json(samples: list[Sample]) -> dict:
    rows = []
    for sample in samples:
        rows.append(
            [
                round(sample.t, 3),
                round(sample.lap_dist_m, 2),
                round(sample.speed_mps, 3),
                round(sample.throttle, 3),
                round(sample.brake, 3),
                round(sample.steering, 3),
                sample.gear,
                round(sample.rpm, 1),
                sample.lap_number,
                sample.sector,
                int(sample.in_pits),
                round(sample.last_lap_time_s, 3),
                round(sample.x, 2),
                round(sample.z, 2),
                round(sample.lateral_m, 3),
                round(sample.track_edge_m, 2),
                round(sample.front_slip, 3),
                round(sample.rear_slip, 3),
            ]
        )
    first = samples[0]
    return {
        "version": 1,
        "track": first.track,
        "car": first.car,
        "track_length_m": first.track_length_m,
        "samples": rows,
    }


def samples_from_json(payload: dict) -> list[Sample]:
    track = payload["track"]
    car = payload["car"]
    length = float(payload["track_length_m"])
    samples = []
    for row in payload["samples"]:
        samples.append(
            Sample(
                t=float(row[0]),
                lap_dist_m=float(row[1]),
                track_length_m=length,
                speed_mps=float(row[2]),
                throttle=float(row[3]),
                brake=float(row[4]),
                steering=float(row[5]),
                gear=int(row[6]),
                rpm=float(row[7]),
                lap_number=int(row[8]),
                sector=int(row[9]),
                in_pits=bool(row[10]),
                last_lap_time_s=float(row[11]),
                best_lap_time_s=0.0,
                lap_invalid=False,
                count_lap=2,
                track=track,
                car=car,
                x=float(row[12]) if len(row) > 12 else float(row[1]),
                z=float(row[13]) if len(row) > 13 else 0.0,
                lateral_m=float(row[14]) if len(row) > 14 else 0.0,
                track_edge_m=float(row[15]) if len(row) > 15 else 0.0,
                front_slip=float(row[16]) if len(row) > 16 else 0.0,
                rear_slip=float(row[17]) if len(row) > 17 else 0.0,
            )
        )
    return samples


def load_replay(path: Path) -> list[Sample]:
    return samples_from_json(json.loads(Path(path).read_text(encoding="utf-8")))


class ReplayClock:
    """Wall-clock playback so the window can show a demo at higher speed."""

    def __init__(self, samples: list[Sample], rate: float) -> None:
        self.samples = samples
        self.rate = rate
        self.index = 0
        self.origin: float | None = None

    def poll_due(self) -> list[Sample]:
        """Every sample whose timestamp has come due. The coach must see them all."""
        if self.index >= len(self.samples):
            return []
        import time

        if self.rate <= 0:
            sample = self.samples[self.index]
            self.index += 1
            return [sample]
        now = time.perf_counter()
        if self.origin is None:
            self.origin = now
        target = self.samples[0].t + (now - self.origin) * self.rate
        due: list[Sample] = []
        while self.index < len(self.samples) and self.samples[self.index].t <= target:
            due.append(self.samples[self.index])
            self.index += 1
        return due

    @property
    def finished(self) -> bool:
        return self.index >= len(self.samples)
