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


def test_aggression_is_recorded_and_replayed(tmp_path: Path):
    from lmu_voice_coach.models import Settings
    from lmu_voice_coach.record import load_recording
    from lmu_voice_coach.store import Store

    store = Store(tmp_path / "settings")
    store.save_settings(Settings(aggression=1))
    assert store.load_settings().aggression == 1.0
    store.settings_path.write_text('{"aggression": 50}', encoding="utf-8")
    assert store.load_settings().aggression == 0.8

    recorder = SessionRecorder(tmp_path)
    recorder.open("Fuji", "GT3", aggression=0.92)
    recorder.write_sample(_sample(0, 2000.0))
    recorder.close()
    assert recorder.path is not None
    _samples, _marks, header = load_recording(recorder.path)
    assert header["aggression"] == 0.92
    summary = replay_recording(recorder.path)
    assert summary.aggression == 0.92
    assert "Intermediate 92%" in summary.text()
    header_row = recorder.path.with_suffix(".cues.csv").read_text(encoding="utf-8").splitlines()[0]
    assert "reason" in header_row
    assert "aggression" in header_row


def test_a_recording_is_readable_before_it_is_closed(tmp_path: Path):
    from lmu_voice_coach.record import load_recording

    recorder = SessionRecorder(tmp_path)
    recorder.open("Spa", "GT3")
    recorder.write_sample(_sample(0, 100.0, brake=0.4))
    assert recorder.path is not None
    assert recorder.path.stat().st_size > 20
    samples, _marks, header = load_recording(recorder.path)
    recorder.close()
    assert header["track"] == "Spa"
    assert len(samples) == 1


def test_anson_fuji_recording_does_not_flicker():
    """The v0.2.4 Fuji session had no F9 lines. The card must stay under two new words per second."""
    from collections import Counter

    from lmu_voice_coach.coach import CoachSession
    from lmu_voice_coach.models import Settings
    from lmu_voice_coach.record import load_recording

    path = Path(__file__).resolve().parent / "recordings" / "Fuji_ELMS23.lmurec"
    samples, marks, header = load_recording(path)
    assert "Fuji" in header["track"]
    assert "ELMS" in header["car"]
    assert marks == []
    assert len(samples) > 5000
    session = CoachSession(settings=Settings(voice_calls=False, voice_beeps=False))
    changes: Counter[int] = Counter()
    previous = None
    for sample in samples:
        session.feed(sample)
        state = session._last_hud
        word = "" if state is None else state.headline
        if word != previous:
            changes[int(sample.t)] += 1
            previous = word
    assert changes
    assert max(changes.values()) <= 4


def test_v028_always_has_a_pedal_target_on_track():
    """Straights ask for full throttle. No on-track sample is left without a target."""
    from lmu_voice_coach.coach import CoachSession
    from lmu_voice_coach.models import Settings
    from lmu_voice_coach.record import load_recording

    path = Path(__file__).resolve().parent / "recordings" / "Fuji_v028_bar.lmurec"
    samples, marks, header = load_recording(path)
    assert header["version"] == "0.2.8"
    assert len(marks) == 2
    assert {round(mark["dist"]) for mark in marks} == {2396, 2957}
    session = CoachSession(settings=Settings(voice_calls=False, voice_beeps=False))
    stable_since = None
    checked = 0
    for sample in samples:
        if sample.track_length_m <= 100 or sample.in_pits or sample.speed_mps < 5:
            stable_since = None
            session.feed(sample)
            continue
        session.feed(sample)
        state = session._last_hud
        assert state is not None and state.show_pedal
        defined = (
            state.target_brake > 0.02
            or state.target_throttle > 0.02
            or state.headline in ("STEADY", "EASE", "WAIT", "GENTLE", "MORE", "FULL", "BRAKE", "LIFT", "READY")
        )
        assert defined, (sample.lap_dist_m, state.headline, state.phase)
        straight = (
            abs(sample.steering) < 0.08
            and sample.speed_mps > 20
            and sample.rear_slip < 2
            and sample.brake < 0.05
            and not (sample.track_edge_m > 1 and abs(sample.lateral_m) > sample.track_edge_m + 0.5)
        )
        braking = state.phase in ("ready", "brake", "braking") and state.target_brake > 0.05
        if straight and not braking:
            if stable_since is None:
                stable_since = sample.t
            if sample.t - stable_since >= 1.2:
                assert state.target_throttle >= 0.99
                assert state.headline == "FULL"
                checked += 1
        else:
            stable_since = None
    assert checked > 50


