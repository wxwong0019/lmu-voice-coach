"""Tightest radius, the stop that stays up, and the braking-distance line.

v041_nocue is Fuji, Garage 59, aggression 0.98. Lap 4 is the complete lap.
Lap 5 is short and leaves the road. The hairpin target is the tight radius,
not the wide-line median, and the card does not go blank once the pedal is down.
"""

import math
import tempfile
from pathlib import Path

from lmu_voice_coach.engine import Engine
from lmu_voice_coach.hud import CLASS_G
from lmu_voice_coach.models import Settings
from lmu_voice_coach.plan import SpeedCurve, _grip_speed, _usable_lat, learn_curve, learn_stops, _finish_lap
from lmu_voice_coach.racing_line import nose_color, travel_heading
from lmu_voice_coach.record import load_recording
from lmu_voice_coach.store import Store
from lmu_voice_coach.telemetry import LiveRead

RECORDINGS = Path(__file__).resolve().parent / "recordings"
LAT = CLASS_G["gt3"][1]


class _Silent:
    def say(self, *args, **kwargs):
        return None

    def stop(self):
        return None

    def set_position(self, *args, **kwargs):
        return None


class _Source:
    def __init__(self, samples):
        self.samples = list(samples)
        self.index = 0

    def poll(self, stop=None):
        if self.index >= len(self.samples):
            return LiveRead(True, "recording", "done", None, True)
        sample = self.samples[self.index]
        self.index += 1
        return LiveRead(True, "recording", "ok", sample, True)

    def close(self):
        return None

    def diagnostic_text(self):
        return ""

    def consume_log_lines(self):
        return []


def _live(samples, aggression):
    """The engine learns as each sample arrives. No finished map is loaded."""
    store = Store(Path(tempfile.mkdtemp()))
    engine = Engine(
        store,
        Settings(
            aggression=aggression,
            voice_calls=False,
            voice_beeps=False,
            overlay_enabled=True,
            coaching=True,
            record_session=False,
        ),
        _Silent(),
    )
    engine.source = _Source(samples)
    engine._loaded_key = store.key(samples[0].track, samples[0].car)
    frames = []
    for _sample in samples:
        engine._tick()
        frames.append((engine.session._last_hud, engine.snapshot.line))
    return frames, engine.session._racing_line, engine.session._speed_curve


def _curve_of(samples):
    curve = SpeedCurve(length_m=samples[0].track_length_m)
    learn_curve(curve, samples, LAT * 9.81)
    learn_stops(curve, samples)
    if len(curve.stop_buf) >= 40:
        _finish_lap(curve, curve.stop_buf)
    return curve


def test_voice_stays_off_and_the_tight_chord_beats_a_wide_median():
    assert Settings().voice_calls is False
    curve = SpeedCurve(length_m=4535.8)
    for dist in range(700, 820, 10):
        for _index in range(8):
            curve.add(dist, 0.0042)
        curve.add(dist, 0.040)
    # Eight wide chords would median to about 220 km/h. The tight one is the target.
    speed = _grip_speed(curve, 749, _usable_lat(curve, LAT * 9.81) or 12.0, 0.98, 55 / 3.6, curve.length_m)
    assert speed is not None
    assert speed * 3.6 < 100.0, round(speed * 3.6)
    # A later wide chord must not raise that target.
    for _index in range(6):
        curve.add(750, 0.0042)
    again = _grip_speed(curve, 749, 15.0, 0.98, 55 / 3.6, curve.length_m)
    assert again is not None and again * 3.6 < 100.0
    # A stored slow apex is still a corner when the radius is tight. The wide
    # median used to drop it for being "too slow for a 220 km/h bend".
    curve.apexes = [(749.0, 55 / 3.6, 260 / 3.6, 13.5)]
    curve.lat_peak = 15.0
    from lmu_voice_coach.plan import _drop_bad_apexes

    _drop_bad_apexes(curve)
    assert curve.apexes, "the hairpin apex was discarded"
    assert curve.apexes[0][1] * 3.6 < 80.0


def test_travel_heading_is_not_the_recorded_yaw():
    heading = travel_heading(0.0, 0.0, 10.0, 0.0)
    assert heading is not None
    assert abs(heading[0] - 1.0) < 1e-6
    # v041's recorded yaw only spans about ±0.8 rad. That is a rate.
    samples, _, _header = load_recording(RECORDINGS / "v041_nocue.lmurec")
    assert max(abs(sample.yaw_rate) for sample in samples) < 1.2
    later = next(sample for sample in samples if sample.lap_dist_m > samples[0].lap_dist_m + 40)
    moved = travel_heading(samples[0].x, samples[0].z, later.x, later.z)
    assert moved is not None
    yaw = math.atan2(moved[0], moved[1])
    assert abs(yaw) > 0.05 or abs(moved[0]) > 0.2


