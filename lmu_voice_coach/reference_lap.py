"""Import and export a reference lap as CSV.

The file is the driver's own export, or a lap CSV they downloaded themselves
(Garage 61's per-lap export is the one that is free and includes distance,
speed, brake and throttle). Nothing here downloads another driver's data.
"""

from __future__ import annotations

import csv
import io
import math
from pathlib import Path

from .models import Sample
from .trace import LapTrace, trace_from_samples

_ALIASES = {
    "dist": ("lap_dist_m", "lapdist", "lap_distance", "distance", "lap distance", "lapdistancem"),
    "pct": ("lapdistpct", "lap_dist_pct", "distpct", "lap distance pct"),
    "speed_mps": ("speed_mps", "speedmps"),
    "speed_kmh": ("speed_kmh", "speedkmh", "speed", "ground speed", "groundspeed", "gps speed"),
    "throttle": ("throttle", "throttle pos", "throttlepos", "throttle_pos"),
    "brake": ("brake", "brake pos", "brakepos", "brake_pos", "unfilteredbrake", "filteredbrake", "brakepressure"),
    "x": ("x", "posx", "position x", "positionx"),
    "z": ("z", "posz", "position z", "positionz"),
    "steering": ("steering", "steeringwheelangle", "steering wheel angle"),
    "track": ("track", "trackname", "track name"),
    "car": ("car", "carname", "car name", "vehicle"),
    "length": ("track_length_m", "tracklength", "track length"),
}


def _norm(name: str) -> str:
    return "".join(ch for ch in name.lower() if ch.isalnum() or ch == " ").strip()


def _column(fieldnames: list[str], kind: str) -> str | None:
    wanted = {_norm(item) for item in _ALIASES[kind]}
    for name in fieldnames:
        if _norm(name) in wanted:
            return name
    return None


def _float(row: dict, column: str | None, default: float = 0.0) -> float:
    if not column:
        return default
    text = str(row.get(column, "") or "").strip()
    if not text:
        return default
    try:
        return float(text)
    except ValueError:
        return default


def export_reference_csv(trace: LapTrace, lap_time_s: float) -> str:
    """One row per distance bin. This is the file Import reference lap reads back."""
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(
        ["track", "car", "track_length_m", "lap_time_s", "lap_dist_m", "speed_mps", "speed_kmh", "throttle", "brake", "steering", "x", "z"]
    )
    count = trace.bin_count()
    for index in range(count):
        dist = index * trace.bin_m
        speed = trace.speed[index]
        writer.writerow(
            [
                trace.track,
                trace.car,
                f"{trace.track_length_m:.3f}",
                f"{lap_time_s:.3f}",
                f"{dist:.3f}",
                f"{speed:.3f}",
                f"{speed * 3.6:.3f}",
                f"{trace.throttle[index]:.4f}",
                f"{trace.brake[index]:.4f}",
                f"{trace.steer[index]:.4f}",
                f"{trace.x[index]:.3f}",
                f"{trace.z[index]:.3f}",
            ]
        )
    return buffer.getvalue()


