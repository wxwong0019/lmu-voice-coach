"""Import a pro lap CSV and fall back to the driver's own best lap."""

from lmu_voice_coach.engine import Engine
from lmu_voice_coach.models import Settings
from lmu_voice_coach.reference_lap import export_reference_csv, import_reference_csv
from lmu_voice_coach.speech import LogSpeaker
from lmu_voice_coach.store import Store

from helpers import blank_trace


GARAGE = """LapDistPct,Speed,Brake,Throttle,Lat,Lon
0.00,50,0,1,0,0
0.08,48,0,1,2,0
0.16,46,0.1,0.4,4,0
0.24,40,0.9,0,8,1
0.32,28,0.7,0,12,3
0.40,24,0.3,0.2,16,5
0.50,30,0,0.6,20,5
0.62,40,0,1,26,4
0.74,48,0,1,32,2
0.86,50,0,1,36,1
0.94,49,0,1,38,0
0.99,48,0,1,40,0
"""


def test_our_csv_round_trips_and_garage61_pct_uses_a_length(tmp_path):
    trace = blank_trace(bins=40, bin_m=25.0, speed=40.0)
    trace.track = "Spa"
    trace.car = "Oreca 07"
    text = export_reference_csv(trace, 95.0)
    loaded, lap_time = import_reference_csv(text)
    assert loaded.track == "Spa"
    assert loaded.car == "Oreca 07"
    assert abs(loaded.track_length_m - 1000) < 30
    assert lap_time > 1
    assert max(loaded.speed) > 30

    pro, _time = import_reference_csv(GARAGE, length_hint_m=4000, track="Spa", car="Oreca 07")
    assert pro.track_length_m == 4000
    assert max(pro.brake) > 0.5
    assert max(pro.speed) > 20

    store = Store(tmp_path)
    store.save_best(trace, 95.0)
    store.save_pro(pro, 80.0)
    engine = Engine(store, Settings(reference_mode="pro"), LogSpeaker())
    engine._ensure_reference("Spa", "Oreca 07")
    assert engine.session.reference is not None
    assert engine.session.reference.track_length_m == 4000
    assert "Pro reference" in engine.session.status_note

    engine.use_reference("best")
    engine._ensure_reference("Spa", "Oreca 07")
    assert abs(engine.session.reference.track_length_m - 1000) < 30

    out = tmp_path / "best.csv"
    engine.session.track = "Spa"
    engine.session.car = "Oreca 07"
    engine.export_best_lap(out)
    body = out.read_text(encoding="utf-8")
    assert body.splitlines()[0].split(",").count("brake") == 1
    assert "lap_dist_m" in body
