"""Read a driving sample from LMU_Data or the rF2 shared-memory plugin.

The hot path copies one car, not the whole map. On Windows the maps are
opened with OpenFileMapping so a missing game does not create an empty
mapping. Parsing itself is pure and is what the tests exercise.
"""

from __future__ import annotations

import ctypes
import json
import math
import os
import struct
import sys
import threading
import time
import traceback
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from .lmu_layout import (
    LMUObjectOut,
    LMUScoringInfo,
    LMUTelemetryData,
    LMUVehicleScoring,
    LMUVehicleTelemetry,
)
from .models import Sample
from .rf2_layout import (
    RF2Scoring,
    RF2Telemetry,
    RF2VehicleScoring,
    RF2VehicleTelemetry,
    SCORING_NAME,
    TELEMETRY_NAME,
)

LMU_NAME = "LMU_Data"
LMU_SIZE = ctypes.sizeof(LMUObjectOut)

# Published from the S397 SharedMemoryInterface used by LMU 1.x (pack 4).
LMU_SCORING_OFFSET = 1632
LMU_TELEMETRY_OFFSET = 128464
RF2_TELEMETRY_SIZE = ctypes.sizeof(RF2Telemetry)
RF2_SCORING_SIZE = ctypes.sizeof(RF2Scoring)

FAILED_TO_INIT = (
    "Failed to initialize shared memory. "
    "In Le Mans Ultimate turn on Settings, Gameplay, Enable Plugins, then fully restart the game."
)


@dataclass
class LiveRead:
    connected: bool
    source: str
    detail: str
    sample: Sample | None
    in_realtime: bool


def cstr(raw) -> str:
    if isinstance(raw, bytes):
        data = raw
    else:
        data = bytes(raw)
    return data.split(b"\x00", 1)[0].decode("utf-8", "replace").strip()


def _as_bytes(buf: bytes | memoryview) -> bytes:
    """Copy a shared-memory view to plain bytes.

    A ctypes ``c_ubyte`` array exports memoryview format ``<B``. Indexing that
    view raises ``NotImplementedError: memoryview: unsupported format <B``.
    A slice copy, or ``ctypes.string_at``, does not.
    """
    if isinstance(buf, bytes):
        return buf
    size = len(buf)
    try:
        copied = bytes(buf[:size])
    except (NotImplementedError, BufferError, TypeError, ValueError):
        copied = b""
    if len(copied) == size:
        return copied
    owner = getattr(buf, "obj", None)
    if owner is not None:
        try:
            return ctypes.string_at(ctypes.addressof(owner), size)
        except (TypeError, ValueError):
            pass
    if copied:
        return copied
    raise ValueError("could not copy the shared-memory view")


def _u8(buf: bytes, offset: int) -> int:
    return struct.unpack_from("<B", buf, offset)[0]


def _i32(buf: bytes, offset: int) -> int:
    return struct.unpack_from("<i", buf, offset)[0]


def _u32(buf: bytes, offset: int) -> int:
    return struct.unpack_from("<I", buf, offset)[0]


def _struct_at(buf: bytes | memoryview, offset: int, cls):
    size = ctypes.sizeof(cls)
    raw = buf if isinstance(buf, bytes) else _as_bytes(buf)
    if offset < 0 or offset + size > len(raw):
        raise ValueError("buffer is shorter than the struct")
    return cls.from_buffer_copy(raw[offset : offset + size])


def _speed(vx: float, vy: float, vz: float) -> float:
    return math.sqrt(vx * vx + vy * vy + vz * vz)


def _sector_number(scoring_sector: int) -> int:
    # rF2 scoring: 0 = sector 3, 1 = sector 1, 2 = sector 2.
    return {1: 1, 2: 2, 0: 3}.get(int(scoring_sector) & 0xFF, 0)


def _wheel_slip(wheels, car_speed: float) -> tuple[float, float]:
    speeds = []
    radii_ok = False
    for wheel in wheels:
        radius_cm = int(wheel.mStaticUndeflectedRadius)
        if radius_cm >= 20:
            radii_ok = True
            radius_m = radius_cm / 100.0
        else:
            radius_m = 0.33
        speeds.append(abs(float(wheel.mRotation)) * radius_m)
    if not speeds:
        return 0.0, 0.0
    if max(speeds) < 1.0 and car_speed > 5.0:
        # Wheels were not filled in. Do not invent a lockup.
        return 0.0, 0.0
    if not radii_ok and max(speeds) < 2.0:
        return 0.0, 0.0
    front = max(car_speed - speed for speed in speeds[:2])
    rear = max(speed - car_speed for speed in speeds[2:])
    return max(0.0, front), max(0.0, rear)


def _plausible(sample: Sample) -> bool:
    if not 0.0 <= sample.throttle <= 1.5:
        return False
    if not 0.0 <= sample.brake <= 1.5:
        return False
    if not -1.5 <= sample.steering <= 1.5:
        return False
    if not 0.0 <= sample.speed_mps < 160.0:
        return False
    if not 0.0 <= sample.rpm < 25000.0:
        return False
    if sample.track_length_m < 100 or sample.track_length_m > 100000:
        return False
    if sample.gear < -2 or sample.gear > 10:
        return False
    return True


def layout_smaller_message(actual: int, expected: int = LMU_SIZE) -> str:
    return (
        f"LMU_Data is open but the layout is smaller than expected "
        f"({actual} bytes, this coach needs {expected}). "
        "Update Le Mans Ultimate, or install one shared-memory plugin."
    )


