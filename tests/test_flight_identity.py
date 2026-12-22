"""같은 편명이 여러 날 등록돼도 원래 예약 하나만 계산하고 변경한다."""

from datetime import datetime

import pytest

from reroute.gates import channel_filter
from reroute.gates.prefilter import gate_in
from reroute.pipeline.normalize import normalize
from reroute.tools import calc, schedule
from reroute.tools.loader import load_scenario_inputs

NOW = datetime.fromisoformat("2027-05-24T15:00:00+09:00")


def _trip(front=True):
    state, events = load_scenario_inputs("S1")
    other = state.items[0].model_copy(update={
        "id": "PREV", "arrive": "2027-05-23T18:00:00+09:00", "revision": 9,
    })
    state.items.insert(0 if front else len(state.items), other)
    return state, events[0], other


@pytest.mark.parametrize("front", [True, False])
def test_chat_recalculation_keeps_both_warnings(front):
    state, notice, _ = _trip(front)
    gate_in(notice, state)
    before = state.model_dump()
    result = schedule.edit_item(state, "APT-1", {"shift_min": -1}, NOW)
    assert set(result.at_risk) == {"CAR-1", "APT-1"}
    assert "20:50" in result.message and "20:44에는 갈 수 없어요" in result.message
    assert state.model_dump() == before


def test_notice_selects_booked_day_for_gate_and_revision():
    state, notice, _ = _trip()
    assert gate_in(notice, state)["pass"]
    assert state.notified[0]["revision"] == 2
    assert "FLT-1" in calc.propagate_delay(state, notice).new_times
    assert gate_in(notice, state)["decision"] == "silent_duplicate"


def test_day_is_local_and_does_not_follow_a_delay_past_midnight():
    state, notice, other = _trip()
    # UTC 날짜는 전날, 제주 현지 시각은 24일 00:10. 변경 도착은 25일이다.
    notice.before = datetime.fromisoformat("2027-05-23T15:10:00Z")
    notice.after = datetime.fromisoformat("2027-05-25T00:15:00+09:00")
    flight = next(i for i in state.items if i.id == "FLT-1")
    flight.arrive = notice.before.isoformat()
    state.items.append(other.model_copy(update={"id": "NEXT", "arrive": "2027-05-25T18:00:00+09:00"}))
    assert gate_in(notice, state)["pass"]
    assert state.notified[0]["key"]["flight_date"] == "2027-05-24"
    assert calc.propagate_delay(state, notice).new_times["FLT-1"] == notice.after
    assert schedule._impact(state).new_times["FLT-1"] == notice.after


def test_ambiguous_notice_waits_without_recording_a_revision():
    state, notice, other = _trip()
    other.arrive = notice.before.isoformat()
    assert gate_in(notice, state)["decision"] == "hold"
    assert not state.notified
    assert not calc.propagate_delay(state, notice).new_times


def test_gate_change_with_only_after_keeps_its_date():
    state, notice, _ = _trip()
    info = notice.model_copy(update={"type": "gate_changed", "before": None})
    assert normalize(info, state).status == "accept"
    info.after = datetime.fromisoformat("2027-05-25T18:00:00+09:00")
    assert normalize(info, state).status == "unrelated"


def test_cancelled_copy_never_hides_active_booking():
    state, notice, other = _trip()
    other.arrive = notice.before.isoformat()
    other.status = "cancelled"
    assert gate_in(notice, state)["pass"]
    assert state.notified[0]["revision"] == 2


def test_channel_uses_the_day_of_the_notice():
    state, notice, _ = _trip()
    gate_in(notice, state)
    assert channel_filter._airport_exit(state).strftime("%H:%M") == "20:50"
