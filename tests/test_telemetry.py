import ctypes
import ctypes.wintypes
import mmap
import os
import sys
import tempfile
from pathlib import Path

from lmu_voice_coach.lmu_layout import LMUObjectOut, LMUVehicleTelemetry
from lmu_voice_coach.rf2_layout import RF2Scoring, RF2Telemetry
from lmu_voice_coach.telemetry import (
    LMU_SIZE,
    driving_lmu_bytes,
    parse_lmu_buffer,
    parse_rf2_buffers,
)


def _blob(struct) -> bytes:
    return ctypes.string_at(ctypes.addressof(struct), ctypes.sizeof(struct))


def test_parse_lmu_buffer_reads_a_memoryview_of_the_real_map_size():
    """ctypes arrays export format '<B', which memoryview cannot index."""
    payload = driving_lmu_bytes()
    assert len(payload) == 324820
    array = (ctypes.c_ubyte * LMU_SIZE).from_buffer_copy(payload)
    view = memoryview(array)
    assert "<B" in view.format or view.format == "B"
    result = parse_lmu_buffer(view)
    assert result.sample is not None
    assert result.sample.speed_mps > 0

    fd, path = tempfile.mkstemp()
    try:
        os.write(fd, payload)
        os.close(fd)
        fd = -1
        with open(path, "r+b") as handle:
            mapped = mmap.mmap(handle.fileno(), LMU_SIZE)
            try:
                mapped_view = memoryview(mapped)
                parsed = parse_lmu_buffer(mapped_view)
                assert parsed.sample is not None
                assert parsed.sample.speed_mps == result.sample.speed_mps
                del mapped_view
            finally:
                mapped.close()
    finally:
        if fd >= 0:
            os.close(fd)
        os.unlink(path)


def test_named_lmu_data_mapping_parses_on_windows():
    if sys.platform != "win32":
        return
    payload = driving_lmu_bytes()
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateFileMappingW.argtypes = (
        ctypes.wintypes.HANDLE,
        ctypes.c_void_p,
        ctypes.c_uint,
        ctypes.c_uint,
        ctypes.c_uint,
        ctypes.c_wchar_p,
    )
    kernel32.CreateFileMappingW.restype = ctypes.c_void_p
    kernel32.MapViewOfFile.argtypes = (
        ctypes.c_void_p,
        ctypes.c_uint,
        ctypes.c_uint,
        ctypes.c_uint,
        ctypes.c_size_t,
    )
    kernel32.MapViewOfFile.restype = ctypes.c_void_p
    kernel32.UnmapViewOfFile.argtypes = (ctypes.c_void_p,)
    kernel32.CloseHandle.argtypes = (ctypes.c_void_p,)
    handle = kernel32.CreateFileMappingW(
        ctypes.wintypes.HANDLE(-1),
        None,
        0x04,
        0,
        LMU_SIZE,
        "LMU_Data",
    )
    assert handle, ctypes.get_last_error()
    view = kernel32.MapViewOfFile(handle, 0x0002, 0, 0, LMU_SIZE)
    assert view, ctypes.get_last_error()
    try:
        ctypes.memmove(view, payload, LMU_SIZE)
        from lmu_voice_coach.telemetry import LiveSource

        source = LiveSource()
        try:
            read = source.poll()
        finally:
            source.close()
        assert read.sample is not None
        assert read.sample.speed_mps > 0
    finally:
        kernel32.UnmapViewOfFile(view)
        kernel32.CloseHandle(handle)


def test_lmu_class_comes_from_scoring_and_lmgt3_is_not_lmp2():
    from lmu_voice_coach.hud import CLASS_G, class_from_telemetry

    data = LMUObjectOut()
    data.generic.gameVersion = 1300
    data.telemetry.activeVehicles = 1
    data.telemetry.playerHasVehicle = True
    data.telemetry.playerVehicleIdx = 0
    vehicle = data.telemetry.telemInfo[0]
    vehicle.mID = 23
    vehicle.mElapsedTime = 12.0
    vehicle.mLapNumber = 1
    vehicle.mVehicleName = b"United Autosports 2025 #23:ELMS"
    vehicle.mTrackName = b"Algarve International Circuit"
    vehicle.mLocalVel.z = 40.0
    vehicle.mGear = 4
    vehicle.mEngineRPM = 7000
    info = data.scoring.scoringInfo
    info.mTrackName = b"Algarve International Circuit"
    info.mLapDist = 4635.0
    info.mNumVehicles = 1
    info.mInRealtime = True
    info.mGamePhase = 5
    scoring = data.scoring.vehScoringInfo[0]
    scoring.mID = 23
    scoring.mLapDist = 200.0
    scoring.mIsPlayer = True
    scoring.mVehicleClass = b"LMGT3"
    scoring.mCountLapFlag = 2
    result = parse_lmu_buffer(_blob(data))
    sample = result.sample
    assert sample is not None
    assert sample.vehicle_class == "LMGT3"
    assert sample.car.startswith("United Autosports")
    label, budget = class_from_telemetry(sample.vehicle_class, sample.car)
    assert label == "LMGT3"
    assert budget == "gt3"
    assert CLASS_G[budget] == CLASS_G["gt3"]
    # No class in the shared memory: the name is the fallback, and this name is GT3.
    empty_label, empty_budget = class_from_telemetry("", sample.car)
    assert empty_label == "GT3"
    assert empty_budget == "gt3"
    assert class_from_telemetry("", "Oreca 07") == ("LMP2", "lmp2")
    assert class_from_telemetry("Hypercar", "anything")[1] == "hypercar"