def parse_lmu_buffer(buf: bytes | memoryview) -> LiveRead:
    raw = _as_bytes(buf)
    if len(raw) < LMU_SIZE:
        return LiveRead(False, LMU_NAME, layout_smaller_message(len(raw)), None, False)
    tel_off = LMUObjectOut.telemetry.offset
    active = _u8(raw, tel_off + LMUTelemetryData.activeVehicles.offset)
    index = _u8(raw, tel_off + LMUTelemetryData.playerVehicleIdx.offset)
    has_car = _u8(raw, tel_off + LMUTelemetryData.playerHasVehicle.offset)
    info = _struct_at(raw, LMUObjectOut.scoring.offset, LMUScoringInfo)
    generic_off = LMUObjectOut.generic.offset
    # gameVersion sits right after the event block.
    from .lmu_layout import LMUGeneric

    version = _i32(raw, generic_off + LMUGeneric.gameVersion.offset)
    in_realtime = bool(info.mInRealtime)
    detail = f"LMU_Data, game version {version}"
    num_vehicles = int(info.mNumVehicles)
    # Zero cars is "no player", not an invitation to scan all 104 slots.
    if num_vehicles <= 0 or not has_car or index >= 104:
        return LiveRead(True, LMU_NAME, detail + ". Waiting for a car.", None, in_realtime)
    veh_off = tel_off + LMUTelemetryData.telemInfo.offset + index * ctypes.sizeof(LMUVehicleTelemetry)
    vehicle = _struct_at(raw, veh_off, LMUVehicleTelemetry)
    scoring = _find_lmu_scoring(raw, int(vehicle.mID), num_vehicles, index)
    sample = _sample_from_parts(
        t=float(vehicle.mElapsedTime),
        dist=float(scoring.mLapDist) if scoring is not None else 0.0,
        length=float(info.mLapDist),
        vx=float(vehicle.mLocalVel.x),
        vy=float(vehicle.mLocalVel.y),
        vz=float(vehicle.mLocalVel.z),
        throttle=float(vehicle.mUnfilteredThrottle),
        brake=float(vehicle.mUnfilteredBrake),
        steer=float(vehicle.mUnfilteredSteering),
        gear=int(vehicle.mGear),
        rpm=float(vehicle.mEngineRPM),
        lap=int(vehicle.mLapNumber),
        sector=_sector_number(int(scoring.mSector) if scoring is not None else 0),
        in_pits=bool(scoring.mInPits) if scoring is not None else False,
        last_lap=float(scoring.mLastLapTime) if scoring is not None else 0.0,
        best_lap=float(scoring.mBestLapTime) if scoring is not None else 0.0,
        invalid=bool(vehicle.mLapInvalidated),
        count_lap=int(scoring.mCountLapFlag) if scoring is not None else 2,
        track=cstr(info.mTrackName) or cstr(vehicle.mTrackName),
        car=cstr(vehicle.mVehicleName),
        vehicle_class=cstr(scoring.mVehicleClass) if scoring is not None else "",
        x=float(vehicle.mPos.x),
        y=float(vehicle.mPos.y),
        z=float(vehicle.mPos.z),
        lateral=float(scoring.mPathLateral) if scoring is not None else 0.0,
        edge=float(scoring.mTrackEdge) if scoring is not None else 0.0,
        wheels=vehicle.mWheels,
        abs_active=bool(vehicle.mABSActive),
        pit_bit=bool(int(vehicle.mCurrentSector) & 0x80000000),
        yaw_rate=float(vehicle.mLocalRot.y),
        lat_g=float(vehicle.mLocalAccel.x) / 9.81,
        source=LMU_NAME,
        heading=_heading_of(vehicle),
    )
    if not in_realtime:
        return LiveRead(True, LMU_NAME, detail + ". In the menus.", None, False)
    if not _plausible(sample):
        return LiveRead(
            True,
            LMU_NAME,
            detail + ". The numbers look wrong, so this frame was skipped.",
            None,
            True,
        )
    if active == 0:
        return LiveRead(True, LMU_NAME, detail + ". No active cars.", None, in_realtime)
    return LiveRead(True, LMU_NAME, detail, sample, True)


def _find_lmu_scoring(buf, vehicle_id: int, num_vehicles: int, fallback_index: int):
    if num_vehicles <= 0:
        return None
    base = LMUObjectOut.scoring.offset
    # vehScoringInfo follows scoringInfo + the 12-byte stream size field.
    from .lmu_layout import LMUScoringData

    veh_base = base + LMUScoringData.vehScoringInfo.offset
    stride = ctypes.sizeof(LMUVehicleScoring)
    count = max(0, min(int(num_vehicles), 104))
    found = None
    for index in range(count):
        item = _struct_at(buf, veh_base + index * stride, LMUVehicleScoring)
        if int(item.mID) == vehicle_id:
            found = item
            break
    if found is None and 0 <= fallback_index < 104:
        found = _struct_at(buf, veh_base + fallback_index * stride, LMUVehicleScoring)
    return found


