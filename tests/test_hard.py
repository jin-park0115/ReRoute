"""#108 경유·복수 예약·복원. 실행 입력과 채점 정답을 분리한다."""

import json
from datetime import timedelta

import pytest
from conftest import ScriptedModel, _call
from langchain_core.messages import ToolMessage

from eval import baseline
from eval.check_scenarios import answer_keys
from eval.grade import grade
from reroute.agent import agent, tools_read
from reroute.gates.prefilter import gate_in
from reroute.gates.recheck import recheck
from reroute.pipeline import runner
from reroute.tools import calc, followup, policy
from reroute.tools.loader import (
    apply_overrides,
    load_all_scenarios,
    load_scenario_inputs,
    load_trip_state,
)
from reroute.types import TripState

IDS = ["S16", "S17", "S18", "S19", "E30", "E31", "E32", "E33", "E34", "E35"]


class ToolModel(ScriptedModel):
    """정답을 보지 않고 도구가 반환한 통과 후보만 선택한다."""

    cites: list[dict] | None = None  # 없으면 conftest가 알림 원문만 인용

    def _generate(self, messages, *args, **kwargs):
        last = messages[-1]
        if isinstance(last, ToolMessage) and last.name == "find_alternatives":
            rows = json.loads(last.content) if isinstance(last.content, str) else last.content
            choice = next((a["id"] for a in rows if a["pass"]), None)
            self.messages = iter([_call("AgentOutput", {
                "decision": "intervene", "reason": "일정 영향 확인", "alternative_id": choice,
                **({"citations": self.cites} if self.cites is not None else {}),
            }, "3")])
        return super()._generate(messages, *args, **kwargs)


def model(*args, **kwargs):
    return ToolModel(messages=iter([_call("propagate_delay"), _call("find_alternatives", i="2")]))


@pytest.mark.parametrize("sid", IDS)
def test_hard_scenario(sid, monkeypatch, tmp_path):
    monkeypatch.setattr(agent, "make_model", model)
    out = runner.replay(sid, runs_dir=tmp_path)
    state, events = load_scenario_inputs(sid)
    row = next(s for s in load_all_scenarios("dev" if sid.startswith("S") else "eval") if s["scenario_id"] == sid)
    initial = baseline.apply_overrides(load_trip_state().model_dump(mode="json"), row["state_overrides"])
    assert TripState.model_validate(initial) == state
    assert not list(answer_keys([initial, *[e.model_dump() for e in events]]))
    if sid == "S18":
        reason = _reservation_retry(monkeypatch).reason
        assert "근거 인용 재시도" in reason and "CAR-1" in reason and "CAR-2" in reason
    result = grade(row, out["log"])
    assert result["correct"] and result["at_risk_match"], result
    assert not result["missing_required_citations"] and not result["unsupported_claims"]
    assert not result["false_alarm"] and not result["duplicate"]
    expected, final = row["expected"], out["final_state"]
    assert [p.status for p in final.proposals] == ([expected["proposal_status_final"]]
                                                 if expected["proposal_status_final"] else [])
    times = calc.propagate_delay(state, events[0]).new_times
    for key, when in expected.get("times_by_item", {}).items():
        assert times[key].isoformat() == when
    if expected["category"] == "silent":
        assert sum(line["llm_calls"] for line in out["log"]) == 0
    if "vendor_by_item" in expected:
        assert {i.id: getattr(i, "vendor_status", "not_requested") for i in final.items
                if i.type == "rental"} == expected["vendor_by_item"]
        steps = json.loads(out["path"].with_suffix(".state.json").read_text(encoding="utf-8"))["steps"]
        targets = [i for i, status in expected["vendor_by_item"].items() if status != "not_requested"]
        requests = [d for s in steps for d in s["shown"]["drafts"] if d["kind"] == "vendor_request"]
        assert [d["item_id"] for d in requests] == final.proposals[0].rental_item_ids == targets
        for draft in requests:
            car = next(i for i in state.items if i.id == draft["item_id"])
            assert car.name in draft["text"]
        assert final.proposals[0].source_event_id == next(s["after_event"] for s in steps if s["proposals"])
    if any(getattr(e, "restart_before", False) for e in events):
        assert not tools_read.sources()


def proposed(sid):
    state, (notice, approval, *_) = load_scenario_inputs(sid)
    assert gate_in(notice, state)["pass"]
    decision = agent.run(notice, state, model=model())
    state.proposals.append(decision.proposal)
    return TripState.model_validate_json(state.model_dump_json()), approval


