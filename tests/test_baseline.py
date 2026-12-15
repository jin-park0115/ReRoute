"""도구 없는 일반 LLM 실행기와 채점기의 연결을 각본 모델로 검증한다."""

import json
from copy import deepcopy
from datetime import datetime, timedelta

import pytest
from conftest import ScriptedModel
from langchain_core.messages import AIMessage

from eval import baseline, grade
from reroute.agent.cache import CacheMiss, FileLLMCache
from reroute.tools.loader import load_all_scenarios, load_trip_state
from reroute.types import RunLogLine


def scripted(*decisions):
    return ScriptedModel(messages=iter(
        AIMessage(content="", tool_calls=[{
            "name": "BaselineOutput", "args": {"decision": decision, "reason": "각본 판단"}, "id": str(i),
        }])
        for i, decision in enumerate(decisions, start=1)
    ))


def test_apply_overrides():
    state = load_trip_state().model_dump(mode="json")
    original = deepcopy(state)
    changed = baseline.apply_overrides(state, {"traveler.checked_bag": False, "items.CAR-1.closes": None})
    assert changed["traveler"]["checked_bag"] is False
    assert next(item for item in changed["items"] if item["id"] == "CAR-1")["closes"] is None
    assert state == original


def test_model_inputs_all_scenarios(monkeypatch):
    scenarios = baseline.load_scenarios()  # 트랙 파일까지 공통 로더로(#105)
    assert [g for g, _ in scenarios].count("dev") == len(load_all_scenarios("dev")) >= 7
    assert [g for g, _ in scenarios].count("eval") == len(load_all_scenarios("eval")) >= 17
    original = baseline.build_messages
    captured = []

    def capture(state, history, event):
        messages = original(state, history, event)
        assert [m.type for m in messages] == ["system", "human"]
        content = "\n".join(m.content for m in messages)
        assert all(key not in content for key in ("expected", "decision_per_event", "alert_expected"))
        captured.append(json.loads(messages[1].content))
        return messages

    monkeypatch.setattr(baseline, "build_messages", capture)
    for _, scenario in scenarios:
        captured.clear()
        events = scenario["events"]
        baseline.run_scenario(scenario, scripted(*["hold"] * len(events)), "replay", "fake")
        assert [m["이번 이벤트"] for m in captured] == events
        for i, message in enumerate(captured):
            history = message["이전 이벤트와 판단"]
            assert [h["event"] for h in history] == events[:i]
            assert all(h["decision"] == "hold" and h["reason"] == "각본 판단" for h in history)


def test_event_rejects_expected():
    with pytest.raises(ValueError, match="expected"):
        baseline.build_messages({}, [], {"expected": None})


def test_s1_run_log_lines():
    (_, scenario), = baseline.load_scenarios(ids=["S1"])
    decisions = ["intervene", "apply_approved", "resume_resolved"]
    lines = baseline.run_scenario(scenario, scripted(*decisions), "replay", "fake")
    assert [line["decision"] for line in lines] == decisions
    assert [line["event_id"] for line in lines] == [event["event_id"] for event in scenario["events"]]
    for line in lines:
        record = RunLogLine.model_validate(line)
        assert record.ts.utcoffset() == timedelta(0)
        assert record.tool_calls == [] and record.llm_calls == 1 and record.proposal_status is None
        assert (line["runner"], line["model"], line["prompt_version"]) == ("baseline", "fake", "baseline-v1")


def test_logs_can_be_graded(tmp_path):
    model = scripted("intervene", "apply_approved", "resume_resolved", "hold")
    meta = baseline.run_baseline(("dev", "eval"), ["S1", "E03"], "replay", tmp_path, model)
    assert meta["scenarios_run"] == ["S1", "E03"] and meta["llm_calls"] == 4
    assert meta["skipped"] == []
    assert datetime.fromisoformat(meta["started_at"]) <= datetime.fromisoformat(meta["finished_at"])
    meta_file, = tmp_path.glob("baseline-meta-*.json")
    assert json.loads(meta_file.read_text(encoding="utf-8")) == meta
    report = grade.summarize(grade.load_results(tmp_path))
    for group, sid in [("dev", "S1"), ("eval", "E03")]:
        row, = [r for r in report["sets"][group]["rows"] if r["scenario_id"] == sid]
        assert row["run_id"].startswith(f"{sid}-") and row["correct"] is True


def test_failed_scenario_discards_partial_log_and_continues(tmp_path):
    # 두 번째 응답에서 파싱 실패. 다음 시나리오에서는 정상 응답한다.
    model = scripted("intervene", "invalid", "hold")
    meta = baseline.run_baseline(("dev", "eval"), ["S1", "E03"], "replay", tmp_path, model)
    assert not list(tmp_path.glob("S1-*.jsonl"))
    assert meta["scenarios_run"] == ["E03"] and meta["llm_calls"] == 3
    skipped, = meta["skipped"]
    assert skipped["scenario_id"] == "S1" and "ValidationError:" in skipped["reason"]


def test_cached_miss_skips_scenario(tmp_path):
    model = ScriptedModel(messages=iter([]), cache=FileLLMCache(tmp_path / "cache", read_only=True))
    meta = baseline.run_baseline(("dev",), ["S1"], "cached", tmp_path, model)
    assert meta["scenarios_run"] == [] and not list(tmp_path.glob("*.jsonl"))
    skipped, = meta["skipped"]
    assert skipped["scenario_id"] == "S1" and CacheMiss.__name__ in skipped["reason"]


def test_dry_run_never_creates_model(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(baseline, "make_model", lambda mode: pytest.fail("모델 생성"))
    baseline.main(["--scenario", "S1", "--scenario", "E03", "--dry-run", "--out", str(tmp_path)])
    output = capsys.readouterr().out
    assert "시나리오 2개" in output and "예상 호출 4회" in output
    assert not list(tmp_path.iterdir())