def parse_rf2_buffers(telemetry: bytes | memoryview, scoring: bytes | memoryview) -> LiveRead:
    telemetry = _as_bytes(telemetry)
    scoring = _as_bytes(scoring)
    if len(telemetry) < 16 or len(scoring) < 16:
        return LiveRead(False, "rF2 plugin", "Shared memory buffers are too small.", None, False)
    if len(telemetry) < RF2_TELEMETRY_SIZE or len(scoring) < RF2_SCORING_SIZE:
        return LiveRead(
            False,
            "rF2 plugin",
            "Shared memory was found but the plugin layout is smaller than this coach expects.",
            None,
            False,
        )
    tel_begin = _u32(telemetry, 0)
    tel_end = _u32(telemetry, 4)
    sc_begin = _u32(scoring, 0)
    sc_end = _u32(scoring, 4)
    if tel_begin != tel_end or sc_begin != sc_end:
        return LiveRead(True, "rF2 plugin", "Plugin is writing a frame. Skipped.", None, True)
    num_tel = _i32(telemetry, 12)
    info_off = RF2Scoring.mScoringInfo.offset
    from .rf2_layout import RF2ScoringInfo

    info = _struct_at(scoring, info_off, RF2ScoringInfo)
    if not info.mInRealtime:
        return LiveRead(True, "rF2 plugin", "Connected to the plugin. In the menus.", None, False)
    player = _find_rf2_player(scoring, int(info.mNumVehicles))
    if player is None:
        return LiveRead(True, "rF2 plugin", "Connected. Waiting for the player car.", None, True)
    vehicle = _find_rf2_vehicle(telemetry, int(player.mID), num_tel)
    if vehicle is None:
        return LiveRead(True, "rF2 plugin", "Scoring is live. Telemetry for your car is missing.", None, True)
    sample = _sample_from_parts(
        t=float(vehicle.mElapsedTime),
        dist=float(player.mLapDist),
        length=float(info.mLapDist),
        vx=float(vehicle.mLocalVel.x),
        vy=float(vehicle.mLocalVel.y),
        vz=float(vehicle.mLocalVel.z),
        throttle=float(vehicle.mUnfilteredThrottle),
        brake=float(vehicle.mUnfilteredBrake),
        steer=float(vehicle.mUnfilteredSteering),
        gear=int(vehicle.mGear),
        rpm=float(vehicle.mEngineRPM),
        lap=int(vehicle.mLapNumber),
        sector=_sector_number(int(player.mSector)),
        in_pits=bool(player.mInPits),
        last_lap=float(player.mLastLapTime),
        best_lap=float(player.mBestLapTime),
        invalid=False,
        count_lap=int(player.mCountLapFlag),
        track=cstr(info.mTrackName) or cstr(vehicle.mTrackName),
        car=cstr(vehicle.mVehicleName) or cstr(player.mVehicleName),
        x=float(vehicle.mPos.x),
        y=float(vehicle.mPos.y),
        z=float(vehicle.mPos.z),
        lateral=float(player.mPathLateral),
        edge=float(player.mTrackEdge),
        wheels=vehicle.mWheels,
        abs_active=False,
        pit_bit=bool(int(vehicle.mCurrentSector) & 0x80000000),
        source="rF2 plugin",
        heading=_heading_of(vehicle),
    )
    if not _plausible(sample):
        return LiveRead(True, "rF2 plugin", "Plugin frame skipped. The numbers look wrong.", None, True)
    # Re-check the version words so a torn copy is dropped.
    if _u32(telemetry, 0) != tel_begin:
        return LiveRead(True, "rF2 plugin", "Plugin is writing a frame. Skipped.", None, True)
    return LiveRead(True, "rF2 plugin", "Reading the shared-memory plugin.", sample, True)


def _find_rf2_player(scoring: bytes | memoryview, num_vehicles: int):
    base = RF2Scoring.mVehicles.offset
    stride = ctypes.sizeof(RF2VehicleScoring)
    count = max(0, min(num_vehicles or 1, 128))
    fallback = None
    for index in range(count):
        item = _struct_at(scoring, base + index * stride, RF2VehicleScoring)
        if fallback is None:
            fallback = item
        if item.mIsPlayer:
            return item
    if count == 1:
        return fallback
    return None


def _find_rf2_vehicle(telemetry: bytes | memoryview, vehicle_id: int, num_vehicles: int):
    base = RF2Telemetry.mVehicles.offset
    stride = ctypes.sizeof(RF2VehicleTelemetry)
    count = max(0, min(num_vehicles if num_vehicles > 0 else 1, 128))
    only = None
    for index in range(count):
        item = _struct_at(telemetry, base + index * stride, RF2VehicleTelemetry)
        only = item
        if int(item.mID) == vehicle_id:
            return item
    if count == 1:
        return only
    return None


def _sample_from_parts(**kwargs) -> Sample:
    speed = _speed(kwargs["vx"], kwargs["vy"], kwargs["vz"])
    front, rear = _wheel_slip(kwargs["wheels"], speed)
    in_pits = bool(kwargs["in_pits"] or kwargs["pit_bit"])
    return Sample(
        t=kwargs["t"],
        lap_dist_m=kwargs["dist"],
        track_length_m=kwargs["length"],
        speed_mps=speed,
        throttle=kwargs["throttle"],
        brake=kwargs["brake"],
        steering=kwargs["steer"],
        gear=kwargs["gear"],
        rpm=kwargs["rpm"],
        lap_number=kwargs["lap"],
        sector=kwargs["sector"],
        in_pits=in_pits,
        last_lap_time_s=kwargs["last_lap"],
        best_lap_time_s=kwargs["best_lap"],
        lap_invalid=kwargs["invalid"],
        count_lap=kwargs["count_lap"] if kwargs["count_lap"] in (0, 1, 2) else 2,
        track=kwargs["track"],
        car=kwargs["car"],
        x=kwargs["x"],
        y=kwargs["y"],
        z=kwargs["z"],
        lateral_m=kwargs["lateral"],
        track_edge_m=kwargs["edge"],
        front_slip=front,
        rear_slip=rear,
        yaw_rate=float(kwargs.get("yaw_rate", 0.0)),
        lat_g=float(kwargs.get("lat_g", 0.0)),
        abs_active=kwargs["abs_active"],
        source=kwargs["source"],
        vehicle_class=str(kwargs.get("vehicle_class") or ""),
        heading=kwargs.get("heading"),
    )


def _heading_of(vehicle) -> float | None:
    """mOri row 2 is local +Z, the forward axis. mLocalRot.y is only the yaw rate."""
    from .racing_line import heading_from_ori

    try:
        return heading_from_ori(vehicle.mOri)
    except (AttributeError, TypeError, ValueError):
        return None