def import_reference_csv(text: str, length_hint_m: float | None = None, track: str = "", car: str = "") -> tuple[LapTrace, float]:
    """Build a lap trace from our CSV or a Garage 61-style telemetry CSV."""
    sample_text = text.lstrip("\ufeff")
    reader = csv.DictReader(io.StringIO(sample_text))
    if not reader.fieldnames:
        raise ValueError("The CSV has no header row.")
    fields = list(reader.fieldnames)
    dist_col = _column(fields, "dist")
    pct_col = _column(fields, "pct")
    if dist_col is None and pct_col is None:
        raise ValueError("Need a lap distance column (lap_dist_m or LapDistPct).")
    speed_mps_col = _column(fields, "speed_mps")
    speed_kmh_col = _column(fields, "speed_kmh")
    if speed_mps_col is None and speed_kmh_col is None:
        raise ValueError("Need a speed column (speed_mps or Speed).")
    throttle_col = _column(fields, "throttle")
    brake_col = _column(fields, "brake")
    x_col = _column(fields, "x")
    z_col = _column(fields, "z")
    steer_col = _column(fields, "steering")
    track_col = _column(fields, "track")
    car_col = _column(fields, "car")
    length_col = _column(fields, "length")
    rows = [row for row in reader if any((value or "").strip() for value in row.values())]
    if len(rows) < 10:
        raise ValueError("Need at least 10 telemetry rows.")
    length = _float(rows[0], length_col, 0.0) or float(length_hint_m or 0.0)
    speeds = []
    for row in rows:
        if speed_mps_col and speed_mps_col != speed_kmh_col:
            speeds.append(_float(row, speed_mps_col))
        else:
            speeds.append(_float(row, speed_kmh_col))
    peak = max(speeds) if speeds else 0.0
    speed_is_kmh = speed_mps_col is None and peak > 100.0
    if dist_col is None:
        if length <= 100:
            raise ValueError("LapDistPct needs track_length_m in the file, or import it while that track is loaded.")
        dists = []
        for row in rows:
            pct = _float(row, pct_col)
            if pct > 1.5:
                pct /= 100.0
            dists.append(pct * length)
    else:
        dists = [_float(row, dist_col) for row in rows]
        if length <= 100:
            length = max(dists) if max(dists) > 100 else 0.0
    if length <= 100:
        raise ValueError("Could not tell the track length.")
    brakes = [_float(row, brake_col) for row in rows]
    throttles = [_float(row, throttle_col) for row in rows]
    if brakes and max(brakes) > 1.5:
        brakes = [value / 100.0 for value in brakes]
    if throttles and max(throttles) > 1.5:
        throttles = [value / 100.0 for value in throttles]
    file_track = str(rows[0].get(track_col) or "").strip() if track_col else ""
    file_car = str(rows[0].get(car_col) or "").strip() if car_col else ""
    track_name = file_track or track or "Imported"
    car_name = file_car or car or "Imported"
    samples: list[Sample] = []
    elapsed = 0.0
    for index, row in enumerate(rows):
        dist = min(length - 0.01, max(0.0, dists[index]))
        if speed_is_kmh:
            speed = max(0.0, speeds[index] / 3.6)
        elif speed_mps_col:
            speed = max(0.0, _float(row, speed_mps_col))
        else:
            speed = max(0.0, speeds[index])
        if index:
            gap = dists[index] - dists[index - 1]
            if gap > 0:
                elapsed += gap / max(speed, 1.0)
        samples.append(
            Sample(
                t=elapsed,
                lap_dist_m=dist,
                track_length_m=length,
                speed_mps=speed,
                throttle=min(1.0, max(0.0, throttles[index] if index < len(throttles) else 0.0)),
                brake=min(1.0, max(0.0, brakes[index] if index < len(brakes) else 0.0)),
                steering=_float(row, steer_col),
                gear=0,
                rpm=0.0,
                lap_number=1,
                sector=1,
                in_pits=False,
                last_lap_time_s=0.0,
                best_lap_time_s=0.0,
                lap_invalid=False,
                track=track_name,
                car=car_name,
                x=_float(row, x_col, dist),
                z=_float(row, z_col, 0.0),
            )
        )
    trace = trace_from_samples(samples)
    if trace is None:
        raise ValueError("The lap did not contain a usable trace.")
    lap_time = elapsed if elapsed > 1 else _float(rows[0], "lap_time_s", 0.0)
    if not math.isfinite(lap_time) or lap_time <= 0:
        lap_time = elapsed
    return trace, lap_time


def import_reference_file(path: Path, length_hint_m: float | None = None, track: str = "", car: str = "") -> tuple[LapTrace, float]:
    return import_reference_csv(Path(path).read_text(encoding="utf-8", errors="replace"), length_hint_m, track, car)
