"""항공편·렌터카 없는 합성 여행에서 현지 시각과 실제 이동 구간을 사용한다."""

from datetime import datetime

import pytest

from reroute.agent import chat
from reroute.types import Item, TripState


@pytest.fixture(params=[
    ("Paris", "Europe/Paris", "오르세 관람", "metro", 25, "2027-06-03T17:00:00Z", "20:30", 65),
    ("Busan", "Asia/Seoul", "광안리 공연", "bus", 40, "2027-06-03T09:00:00Z", "19:30", 110),
])
def trip(request):
    city, tz, name, mode, minutes, start, end, slack = request.param
    state = TripState(
        trip_id=city, tz=tz, traveler={}, plan=["show", "stay"],
        items=[
            Item(id="show", type="appointment", name=name, at=start, duration_min=60),
            Item(id="stay", type="hotel", name=f"{city} Inn",
                 checkin_until=f"2027-06-03T22:00:00{'+02:00' if city == 'Paris' else '+09:00'}"),
        ],
        legs=[{"from": "show", "to": "stay", "mode": mode, "travel_min": minutes}],
    )
    return state, end, slack


def test_local_checkin_preview(trip):
    state, end, slack = trip
    before = state.model_dump()
    now = datetime.fromisoformat("2027-06-03T06:00:00+00:00")
    question = f"{state.items[0].name} 30분 미루면 호텔 체크인 괜찮아?"
    result = chat.reply(question, state, "cached", now)
    assert result["card"] is result["action"] is None
    assert result["llm_calls"] == 0
    for value in (end, "22:00", f"이동 {state.legs[0]['travel_min']}분 포함", f"{slack}분"):
        assert value in result["reply"]
    assert state.model_dump() == before
