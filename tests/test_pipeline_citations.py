"""#19 원문 검증을 통과한 초안과 근거만 실행 기록에 남긴다."""

import json
from pathlib import Path

import pytest
from conftest import ScriptedModel, _call

from eval.grade import grade
from reroute.agent import agent, tools_read
from reroute.pipeline.runner import replay
from reroute.tools.loader import load_scenario_inputs
from reroute.types import Citation


@pytest.mark.parametrize("sid", ["S1", "E15", "E16"])
def test_saved_citations_cover_flight_and_reply(sid, tmp_path):
    path = "sample-data/events.json" if sid == "S1" else "eval/scenarios_eval.json"
    data = json.loads((Path(__file__).resolve().parents[1] / path).read_text(encoding="utf-8"))
    scenario = next(s for s in data["scenarios"] if s["scenario_id"] == sid)
    out = replay(sid, "cached", runs_dir=tmp_path)
    lines = [json.loads(line) for line in out["path"].read_text(encoding="utf-8").splitlines()]
    result = grade(scenario, lines)
    assert result["correct"] and result["unsupported_claims"] == 0
    assert result["missing_required_citations"] == []
    assert len(lines[0]["citations"]) == 1  # 세 초안이 같은 항공편 원문을 인용


def test_computed_time_cannot_be_quoted_in_a_draft(monkeypatch, tmp_path):
    build = agent.build_drafts

    def bad_quote(event, *args):
        drafts = build(event, *args)
        notice = next(d for d in drafts if d.kind == "late_notice")
        notice.citations.append(Citation(source_record_id=event.source_record_id, quote="21:05"))
        return drafts

    monkeypatch.setattr(agent, "build_drafts", bad_quote)
    out = replay("S1", "cached", runs_dir=tmp_path)
    record = json.loads(out["path"].with_suffix(".state.json").read_text(encoding="utf-8"))
    shown = record["steps"][0]["shown"]
    assert [d["kind"] for d in shown["drafts"]] == ["schedule_diff", "vendor_request"]
    assert "21:05" in " ".join(shown["impact"]["calc_steps"])
    reason = out["log"][0]["reason"]
    assert "late_notice" in reason and "quote_not_found" in reason and "msg-ke1207-a1" in reason
    assert all(c["quote"] != "21:05" for c in out["log"][0]["citations"])


@pytest.mark.parametrize("mismatch", [None, "reservation_id", "branch", "date", "item", "trip_id", "sender_verified"])
def test_vendor_source_must_match_current_booking(monkeypatch, mismatch):
    monkeypatch.setattr(tools_read, "_RECORDS", {})
    state, (flight, _, reply) = load_scenario_inputs("S1")
    car = next(i for i in state.items if i.type == "rental")
    car.reservation_id = "BR-0524"
    car.branch = "제주공항점"
    fields = {"branch": car.branch, "date": "2027-05-24"}
    if mismatch == "reservation_id":
        fields["body"] = reply.body.replace("BR-0524", "BR-0525")
    elif mismatch == "sender_verified":
        fields["sender_verified"] = False
    elif mismatch:
        fields[mismatch] = "other"
    tools_read.register_event(reply.model_copy(update=fields))
    response = _call("AgentOutput", {
        "decision": "intervene", "reason": "지연", "alternative_id": "ALT-TAXI",
        "citations": [{"source_record_id": reply.source_record_id, "quote": "픽업을"},
                      {"source_record_id": flight.source_record_id, "quote": "20:30"}],  # 알림 인용은 필수(#152)
    })
    decision = agent.run(flight, state, model=ScriptedModel(messages=iter([response])))
    assert {d.kind for d in decision.drafts} >= {"schedule_diff", "late_notice"}
    if mismatch:
        assert "vendor_request" not in [d.kind for d in decision.drafts]
        assert decision.proposal is None
        assert reply.source_record_id in decision.reason
        assert "context_mismatch" in decision.reason
        assert all(c.source_record_id != reply.source_record_id for c in decision.citations)
    else:
        assert decision.proposal is not None
        assert any(c.quote == "예약 BR-0524" for c in decision.citations)