class DistanceSmoother:
    """Hold scoring lap-distance and walk it forward with speed between updates."""

    def __init__(self) -> None:
        self.dist = None
        self.scoring_dist = None
        self.prev_t = None

    def apply(self, sample: Sample) -> Sample:
        if sample.track_length_m <= 100:
            return sample
        if self.dist is None or self.prev_t is None:
            self.dist = sample.lap_dist_m
            self.scoring_dist = sample.lap_dist_m
            self.prev_t = sample.t
            return sample
        dt = sample.t - self.prev_t
        scoring_moved = abs(sample.lap_dist_m - (self.scoring_dist or 0.0)) > 0.05
        if scoring_moved or dt <= 0 or dt > 0.5:
            self.dist = sample.lap_dist_m
        else:
            self.dist = (self.dist + sample.speed_mps * dt) % sample.track_length_m
        self.scoring_dist = sample.lap_dist_m
        self.prev_t = sample.t
        sample.lap_dist_m = self.dist
        return sample


def plugin_dll_warning(plugins_folder: str) -> str:
    if not plugins_folder:
        return ""
    folder = Path(plugins_folder)
    if not folder.is_dir():
        return ""
    matches = []
    try:
        names = [item.name for item in folder.iterdir() if item.suffix.lower() == ".dll"]
    except OSError:
        return ""
    for name in names:
        lowered = name.lower()
        if "sharedmemory" in lowered or lowered.startswith("lmu.") and "plugin" in lowered:
            matches.append(name)
    if len(matches) <= 1:
        return ""
    listed = ", ".join(sorted(matches))
    return (
        "More than one shared-memory plugin is in the Plugins folder "
        f"({listed}). Le Mans Ultimate only needs one. Extra copies from "
        "Moza Pit House and Crew Chief can fight. The built-in LMU_Data map "
        "needs no plugin DLL."
    )


_http_gate = threading.Lock()
_http_busy = False


def _http_get(url: str, timeout: float) -> bytes | None:
    """GET with a hard wait. A black-holed local port must not stall the coach loop."""
    global _http_busy
    with _http_gate:
        if _http_busy:
            return None
        _http_busy = True
    box: dict = {}

    def run() -> None:
        try:
            with urllib.request.urlopen(url, timeout=timeout) as response:
                box["status"] = getattr(response, "status", 200)
                box["body"] = response.read(200_000)
        except Exception as exc:
            box["error"] = exc
        finally:
            with _http_gate:
                global _http_busy
                _http_busy = False

    worker = threading.Thread(target=run, name="lmu-rest", daemon=True)
    worker.start()
    worker.join(timeout + 0.05)
    if worker.is_alive():
        return None
    if box.get("error") is not None or int(box.get("status", 500)) >= 500:
        return None
    body = box.get("body")
    return body if isinstance(body, bytes) else None


def rest_api_is_up(timeout: float = 0.12, budget: float = 0.28) -> bool:
    """Probe the local LMU REST port without stalling the poll thread."""
    started = time.monotonic()
    hosts = ("http://127.0.0.1:6397", "http://[::1]:6397")
    paths = ("/rest/watch/sessionInfo",)
    for host in hosts:
        for path in paths:
            remaining = budget - (time.monotonic() - started)
            if remaining <= 0.02:
                return False
            if _http_get(host + path, min(timeout, remaining)) is not None:
                return True
    return False


def fetch_standings(timeout: float = 0.4) -> list | None:
    """Player rows from the built-in REST API. None when the game is not publishing them."""
    for host in ("http://127.0.0.1:6397", "http://[::1]:6397"):
        body = _http_get(host + "/rest/watch/standings", timeout)
        if body is None:
            continue
        try:
            payload = json.loads(body.decode("utf-8", "replace"))
        except Exception:
            continue
        if isinstance(payload, list):
            return payload
    return None


def sample_from_standings(rows, previous: tuple[float, float] | None, now: float) -> Sample | None:
    """Speed and position from /rest/watch/standings when shared memory is closed.

    Speed is the change in lapDistance over the time since the previous sample.
    """
    if not isinstance(rows, list):
        return None
    player = next((row for row in rows if isinstance(row, dict) and row.get("player")), None)
    if player is None:
        return None
    try:
        lap = float(player.get("lapDistance") or 0.0)
    except (TypeError, ValueError):
        lap = 0.0
    prev_m, prev_t = previous if previous is not None else (lap, now)
    dt = now - prev_t
    delta = lap - prev_m
    speed = delta / dt if dt > 0 and delta >= 0 else 0.0
    pos = player.get("carPosition") if isinstance(player.get("carPosition"), dict) else {}
    try:
        lateral = float(player.get("pathLateral") or 0.0)
    except (TypeError, ValueError):
        lateral = 0.0
    try:
        laps = int(player.get("lapsCompleted") or 0)
    except (TypeError, ValueError):
        laps = 0
    return Sample(
        t=now,
        lap_dist_m=lap,
        track_length_m=0.0,
        speed_mps=speed,
        throttle=0.0,
        brake=0.0,
        steering=0.0,
        gear=0,
        rpm=0.0,
        lap_number=laps,
        sector=0,
        in_pits=bool(player.get("inGarageStall")),
        last_lap_time_s=0.0,
        best_lap_time_s=0.0,
        lap_invalid=False,
        track="Le Mans Ultimate",
        car=str(player.get("vehicleName") or "car"),
        x=float(pos.get("x") or 0.0),
        y=float(pos.get("z") or pos.get("y") or 0.0),
        lateral_m=lateral,
        source="rest",
    )


