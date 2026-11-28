"""Session recordings and the headless replay harness.

A recording is gzip JSONL. The first line is a header. Later lines are one
parsed telemetry and scoring sample, a cue change, or an issue marker.
Parsed fields stay small enough that ten laps fit well under 20 MB.
"""

from __future__ import annotations

import csv
import gzip
import json
import os
import time
import zlib
from dataclasses import dataclass, field
from pathlib import Path

from . import __version__
from .models import Sample


def recordings_dir(root: Path) -> Path:
    folder = Path(root) / "recordings"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def _safe(text: str) -> str:
    cleaned = "".join(ch if ch.isalnum() else "_" for ch in (text or "").strip())
    cleaned = cleaned.strip("_")
    return (cleaned or "unknown")[:40]


class SessionRecorder:
    def __init__(self, root: Path) -> None:
        self.root = Path(root)
        self.path: Path | None = None
        self._gz: gzip.GzipFile | None = None
        self._file = None
        self._phase = ""
        self._bytes = 0
        self._flushed = 0.0
        self._aggression = 0.85
        self._pending_aggression = 0.85

    @property
    def active(self) -> bool:
        return self._gz is not None

    def open(self, track: str, car: str, aggression: float | None = None) -> Path:
        from .hud import clamp_aggression

        if aggression is not None:
            self._pending_aggression = clamp_aggression(aggression)
        self.close()
        folder = recordings_dir(self.root)
        stamp = time.strftime("%Y%m%d_%H%M%S") + f"_{time.time_ns() % 1_000_000:06d}"
        self.path = folder / f"{_safe(track)}_{_safe(car)}_{stamp}.lmurec"
        self._file = self.path.open("wb")
        self._gz = gzip.GzipFile(fileobj=self._file, mode="wb", compresslevel=6, mtime=0)
        self._phase = ""
        from .hud import AGGRESSION_DEFAULT, clamp_aggression

        self._aggression = round(clamp_aggression(getattr(self, "_pending_aggression", AGGRESSION_DEFAULT)), 3)
        self._write(
            {
                "kind": "header",
                "version": __version__,
                "track": track,
                "car": car,
                "hz": 33,
                "aggression": self._aggression,
            }
        )
        return self.path

    def note_cues(self, rows: list[dict]) -> None:
        if self._gz is None or not rows:
            return
        self._write({"kind": "cues", "rows": rows})

    def close(self) -> None:
        if self._gz is not None:
            self._gz.close()
            self._gz = None
        if self._file is not None:
            self._file.close()
            self._file = None

    def write_sample(
        self,
        sample: Sample,
        phase: str = "",
        headline: str = "",
        aggression: float | None = None,
        mark: float | None = None,
    ) -> None:
        if self._gz is None:
            self.open(sample.track, sample.car, aggression=aggression)
        elif aggression is not None:
            from .hud import clamp_aggression

            value = round(clamp_aggression(aggression), 3)
            if abs(value - self._aggression) > 0.004:
                self._aggression = value
                self._write({"kind": "aggression", "value": value})
        assert self._gz is not None
        self._write(
            {
                "kind": "sample",
                "t": round(sample.t, 3),
                "dist": round(sample.lap_dist_m, 2),
                "len": round(sample.track_length_m, 1),
                "v": round(sample.speed_mps, 2),
                "thr": round(sample.throttle, 3),
                "brk": round(sample.brake, 3),
                "stw": round(sample.steering, 3),
                "gear": sample.gear,
                "rpm": round(sample.rpm, 0),
                "lap": sample.lap_number,
                "sec": sample.sector,
                "pit": int(sample.in_pits),
                "last": round(sample.last_lap_time_s, 3),
                "best": round(sample.best_lap_time_s, 3),
                "inv": int(sample.lap_invalid),
                "track": sample.track,
                "car": sample.car,
                "x": round(sample.x, 2),
                "y": round(sample.y, 2),
                "z": round(sample.z, 2),
                "lat": round(sample.lateral_m, 2),
                "edge": round(sample.track_edge_m, 2),
                "fs": round(sample.front_slip, 2),
                "rs": round(sample.rear_slip, 2),
                "yaw": round(sample.yaw_rate, 3),
                "gg": round(sample.lat_g, 3),
                "abs": int(sample.abs_active),
                "phase": phase,
                "head": headline,
                "agg": self._aggression,
                **({} if mark is None else {"mark": round(float(mark), 3)}),
                **({"vclass": sample.vehicle_class} if getattr(sample, "vehicle_class", "") else {}),
            }
        )
        if phase and phase != self._phase:
            self._phase = phase
            self._write({"kind": "cue", "t": round(sample.t, 3), "dist": round(sample.lap_dist_m, 2), "phase": phase, "head": headline})
        self._sync(force=False)

    def mark(self, sample: Sample | None, note: str = "issue") -> None:
        if self._gz is None:
            return
        dist = 0.0 if sample is None else sample.lap_dist_m
        stamp = 0.0 if sample is None else sample.t
        self._write({"kind": "mark", "t": round(stamp, 3), "dist": round(dist, 2), "note": note})
        self._sync(force=True)

    def _sync(self, force: bool) -> None:
        """Push a complete gzip block to disk so a killed session is still readable."""
        now = time.monotonic()
        if not force and now - self._flushed < 2.0:
            return
        self._flushed = now
        if self._gz is not None:
            self._gz.flush(zlib.Z_SYNC_FLUSH)
        if self._file is not None:
            self._file.flush()
            os.fsync(self._file.fileno())

    def _write(self, row: dict) -> None:
        assert self._gz is not None
        line = json.dumps(row, separators=(",", ":")).encode("utf-8") + b"\n"
        self._gz.write(line)
        self._bytes += len(line)


