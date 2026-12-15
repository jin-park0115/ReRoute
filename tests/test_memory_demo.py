"""#14 동일한 여행의 거절 이력만 바꿔 추천과 저장 기록을 확인한다."""

import json

import pytest
from conftest import ScriptedModel, _call

from reroute import __main__ as cli
from reroute.agent import agent
from reroute.pipeline import runner
from reroute.tools import policy
from reroute.tools.loader import load_scenario_inputs
from reroute.types import Proposal


def test_s5_snapshots_keep_the_history_at_each_event(tmp_path):
    out = runner.replay("S5", "cached", runs_dir=tmp_path)
    record = json.loads(out["path"].with_suffix(".state.json").read_text(encoding="utf-8"))
    assert record["initial"]["preferences_log"] == []
    assert record["steps"][0]["preferences_log"] == []
    entry, = record["steps"][1]["preferences_log"]
    assert (entry["reason"], entry["chosen"], entry["count"]) == ("cost_over", "ALT-LIMO", 1)
    assert entry["proposal_id"] == record["steps"][1]["proposals"][0]["proposal_id"]
    assert "preferences_log" not in out["log"][-1]


def test_memory_demo_is_offline_and_separate_from_grading(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(agent, "make_model", lambda *a, **kw: pytest.fail("시연 중 모델 호출"))
    assert cli.main(["memory-demo", "--out", str(tmp_path)]) == 0
    assert not list(tmp_path.rglob("*.jsonl"))
    path, = tmp_path.glob("*.json")
    data = json.loads(path.read_text(encoding="utf-8"))
    assert (data["budget"], data["max_transfers"]) == (50000, 1)
    steps = data["steps"]
    assert [s["recommendation_id"] for s in steps] == ["ALT-TAXI", "ALT-TAXI", "ALT-LIMO", "ALT-TAXI"]
    assert [len(s["preferences_log"]) for s in steps] == [0, 1, 2, 0]
    first, second = steps[2]["preferences_log"]
    assert first["proposal_id"] != second["proposal_id"]
    assert first["at"] != second["at"] and second["count"] == 2
    assert [p["status"] for p in steps[3]["proposals"]] == ["rejected", "rejected"]
    assert all(s["items"] == steps[0]["items"] for s in steps)
    for step in steps:
        passed = [a for a in step["shown"]["alternatives"] if a["pass"]]
        assert {a["id"] for a in passed} == {"ALT-TAXI", "ALT-LIMO"}
        assert step["recommendation_id"] == passed[0]["id"]
    assert "기억 삭제" in capsys.readouterr().out
    assert cli.main(["memory-demo", "--out", str(tmp_path)]) == 0
    assert json.loads(path.read_text(encoding="utf-8")) == data


def test_repeated_preference_reaches_proposal_and_draft():
    state, (flight, rejection) = load_scenario_inputs("S5")
    for ref in ("a", "b"):
        state.proposals.append(Proposal(proposal_id=ref, alternative_id="ALT-TAXI"))
        policy.record_rejection(state, ref, rejection.reason, rejection.chosen_instead, rejection.occurred_at)

    # 가짜 모델은 택시를 고르지만 두 번 반복된 선택이 최종 제안과 일정표에 반영된다.
    decision = agent.run(flight, state, mode="cached")
    assert decision.proposal.alternative_id == decision.alternatives[0].id == "ALT-LIMO"
    schedule = next(d for d in decision.drafts if d.kind == "schedule_diff")
    assert "리무진" in schedule.text and "5,500원" in schedule.text
    assert "2회" in decision.reason

    # 제외된 대안을 고른 모델 응답을 개인화로 덮어 승인 가능한 제안으로 바꾸지 않는다.
    invalid = _call("AgentOutput", {"decision": "intervene", "reason": "x", "alternative_id": "ALT-BUS"})
    blocked = agent.run(flight, state, mode="cached", model=ScriptedModel(messages=iter([invalid])))
    assert blocked.decision == "hold" and blocked.proposal is None

    # 리무진이 체크인 마감을 넘기면 선호가 있어도 제외한다.
    hotel = next(i for i in state.items if i.type == "hotel")
    hotel.checkin_until = "2027-05-24T22:00:00+09:00"
    assert agent.run(flight, state, mode="cached").proposal.alternative_id == "ALT-TAXI"
    hotel.checkin_until = "2027-05-24T23:00:00+09:00"
    assert policy.clear_memory(state.trip_id, state=state) == 2
    assert agent.run(flight, state, mode="cached").proposal.alternative_id == "ALT-TAXI"
