"""#229 공항에서 숙소로 가는 후보마다 약속 도착 가능 여부를 확인한다."""

from datetime import datetime

import pytest
from conftest import ScriptedModel, _call

from reroute.agent import agent, tools_read
from reroute.tools.alternatives import find_alternatives, no_meeting_route
from reroute.tools.calc import propagate_delay
from reroute.tools.loader import load_scenario_inputs
from reroute.tools.presentation import shown


def trip(time="22:00", minutes=0, location="해솔 스테이 정문"):
    state, events = load_scenario_inputs("S1")
    apt = next(i for i in state.items if i.id == "APT-1")
    apt.at = f"2027-05-24T{time}:00+09:00"
    apt.location = location
    state.plan = ["FLT-1", "CAR-1", "HTL-1", "APT-1", "TKT-1"]
    state.legs.append({"from": "HTL-1", "to": apt.id, "travel_min": minutes})
    return state, events[0], apt


def candidates(state, event, **policy):
    before = state.model_dump()
    result = find_alternatives(state, propagate_delay(state, event), policy)
    assert state.model_dump() == before
    return {a.id: a for a in result}


@pytest.mark.parametrize(("budget", "time", "expected"), [
    (10000, "22:00", set()),
    (50000, "22:00", {"ALT-TAXI"}),
    (10000, "22:30", {"ALT-LIMO"}),
    (50000, "22:30", {"ALT-TAXI", "ALT-LIMO"}),
])
def test_meeting_and_budget_are_independent(budget, time, expected):
    state, event, _ = trip(time)
    options = candidates(state, event, max_extra_cost=budget)
    assert {a.id for a in options.values() if a.passed} == expected
    bus = options["ALT-LIMO"]
    assert ("10분 지각" if time == "22:00" else "20분 여유") in bus.reason
    assert "22:10" in bus.reason and time in bus.reason
    assert "환승 한도 초과" in options["ALT-BUS"].reason
    if budget == 10000:
        assert "예산 초과" in options["ALT-TAXI"].reason


@pytest.mark.parametrize(("time", "minutes", "passed"), [
    ("22:10", 0, True), ("22:09", 0, False), ("22:30", 20, True), ("22:30", 21, False),
])
def test_meeting_boundary_and_onward_leg(time, minutes, passed):
    state, event, _ = trip(time, minutes, "식당" if minutes else "해솔 스테이 정문")
    bus = candidates(state, event)["ALT-LIMO"]
    assert bus.passed is passed
    assert bus.arrive.strftime("%H:%M") == "22:10"
    assert ("정각" if passed else "1분 지각") in bus.reason
    assert (bus.kept if passed else bus.at_risk) == ["APT-1"]


@pytest.mark.parametrize(("time", "before_hotel", "has_leg"), [
    ("09:00", False, True), ("09:00", False, False),
    ("21:30", True, True), ("21:30", True, False),
])
def test_past_or_before_hotel_meeting_does_not_block_ground_routes(time, before_hotel, has_leg):
    state, event, _ = trip(time, 10, "식당")
    if before_hotel:
        state.plan = ["FLT-1", "CAR-1", "APT-1", "HTL-1", "TKT-1"]
    if not has_leg:
        state.legs.pop()
    options = list(candidates(state, event).values())
    assert {a.id for a in options if a.passed} == {"ALT-TAXI", "ALT-LIMO"}
    assert not no_meeting_route(options)
    assert all(a.kept is None and "약속" not in a.reason for a in options)


def test_meeting_at_airport_exit_is_not_in_the_past():
    state, event, _ = trip("20:50")
    assert no_meeting_route(list(candidates(state, event).values()))


def test_unknown_not_zero_and_reverse_leg_is_not_used():
    state, event, _ = trip("22:30", None, "식당")
    state.legs[-2]["travel_min"] = 1  # 약속 → 숙소
    for _ in range(2):
        bus = candidates(state, event)["ALT-LIMO"]
        assert not bus.passed and bus.unconfirmed == ["APT-1"]
        assert "확인 필요" in bus.reason
        state.legs.pop()


