"""Read a driving sample from LMU_Data or the rF2 shared-memory plugin.

The hot path copies one car, not the whole map. On Windows the maps are
opened with OpenFileMapping so a missing game does not create an empty
mapping. Parsing itself is pure and is what the tests exercise.
"""

from __future__ import annotations

import ctypes
import math
import os
import sys
import time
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


def _struct_at(buf: bytes | memoryview, offset: int, cls):
    size = ctypes.sizeof(cls)
    chunk = bytes(buf[offset : offset + size])
    if len(chunk) < size:
        raise ValueError("buffer is shorter than the struct")
    return cls.from_buffer_copy(chunk)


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


def parse_lmu_buffer(buf: bytes | memoryview) -> LiveRead:
    if len(buf) < LMU_SIZE:
        return LiveRead(
            False,
            LMU_NAME,
            "Shared memory was found but the layout is smaller than this coach expects. "
            "Update Le Mans Ultimate, or install one shared-memory plugin.",
            None,
            False,
        )
    tel_off = LMUObjectOut.telemetry.offset
    active = buf[tel_off + LMUTelemetryData.activeVehicles.offset]
    index = buf[tel_off + LMUTelemetryData.playerVehicleIdx.offset]
    has_car = buf[tel_off + LMUTelemetryData.playerHasVehicle.offset]
    info = _struct_at(buf, LMUObjectOut.scoring.offset, LMUScoringInfo)
    generic_off = LMUObjectOut.generic.offset
    # gameVersion sits right after the event block. Read it as a little-endian int
    # without copying the whole generic struct.
    from .lmu_layout import LMUGeneric

    version = int.from_bytes(bytes(buf[generic_off + LMUGeneric.gameVersion.offset :][:4]), "little", signed=True)
    in_realtime = bool(info.mInRealtime)
    detail = f"LMU_Data, game version {version}"
    if not has_car or index >= 104:
        return LiveRead(True, LMU_NAME, detail + ". Waiting for a car.", None, in_realtime)
    veh_off = tel_off + LMUTelemetryData.telemInfo.offset + index * ctypes.sizeof(LMUVehicleTelemetry)
    vehicle = _struct_at(buf, veh_off, LMUVehicleTelemetry)
    scoring = _find_lmu_scoring(buf, int(vehicle.mID), int(info.mNumVehicles), index)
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
        x=float(vehicle.mPos.x),
        y=float(vehicle.mPos.y),
        z=float(vehicle.mPos.z),
        lateral=float(scoring.mPathLateral) if scoring is not None else 0.0,
        edge=float(scoring.mTrackEdge) if scoring is not None else 0.0,
        wheels=vehicle.mWheels,
        abs_active=bool(vehicle.mABSActive),
        pit_bit=bool(int(vehicle.mCurrentSector) & 0x80000000),
        source=LMU_NAME,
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
    base = LMUObjectOut.scoring.offset
    # vehScoringInfo follows scoringInfo + the 12-byte stream size field.
    from .lmu_layout import LMUScoringData

    veh_base = base + LMUScoringData.vehScoringInfo.offset
    stride = ctypes.sizeof(LMUVehicleScoring)
    count = max(0, min(int(num_vehicles) if num_vehicles else 104, 104))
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
    tel_begin = int.from_bytes(bytes(telemetry[0:4]), "little")
    tel_end = int.from_bytes(bytes(telemetry[4:8]), "little")
    sc_begin = int.from_bytes(bytes(scoring[0:4]), "little")
    sc_end = int.from_bytes(bytes(scoring[4:8]), "little")
    if tel_begin != tel_end or sc_begin != sc_end:
        return LiveRead(True, "rF2 plugin", "Plugin is writing a frame. Skipped.", None, True)
    num_tel = int.from_bytes(bytes(telemetry[12:16]), "little", signed=True)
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
    )
    if not _plausible(sample):
        return LiveRead(True, "rF2 plugin", "Plugin frame skipped. The numbers look wrong.", None, True)
    # Re-check the version words so a torn copy is dropped.
    if int.from_bytes(bytes(telemetry[0:4]), "little") != tel_begin:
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
        abs_active=kwargs["abs_active"],
        source=kwargs["source"],
    )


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