def probe_sync_objects() -> list[tuple[str, MapProbe]]:
    """Log the lock mapping and event. They are not required to read LMU_Data, and this never creates them."""
    if sys.platform != "win32":
        return []
    found: list[tuple[str, MapProbe]] = []
    lock = _probe_windows("LMU_SharedMemoryLockData", 8)
    if lock.mapping is not None:
        lock.mapping.close()
        lock.mapping = None
    found.append(("LMU_SharedMemoryLockData", lock))
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenEventW.argtypes = (ctypes.c_uint, ctypes.c_bool, ctypes.c_wchar_p)
    kernel32.OpenEventW.restype = ctypes.c_void_p
    kernel32.CloseHandle.argtypes = (ctypes.c_void_p,)
    kernel32.CloseHandle.restype = ctypes.c_bool
    kernel32.SetLastError.argtypes = (ctypes.c_ulong,)
    kernel32.SetLastError(0)
    handle = kernel32.OpenEventW(0x00100000, False, "LMU_SharedMemoryLockEvent")
    if handle:
        kernel32.CloseHandle(handle)
        found.append(("LMU_SharedMemoryLockEvent", MapProbe(None, 0, "ok", 0)))
    else:
        error = int(ctypes.get_last_error())
        state = "denied" if error == 5 else "missing"
        found.append(("LMU_SharedMemoryLockEvent", MapProbe(None, 0, state, error)))
    return found


class _Mapping:
    def __init__(self, data: memoryview, close) -> None:
        self.data = data
        self._close = close

    def close(self) -> None:
        self._close()


@dataclass
class MapProbe:
    """What open_named_mapping found. ``state`` is ok, missing, short, or denied."""

    mapping: _Mapping | None
    size: int
    state: str
    win_error: int = 0


_WIN_ERROR_NAMES = {
    0: "OK",
    2: "FILE_NOT_FOUND",
    5: "ACCESS_DENIED",
    6: "INVALID_HANDLE",
    161: "BAD_PATHNAME",
}


def windows_error_label(code: int) -> str:
    name = _WIN_ERROR_NAMES.get(int(code), "")
    return f"{int(code)} ({name})" if name else str(int(code))


def lmu_map_candidates() -> list[str]:
    """Bare name, then the Local and Global namespaces. Same object, different open path."""
    return [LMU_NAME, "Local\\" + LMU_NAME, "Global\\" + LMU_NAME]


def rf2_map_pairs() -> list[tuple[str, str]]:
    telemetry = TELEMETRY_NAME
    scoring = SCORING_NAME
    return [
        (telemetry, scoring),
        ("Local\\" + telemetry, "Local\\" + scoring),
        ("Global\\" + telemetry, "Global\\" + scoring),
    ]


def format_map_attempt(name: str, state: str, size: int, win_error: int) -> str:
    return f"{name}: {state}, {size} bytes, Windows error {windows_error_label(win_error)}"


def format_diagnostics(
    rest: bool,
    elevated: bool,
    attempts: list[tuple[str, str, int, int]],
    version: int | None,
    scoring_updates: int | None,
    telemetry_updates: int | None,
    scoring_changing: bool,
    telemetry_changing: bool,
    install_path: str,
    plugins: str,
) -> str:
    """Text for the diagnostics panel and coach.log."""
    lines = [
        f"REST API port 6397: {'yes' if rest else 'no'}",
        f"Elevated: {'yes' if elevated else 'no'}",
        f"LMU install: {install_path or 'not found'}",
        plugins,
    ]
    if version is None:
        lines.append("Update counters: no map open")
    else:
        scoring_word = "changing" if scoring_changing else "not changing"
        telemetry_word = "changing" if telemetry_changing else "not changing"
        lines.append(
            f"Update counters: version {version}, "
            f"scoring {scoring_updates} ({scoring_word}), "
            f"telemetry {telemetry_updates} ({telemetry_word})"
        )
    lines.append("Maps:")
    if not attempts:
        lines.append("  (not probed yet)")
    for name, state, size, win_error in attempts:
        lines.append("  " + format_map_attempt(name, state, size, win_error))
    if not any(state == "ok" for _name, state, _size, _error in attempts):
        lines.append(
            "LMU_Data is not open yet. Windows error 2 means the game has not created the map; "
            "it appears once the car is on track. REST port 6397 being closed, and an empty "
            "CustomPluginVariables.json, are normal and are not why the map is missing."
        )
    if any(error == 5 for _name, _state, _size, error in attempts):
        lines.append(
            "Windows error 5 (ACCESS_DENIED) means the coach and the game are not the same privilege. "
            "Do not run LMUVoiceCoach.exe as administrator unless the game is too."
        )
    return "\n".join(lines)


def probe_named_mapping(name: str, expected: int, *, wide: bool = True) -> MapProbe:
    """Open an existing mapping with OpenFileMapping and FILE_MAP_READ. Never creates one.

    TinyPedal opens LMU_Data through Python's mmap tagname, which is
    CreateFileMappingW and would create an empty map when the game has not
    published one. This reader only opens a map the game already created.

    A mapping that exists but is smaller than ``expected`` is reported as
    ``short`` instead of looking like the game is not running.
    """
    if sys.platform == "win32":
        return _probe_windows(name, expected, wide=wide)
    return _probe_posix(name, expected)


def open_named_mapping(name: str, min_size: int) -> _Mapping | None:
    probed = probe_named_mapping(name, min_size)
    if probed.state != "ok":
        return None
    return probed.mapping


def _probe_posix(name: str, expected: int) -> MapProbe:
    path = Path("/dev/shm") / name
    if not path.is_file():
        return MapProbe(None, 0, "missing")
    size = path.stat().st_size
    if size < expected:
        return MapProbe(None, size, "short")
    handle = open(path, "rb")
    import mmap

    view = mmap.mmap(handle.fileno(), expected, access=mmap.ACCESS_READ)

    def close() -> None:
        view.close()
        handle.close()

    return MapProbe(_Mapping(memoryview(view), close), size, "ok")