def _recording_text(path: Path) -> str:
    """Gzip JSONL. A recording that was still open has no gzip trailer; keep the frames that are there."""
    import zlib

    raw = Path(path).read_bytes()
    decoder = zlib.decompressobj(16 + zlib.MAX_WBITS)
    try:
        body = decoder.decompress(raw)
        try:
            body += decoder.flush()
        except zlib.error:
            pass
    except zlib.error:
        body = decoder.unconsumed_tail
    return body.decode("utf-8", "replace")


def load_recording(path: Path) -> tuple[list[Sample], list[dict], dict]:
    header: dict = {}
    samples: list[Sample] = []
    marks: list[dict] = []
    for line in _recording_text(path).splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        kind = row.get("kind")
        if kind == "header":
            header = row
        elif kind == "sample":
            if "agg" in row and "aggression" not in header:
                header["aggression"] = row["agg"]
            samples.append(_sample_from_row(row))
        elif kind == "aggression":
            header["aggression"] = row.get("value", header.get("aggression"))
        elif kind == "cues":
            header["cues"] = row.get("rows") or []
        elif kind == "mark":
            marks.append(row)
    return samples, marks, header


def _sample_from_row(row: dict) -> Sample:
    return Sample(
        t=float(row.get("t") or 0.0),
        lap_dist_m=float(row.get("dist") or 0.0),
        track_length_m=float(row.get("len") or 0.0),
        speed_mps=float(row.get("v") or 0.0),
        throttle=float(row.get("thr") or 0.0),
        brake=float(row.get("brk") or 0.0),
        steering=float(row.get("stw") or 0.0),
        gear=int(row.get("gear") or 0),
        rpm=float(row.get("rpm") or 0.0),
        lap_number=int(row.get("lap") or 0),
        sector=int(row.get("sec") or 0),
        in_pits=bool(row.get("pit")),
        last_lap_time_s=float(row.get("last") or 0.0),
        best_lap_time_s=float(row.get("best") or 0.0),
        lap_invalid=bool(row.get("inv")),
        track=str(row.get("track") or ""),
        car=str(row.get("car") or ""),
        x=float(row.get("x") or 0.0),
        y=float(row.get("y") or 0.0),
        z=float(row.get("z") or 0.0),
        lateral_m=float(row.get("lat") or 0.0),
        track_edge_m=float(row.get("edge") or 0.0),
        front_slip=float(row.get("fs") or 0.0),
        rear_slip=float(row.get("rs") or 0.0),
        yaw_rate=float(row.get("yaw") or 0.0),
        lat_g=float(row.get("gg") or 0.0),
        abs_active=bool(row.get("abs")),
        shown_mark=float(row["mark"]) if "mark" in row and row["mark"] is not None else None,
        vehicle_class=str(row.get("vclass") or ""),
    )


@dataclass
class ReplaySummary:
    samples: int = 0
    cues: list[tuple[float, str, str]] = field(default_factory=list)
    brake_leads_s: list[float] = field(default_factory=list)
    stuck_ready_s: list[float] = field(default_factory=list)
    throttle_during_slide: int = 0
    marks: int = 0
    aggression: float = 0.85

    def text(self) -> str:
        if self.brake_leads_s:
            average = sum(self.brake_leads_s) / len(self.brake_leads_s)
            lead = f"{len(self.brake_leads_s)} brake cues, mean lead {average:.2f}s before the pedal"
        else:
            lead = "no brake cue before a pedal application"
        stuck = "none" if not self.stuck_ready_s else ", ".join(f"{item:.1f}s" for item in self.stuck_ready_s)
        from .hud import aggression_label

        return (
            f"samples {self.samples}; {lead}; "
            f"GET READY stuck {stuck}; "
            f"throttle cues during a slide {self.throttle_during_slide}; "
            f"issue marks {self.marks}; "
            f"aggression {aggression_label(self.aggression)}"
        )


