"""#9 승인·거절·정정: 코드 규칙으로 처리하고 AI는 부르지 않는다. 키 없이 가짜 모델로."""

import json
from pathlib import Path

import pytest

from reroute.agent import agent
from reroute.agent.user_events import correction
from reroute.pipeline.runner import replay
from reroute.tools.loader import load_scenario, load_trip_state
from reroute.types import Event, Proposal

EVENTS = Path(__file__).resolve().parent.parent / "sample-data/events.json"
APPROVE = Event(event_id="EVT-X", source="user", source_record_id="approve-x", trip_id="TRIP-JEJU-01",
                type="user_approved", proposal_ref="first_proposal", occurred_at="2027-05-24T15:00:00+09:00")


def scenario(sid):
    return next(s for s in json.loads(EVENTS.read_text(encoding="utf-8"))["scenarios"] if s["scenario_id"] == sid)


def lines(out):
    return {line["event_id"]: line for line in out["log"]}


@pytest.fixture
def no_ai(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("AI를 부르면 안 됨")
    monkeypatch.setattr(agent, "make_model", boom)


def test_s1_approval_applies_once_without_ai(tmp_path, monkeypatch):
    out = replay("S1", runs_dir=tmp_path)
    log = lines(out)["EVT-102"]
    assert (log["decision"], log["llm_calls"], log["tool_calls"]) == ("apply_approved", 0, [])
    state = out["final_state"]
    assert [p.status for p in state.proposals] == ["approved"]
    # #15 연결: 승인 직후 업체 대기 → EVT-103 회신으로 해결(정답 final_status·vendor_status_final)
    assert {k: v["decision"] for k, v in lines(out).items()} == scenario("S1")["expected"]["decision_per_event"]
    car = next(i for i in state.items if i.id == "CAR-1")
    assert (car.status, car.vendor_status) == ("rescheduled", "confirmed")
    monkeypatch.setattr(agent, "make_model", lambda *a, **k: pytest.fail("AI 호출"))
    again = agent.run(APPROVE, state)  # 같은 제안에 두 번째 승인 → 적용 0건
    assert (again.decision, again.reason, again.llm_calls) == ("hold", "이미 적용된 승인", 0)


def test_s5_rejection_keeps_plan(tmp_path):
    out = replay("S5", runs_dir=tmp_path)
    log = lines(out)["EVT-502"]
    assert (log["decision"], log["llm_calls"]) == ("record_rejection", 0)
    state = out["final_state"]
    assert [p.status for p in state.proposals] == ["rejected"]
    assert {i.status for i in state.items} == {"booked"}  # 기존 일정 유지
    want = scenario("S5")["expected"]["preferences_log_added"]  # #14 선호 기록 1건
    assert [{k: r[k] for k in want} for r in state.preferences_log] == [want]


def test_s4_correction_withdraws_and_late_approval_applies_nothing(tmp_path):
    out = replay("S4", runs_dir=tmp_path)
    log = lines(out)["EVT-402"]
    assert (log["decision"], log["llm_calls"]) == ("correct", 0)
    assert log["reason"].startswith("정정") and log["proposal_status"] is None  # 새 제안·초안 없음
    assert "19:25 인수 완료 예상 ≤ 20:00 마감" in log["reason"]  # #12 실제 계산, 정답 timing.pickup_done과 같음
    assert [c["source_record_id"] for c in log["citations"]] == ["msg-ke1207-c1"]
    state = out["final_state"]
    assert [p.status for p in state.proposals] == ["withdrawn"]
    late = agent.run(APPROVE, state)
    assert (late.decision, late.reason) == ("hold", "withdrawn 제안에 늦게 온 승인")
    assert [p.status for p in state.proposals] == ["withdrawn"]


def test_correction_rule_needs_pending_proposal_and_no_risk(no_ai):
    assert correction(load_scenario("S4")[1], load_trip_state()) is None  # 대기 제안 없음
    state = load_trip_state()
    state.proposals.append(Proposal(proposal_id="PRP-EVT-101", alternative_id="ALT-TAXI"))
    assert correction(load_scenario("S1")[0], state) is None  # 위험이 남아 있으면 정정 아님
    assert state.proposals[0].status == "pending_approval"


def test_reject_without_pending_proposal_holds(no_ai):
    ev = load_scenario("S5")[1]
    assert agent.run(ev, load_trip_state()).decision == "hold"


def test_reply_for_other_trip_holds_instead_of_raising(no_ai):
    ev = load_scenario("S1")[2].model_copy(update={"trip_id": "TRIP-OTHER"})
    assert agent.user_events.handle(ev, load_trip_state()).decision == "hold"
