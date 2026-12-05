"""Best laps and session notes on local disk. No network."""

from __future__ import annotations

import json
import os
from pathlib import Path

from .models import Settings
from .overlay import clamp_opacity, clamp_position, clamp_scale, normalise_hotkey
from .trace import BIN_M, LapTrace


def default_data_dir() -> Path:
    if os.name == "nt":
        base = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
        return Path(base) / "LMUVoiceCoach"
    base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(base) / "LMUVoiceCoach"


class Store:
    def __init__(self, root: Path | None = None) -> None:
        self.root = Path(root) if root is not None else default_data_dir()
        self.root.mkdir(parents=True, exist_ok=True)
        self.best_path = self.root / "best_laps.json"
        self.pro_path = self.root / "pro_laps.json"
        self.cues_path = self.root / "learned_cues.json"
        self.curve_path = self.root / "speed_curves.json"
        self.line_path = self.root / "racing_lines.json"
        self.settings_path = self.root / "settings.json"
        self.sessions = self.root / "sessions"
        self.sessions.mkdir(parents=True, exist_ok=True)
        self._curves_readable = True
        self._best = self._read_json(self.best_path)
        self._pro = self._read_json(self.pro_path)
        self._cues = self._read_json(self.cues_path)
        self._curves = self._read_json(self.curve_path)
        self._lines = self._read_json(self.line_path)

    def key(self, track: str, car: str) -> str:
        return f"{track.strip()}|{car.strip()}"

    def get_best(self, track: str, car: str) -> tuple[LapTrace, float] | None:
        raw = self._best.get(self.key(track, car))
        if not raw:
            return None
        try:
            trace = _trace_from_json(raw)
        except (KeyError, TypeError, ValueError):
            return None
        return trace, float(raw["lap_time_s"])

    def get_pro(self, track: str, car: str) -> tuple[LapTrace, float] | None:
        raw = self._pro.get(self.key(track, car))
        if not raw:
            return None
        try:
            trace = _trace_from_json(raw)
        except (KeyError, TypeError, ValueError):
            return None
        return trace, float(raw.get("lap_time_s") or 0.0)

    def save_pro(self, trace: LapTrace, lap_time_s: float) -> None:
        payload = _trace_to_json(trace, lap_time_s)
        self._pro[self.key(trace.track, trace.car)] = payload
        self._write_json(self.pro_path, self._pro)

    def get_cues(self, track: str, car: str) -> list:
        rows = self._cues.get(self.key(track, car))
        return list(rows) if isinstance(rows, list) else []

    def get_curve(self, track: str, car: str):
        """The safe-speed map and stops for this car, or nothing if this combo is new."""
        from .plan import curve_from_json

        raw = self._curves.get(self.key(track, car))
        if not isinstance(raw, dict):
            return None
        try:
            return curve_from_json(raw)
        except (TypeError, ValueError):
            return None

    def save_curve(self, track: str, car: str, curve) -> None:
        """Write the map for this car. Other cars in the file stay put."""
        from .plan import curve_to_json

        if not track or not car or curve is None:
            return
        if not self._curves_readable:
            # A torn file must not be replaced by the one car we still have in memory.
            return
        self._curves[self.key(track, car)] = curve_to_json(curve)
        self._write_json(self.curve_path, self._curves)

    def save_cues(self, track: str, car: str, rows: list) -> None:
        if not track or not car or not rows:
            return
        self._cues[self.key(track, car)] = rows
        self._write_json(self.cues_path, self._cues)

    def save_best(self, trace: LapTrace, lap_time_s: float) -> None:
        payload = _trace_to_json(trace, lap_time_s)
        self._best[self.key(trace.track, trace.car)] = payload
        self._write_json(self.best_path, self._best)

    def load_settings(self) -> Settings:
        raw = self._read_json(self.settings_path)
        if not raw:
            return Settings()
        settings = Settings()
        for name in (
            "muted",
            "coaching",
            "verbosity",
            "volume",
            "rate",
            "voice_id",
            "speed_unit",
            "call_target_speed",
            "cooldown_s",
            "voice_calls",
            "voice_beeps",
            "reference_mode",
            "brake_lead_s",
            "aggression",
            "overlay_enabled",
            "overlay_x",
            "overlay_y",
            "overlay_scale",
            "overlay_opacity",
            "overlay_hotkey",
            "overlay_placed",
            "record_session",
            "mark_hotkey",
            "wheel_id",
            "wheel_name",
            "wheel_button",
            "line_x",
            "line_y",
            "line_placed",
        ):
            if name in raw:
                setattr(settings, name, raw[name])
        if settings.verbosity not in ("quiet", "normal", "chatty"):
            settings.verbosity = "normal"
        if settings.reference_mode not in ("best", "pro"):
            settings.reference_mode = "best"
        try:
            settings.brake_lead_s = min(1.2, max(0.2, float(settings.brake_lead_s)))
        except (TypeError, ValueError):
            settings.brake_lead_s = 0.5
        from .hud import clamp_aggression

        settings.aggression = clamp_aggression(getattr(settings, "aggression", 0.85))
        if settings.speed_unit not in ("km/h", "mph"):
            settings.speed_unit = "km/h"
        if not isinstance(settings.overlay_enabled, bool):
            settings.overlay_enabled = False
        if not isinstance(settings.voice_calls, bool):
            settings.voice_calls = False
        if not isinstance(settings.voice_beeps, bool):
            settings.voice_beeps = False
        if not isinstance(settings.overlay_placed, bool):
            settings.overlay_placed = False
        if not isinstance(settings.record_session, bool):
            settings.record_session = False
        settings.mark_hotkey = normalise_hotkey(getattr(settings, "mark_hotkey", "F9") or "F9")
        settings.wheel_id = str(getattr(settings, "wheel_id", "") or "")
        settings.wheel_name = str(getattr(settings, "wheel_name", "") or "")
        try:
            settings.wheel_button = int(getattr(settings, "wheel_button", -1))
        except (TypeError, ValueError):
            settings.wheel_button = -1
        settings.overlay_x = clamp_position(settings.overlay_x, 80)
        settings.line_x = clamp_position(getattr(settings, "line_x", 680), 680)
        settings.line_y = clamp_position(getattr(settings, "line_y", 80), 80)
        if not isinstance(getattr(settings, "line_placed", False), bool):
            settings.line_placed = False
        settings.overlay_y = clamp_position(settings.overlay_y, 80)
        settings.overlay_scale = clamp_scale(settings.overlay_scale)
        settings.overlay_opacity = clamp_opacity(settings.overlay_opacity)
        settings.overlay_hotkey = normalise_hotkey(settings.overlay_hotkey)
        return settings

    def save_settings(self, settings: Settings) -> None:
        self._write_json(
            self.settings_path,
            {
                "muted": settings.muted,
                "coaching": settings.coaching,
                "verbosity": settings.verbosity,
                "volume": settings.volume,
                "rate": settings.rate,
                "voice_id": settings.voice_id,
                "speed_unit": settings.speed_unit,
                "call_target_speed": settings.call_target_speed,
                "cooldown_s": settings.cooldown_s,
                "voice_calls": bool(settings.voice_calls),
                "voice_beeps": bool(settings.voice_beeps),
                "reference_mode": settings.reference_mode if settings.reference_mode in ("best", "pro") else "best",
                "brake_lead_s": float(settings.brake_lead_s),
                "aggression": float(getattr(settings, "aggression", 0.85)),
                "overlay_enabled": bool(settings.overlay_enabled),
                "overlay_x": int(settings.overlay_x),
                "overlay_y": int(settings.overlay_y),
                "overlay_scale": float(settings.overlay_scale),
                "overlay_opacity": float(settings.overlay_opacity),
                "overlay_hotkey": settings.overlay_hotkey,
                "overlay_placed": bool(settings.overlay_placed),
                "record_session": bool(getattr(settings, "record_session", False)),
                "mark_hotkey": getattr(settings, "mark_hotkey", "F9"),
                "wheel_id": getattr(settings, "wheel_id", "") or "",
                "wheel_name": getattr(settings, "wheel_name", "") or "",
                "wheel_button": int(getattr(settings, "wheel_button", -1)),
                "line_x": int(getattr(settings, "line_x", 680)),
                "line_y": int(getattr(settings, "line_y", 80)),
                "line_placed": bool(getattr(settings, "line_placed", False)),
            },
        )

    def get_line(self, track: str, car: str):
        """Saved corner shapes for this car, or nothing if this combo is new."""
        from .racing_line import line_from_json

        raw = self._lines.get(self.key(track, car))
        if not isinstance(raw, dict):
            return None
        try:
            return line_from_json(raw)
        except (TypeError, ValueError):
            return None

    def save_line(self, track: str, car: str, book) -> None:
        from .racing_line import line_to_json

        if not track or not car or book is None or not getattr(book, "turns", None):
            return
        self._lines[self.key(track, car)] = line_to_json(book)
        self._write_json(self.line_path, self._lines)

    def write_summary(self, session_dir: Path, payload: dict, maps: dict[str, str]) -> Path:
        session_dir.mkdir(parents=True, exist_ok=True)
        target = session_dir / "summary.json"
        body = dict(payload)
        body["maps"] = {name: str(path) for name, path in maps.items()}
        self._write_json(target, body)
        lines = [
            f"Track: {payload.get('track', '')}",
            f"Car: {payload.get('car', '')}",
            f"Best lap: {payload.get('best_lap', '')}",
            f"Valid laps: {payload.get('valid_laps', 0)}",
            "",
            "Top corners",
        ]
        for row in payload.get("top_corners", []):
            lines.append(
                f"- {row['name']}: {row['average_loss_s']:.2f}s  {row.get('tip', '')}  "
                f"target {row.get('target_speed', 0)} {row.get('unit', 'km/h')}"
            )
        if not payload.get("top_corners"):
            lines.append("- no compared laps yet")
        (session_dir / "summary.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
        return target

    def _read_json(self, path: Path) -> dict:
        if not path.exists():
            if path == getattr(self, "curve_path", None):
                self._curves_readable = True
            return {}
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            if path == getattr(self, "curve_path", None):
                self._curves_readable = False
            return {}
        if path == getattr(self, "curve_path", None):
            self._curves_readable = isinstance(loaded, dict)
        return loaded if isinstance(loaded, dict) else {}

    def _write_json(self, path: Path, payload: dict) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(path.suffix + ".tmp")
        temporary.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        temporary.replace(path)


def _round_list(values: list[float]) -> list[float]:
    return [round(float(value), 3) for value in values]


def _trace_to_json(trace: LapTrace, lap_time_s: float) -> dict:
    return {
        "version": 1,
        "track": trace.track,
        "car": trace.car,
        "lap_time_s": lap_time_s,
        "track_length_m": trace.track_length_m,
        "bin_m": trace.bin_m,
        "coverage": trace.coverage,
        "speed": _round_list(trace.speed),
        "throttle": _round_list(trace.throttle),
        "brake": _round_list(trace.brake),
        "steer": _round_list(trace.steer),
        "x": _round_list(trace.x),
        "z": _round_list(trace.z),
        "lateral": _round_list(trace.lateral),
        "edge": _round_list(trace.edge),
        "front_slip": _round_list(trace.front_slip),
        "abs_on": _round_list(trace.abs_on),
    }


def _trace_from_json(raw: dict) -> LapTrace:
    speed = [float(v) for v in raw["speed"]]
    count = len(speed)

    def channel(name: str) -> list[float]:
        values = raw.get(name)
        if not values or len(values) != count:
            return [0.0] * count
        return [float(v) for v in values]

    return LapTrace(
        track=str(raw["track"]),
        car=str(raw["car"]),
        track_length_m=float(raw["track_length_m"]),
        bin_m=float(raw.get("bin_m") or BIN_M),
        speed=speed,
        throttle=channel("throttle"),
        brake=channel("brake"),
        steer=channel("steer"),
        x=channel("x"),
        z=channel("z"),
        lateral=channel("lateral"),
        edge=channel("edge"),
        front_slip=channel("front_slip"),
        abs_on=channel("abs_on"),
        coverage=float(raw.get("coverage") or 1.0),
    )
