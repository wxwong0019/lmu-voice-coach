"""Session recordings stay small and replay as a cue timeline."""

from pathlib import Path

from lmu_voice_coach.hud import CuePoint, cues_to_rows
from lmu_voice_coach.models import Sample
from lmu_voice_coach.record import SessionRecorder, replay_directory, replay_recording


def _sample(index: int, dist: float, brake: float = 0.0, steer: float = 0.0, rear_slip: float = 0.0) -> Sample:
    return Sample(
        t=index * 0.03,
        lap_dist_m=dist,
        track_length_m=4000,
        speed_mps=50,
        throttle=0.2 if brake else 1.0,
        brake=brake,
        steering=steer,
        gear=4,
        rpm=7000,
        lap_number=2,
        sector=1,
        in_pits=False,
        last_lap_time_s=0,
        best_lap_time_s=0,
        lap_invalid=False,
        track="Spa",
        car="GT3",
        track_edge_m=8,
    )


def _write_corner(path_root: Path) -> Path:
    recorder = SessionRecorder(path_root)
    recorder.open("Spa", "GT3")
    recorder.note_cues(cues_to_rows([CuePoint("T3", 500, 560, 600, 26.4, 50, 0.9)]))
    dist = 430.0
    for index in range(80):
        brake = 0.7 if dist >= 512 else 0.0
        recorder.write_sample(_sample(index, dist, brake=brake))
        dist += 50 * 0.03
    recorder.close()
    assert recorder.path is not None
    return recorder.path


def test_recording_replays_a_brake_cue_and_stays_small(tmp_path: Path):
    path = _write_corner(tmp_path)
    bulky = SessionRecorder(tmp_path)
    bulky.open("Spa", "GT3")
    for index in range(4000):
        bulky.write_sample(_sample(index, float(index % 4000), steer=0.1))
    bulky.close()
    assert bulky.path is not None
    assert bulky.path.stat().st_size < 2_000_000

    summary = replay_recording(path)
    assert summary.samples == 80
    assert summary.brake_leads_s
    assert summary.brake_leads_s[0] < 3.0
    assert not summary.stuck_ready_s
    assert summary.throttle_during_slide == 0
    assert path.with_suffix(".cues.csv").exists()


def test_packaged_recordings_replay():
    folder = Path(__file__).resolve().parent / "recordings"
    folder.mkdir(exist_ok=True)
    if not list(folder.glob("*.lmurec")):
        _write_corner(folder.parent)
    found = replay_directory(folder)
    assert found
    for _path, summary in found:
        assert summary.samples > 0
        assert not summary.stuck_ready_s
        assert summary.throttle_during_slide == 0