def replay_recording(path: Path, csv_path: Path | None = None) -> ReplaySummary:
    """Run the coach on a recording and write the cue timeline."""
    from .coach import CoachSession, rear_slip_rising
    from .hud import hud_state, refresh_cues
    from .models import Settings

    from .hud import cues_from_rows

    from .hud import clamp_aggression

    samples, marks, header = load_recording(path)
    aggression = clamp_aggression(header.get("aggression", 0.85))
    session = CoachSession(settings=Settings(voice_calls=True, voice_beeps=False, aggression=aggression))
    learned = cues_from_rows(header.get("cues") or [])
    if learned:
        session._persistent_cues = learned
    summary = ReplaySummary(samples=len(samples), marks=len(marks), aggression=aggression)
    rows: list[dict] = []
    ready_started: float | None = None
    brake_t: float | None = None
    for sample in samples:
        spoken = session.feed(sample)
        points = refresh_cues(session, sample)
        state = hud_state(
            speed_mps=sample.speed_mps,
            lap_dist_m=sample.lap_dist_m,
            length_m=sample.track_length_m,
            brake=sample.brake,
            points=points,
            throttle=sample.throttle,
            steer=sample.steering,
            front_slip=sample.front_slip,
            yaw_rate=sample.yaw_rate,
            rear_slip=sample.rear_slip,
            lat_g=sample.lat_g,
            now_t=sample.t,
            latch=getattr(session, "_cue_latch", None),
            in_pits=sample.in_pits,
            gear=sample.gear,
            off_track=bool(getattr(session, "off_track", None) and session.off_track.active),
            slip_rising=rear_slip_rising(session, sample),
            aggression=aggression,
            curve=getattr(session, "_speed_curve", None),
        )
        if state.phase == "ready":
            if ready_started is None:
                ready_started = sample.t
        else:
            if ready_started is not None and sample.t - ready_started > 3.6:
                summary.stuck_ready_s.append(sample.t - ready_started)
            ready_started = None
        if state.phase == "brake" and brake_t is None:
            brake_t = sample.t
        if brake_t is not None and sample.brake >= 0.2:
            summary.brake_leads_s.append(sample.t - brake_t)
            brake_t = None
        word_started = getattr(getattr(session, "_cue_latch", None), "_sm_word_t", None)
        word_age = 0.0 if word_started is None else sample.t - word_started
        if (
            state.phase == "throttle"
            and state.headline == "FULL"
            and sample.rear_slip > 4.0
            and word_age >= 0.30
        ):
            # FULL that has already been readable and is still up over a slide.
            summary.throttle_during_slide += 1
        cue_text = spoken[-1].text if spoken else ""
        if cue_text:
            summary.cues.append((sample.t, state.phase, cue_text))
        rows.append(
            {
                "t": f"{sample.t:.3f}",
                "lap_dist_m": f"{sample.lap_dist_m:.1f}",
                "speed_mps": f"{sample.speed_mps:.2f}",
                "phase": state.phase,
                "headline": state.headline,
                "brake": f"{sample.brake:.2f}",
                "throttle": f"{sample.throttle:.2f}",
                "steer": f"{sample.steering:.2f}",
                "rear_slip": f"{sample.rear_slip:.2f}",
                "cue": cue_text,
                "reason": state.reason if state.headline == "STEADY" else "",
                "target_throttle": f"{state.target_throttle:.2f}",
                "target_brake": f"{state.target_brake:.2f}",
                "aggression": f"{aggression:.2f}",
            }
        )
    if ready_started is not None and samples and samples[-1].t - ready_started > 3.6:
        summary.stuck_ready_s.append(samples[-1].t - ready_started)
    target = csv_path or path.with_suffix(".cues.csv")
    with target.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0]) if rows else ["t"])
        writer.writeheader()
        writer.writerows(rows)
    target.with_suffix(".summary.txt").write_text(summary.text() + "\n", encoding="utf-8")
    return summary


def replay_directory(folder: Path) -> list[tuple[Path, ReplaySummary]]:
    found = []
    for path in sorted(Path(folder).glob("*.lmurec")):
        found.append((path, replay_recording(path)))
    return found
