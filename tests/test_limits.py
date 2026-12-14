"""#10: 호출 상한·로컬 트레이스, #11: 응답 기록·재생. 실제 모델·키 없이 돈다."""

import pytest
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage
from langchain_core.tools import tool
from pydantic import BaseModel

from reroute.agent import config
from reroute.agent.agent import build_agent, run_event
from reroute.agent.cache import CacheMiss, FileLLMCache


class FakeToolModel(GenericFakeChatModel):
    def bind_tools(self, tools, **kwargs):
        return self


class FakeDecision(BaseModel):  # #3의 Decision 확정 전 임시
    decision: str


@tool
def get_trip_state() -> str:
    """현재 여행 상태를 읽는다."""
    return "{}"


def tool_call(name, args=None, i="1"):
    return AIMessage(content="", tool_calls=[{"name": name, "args": args or {}, "id": i}])


@pytest.fixture(autouse=True)
def no_langsmith(monkeypatch, tmp_path):
    monkeypatch.delenv("LANGSMITH_API_KEY", raising=False)
    monkeypatch.delenv("LANGSMITH_TRACING", raising=False)
    monkeypatch.chdir(tmp_path)


def test_call_limit_1_ends_in_hold():
    # 모델은 계속 도구를 부르려 하지만 상한 1이면 두 번째 호출 전에 끝남
    model = FakeToolModel(messages=iter([tool_call("get_trip_state", i=str(i)) for i in range(5)]))
    agent = build_agent([get_trip_state], response_format=FakeDecision, model=model, max_calls=1)
    assert run_event(agent, "EVT-101")["decision"] == "hold"


def test_decision_within_limit():
    model = FakeToolModel(messages=iter([tool_call("FakeDecision", {"decision": "intervene"})]))
    agent = build_agent([get_trip_state], response_format=FakeDecision, model=model)
    assert run_event(agent, "EVT-101")["decision"].decision == "intervene"


def test_local_trace_written_without_key(tmp_path, monkeypatch):
    monkeypatch.setenv("REROUTE_MEMBER", "동현")
    model = FakeToolModel(messages=iter([tool_call("FakeDecision", {"decision": "intervene"})]))
    run_event(build_agent([], response_format=FakeDecision, model=model), "EVT-101")
    traces = list((tmp_path / "runs" / "trace").glob("trace-*.jsonl"))
    assert traces and "member:동현" in traces[0].read_text(encoding="utf-8")


def test_cached_replays_without_calling_model(tmp_path):
    recorded = FakeToolModel(messages=iter([AIMessage(content="기록된 답")]), cache=FileLLMCache())
    assert recorded.invoke("질문").content == "기록된 답"

    # 새 모델은 줄 답이 하나도 없음 → 기록에서만 나와야 함
    replay = FakeToolModel(messages=iter([]), cache=FileLLMCache(read_only=True))
    assert replay.invoke("질문").content == "기록된 답"
    with pytest.raises(CacheMiss):
        replay.invoke("다른 질문")


def test_cache_key_ignores_ids_and_metadata():
    from langchain_core.load import dumps

    from reroute.agent.cache import _normalize

    a = AIMessage(content="", id="resp_1", response_metadata={"created_at": 1}, tool_calls=[{"name": "t", "args": {}, "id": "call_1"}])
    b = AIMessage(content="", id="resp_2", response_metadata={"created_at": 2}, tool_calls=[{"name": "t", "args": {}, "id": "call_2"}])
    c = AIMessage(content="", tool_calls=[{"name": "다른도구", "args": {}, "id": "call_1"}])
    assert _normalize(dumps([a])) == _normalize(dumps([b]))
    assert _normalize(dumps([a])) != _normalize(dumps([c]))


def test_pick_model_rule(monkeypatch):
    monkeypatch.setattr(config, "MODEL_SMALL", "small")
    monkeypatch.setattr(config, "MODEL_LARGE", "large")
    assert config.pick_model(ambiguous=False) == "small"
    assert config.pick_model(ambiguous=True) == "large"
