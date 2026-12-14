"""#20 상태 전환·승인 직전 재확인 완료 기준. 모델 호출 없음."""

import json
from pathlib import Path

import pytest

from reroute.gates.prefilter import gate_in
from reroute.gates.recheck import recheck
from reroute.pipeline.state import InvalidTransition, approve, move, reject, withdraw
from reroute.tools.loader import load_trip_state
from reroute.types import Event, Proposal

ROOT = Path(__file__).resolve().parent.parent


def scenario(scenario_id):
    path = ROOT / ("eval/scenarios_eval.json" if scenario_id.startswith("E") else "sample-data/events.json")
    return next(s for s in json.loads(path.read_text(encoding="utf-8"))["scenarios"]
                if s["scenario_id"] == scenario_id)


def expected(scenario_id):
    return scenario(scenario_id)["expected"]


def seen(scenario_id, *event_ids):
    """기본 여행 상태에서 이벤트들을 관문에 통과시키고, 첫 이벤트로 만든 대기 제안을 붙인다."""
    state = load_trip_state()
    by_id = {e["event_id"]: e for e in scenario(scenario_id)["events"]}
    for eid in event_ids:
        gate_in(Event.model_validate(by_id[eid]), state)
    state.proposals.append(Proposal(proposal_id=f"PRP-{event_ids[0]}", alternative_id="ALT-TAXI"))
    return state


def car_of(state):
    return next(i for i in state.items if i.id == "CAR-1")


@pytest.mark.parametrize(("field", "now", "to"), [
    ("status", "approved", "withdrawn"),
    ("status", "withdrawn", "approved"),
    ("status", "rejected", "pending_approval"),
])
def test_proposal_bad_transition_raises(field, now, to):
    p = Proposal(proposal_id="PRP-X", alternative_id="ALT-TAXI", status=now)
    with pytest.raises(InvalidTransition):
        move(p, field, to)


def test_item_and_vendor_transitions():
    state = load_trip_state()
    car = car_of(state)
    with pytest.raises(InvalidTransition):
        move(car, "status", "rescheduled")  # booked에서 바로 해결로 건너뛸 수 없음
    with pytest.raises(InvalidTransition):
        move(car, "vendor_status", "confirmed")  # 요청 전에 확정 불가
    move(car, "status", "at_risk")
    move(car, "vendor_status", "waiting")
    move(car, "vendor_status", "confirmed")
    move(car, "status", "rescheduled")
    assert (car.status, car.vendor_status) == ("rescheduled", "confirmed")
    with pytest.raises(InvalidTransition):
        move(car, "vendor_status", "timeout")  # 확정 뒤 기한 초과로 되돌릴 수 없음


@pytest.mark.parametrize("final", ["confirmed", "declined", "timeout"])
def test_vendor_final_values_match_answers(final):
    sid = {"confirmed": "E16", "declined": "E15", "timeout": "E14"}[final]
    assert expected(sid)["vendor_status_final"] == final
    state = load_trip_state()
    car = car_of(state)
    move(car, "vendor_status", "waiting")
    move(car, "vendor_status", final)


def test_s1_approval_applies_once():
    state = seen("S1", "EVT-101")
    assert approve(state, "first_proposal") == (True, "승인 적용")
    assert approve(state, "first_proposal") == (False, "이미 적용된 승인")
    assert state.proposals[0].status == expected("S1")["proposal_status_final"] == "approved"


@pytest.mark.parametrize(("sid", "first", "correction"), [("S4", "EVT-401", "EVT-402"),
                                                         ("E13", "EVT-E13-1", "EVT-E13-2")])
def test_approval_after_correction_withdraws(sid, first, correction):
    state = seen(sid, first, correction)
    check = recheck(state.proposals[0], state)
    assert (check["ok"], check["changed"]) == (False, True)
    applied, reason = approve(state, "first_proposal")
    assert not applied and correction in reason
    assert state.proposals[0].status == expected(sid)["proposal_status_final"] == "withdrawn"


def test_late_approval_on_withdrawn_or_rejected_applies_nothing():
    state = seen("S4", "EVT-401")
    withdraw(state, "first_proposal")
    assert approve(state, "first_proposal") == (False, "withdrawn 제안에 늦게 온 승인")
    state = seen("S5", "EVT-501")
    reject(state, "first_proposal")
    assert state.proposals[0].status == expected("S5")["proposal_status_final"] == "rejected"
    assert approve(state, "first_proposal")[0] is False


def test_unverifiable_source_holds():
    state = load_trip_state()  # 관문을 거치지 않아 근거 기록이 없음
    state.proposals.append(Proposal(proposal_id="PRP-EVT-101", alternative_id="ALT-TAXI"))
    assert approve(state, "first_proposal") == (False, "제안 근거 원문 확인 불가")
    assert state.proposals[0].status == "pending_approval"


def test_no_proposal_to_approve():
    state = load_trip_state()
    assert approve(state, "first_proposal") == (False, "승인할 제안 없음")
    with pytest.raises(InvalidTransition):
        reject(state, "first_proposal")
