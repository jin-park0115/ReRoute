"""#40: 유료 호출 차단 중 기존 테스트가 안 덮는 두 곳. 실제 모델·키·네트워크 없이 돈다.

이미 덮인 것: 키 없으면 cached(test_config.py::test_no_key_falls_back_to_cached),
호출 횟수 상한(test_limits.py::test_call_limit_1_ends_in_hold),
가짜 모델의 녹화 누락 → CacheMiss(test_limits.py::test_cached_replays_without_calling_model).
"""

import pytest
from langchain_core.messages import AIMessage
from langchain_openai import ChatOpenAI

from reroute.agent.agent import build_agent, make_model, run_event
from reroute.agent.cache import CacheMiss
from tests.test_limits import (  # noqa: F401
    FakeDecision,
    FakeToolModel,
    get_trip_state,
    no_langsmith,
    tool_call,
)


def test_real_cached_model_stops_on_miss_without_network(monkeypatch, tmp_path):
    # 실행기가 쓰는 진짜 cached 모델(ChatOpenAI). 녹화가 없으면 요청을 만들기 전에 멈춰야 한다
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)

    def no_network(*args, **kwargs):
        raise AssertionError("cached 모드에서 실제 모델 호출 시도")

    monkeypatch.setattr(ChatOpenAI, "_generate", no_network)
    with pytest.raises(CacheMiss):
        make_model("cached").invoke("녹화된 적 없는 질문 #40")



def test_claude_cached_model_stops_on_miss_without_network(monkeypatch, tmp_path):
    """.env가 Claude여도 cached는 녹화 모델(루나) 이름으로 재생하고, 녹화가 없으면 요청 전에 멈춘다(12/20 루나 통일)."""
    from langchain_openai import ChatOpenAI

    from reroute.agent import config

    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setattr(config, "MODEL_SMALL", "claude-sonnet-5-5")

    def no_network(*args, **kwargs):
        raise AssertionError("cached 모드에서 실제 모델 호출 시도")

    monkeypatch.setattr(ChatOpenAI, "_generate", no_network)
    model = make_model("cached")
    assert isinstance(model, ChatOpenAI) and model.model_name == config.RECORDED_MODEL
    with pytest.raises(CacheMiss):
        model.invoke("녹화된 적 없는 질문 #40")



def test_input_token_limit_ends_in_hold():
    # 첫 응답이 입력 토큰 상한을 넘겼다고 보고하면, 모델이 더 부르려 해도 두 번째 호출 전에 끝난다
    over = tool_call("get_trip_state")
    over.usage_metadata = {"input_tokens": 100, "output_tokens": 1, "total_tokens": 101}
    model = FakeToolModel(messages=iter([over, *[tool_call("get_trip_state", i=str(i)) for i in range(5)]]))
    out = run_event(build_agent([get_trip_state], response_format=FakeDecision, model=model, max_input_tokens=50), "EVT-101")
    assert out["decision"] == "hold"
    assert out["llm_calls"] == 1
    assert isinstance(out["messages"][-1], AIMessage) and "입력 토큰 상한" in out["messages"][-1].content
