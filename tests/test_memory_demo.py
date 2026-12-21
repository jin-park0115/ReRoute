"""#14 동일한 여행의 거절 이력만 바꿔 추천과 저장 기록을 확인한다."""

import json
import os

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


def test_memory_agent_reads_tools_without_openai_or_upload(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("LANGSMITH_TRACING", "true")
    monkeypatch.setenv("LANGSMITH_API_KEY", "test-disabled")
    monkeypatch.setattr(agent, "make_model", lambda *a, **kw: pytest.fail("유료 모델 사용"))
    from langsmith import Client

    monkeypatch.setattr(Client, "create_run", lambda *a, **kw: pytest.fail("무단 업로드"))
    assert cli.main(["memory-demo", "--mode", "scripted", "--out", str(tmp_path)]) == 0
    data = json.loads((tmp_path / "S5-memory-scripted.json").read_text(encoding="utf-8"))
    assert data["mode"] == "scripted" and data["trace_id"] is None
    steps = data["steps"]
    assert [s["recommendation_id"] for s in steps] == ["ALT-TAXI", "ALT-TAXI", "ALT-LIMO", "ALT-TAXI"]
    assert [len(s["preferences_log"]) for s in steps] == [0, 1, 2, 0]
    for step in steps:
        assert {"get_trip_state", "get_user_policy", "find_alternatives"} <= set(step["tool_calls"])
        assert step["recommendation_id"] == step["shown"]["alternatives"][0]["id"]
        assert step["shown"]["drafts"][0]["kind"] == "schedule_diff"
    assert "리무진" in steps[2]["shown"]["drafts"][0]["text"]
    assert len({p["proposal_id"] for p in steps[-1]["proposals"]}) == 2
    assert not list(tmp_path.glob("*.jsonl"))


def test_demo_missing_credentials_stops_before_running(tmp_path, monkeypatch):
    monkeypatch.setattr(agent, "run", lambda *a, **kw: pytest.fail("설정 오류 시 실행 금지"))
    monkeypatch.delenv("LANGSMITH_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    for args in (["--mode", "scripted", "--langsmith"], ["--mode", "replay"]):
        assert cli.main(["memory-demo", "--out", str(tmp_path), *args]) == 2
    assert not list(tmp_path.glob("*.json"))


def test_replay_routes_to_configured_model_and_does_not_publish(tmp_path, monkeypatch):
    from reroute.agent.memory_model import MemoryDemoModel

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("OPENAI_API_KEY", "test-only")
    modes = []

    def fake_model(mode, ambiguous):
        modes.append(mode)
        return MemoryDemoModel()

    monkeypatch.setattr(agent, "make_model", fake_model)
    assert cli.main(["memory-demo", "--mode", "replay", "--out", str(tmp_path)]) == 0
    assert modes == ["replay"] * 4
    data = json.loads((tmp_path / "S5-memory-replay.json").read_text(encoding="utf-8"))
    assert data["trace_id"] is None and data["mode"] == "replay"


@pytest.fixture
def trace_env(monkeypatch):
    from langsmith import utils

    for key in ("LANGSMITH_PROJECT", "LANGCHAIN_PROJECT", "LANGCHAIN_SESSION", "LANGSMITH_SESSION",
                "HOSTED_LANGSERVE_PROJECT_NAME", "LANGSMITH_AGENT_ID", "LANGSMITH_AGENT_ENVIRONMENT"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("LANGSMITH_TRACING", "true")
    monkeypatch.setenv("LANGSMITH_API_KEY", "test-only")
    # SDK는 환경변수 조회를 캐시한다. 테스트마다 별도 프로세스처럼 시작한다.
    utils.get_env_var.cache_clear()
    utils.get_tracer_project.cache_clear()
    yield
    utils.get_env_var.cache_clear()
    utils.get_tracer_project.cache_clear()


@pytest.mark.parametrize("destination", ["memory-test", "agent", None])
def test_one_trace_for_four_comparisons(tmp_path, monkeypatch, trace_env, destination, capsys):
    from langsmith import Client

    from reroute.pipeline import memory_demo

    if destination == "agent":
        monkeypatch.setenv("LANGSMITH_AGENT_ID", "reroute")
        monkeypatch.setenv("LANGSMITH_AGENT_ENVIRONMENT", "local")
    elif destination:
        monkeypatch.setenv("LANGSMITH_PROJECT", destination)
    monkeypatch.setattr(agent, "make_model", lambda *a, **kw: pytest.fail("유료 호출"))
    runs = {}

    def create(self, **kwargs):
        runs[str(kwargs["id"])] = kwargs

    def update(self, run_id, **kwargs):
        runs[str(run_id)].update(kwargs)

    monkeypatch.setattr(Client, "create_run", create)
    monkeypatch.setattr(Client, "update_run", update)
    monkeypatch.setattr(memory_demo, "Client", lambda: Client(auto_batch_tracing=False))
    assert cli.main(["memory-demo", "--langsmith", "--out", str(tmp_path)]) == 0
    record = json.loads((tmp_path / "S5-memory-scripted.json").read_text(encoding="utf-8"))
    root_id = record["trace_id"]
    root = runs[root_id]
    if destination == "agent":
        assert root["address"] == {"kind": "AGENT", "id": "reroute", "environment": "LOCAL"}
        assert not root.get("session_name") and "reroute" in capsys.readouterr().out
    else:
        assert root["session_name"] == (destination or "reroute-dev")
        assert not root.get("address")
    assert os.getenv("LANGSMITH_PROJECT") == ("memory-test" if destination == "memory-test" else None)
    assert "TEST" in root["name"] and "scripted" in root["tags"]
    assert [s["history_size"] for s in root["outputs"]["steps"]] == [0, 1, 2, 0]
    assert all(str(r["trace_id"]) == root_id for r in runs.values())
    assert sum(str(r.get("parent_run_id")) == root_id for r in runs.values()) == 4
    for tool in ("get_trip_state", "get_user_policy", "find_alternatives"):
        assert sum(r["run_type"] == "tool" and r["name"] == tool for r in runs.values()) == 4


@pytest.mark.parametrize("project,agent_id", [(None, "reroute"), ("explicit", None), (None, None)])
def test_agent_run_destination_is_scoped(monkeypatch, trace_env, project, agent_id):
    from langsmith.address import resolve_destination
    from langsmith.run_helpers import get_tracing_context

    if project:
        monkeypatch.setenv("LANGSMITH_PROJECT", project)
    if agent_id:
        monkeypatch.setenv("LANGSMITH_AGENT_ID", agent_id)
        monkeypatch.setenv("LANGSMITH_AGENT_ENVIRONMENT", "local")

    class Probe:
        def invoke(self, inputs, config):
            ctx = get_tracing_context()
            name, address = resolve_destination(ctx["project_name"], ctx["address"])
            if agent_id:
                assert name is None and address["id"] == agent_id and address["environment"] == "LOCAL"
            else:
                assert name == (project or "reroute-dev") and address is None
            return {"messages": [], "structured_response": "ok"}

    assert agent.run_event(Probe(), "test")["decision"] == "ok"
    assert os.getenv("LANGSMITH_PROJECT") == project
    assert get_tracing_context()["project_name"] is None


@pytest.mark.parametrize("project,env", [("explicit", "local"), (None, None)])
def test_demo_invalid_destination_stops_before_publish(tmp_path, monkeypatch, trace_env, project, env):
    from reroute.pipeline import memory_demo

    monkeypatch.setenv("LANGSMITH_AGENT_ID", "reroute")
    if env:
        monkeypatch.setenv("LANGSMITH_AGENT_ENVIRONMENT", env)
    if project:
        monkeypatch.setenv("LANGSMITH_PROJECT", project)
    monkeypatch.setattr(memory_demo, "Client", lambda: pytest.fail("잘못된 설정에서 전송 시도"))
    assert cli.main(["memory-demo", "--langsmith", "--out", str(tmp_path)]) == 2


def test_private_and_parent_trace_contexts_take_precedence(trace_env, monkeypatch):
    from langsmith import tracing_context
    from langsmith.run_helpers import get_tracing_context

    from reroute.agent import config

    monkeypatch.setenv("LANGSMITH_AGENT_ID", "reroute")
    monkeypatch.setenv("LANGSMITH_AGENT_ENVIRONMENT", "local")
    with tracing_context(enabled=False), config.trace_scope():
        assert get_tracing_context()["enabled"] is False
        assert config.trace_callbacks() == []
    with tracing_context(project_name="parent"), config.trace_scope():
        assert get_tracing_context()["project_name"] == "parent"
        assert not get_tracing_context()["address"]


def test_invalid_agent_destination_suppresses_only_tracing(trace_env, monkeypatch):
    from langsmith.run_helpers import get_tracing_context

    from reroute.agent import config

    monkeypatch.setenv("LANGSMITH_AGENT_ID", "reroute")
    with pytest.warns(UserWarning, match="LANGSMITH_AGENT_ENVIRONMENT"):
        scope = config.trace_scope()
    with scope:
        assert get_tracing_context()["enabled"] is False
        assert config.trace_callbacks() == []
    assert "LANGSMITH_PROJECT" not in os.environ