def test_connection_without_transfer_time_needs_confirmation():
    state, (event,) = load_scenario_inputs("S16")
    state.legs[-1]["travel_min"] = None
    assert gate_in(event, state)["pass"]
    decision = agent.run(event, state, model=model())
    assert decision.decision == "hold" and decision.llm_calls == 0


def test_other_flight_does_not_make_a_proposal_stale():
    state, (other, notice, approval) = load_scenario_inputs("E32")
    assert gate_in(notice, state)["pass"]
    proposal = agent.run(notice, state, model=model()).proposal
    proposal.proposal_id = "opaque"
    state.proposals.append(proposal)
    other.occurred_at = notice.occurred_at + timedelta(seconds=1)
    gate = gate_in(other, state)
    if gate["pass"]:
        agent.run(other, state, model=model())
    assert proposal.status == "pending_approval"
    assert gate["decision"] == "silent_no_impact"
    assert recheck(proposal, state)["ok"]
    assert agent.run(approval, state).decision == "apply_approved"


def test_correction_only_withdraws_matching_proposals():
    state, (other, notice, _) = load_scenario_inputs("E32")
    assert gate_in(notice, state)["pass"]
    proposal = agent.run(notice, state, model=model()).proposal
    state.proposals.append(proposal)
    other.occurred_at = notice.occurred_at + timedelta(seconds=1)
    gate_in(other, state)
    second = proposal.model_copy(update={"proposal_id": "other", "source_event_id": other.event_id})
    state.proposals.append(second)
    change = other.model_copy(update={
        "event_id": "rr-update", "source_record_id": "rr2",
        "occurred_at": other.occurred_at + timedelta(minutes=1),
        "before": other.after, "after": other.before, "body": "RR710 부산 도착 시각 정정",
    })
    assert gate_in(change, state)["pass"]
    result = agent.run(change, state, model=model())
    assert (result.decision, result.llm_calls) == ("correct", 0)
    assert second.status == "withdrawn" and proposal.status == "pending_approval"


@pytest.mark.parametrize("field", ["trip_id", "flight_date"])
def test_correction_does_not_cross_trip_or_date(field):
    state, (notice, corrected) = load_scenario_inputs("S4")
    assert gate_in(notice, state)["pass"]
    proposal = agent.run(notice, state, model=model()).proposal
    state.proposals.append(proposal)
    state.notified[0]["key"][field] = "other" if field == "trip_id" else "2027-05-23"
    assert gate_in(corrected, state)["decision"] == "silent_no_impact"
    assert agent.user_events.correction(corrected, state) is None
    assert proposal.status == "pending_approval"


@pytest.mark.parametrize("minute,waiting", [(59, True), (60, False), (65, False)])
def test_rental_cutoff_does_not_block_transport(minute, waiting):
    state, approval = proposed("S1")
    approval.occurred_at = approval.occurred_at.replace(hour=21, minute=0) + timedelta(minutes=minute)
    decision = agent.run(approval, state)
    assert decision.decision == "apply_approved" and state.proposals[0].status == "approved"
    car = next(i for i in state.items if i.type == "rental")
    if waiting:
        assert car.vendor_status == "waiting"
    else:
        assert "회신 마감" in decision.reason and not hasattr(car, "vendor_status")
        assert not hasattr(car, "vendor_proposal_id") and car.status == "booked"
    assert agent.run(approval, state).decision == "hold"


def test_expired_vehicle_does_not_hide_ambiguity_or_start_partial_requests():
    state, approval = proposed("S18")
    approval.occurred_at = approval.occurred_at.replace(hour=22, minute=5)
    state.proposals[0].rental_item_ids = ["CAR-1", "missing"]
    assert agent.run(approval, state).decision == "hold"
    assert state.proposals[0].status == "pending_approval"
    state.proposals[0].rental_item_ids = ["CAR-1", "CAR-2"]
    state.items[-1].pickup_at = "2027-05-25T19:15:00+09:00"
    assert agent.run(approval, state).decision == "apply_approved"
    assert not any(hasattr(i, "vendor_status") for i in state.items)


def test_transfer_hold_does_not_depend_on_text(monkeypatch):
    state, (notice,) = load_scenario_inputs("S16")
    state.legs[-1]["travel_min"] = None
    calculate = calc.propagate_delay

    def reworded(*args):
        impact = calculate(*args)
        impact.calc_steps = ["다음 비행기까지 걸리는 시간을 알려 주세요"]
        return impact

    monkeypatch.setattr(calc, "propagate_delay", reworded)
    assert gate_in(notice, state)["pass"]
    result = agent.run(notice, state, model=model())
    assert (result.decision, result.llm_calls) == ("hold", 0)


