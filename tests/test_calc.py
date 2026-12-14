import json
from datetime import UTC, datetime

import pytest

from eval.check_scenarios import FILES
from reroute.tools.calc import propagate_delay
from reroute.tools.loader import load_scenario_inputs

CASES = [row for path in FILES.values()
         for row in json.loads(path.read_text(encoding="utf-8"))["scenarios"]
         if "timing" in row["expected"]]


@pytest.mark.parametrize("row", CASES, ids=lambda row: row["scenario_id"])
def test_timing_against_independent_fixtures(row):
    state, events = load_scenario_inputs(row["scenario_id"])
    flight = next(e for e in reversed(events) if e.after)
    expected = row["expected"]
    timing = expected["timing"]
    if "if_bag" in timing:
        conditional = propagate_delay(state, flight)
        assert "CAR-1" not in conditional.at_risk
        assert "airport_exit" not in conditional.new_times
        for branch in ("if_bag", "if_no_bag"):
            assert conditional.new_times[f"{branch}.pickup_done"].isoformat() == (
                timing[branch]["pickup_done"]
            )
        answer = events[-1].value
        state.traveler["checked_bag"] = answer
        timing = timing["if_bag" if answer else "if_no_bag"]
    before = state.model_dump()
    result = propagate_delay(state, flight)
    for key in ("airport_exit", "rental_counter", "pickup_done", "taxi_hotel_arrival"):
        assert result.new_times[key].isoformat() == timing[key]
    assert result.at_risk == expected["at_risk"]
    assert before == state.model_dump()


@pytest.mark.parametrize("arrival,bag,counter,done,risk", [
    ("18:10", True, "18:45", "19:05", False),
    ("18:30", True, "19:05", "19:25", False),
    ("19:05", True, "19:40", "20:00", False),
    ("19:06", True, "19:41", "20:01", True),
    ("19:10", False, "19:35", "19:55", False),
    ("19:10", True, "19:45", "20:05", True),
    ("20:30", True, "21:05", "21:25", True),
])
def test_rental_boundary(arrival, bag, counter, done, risk):
    state, events = load_scenario_inputs("S1")
    state.traveler["checked_bag"] = bag
    events[0].after = datetime.fromisoformat(f"2027-05-24T{arrival}+09:00").astimezone(UTC)
    result = propagate_delay(state, events[0])
    assert ("CAR-1" in result.at_risk) == risk
    assert result.new_times["rental_counter"].strftime("%H:%M") == counter
    assert result.new_times["pickup_done"].strftime("%H:%M") == done
    assert done in result.calc_steps[1]


def test_correction_and_tentative_request():
    state, events = load_scenario_inputs("S4")
    late, corrected = [propagate_delay(state, event) for event in events]
    assert late.new_times["CAR-1"].isoformat() == "2027-05-25T09:00:00+09:00"
    assert not corrected.at_risk
    assert "CAR-1" not in corrected.new_times


def test_missing_deadline_or_arrival():
    state, events = load_scenario_inputs("E04")
    assert "마감 시각 확인 필요" in propagate_delay(state, events[0]).calc_steps[1]
    events[0].after = None
    assert not propagate_delay(state, events[0]).new_times