def test_v041_hairpin_brake_and_the_line():
    samples, _, header = load_recording(RECORDINGS / "v041_nocue.lmurec")
    assert header["track"] == "Fuji Speedway"
    assert "Garage 59" in header["car"]
    assert float(header["aggression"]) == 0.98
    curve = _curve_of(samples)
    hairpin = [row for row in curve.apexes if 700 < row[0] < 800]
    assert hairpin
    usable = _usable_lat(curve, LAT * 9.81)
    target = _grip_speed(curve, hairpin[0][0], usable, 0.98, hairpin[0][1], curve.length_m)
    assert target is not None and target * 3.6 < 90.0, round(target * 3.6, 1)

    frames, book, learned = _live(samples, 0.98)
    assert book.turns
    assert {turn.lap for turn in book.turns} == {4}
    second = [turn for turn in book.turns if 1200 < turn.apex_m < 1400]
    assert second, "the second turn was not kept"
    assert max(abs(point.lat) for point in second[0].points) < 8.0

    # The nose is the card's word. A high BRAKE mark is red on the same frame.
    disagree = [
        (round(sample.lap_dist_m), hud.headline, round(hud.target_brake, 2), line.nose)
        for sample, (hud, line) in zip(samples, frames)
        if hud is not None and line is not None and hud.headline == "BRAKE" and hud.target_brake >= 0.5 and line.nose != "red"
    ]
    assert not disagree, disagree[:6]

    def zone(lap, start, end):
        return [
            (sample, hud, line)
            for sample, (hud, line) in zip(samples, frames)
            if hud is not None and sample.lap_number == lap and start <= sample.lap_dist_m <= end
        ]

    for lap in (4, 5):
        rows = zone(lap, 520, 780)
        brakes = [
            (sample.lap_dist_m, hud.target_mps * 3.6)
            for sample, hud, _line in rows
            if hud.headline == "BRAKE"
        ]
        assert brakes, f"lap {lap} hairpin never called BRAKE"
        # The call is where the tight radius puts it, not a forced 567 m.
        assert 520 <= brakes[0][0] <= 640, round(brakes[0][0])
        assert all(speed < 100 for _dist, speed in brakes)
        blank = [
            round(sample.lap_dist_m)
            for sample, hud, _line in rows
            if 579 <= sample.lap_dist_m <= 748 and sample.brake >= 0.20 and not hud.headline
        ]
        assert not blank, blank[:6]
    # The learning lap does not invent the apex speed. The next pass uses it.
    lap5 = zone(5, 520, 780)
    lap5_targets = [hud.target_mps * 3.6 for _s, hud, _l in lap5 if hud.headline == "BRAKE"]
    assert lap5_targets and 50 < min(lap5_targets) < 90, lap5_targets[:3]
    # The bite, not the average from the first touch. 3421 was ~4.8 from the coast.
    def bite_near(dist):
        near = [row[3] for row in learned.apexes if abs(row[0] - dist) < 30]
        return max(near) if near else 0.0

    assert bite_near(3421) > 10.0, [(round(row[0]), round(row[3], 1)) for row in learned.apexes]
    assert bite_near(3683) > 12.0, [(round(row[0]), round(row[3], 1)) for row in learned.apexes]

    for start, end in ((3000, 3180), (3280, 3480), (3540, 3720)):
        rows = zone(4, start, end)
        blank = [
            round(sample.lap_dist_m)
            for sample, hud, _line in rows
            if sample.brake >= 0.20 and not hud.headline
        ]
        assert not blank, (start, blank[:6])

    # Nose color from the same frame the window draws. Lap 4 is still learning,
    # so the path is red for the stop and green once it is over. Lap 5 has the
    # radius: red while the bar is still on a high BRAKE, green at the apex.
    def nose_at(lap, dist, span=1.0):
        for sample, hud, line in zone(lap, dist - span, dist + span):
            if line is None:
                continue
            return line.nose, hud.headline, round(sample.speed_mps * 3.6), hud.target_brake
        raise AssertionError(dist)

    assert nose_at(4, 692)[0] == "red"
    assert nose_at(4, 731)[0] == "red"
    assert nose_at(4, 731)[1] == "BRAKE"
    assert nose_at(4, 760)[0] == "green"
    # The nose matches the bar. FULL is not red; the red edge is still ahead.
    before = nose_at(5, 535)
    assert before[1] in ("FULL", "MORE", "GENTLE", "")
    assert before[0] != "red", before
    assert nose_at(5, 559)[0] != "red"
    called = next(
        (line.nose, hud.headline, round(sample.speed_mps * 3.6), round(sample.lap_dist_m))
        for sample, hud, line in zone(5, 560, 600)
        if line is not None and hud.headline == "BRAKE"
    )
    assert called[0] == "red" and called[2] > 200, called
    high = nose_at(5, 731)
    assert high[1] == "BRAKE" and high[3] >= 0.5 and high[0] == "red", high
    # Once the mark has fallen into LIFT, the nose is not still red.
    release = [
        (line.nose, hud.headline, hud.target_brake)
        for sample, hud, line in zone(5, 746, 756)
        if line is not None and hud.headline == "LIFT"
    ]
    assert release and all(nose != "red" for nose, _word, _mark in release), release[:4]
    assert nose_at(5, 760)[0] == "green"
    # The unknown apex stays off the card. 0 km/h is not a target.
    for _sample, hud, _line in zone(4, 579, 700):
        if hud.headline == "BRAKE":
            assert hud.target_mps == 0.0
            assert hud.hint not in ("0", "0 km/h", "0 mph")
            break
    # A pedal down at 141 km/h is BRAKE, not a mark parked at 0.18.
    buried = [
        hud
        for sample, hud, _line in zone(4, 3061, 3090)
        if sample.brake >= 0.5 and hud.headline == "LIFT" and abs(hud.target_brake - 0.18) < 0.02
    ]
    assert not buried
    # One scale. Red is the bite. It does not fall to yellow while the ratio
    # is still a high BRAKE, and it does not jump when the word appears.
    assert nose_color(0.86, "red", in_stop=False) == "red"
    assert nose_color(0.86, "", in_stop=False) == "red"
    assert nose_color(0.40, "red", in_stop=False) == "red"
    assert nose_color(0.40, "", in_stop=False) == "yellow"
    assert nose_color(0.40, "", in_stop=True) == "yellow"