def rest_api_is_up(timeout: float = 0.4) -> bool:
    hosts = ("http://127.0.0.1:6397", "http://[::1]:6397")
    paths = ("/rest/watch/sessionInfo", "/rest/sessions", "/swagger/index.html")
    for host in hosts:
        for path in paths:
            try:
                with urllib.request.urlopen(host + path, timeout=timeout) as response:
                    if getattr(response, "status", 200) < 500:
                        return True
            except Exception:
                continue
    return False


class _Mapping:
    def __init__(self, data: memoryview, close) -> None:
        self.data = data
        self._close = close

    def close(self) -> None:
        self._close()


def open_named_mapping(name: str, min_size: int) -> _Mapping | None:
    """Open an existing mapping. Never creates one."""
    if sys.platform == "win32":
        return _open_windows(name, min_size)
    return _open_posix(name, min_size)


def _open_posix(name: str, min_size: int) -> _Mapping | None:
    path = Path("/dev/shm") / name
    if not path.is_file() or path.stat().st_size < min_size:
        return None
    handle = open(path, "rb")
    import mmap

    view = mmap.mmap(handle.fileno(), min_size, access=mmap.ACCESS_READ)

    def close() -> None:
        view.close()
        handle.close()

    return _Mapping(memoryview(view), close)


def _open_windows(name: str, min_size: int) -> _Mapping | None:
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
    FILE_MAP_READ = 0x0004
    handle = kernel32.OpenFileMappingW(FILE_MAP_READ, False, name)
    if not handle:
        return None
    address = kernel32.MapViewOfFile(handle, FILE_MAP_READ, 0, 0, min_size)
    if not address:
        kernel32.CloseHandle(handle)
        return None
    array = (ctypes.c_ubyte * min_size).from_address(address)

    def close() -> None:
        kernel32.UnmapViewOfFile(address)
        kernel32.CloseHandle(handle)

    return _Mapping(memoryview(array), close)


class LiveSource:
    """Prefer the built-in LMU_Data map, then the rF2 plugin maps."""

    def __init__(self) -> None:
        self._lmu = None
        self._tel = None
        self._score = None
        self._kind = ""
        self._next_probe = 0.0
        self._rest_checked = 0.0
        self._rest_up = False
        self._plugin_note = ""
        self.smoother = DistanceSmoother()
        self._bad_frames = 0

    def close(self) -> None:
        for mapping in (self._lmu, self._tel, self._score):
            if mapping is not None:
                mapping.close()
        self._lmu = self._tel = self._score = None
        self._kind = ""

    def poll(self) -> LiveRead:
        now = time.monotonic()
        if self._kind == "" and now >= self._next_probe:
            self._try_connect()
            self._next_probe = now + 1.0
        if self._kind == "lmu" and self._lmu is not None:
            result = parse_lmu_buffer(self._lmu.data)
        elif self._kind == "rf2" and self._tel is not None and self._score is not None:
            result = parse_rf2_buffers(self._tel.data, self._score.data)
        else:
            result = self._disconnected(now)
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

    def _try_connect(self) -> None:
        self.close()
        lmu = open_named_mapping(LMU_NAME, LMU_SIZE)
        if lmu is not None:
            self._lmu = lmu
            self._kind = "lmu"
            self._note_plugins(lmu.data)
            return
        tel = open_named_mapping(TELEMETRY_NAME, RF2_TELEMETRY_SIZE)
        score = open_named_mapping(SCORING_NAME, RF2_SCORING_SIZE)
        if tel is not None and score is not None:
            self._tel = tel
            self._score = score
            self._kind = "rf2"
            return
        if tel is not None:
            tel.close()
        if score is not None:
            score.close()

    def _note_plugins(self, buf) -> None:
        from .lmu_layout import LMUPathData

        try:
            paths = _struct_at(buf, LMUObjectOut.paths.offset, LMUPathData)
        except ValueError:
            return
        self._plugin_note = plugin_dll_warning(cstr(paths.pluginsFolder))

    def _disconnected(self, now: float) -> LiveRead:
        if now - self._rest_checked > 3.0:
            self._rest_checked = now
            self._rest_up = rest_api_is_up()
        if self._rest_up:
            detail = (
                FAILED_TO_INIT
                + " The game looks like it is running (local port 6397 answers) "
                "but the driving data is not published yet."
            )
        else:
            detail = FAILED_TO_INIT
        return LiveRead(False, "", detail, None, False)
