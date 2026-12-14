import json
from pathlib import Path

DATA = Path(__file__).resolve().parent.parent / "sample-data"


def test_sample_data_loads_and_matches_trip():
    state = json.loads((DATA / "trip_state.json").read_text(encoding="utf-8"))
    scenarios = json.loads((DATA / "events.json").read_text(encoding="utf-8"))["scenarios"]

    s1 = next(s for s in scenarios if s["scenario_id"] == "S1")
    first = s1["events"][0]
    assert first["trip_id"] == state["trip_id"]
    assert first["flight"] == next(i for i in state["items"] if i["id"] == "FLT-1")["flight"]