def _probe_windows(name: str, expected: int, *, wide: bool = True) -> MapProbe:
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenFileMappingW.argtypes = (ctypes.c_uint, ctypes.c_bool, ctypes.c_wchar_p)
    kernel32.OpenFileMappingW.restype = ctypes.c_void_p
    kernel32.MapViewOfFile.argtypes = (
        ctypes.c_void_p,
        ctypes.c_uint,
        ctypes.c_uint,
        ctypes.c_uint,
        ctypes.c_size_t,
    )
    kernel32.MapViewOfFile.restype = ctypes.c_void_p
    kernel32.UnmapViewOfFile.argtypes = (ctypes.c_void_p,)
    kernel32.UnmapViewOfFile.restype = ctypes.c_bool
    kernel32.CloseHandle.argtypes = (ctypes.c_void_p,)
    kernel32.CloseHandle.restype = ctypes.c_bool
    kernel32.VirtualQuery.argtypes = (ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t)
    kernel32.VirtualQuery.restype = ctypes.c_size_t
    FILE_MAP_READ = 0x0004
    kernel32.SetLastError.argtypes = (ctypes.c_ulong,)
    kernel32.SetLastError(0)
    if wide:
        handle = kernel32.OpenFileMappingW(FILE_MAP_READ, False, name)
    else:
        kernel32.OpenFileMappingA.argtypes = (ctypes.c_uint, ctypes.c_bool, ctypes.c_char_p)
        kernel32.OpenFileMappingA.restype = ctypes.c_void_p
        handle = kernel32.OpenFileMappingA(FILE_MAP_READ, False, name.encode("ascii", "ignore"))
    if not handle:
        error = int(ctypes.get_last_error())
        state = "denied" if error == 5 else "missing"
        return MapProbe(None, 0, state, error)
    kernel32.SetLastError(0)
    address = kernel32.MapViewOfFile(handle, FILE_MAP_READ, 0, 0, expected)
    if address:
        array = (ctypes.c_ubyte * expected).from_address(address)
        size = _mapped_region_size(kernel32, address) or expected

        def close() -> None:
            kernel32.UnmapViewOfFile(address)
            kernel32.CloseHandle(handle)

        return MapProbe(_Mapping(memoryview(array), close), size, "ok", 0)
    view_error = int(ctypes.get_last_error())
    # The requested view did not fit. Map the whole object and measure it.
    address = kernel32.MapViewOfFile(handle, FILE_MAP_READ, 0, 0, 0)
    if not address:
        kernel32.CloseHandle(handle)
        return MapProbe(None, 0, "missing", view_error)
    size = _mapped_region_size(kernel32, address)
    if size < expected:
        kernel32.UnmapViewOfFile(address)
        kernel32.CloseHandle(handle)
        return MapProbe(None, size, "short", 0)
    view_size = expected
    array = (ctypes.c_ubyte * view_size).from_address(address)

    def close_full() -> None:
        kernel32.UnmapViewOfFile(address)
        kernel32.CloseHandle(handle)

    return MapProbe(_Mapping(memoryview(array), close_full), size, "ok", 0)


def _mapped_region_size(kernel32, address) -> int:
    """RegionSize from VirtualQuery. x64 MEMORY_BASIC_INFORMATION."""

    class MEMORY_BASIC_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("BaseAddress", ctypes.c_uint64),
            ("AllocationBase", ctypes.c_uint64),
            ("AllocationProtect", ctypes.c_uint32),
            ("PartitionId", ctypes.c_uint16),
            ("_pad", ctypes.c_uint16),
            ("RegionSize", ctypes.c_uint64),
            ("State", ctypes.c_uint32),
            ("Protect", ctypes.c_uint32),
            ("Type", ctypes.c_uint32),
        ]

    info = MEMORY_BASIC_INFORMATION()
    got = kernel32.VirtualQuery(address, ctypes.byref(info), ctypes.sizeof(info))
    if not got:
        return 0
    return int(info.RegionSize)


