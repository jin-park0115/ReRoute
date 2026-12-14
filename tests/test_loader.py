import json

import pytest

from eval.check_scenarios import FILES, answer_keys
from reroute.tools import loader


@pytest.mark.parametrize("path", FILES.values())
def test_inputs_exclude_answers(path):
    for row in json.loads(path.read_text(encoding="utf-8"))["scenarios"]:
        sid = row["scenario_id"]
        state, events = loader.load_scenario_inputs(sid)
        assert state == loader.load_trip_state(sid)
        assert events == loader.load_scenario(sid)
        assert not list(answer_keys([state.model_dump(), *[e.model_dump() for e in events]]))
        assert [e.event_id for e in events] == [raw["event_id"] for raw in row["events"]]


def test_overrides_are_isolated():
    first = loader.load_trip_state("E02")
    assert first.traveler["max_extra_cost"] == 10000
    first.items.clear()
    first.preferences_log.append({"reason": "cost_over"})
    assert loader.load_trip_state("S3").traveler["checked_bag"] is None
    assert loader.load_trip_state("E04").items[1].closes is None
    assert loader.load_trip_state("E11").items[1].open_24h
    baseline = loader.load_trip_state("S1")
    assert baseline.traveler["max_extra_cost"] == 50000
    assert baseline.traveler["checked_bag"] is True
    assert baseline.items[1].closes == "20:00"
    assert not baseline.preferences_log
    assert baseline == loader.load_trip_state()


def test_invalid_id_or_nested_answer(monkeypatch):
    with pytest.raises(ValueError, match="시나리오"):
        loader.load_scenario("S999")
    monkeypatch.setattr(loader, "_inputs", lambda _: ({}, [{"meta": {"expected": {}}}]))
    with pytest.raises(ValueError, match="expected"):
        loader.load_scenario("S1")
