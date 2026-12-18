from datetime import datetime

import pytest

from reroute.agent.chat_impact import baggage_pickup, hotel_slack
from reroute.tools.loader import load_scenario_inputs


@pytest.mark.parametrize("travel, expected", [(None, "이동 시간 제외 45분"), (20, "25분 남아요"), (50, "5분 초과")])
def test_hotel_slack(travel, expected):
    state, _ = load_scenario_inputs("S1")
    state.legs = [{"from": "APT-1", "to": "HTL-1", "travel_min": travel}]
    before = state.model_dump()
    text = hotel_slack(state, "APT-1", 30)
    assert "22:15" in text and "23:00" in text and expected in text
    assert ("확답하기 어려워요" in text) == (travel is None)
    assert state.model_dump() == before


def test_baggage_estimate_needs_baseline_and_shuttle():
    state, _ = load_scenario_inputs("S1")
    state.traveler["checked_bag"] = None
    question = "짐이 15분 더 늦게 나오면 렌터카 받을 수 있어?"
    assert "총 시간" in baggage_pickup(question, state)
    state.traveler["checked_bag"] = True
    state.legs = []
    answer = baggage_pickup(question, state)
    assert "셔틀 소요 시간 확인 필요" in answer and "픽업 가능" not in answer


def test_wait_from_now_uses_trip_clock_once():
    state, _ = load_scenario_inputs("S1")
    now = datetime.fromisoformat("2027-05-24T21:03:00+09:00")
    before = state.model_dump()
    text = "짐 이미 15분 기다렸는데 앞으로 10분 더 걸리면 렌터카 받을 수 있어?"
    answer = baggage_pickup(text, state, now)
    assert "현재 21:03" in answer and "21:13" in answer and "21:48" in answer
    assert state.model_dump() == before
    car = next(i for i in state.items if i.type == "rental")
    state.items.append(car.model_copy(update={"id": "CAR-2"}))
    assert "어느 항공편" in baggage_pickup(text, state, now)