def test_lmu_layout_size_matches_the_published_mapping():
    # S397 SharedMemoryInterface, pack 4, as checked by community readers
    # (KoDriver / ApexTrace): 324820 bytes, scoring at 1632, telemetry at 128464.
    assert ctypes.sizeof(LMUObjectOut) == 324820
    assert LMU_SIZE == 324820
    assert ctypes.sizeof(LMUVehicleTelemetry) == 1888
    assert LMUObjectOut.scoring.offset == 1632
    assert LMUObjectOut.telemetry.offset == 128464


def test_parse_lmu_player_car_including_line_and_slip():
    data = LMUObjectOut()
    data.generic.gameVersion = 1300
    data.telemetry.activeVehicles = 4
    data.telemetry.playerHasVehicle = True
    data.telemetry.playerVehicleIdx = 2
    vehicle = data.telemetry.telemInfo[2]
    vehicle.mID = 7
    vehicle.mElapsedTime = 42.5
    vehicle.mLapNumber = 3
    vehicle.mVehicleName = b"Oreca 07"
    vehicle.mTrackName = b"Spa"
    vehicle.mPos.x = 120.0
    vehicle.mPos.y = 1.5
    vehicle.mPos.z = -40.0
    vehicle.mLocalVel.z = 36.0
    vehicle.mGear = 4
    vehicle.mEngineRPM = 7600
    vehicle.mUnfilteredThrottle = 0.25
    vehicle.mUnfilteredBrake = 0.8
    vehicle.mUnfilteredSteering = -0.3
    vehicle.mCurrentSector = 1
    vehicle.mLapInvalidated = False
    vehicle.mABSActive = True
    for wheel in vehicle.mWheels:
        wheel.mStaticUndeflectedRadius = 33
        wheel.mRotation = 110.0
    vehicle.mWheels[0].mRotation = 8.0
    vehicle.mWheels[1].mRotation = 8.0

    info = data.scoring.scoringInfo
    info.mTrackName = b"Spa"
    info.mLapDist = 7004.0
    info.mNumVehicles = 4
    info.mInRealtime = True
    info.mGamePhase = 5
    scoring = data.scoring.vehScoringInfo[1]
    scoring.mID = 7
    scoring.mLapDist = 1500.0
    scoring.mPathLateral = -4.25
    scoring.mTrackEdge = 9.0
    scoring.mLastLapTime = 112.3
    scoring.mBestLapTime = 110.0
    scoring.mIsPlayer = True
    scoring.mInPits = False
    scoring.mCountLapFlag = 2
    scoring.mSector = 1
    scoring.mPlace = 3

    result = parse_lmu_buffer(_blob(data))
    assert result.connected
    assert result.in_realtime
    sample = result.sample
    assert sample is not None
    assert sample.track == "Spa"
    assert sample.car == "Oreca 07"
    assert sample.speed_mps == 36.0
    assert sample.brake == 0.8
    assert sample.throttle == 0.25
    assert sample.steering == -0.3
    assert sample.gear == 4
    assert sample.rpm == 7600
    assert sample.lap_number == 3
    assert sample.lap_dist_m == 1500.0
    assert sample.track_length_m == 7004.0
    assert sample.lateral_m == -4.25
    assert sample.track_edge_m == 9.0
    assert sample.x == 120.0
    assert sample.z == -40.0
    assert sample.sector == 1
    assert sample.last_lap_time_s == 112.3
    assert sample.abs_active
    assert sample.front_slip > 5
    assert not sample.in_pits
    assert "1300" in result.detail