class LiveSource:
    """Prefer the built-in LMU_Data map, then the rF2 plugin maps."""

    def __init__(self) -> None:
        self._lmu = None
        self._tel = None
        self._score = None
        self._kind = ""
        self._next_probe = 0.0
        self._next_survey = 0.0
        self._rest_checked = 0.0
        self._rest_up = False
        self._plugin_note = ""
        self.smoother = DistanceSmoother()
        self._bad_frames = 0
        self._short_detail = ""
        self._attempts: list[tuple[str, str, int, int]] = []
        self._version: int | None = None
        self._scoring_updates: int | None = None
        self._telemetry_updates: int | None = None
        self._scoring_changing = False
        self._telemetry_changing = False
        self._install_path = ""
        self._plugins = "CustomPluginVariables.json: not checked yet"
        self._install_checked = 0.0
        self._log_lines: list[str] = []
        self._last_attempt_text = ""
        self._last_attempt_logged = 0.0
        self._next_rest_sample = 0.0
        self._rest_rows: list | None = None
        self._rest_prev: tuple[float, float] | None = None
        self._rest_cached: Sample | None = None
        self._parse_error_at = 0.0
        self._parse_error_text = ""

    def close(self) -> None:
        for mapping in (self._lmu, self._tel, self._score):
            if mapping is not None:
                mapping.close()
        self._lmu = self._tel = self._score = None
        self._kind = ""

    def poll(self, stop=None) -> LiveRead:
        if stop is not None and stop.is_set():
            return LiveRead(False, "", "Stopped.", None, False)
        now = time.monotonic()
        if self._kind in ("", "short") and now >= self._next_probe:
            self._try_connect()
            self._next_probe = now + 2.0
        elif self._kind not in ("", "short") and now >= self._next_survey:
            self._refresh_survey()
            self._next_survey = now + 2.0
        if self._kind == "lmu" and self._lmu is not None:
            self._note_counters(self._lmu.data)
        if self._kind == "short":
            result = LiveRead(False, LMU_NAME, self._short_detail, None, False)
        elif self._kind == "lmu" and self._lmu is not None:
            result = self._parse_guard(lambda: parse_lmu_buffer(self._lmu.data), LMU_NAME)
        elif self._kind == "rf2" and self._tel is not None and self._score is not None:
            result = self._parse_guard(
                lambda: parse_rf2_buffers(self._tel.data, self._score.data),
                "rF2 plugin",
            )
        else:
            result = self._disconnected(now, stop)
        if result.sample is None and result.connected and "wrong" in result.detail:
            self._bad_frames += 1
            if self._bad_frames >= 8:
                result.detail = (
                    "Shared memory is open but the layout does not match. "
                    "A game update may have changed it."
                )
        else:
            self._bad_frames = 0
        if result.sample is not None:
            result.sample = self.smoother.apply(result.sample)
        if self._plugin_note and result.connected:
            result.detail = result.detail + " " + self._plugin_note
        return result

    def _parse_guard(self, read, source: str) -> LiveRead:
        """A bad frame is logged at most twice a minute. The mapping stays open."""
        try:
            return read()
        except Exception:
            tb = traceback.format_exc()
            now = time.monotonic()
            if tb != self._parse_error_text or now - self._parse_error_at >= 30.0:
                self._parse_error_text = tb
                self._parse_error_at = now
                self._log_lines.append(f"parse failed ({source}):\n{tb}")
            return LiveRead(True, source, f"{source} is open but this frame could not be read. Retrying.", None, False)

    def consume_log_lines(self) -> list[str]:
        lines = self._log_lines
        self._log_lines = []
        return lines

    def _queue_attempt_log(self) -> None:
        now = time.monotonic()
        if now - self._rest_checked > 3.0:
            self._rest_checked = now
            self._rest_up = rest_api_is_up()
        text = " | ".join(format_map_attempt(name, state, size, error) for name, state, size, error in self._attempts)
        if text == self._last_attempt_text and now - self._last_attempt_logged < 30.0:
            return
        self._last_attempt_text = text
        self._last_attempt_logged = now
        rest = "yes" if self._rest_up else "no"
        elevated = "yes" if process_is_elevated() else "no"
        self._log_lines.append(f"map attempt: {text}; REST 6397={rest}; elevated={elevated}")

    def _record(self, name: str, probe: MapProbe) -> None:
        self._attempts.append((name, probe.state, probe.size, probe.win_error))

    def _survey(self) -> list[tuple[str, MapProbe]]:
        found: list[tuple[str, MapProbe]] = []
        self._attempts = []
        for name in lmu_map_candidates():
            probe = probe_named_mapping(name, LMU_SIZE)
            self._record(name, probe)
            if probe.state != "ok" and sys.platform == "win32":
                ansi = _probe_windows(name, LMU_SIZE, wide=False)
                self._record(f"{name} (OpenFileMappingA)", ansi)
                if ansi.state == "ok":
                    probe = ansi
            found.append((name, probe))
        for telemetry_name, scoring_name in rf2_map_pairs():
            telemetry = probe_named_mapping(telemetry_name, RF2_TELEMETRY_SIZE)
            scoring = probe_named_mapping(scoring_name, RF2_SCORING_SIZE)
            self._record(telemetry_name, telemetry)
            self._record(scoring_name, scoring)
            found.append((telemetry_name, telemetry))
            found.append((scoring_name, scoring))
        for name, probe in probe_sync_objects():
            self._record(name, probe)
        self._queue_attempt_log()
        return found

    def _close_probes(self, found: list[tuple[str, MapProbe]], keep: set[int]) -> None:
        for index, (_name, probe) in enumerate(found):
            if index in keep or probe.mapping is None:
                continue
            probe.mapping.close()
            probe.mapping = None

    def _try_connect(self) -> None:
        self.close()
        self._short_detail = ""
        found = self._survey()
        lmu = [(index, probe) for index, (name, probe) in enumerate(found) if name.endswith("LMU_Data")]
        opened = next((item for item in lmu if item[1].state == "ok" and item[1].mapping is not None), None)
        if opened is not None:
            index, probe = opened
            self._lmu = probe.mapping
            self._kind = "lmu"
            self._note_plugins(probe.mapping.data)
            self._note_counters(probe.mapping.data)
            self._close_probes(found, {index})
            return
        short = next((probe for _index, probe in lmu if probe.state == "short"), None)
        if short is not None:
            self._kind = "short"
            self._short_detail = layout_smaller_message(short.size)
            self._close_probes(found, set())
            return
        pairs = rf2_map_pairs()
        # The survey stored telemetry then scoring for each pair, after the LMU names.
        offset = len(lmu_map_candidates())
        for pair_index, (_telemetry_name, _scoring_name) in enumerate(pairs):
            telemetry_index = offset + pair_index * 2
            scoring_index = telemetry_index + 1
            telemetry = found[telemetry_index][1]
            scoring = found[scoring_index][1]
            if (
                telemetry.state == "ok"
                and scoring.state == "ok"
                and telemetry.mapping is not None
                and scoring.mapping is not None
            ):
                self._tel = telemetry.mapping
                self._score = scoring.mapping
                self._kind = "rf2"
                self._close_probes(found, {telemetry_index, scoring_index})
                return
            if telemetry.state == "short" or scoring.state == "short":
                self._kind = "short"
                actual = telemetry.size if telemetry.state == "short" else scoring.size
                self._short_detail = (
                    "The shared-memory plugin is open but the layout is smaller than expected "
                    f"({actual} bytes). Update the plugin, or remove extra copies and use LMU_Data."
                )
                self._close_probes(found, set())
                return
        self._close_probes(found, set())

    def _refresh_survey(self) -> None:
        found = self._survey()
        self._close_probes(found, set())

    def _note_counters(self, buf) -> None:
        version, scoring, telemetry = read_lmu_counters(buf)
        self._scoring_changing = self._scoring_updates is not None and scoring != self._scoring_updates
        self._telemetry_changing = self._telemetry_updates is not None and telemetry != self._telemetry_updates
        self._version = version
        self._scoring_updates = scoring
        self._telemetry_updates = telemetry

    def diagnostic_text(self) -> str:
        now = time.monotonic()
        if now - self._install_checked > 30.0:
            self._install_checked = now
            self._refresh_install()
        return format_diagnostics(
            rest=self._rest_up,
            elevated=process_is_elevated(),
            attempts=list(self._attempts),
            version=self._version,
            scoring_updates=self._scoring_updates,
            telemetry_updates=self._telemetry_updates,
            scoring_changing=self._scoring_changing,
            telemetry_changing=self._telemetry_changing,
            install_path=self._install_path,
            plugins=self._plugins,
        )

    def _refresh_install(self) -> None:
        from .install_info import describe_plugin_file, find_lmu_install, plugin_variables_path

        install = find_lmu_install()
        if install is None:
            self._install_path = ""
            self._plugins = describe_plugin_file(None)
            return
        self._install_path = str(install)
        self._plugins = describe_plugin_file(plugin_variables_path(install))

    def _note_plugins(self, buf) -> None:
        from .lmu_layout import LMUPathData

        try:
            paths = _struct_at(buf, LMUObjectOut.paths.offset, LMUPathData)
        except ValueError:
            return
        self._plugin_note = plugin_dll_warning(cstr(paths.pluginsFolder))

    def _disconnected(self, now: float, stop=None) -> LiveRead:
        if stop is not None and stop.is_set():
            return LiveRead(False, "", "Stopped.", None, False)
        if now - self._rest_checked > 3.0:
            self._rest_checked = now
            self._rest_up = rest_api_is_up()
        if self._rest_up:
            sample = self._sample_from_rest(now)
            if sample is not None:
                return LiveRead(
                    True,
                    "REST",
                    "Shared memory is closed. Speed and position are coming from the game REST API.",
                    sample,
                    False,
                )
            detail = (
                "LMU_Data is not open yet. Port 6397 answered, and the driving map still appears on track. "
                "An empty CustomPluginVariables.json is normal."
            )
        else:
            detail = (
                "Waiting for LMU_Data. The map is created when the car is on track "
                "(Windows error 2 until then). REST 6397 being off and an empty plugin file are normal."
            )
        if any(error == 5 for _name, _state, _size, error in self._attempts):
            detail += " Windows error 5 (ACCESS_DENIED): do not run the coach as administrator unless the game is too."
        return LiveRead(False, "", detail, None, False)

    def _sample_from_rest(self, now: float) -> Sample | None:
        if now >= self._next_rest_sample:
            self._next_rest_sample = now + 0.5
            self._rest_rows = fetch_standings()
        sample = sample_from_standings(self._rest_rows, self._rest_prev, now)
        if sample is None:
            self._rest_cached = None
            return None
        self._rest_prev = (sample.lap_dist_m, now)
        self._rest_cached = sample
        return sample