def test_only_appointment_is_at_risk():
    state, (notice, approval, _) = load_scenario_inputs("S1")
    state.items[1].open_24h = True
    assert gate_in(notice, state)["pass"]
    change = agent.run(notice, state, model=model())
    state.proposals.append(change.proposal)
    assert change.proposal.rental_item_ids == []
    assert agent.run(approval, state).decision == "apply_approved"
    assert not hasattr(state.items[1], "vendor_status")


def test_opaque_proposal_id_and_invalid_explicit_source():
    state, approval = proposed("S17")
    proposal = state.proposals[0]
    proposal.proposal_id = "opaque"
    assert recheck(proposal, state)["ok"] and policy.recheck_after_options(state)[0]["valid"]
    assert agent.run(approval, state).decision == "apply_approved"
    assert next(i for i in state.items if i.id == "CAR-2").vendor_proposal_id == "opaque"
    state, approval = proposed("S17")
    state.proposals[0].source_event_id = "missing"
    assert not policy.recheck_after_options(state)[0]["valid"]
    assert agent.run(approval, state).decision == "hold"


def test_opaque_flight_id_still_rechecks_the_stored_offer():
    state, approval = proposed("S8")
    state.proposals[0].proposal_id = "opaque"
    assert policy.recheck_after_options(state)[0]["valid"]
    assert agent.run(approval, state).decision == "apply_approved"


@pytest.mark.parametrize("targets", [None, ["CAR-1", "missing"], ["CAR-2", "CAR-2"]])
def test_unclear_targets_never_apply_partially(targets):
    state, approval = proposed("S18")
    state.proposals[0].rental_item_ids = targets
    before = state.model_dump()
    assert agent.run(approval, state).decision == "hold"
    assert state.model_dump() == before


def test_unrelated_vendor_cannot_be_registered():
    state, approval = proposed("S17")
    assert agent.run(approval, state).decision == "apply_approved"
    with pytest.raises(ValueError, match="대상"):
        followup.register_followup(state, "CAR-1", "first_proposal", approval.occurred_at)


def _reservation_retry(monkeypatch):
    monkeypatch.setattr(tools_read, "_RECORDS", {})
    state, (notice, _, reply, _) = load_scenario_inputs("S18")
    for car in reversed([i for i in state.items if i.type == "rental"]):
        tools_read.register_event(reply.model_copy(update={
            "source_record_id": car.id, "item": car.id, "date": "2027-05-24",
            "body": f"예약 {car.reservation_id} 접수",
        }))
    assert gate_in(notice, state)["pass"]
    # 하위 모델은 알림만 인용 → 두 예약 원문 누락이라 상위 모델로 1회 재시도(#152), 상위 모델은 셋 다 인용
    cites = [{"source_record_id": notice.source_record_id, "quote": "KE1207"},
             *({"source_record_id": c, "quote": "접수"} for c in ("CAR-1", "CAR-2"))]
    large = model()
    large.cites = cites
    return agent.run(notice, state, model=model(), large_model=large)


def test_reservations_keep_their_own_sources(monkeypatch):
    result = _reservation_retry(monkeypatch)
    assert "근거 인용 재시도 1회" in result.reason
    assert result.proposal.rental_item_ids == ["CAR-1", "CAR-2"]
    for request in (d for d in result.drafts if d.kind == "vendor_request"):
        assert request.citations[-1].source_record_id == request.item_id


@pytest.mark.parametrize("changes", [
    {"add_items": [load_trip_state().items[1].model_dump()]},
    {"add_legs": [{"from": "FLT-1", "to": "missing"}]},
    {"add_legs": [{"from": "FLT-1", "to": "TKT-1", "travel_min": -1}]},
    {"add_items": [{"id": "CAR-9", "type": "rental", "meta": {"expected": {}}}]},
    {"items.FLT-1.depart": "2027-05-24T16:30:00"},
])
def test_invalid_itinerary(changes):
    with pytest.raises(ValueError):
        apply_overrides(load_trip_state().model_dump(), changes)


@pytest.mark.parametrize("sid", ["S8", "S9"])
def test_flight_retry_reason(sid):
    state, events = load_scenario_inputs(sid)
    assert gate_in(events[0], state)["pass"]
    small = model()
    small.cites = []
    d = agent.run(events[0], state, model=small, large_model=model())
    assert d.decision == "intervene" and d.llm_calls == 6
    assert d.impact.calc_steps and " · ".join(d.impact.calc_steps) in d.reason
    assert "근거 인용 재시도" in d.reason