def test_zero_vehicle_count_does_not_use_a_later_slot():
    data = LMUObjectOut()
    data.generic.gameVersion = 1300
    data.telemetry.activeVehicles = 0
    data.telemetry.playerHasVehicle = True
    data.telemetry.playerVehicleIdx = 0
    vehicle = data.telemetry.telemInfo[0]
    vehicle.mID = 7
    vehicle.mElapsedTime = 10
    vehicle.mLocalVel.z = 30
    vehicle.mGear = 3
    vehicle.mEngineRPM = 7000
    vehicle.mVehicleName = b"Oreca 07"
    info = data.scoring.scoringInfo
    info.mTrackName = b"Spa"
    info.mLapDist = 7004.0
    info.mNumVehicles = 0
    info.mInRealtime = True
    decoy = data.scoring.vehScoringInfo[50]
    decoy.mID = 7
    decoy.mLapDist = 1500.0
    decoy.mIsPlayer = True
    result = parse_lmu_buffer(_blob(data))
    assert result.sample is None
    assert "Waiting" in result.detail
    from lmu_voice_coach.telemetry import _find_lmu_scoring

    assert _find_lmu_scoring(b"", 7, 0, 0) is None


def test_lmu_short_buffer_and_menus():
    short = parse_lmu_buffer(b"\x00" * 100)
    assert not short.connected
    assert "smaller" in short.detail
    data = LMUObjectOut()
    data.telemetry.playerHasVehicle = True
    data.telemetry.playerVehicleIdx = 0
    data.telemetry.telemInfo[0].mID = 1
    data.telemetry.telemInfo[0].mLocalVel.z = 10
    data.scoring.scoringInfo.mInRealtime = False
    data.scoring.scoringInfo.mLapDist = 5000
    data.scoring.scoringInfo.mNumVehicles = 1
    data.scoring.vehScoringInfo[0].mID = 1
    data.scoring.vehScoringInfo[0].mLapDist = 10
    result = parse_lmu_buffer(_blob(data))
    assert result.connected
    assert result.sample is None
    assert "menus" in result.detail


def test_parse_rf2_plugin_player_is_not_slot_zero():
    telemetry = RF2Telemetry()
    scoring = RF2Scoring()
    telemetry.mVersionUpdateBegin = 4
    telemetry.mVersionUpdateEnd = 4
    telemetry.mNumVehicles = 5
    scoring.mVersionUpdateBegin = 4
    scoring.mVersionUpdateEnd = 4
    vehicle = telemetry.mVehicles[3]
    vehicle.mID = 19
    vehicle.mElapsedTime = 12.0
    vehicle.mLapNumber = 2
    vehicle.mVehicleName = b"Ferrari 499P"
    vehicle.mTrackName = b"Le Mans"
    vehicle.mPos.x = 5.0
    vehicle.mPos.z = 8.0
    vehicle.mLocalVel.x = 0.0
    vehicle.mLocalVel.z = -28.0
    vehicle.mGear = 3
    vehicle.mEngineRPM = 6400
    vehicle.mUnfilteredThrottle = 0.1
    vehicle.mUnfilteredBrake = 0.55
    vehicle.mUnfilteredSteering = 0.2
    for wheel in vehicle.mWheels:
        wheel.mStaticUndeflectedRadius = 33
        wheel.mRotation = 90.0

    info = scoring.mScoringInfo
    info.mTrackName = b"Le Mans"
    info.mLapDist = 13626.0
    info.mNumVehicles = 5
    info.mInRealtime = 1
    info.mGamePhase = 5
    player = scoring.mVehicles[2]
    player.mID = 19
    player.mIsPlayer = 1
    player.mVehicleName = b"Ferrari 499P"
    player.mLapDist = 800.0
    player.mPathLateral = 2.5
    player.mTrackEdge = 7.5
    player.mLastLapTime = 210.4
    player.mBestLapTime = 208.0
    player.mInPits = 0
    player.mCountLapFlag = 2
    player.mSector = 2

    result = parse_rf2_buffers(_blob(telemetry), _blob(scoring))
    assert result.connected and result.sample is not None
    sample = result.sample
    assert sample.car == "Ferrari 499P"
    assert sample.track == "Le Mans"
    assert abs(sample.speed_mps - 28.0) < 0.01
    assert sample.brake == 0.55
    assert sample.lateral_m == 2.5
    assert sample.track_edge_m == 7.5
    assert sample.x == 5.0 and sample.z == 8.0
    assert sample.sector == 2
    assert sample.lap_dist_m == 800.0
    assert sample.track_length_m == 13626.0

    telemetry.mVersionUpdateEnd = 5
    torn = parse_rf2_buffers(_blob(telemetry), _blob(scoring))
    assert torn.sample is None
    assert torn.connected


def test_replay_file_roundtrip(tmp_path: Path):
    from lmu_voice_coach.replay import demo_samples, load_replay, samples_to_json
    import json

    original = demo_samples()[:50]
    path = tmp_path / "laps.json"
    path.write_text(json.dumps(samples_to_json(original)), encoding="utf-8")
    loaded = load_replay(path)
    assert len(loaded) == 50
    assert loaded[10].brake == original[10].brake
    assert loaded[10].lateral_m == original[10].lateral_m
    assert loaded[10].track == original[10].track