def process_is_elevated() -> bool:
    if sys.platform != "win32":
        return False
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def read_lmu_counters(buf: bytes | memoryview) -> tuple[int, int, int]:
    """Game version plus the scoring and telemetry update counters from LMU_Data."""
    from .lmu_layout import LMUEvent, LMUGeneric

    raw = _as_bytes(buf)
    base = LMUObjectOut.generic.offset
    version = _i32(raw, base + LMUGeneric.gameVersion.offset)
    events = base + LMUGeneric.events.offset
    scoring = _u32(raw, events + LMUEvent.SME_UPDATE_SCORING.offset)
    telemetry = _u32(raw, events + LMUEvent.SME_UPDATE_TELEMETRY.offset)
    return version, scoring, telemetry


def driving_lmu_bytes() -> bytes:
    """A full-size LMU_Data image with one car moving at 36 m/s. Used by tests."""
    data = LMUObjectOut()
    data.generic.gameVersion = 1300
    data.telemetry.activeVehicles = 1
    data.telemetry.playerHasVehicle = True
    data.telemetry.playerVehicleIdx = 0
    vehicle = data.telemetry.telemInfo[0]
    vehicle.mID = 7
    vehicle.mElapsedTime = 12.0
    vehicle.mLapNumber = 1
    vehicle.mVehicleName = b"Oreca 07"
    vehicle.mTrackName = b"Spa"
    vehicle.mLocalVel.z = 36.0
    vehicle.mGear = 4
    vehicle.mEngineRPM = 7000
    vehicle.mUnfilteredThrottle = 0.5
    info = data.scoring.scoringInfo
    info.mTrackName = b"Spa"
    info.mLapDist = 7004.0
    info.mNumVehicles = 1
    info.mInRealtime = True
    scoring = data.scoring.vehScoringInfo[0]
    scoring.mID = 7
    scoring.mLapDist = 400.0
    scoring.mIsPlayer = True
    scoring.mCountLapFlag = 2
    return ctypes.string_at(ctypes.addressof(data), ctypes.sizeof(data))