def test_v029_markers_and_no_full_chatter():
    """F9 moments get a sensible throttle, and a straight does not flip MORE/FULL."""
    from lmu_voice_coach.coach import CoachSession
    from lmu_voice_coach.models import Settings
    from lmu_voice_coach.record import load_recording

    path = Path(__file__).resolve().parent / "recordings" / "Fuji_v029.lmurec"
    samples, marks, _header = load_recording(path)
    assert len(marks) == 3
    session = CoachSession(settings=Settings(voice_calls=False, voice_beeps=False))
    by_dist = {}
    prev = None
    flips = 0
    for sample in samples:
        session.feed(sample)
        state = session._last_hud
        if state is None:
            continue
        by_dist[round(sample.lap_dist_m)] = state
        straight = abs(sample.steering) < 0.08 and sample.speed_mps > 25 and sample.brake < 0.05
        word = state.headline
        if straight and prev == "FULL" and word == "MORE":
            flips += 1
        prev = word if straight else None
        if state.headline == "STEADY":
            assert state.reason in ("grip", "too fast", "slide")
    assert flips == 0
    nearest = {}
    session = CoachSession(settings=Settings(voice_calls=False, voice_beeps=False))
    for sample in samples:
        session.feed(sample)
        state = session._last_hud
        if state is None:
            continue
        for mark in marks:
            stamp = mark["t"]
            chosen = nearest.get(stamp)
            if chosen is None or abs(sample.t - stamp) < abs(chosen[0].t - stamp):
                nearest[stamp] = (sample, state)
    # Dead straight at 200 km/h. Slip noise is not a reason to drop off full throttle.
    straight = nearest[670.553][1]
    assert straight.target_throttle >= 0.9
    assert straight.headline == "FULL"
    # Stable fast exit, about a tenth of lock and under 1 g. Not a coast.
    sweeper = nearest[714.832][1]
    assert sweeper.target_throttle >= 0.55
    assert sweeper.headline != "STEADY"
    # Corner exit at ~70% throttle and a tenth of lock. A partial target, not coast.
    exit_ = nearest[824.273][1]
    assert 0.40 <= exit_.target_throttle <= 0.95


def _slowdown_zones(samples):
    """Starts of big stops: speed falls at least 18 m/s within the next 160 m."""
    found = []
    used = set()
    index = 0
    count = len(samples)
    while index < count:
        sample = samples[index]
        if sample.speed_mps >= 35:
            end = index
            while end < count and 0 <= samples[end].lap_dist_m - sample.lap_dist_m < 160:
                end += 1
            window = samples[index:end]
            if window and sample.speed_mps - min(item.speed_mps for item in window) >= 18:
                start = sample
                for item in window:
                    if item.brake >= 0.3 or item.speed_mps <= sample.speed_mps - 4:
                        start = item
                        break
                key = round(start.lap_dist_m / 40)
                if key not in used:
                    used.add(key)
                    found.append(start)
                index = end
                continue
        index += 1
    kept = []
    for zone in found:
        if kept and 0 <= zone.lap_dist_m - kept[-1].lap_dist_m < 90:
            continue
        kept.append(zone)
    return kept


def test_voice_calls_default_off_and_brake_cues_lead_the_stops():
    """Voice is quiet until he turns it on, and every big stop still gets a brake warning."""
    from lmu_voice_coach.coach import CoachSession
    from lmu_voice_coach.models import Settings
    from lmu_voice_coach.record import load_recording

    assert Settings().voice_calls is False
    folder = Path(__file__).resolve().parent / "recordings"
    checked = 0
    for path in sorted(folder.glob("*.lmurec")):
        samples, _marks, _header = load_recording(path)
        if len(samples) < 200:
            continue
        session = CoachSession(settings=Settings())
        cues = []
        for sample in samples:
            session.feed(sample)
            state = session._last_hud
            if state is None or state.headline not in ("READY", "BRAKE", "LIFT"):
                continue
            if not cues or abs(sample.lap_dist_m - cues[-1][0]) > 20:
                cues.append((sample.lap_dist_m, state.headline))
        for zone in _slowdown_zones(samples):
            covered = [cue for cue in cues if -20 <= zone.lap_dist_m - cue[0] <= 300]
            assert covered, f"{path.name} has no brake cue near {zone.lap_dist_m:.0f} m"
            checked += 1
    assert checked >= 8
    garage = load_recording(folder / "Fuji_v031_garage59.lmurec")[0]
    session = CoachSession(settings=Settings())
    first = second = None
    for sample in garage:
        session.feed(sample)
        state = session._last_hud
        if state is None or state.headline not in ("READY", "BRAKE"):
            continue
        if first is None and sample.lap_dist_m <= 730:
            first = (sample.lap_dist_m, state.headline)
        if second is None and 1100 <= sample.lap_dist_m <= 1330 and state.headline == "BRAKE":
            second = sample.lap_dist_m
    assert first is not None and first[1] == "BRAKE"
    assert second is not None and second <= 1330


def test_false_brakes_stay_quiet_and_the_last_corner_is_warned():
    """A loaded sweeper is not a brake. The corner that spins him still is."""
    from lmu_voice_coach.coach import CoachSession
    from lmu_voice_coach.models import Settings
    from lmu_voice_coach.record import load_recording

    path = Path(__file__).resolve().parent / "recordings" / "Fuji_v032_marks.lmurec"
    samples, marks, _header = load_recording(path)
    assert [round(mark["t"], 3) for mark in marks] == [72.582, 107.582, 128.523, 160.203, 166.113]
    session = CoachSession(settings=Settings())
    false = 0
    warned_last = False
    warned = {mark["t"]: False for mark in marks[:3]}
    for sample in samples:
        session.feed(sample)
        state = session._last_hud
        if state is None:
            continue
        if 154.5 <= sample.t <= 160.4 and state.headline in ("BRAKE", "READY", "LIFT"):
            false += 1
        if 164.5 <= sample.t < 166.113 and state.headline in ("BRAKE", "LIFT") and sample.speed_mps > 40:
            warned_last = True
        for mark in marks[:3]:
            if mark["t"] - 8 <= sample.t <= mark["t"] and state.headline in ("BRAKE", "LIFT", "READY"):
                warned[mark["t"]] = True
    assert false == 0
    assert warned_last
    assert all(warned.values())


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
