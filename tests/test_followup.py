from datetime import timedelta

import pytest

from reroute.pipeline.state import InvalidTransition, move
from reroute.tools.followup import handle_followup, register_followup
from reroute.tools.loader import load_scenario_inputs
from reroute.types import Proposal, TripState


def waiting(sid):
    state, (_, approval, reply) = load_scenario_inputs(sid)
    state.proposals.append(Proposal(proposal_id="P1", alternative_id="ALT-TAXI", status="approved"))
    timeout = register_followup(state, "CAR-1", "P1", approval.occurred_at)
    assert timeout.occurred_at.isoformat() == "2027-05-24T22:00:00+09:00"
    assert state.items[1].vendor_status == "waiting"
    assert state.proposals[0].status == "approved"
    return TripState.model_validate_json(state.model_dump_json()), reply, timeout


@pytest.mark.parametrize("sid,status,decision", [
    ("S1", "confirmed", "resume_resolved"),
    ("E07", "waiting", "hold"),
    ("E14", "timeout", "intervene"),
    ("E15", "declined", "intervene"),
    ("E16", "confirmed", "resume_resolved"),
])
def test_vendor_scenarios(sid, status, decision):
    state, reply, timeout = waiting(sid)
    result = handle_followup(state, reply)
    car = state.items[1]
    assert result.decision == decision
    assert car.vendor_status == status
    assert state.proposals[0].status == "approved"
    if status == "confirmed":
        assert car.status == "rescheduled" and car.home_card == "픽업 확정 · 이동 시간 확인 필요"
        assert not result.at_risk and "이동 시간 미확인" in result.reason
        assert ("09:00" if sid == "S1" else "10:00") in car.pickup_at
        assert "14:00" in result.reason
    elif status in ("declined", "timeout"):
        assert car.status == "unresolved"
        assert "대안" in result.reason
    if status != "waiting":
        before = state.model_dump()
        assert handle_followup(state, timeout).decision == "silent_duplicate"
        assert state.model_dump() == before


def test_pending_or_untrusted_or_early_event_cannot_confirm():
    state, reply, timeout = waiting("S1")
    timeout.occurred_at -= timedelta(seconds=1)
    assert handle_followup(state, timeout).decision == "hold"
    reply.sender_verified = False
    untrusted = handle_followup(state, reply)
    assert untrusted.decision == "hold" and not untrusted.citations
    reply.sender_verified = True
    reply.body = "5월 25일 09:00 픽업 가능합니다. 단, 추가 결제가 필요합니다."
    assert handle_followup(state, reply).decision == "hold"
    assert state.items[1].vendor_status == "waiting"
    state.proposals[0].status = "withdrawn"
    assert handle_followup(state, reply).decision == "hold"


@pytest.mark.parametrize("minutes,expected", [
    (None, "픽업 확정 · 이동 시간 확인 필요"), (0, "해결됨"), (280, "해결됨"), (281, "후속 일정 확인 필요"),
])
def test_required_stop_after_pickup(minutes, expected):
    state, reply, _ = waiting("S1")
    state.legs.append({"from": "CAR-1", "to": "TKT-1", "travel_min": minutes})
    result = handle_followup(state, reply)
    assert state.items[1].home_card == expected
    assert result.decision == ("intervene" if minutes == 281 else "resume_resolved")
    assert result.at_risk == (["TKT-1"] if minutes == 281 else [])


def test_recheck_next_day_and_late_reply():
    state, reply, timeout = waiting("S1")
    state.legs.append({"from": "CAR-1", "to": "TKT-1", "travel_min": 300})
    assert handle_followup(state, reply).at_risk == ["TKT-1"]
    state, reply, timeout = waiting("S1")
    assert handle_followup(state, timeout).decision == "intervene"
    assert handle_followup(state, reply).decision == "silent_duplicate"
    assert state.items[1].vendor_status == "timeout"


def test_unapproved_cannot_register():
    state, events = load_scenario_inputs("S1")
    with pytest.raises(ValueError):
        register_followup(state, "CAR-1", "P1", events[1].occurred_at)


def test_register_already_at_risk():
    state, events = load_scenario_inputs("S1")
    state.proposals.append(Proposal(proposal_id="P1", alternative_id="ALT-TAXI", status="approved"))
    car = state.items[1]
    move(car, "status", "at_risk")
    register_followup(state, car.id, "P1", events[1].occurred_at)
    assert (car.status, car.vendor_status) == ("at_risk", "waiting")


def test_reply_cannot_reschedule_cancelled_item():
    state, reply, _ = waiting("S1")
    move(state.items[1], "status", "cancelled")
    before = state.model_dump()
    with pytest.raises(InvalidTransition, match="cancelled → rescheduled"):
        handle_followup(state, reply)
    assert state.model_dump() == before