def test_explicit_destination_and_missing_location():
    state, event, apt = trip("22:10", location="HTL-1")
    state.legs.pop()
    assert "정각" in candidates(state, event)["ALT-LIMO"].reason
    apt.location = None
    bus = candidates(state, event)["ALT-LIMO"]
    assert not bus.passed and bus.unconfirmed == ["APT-1"]


def test_missing_location_does_not_reuse_an_old_zero_minute_leg():
    state, event, apt = trip()
    del apt.location
    taxi = candidates(state, event)["ALT-TAXI"]
    assert not taxi.passed and taxi.unconfirmed == ["APT-1"]


def test_both_deadlines_and_cancelled_meeting():
    state, event, apt = trip()
    hotel = next(i for i in state.items if i.id == "HTL-1")
    hotel.checkin_until = "2027-05-24T22:05:00+09:00"
    bus = candidates(state, event)["ALT-LIMO"]
    assert "체크인 마감 초과" in bus.reason and "10분 지각" in bus.reason
    apt.status = "cancelled"
    bus = candidates(state, event)["ALT-LIMO"]
    assert not bus.passed and "체크인 마감 초과" in bus.reason and "지각" not in bus.reason


def test_timezone_and_buffer():
    state, event, apt = trip()
    apt.at = datetime.fromisoformat("2027-05-24T13:30:00+00:00")
    assert candidates(state, event, buffer_min=20)["ALT-LIMO"].passed
    bus = candidates(state, event, buffer_min=30)["ALT-LIMO"]
    assert bus.passed and "20분 여유" in bus.reason and "30분 미달" in bus.reason


def test_personalized_no_route_keeps_verified_rental_draft(monkeypatch):
    state, event, _ = trip()
    state.traveler["max_extra_cost"] = 10000
    monkeypatch.setattr(tools_read, "_RECORDS", {})
    tools_read.register_event(event)
    d = agent.personalized_ground(event, state)
    assert d.decision == "intervene" and d.proposal is None
    assert any(x.kind == "vendor_request" and x.citations for x in d.drafts)
    result = shown(state, event, d)
    bus = next(a for a in result["alternatives"] if a["id"] == "ALT-LIMO")
    assert not bus["pass"] and "10분 지각" in bus["reason"]
    assert d.llm_calls == 0 and not state.proposals


def test_agent_uses_verified_draft_without_a_route(monkeypatch):
    state, event, _ = trip()
    state.traveler["max_extra_cost"] = 10000
    monkeypatch.setattr(tools_read, "_RECORDS", {})
    model = ScriptedModel(messages=iter([
        _call("propagate_delay"), _call("find_alternatives", i="2"),
        _call("AgentOutput", {"decision": "intervene", "reason": "렌터카 인수 문의 필요",
                              "at_risk": ["CAR-1"], "alternative_id": None}, i="3"),
    ]))
    decision = agent.run(event, state, model=model)
    assert decision.decision == "intervene" and decision.proposal is None
    assert any(x.kind == "vendor_request" and x.citations for x in decision.drafts)
    assert not any(a.passed for a in decision.alternatives)


def test_recalculate_no_route_then_raise_budget(monkeypatch):
    from reroute import api

    state, event, _ = trip()
    state.traveler["max_extra_cost"] = 10000
    monkeypatch.setattr(tools_read, "_RECORDS", {})
    session = {"state": state, "mode": "cached", "personalized": True, "steps": [], "events": {}}
    decision = api._process(session, event)
    assert not decision.proposal and event.event_id in session["unavailable"]
    api._recalculate(session)
    step = session["steps"][0]
    assert any(d["kind"] == "vendor_request" for d in step["shown"]["drafts"])
    assert not session["state"].proposals
    session["state"].traveler["max_extra_cost"] = 50000
    api._recalculate(session)
    assert session["state"].proposals[0].alternative_id == "ALT-TAXI"
    assert not session["unavailable"]


def test_legacy_unknown_place_keeps_existing_options():
    state, events = load_scenario_inputs("S1")
    options = candidates(state, events[0])
    assert {a.id for a in options.values() if a.passed} == {"ALT-TAXI", "ALT-LIMO"}
    for a in options.values():
        assert not {"kept", "at_risk", "unconfirmed"}.intersection(a.model_dump())
        assert "약속" not in a.reason
