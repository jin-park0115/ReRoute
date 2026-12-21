"""모델 호출 예외 시나리오(docs/model-calls-flow.md 5절): X8·X3d 모델 실패는 그 이벤트만 보류,
X4c 하루 상한은 유료 모델을 부르지 않는 Slack을 막지 않음, X23 챗봇 로컬 모델은 받을 수 있는 주소로만."""

import httpx
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from openai import APITimeoutError

from reroute import api
from reroute.agent import agent
from reroute.agent.cache import CacheMiss
from reroute.types import Event


def _timeout(*_a, **_k):
    raise APITimeoutError(request=httpx.Request("POST", "https://api.example.com/v1/chat"))


def _unrecorded(*_a, **_k):
    raise CacheMiss("녹화 없음")


@pytest.mark.parametrize(("failure", "reason"), [
    (_timeout, "모델 호출이 실패해 보류해요"),
    (TimeoutError, "모델 호출이 실패해 보류해요"),
    (_unrecorded, "녹화된 모델 응답이 없어 보류해요"),
])
def test_x8_model_failure_holds_only_that_event(monkeypatch, failure, reason):
    """판정 에이전트 첫 호출의 제공자 오류·시간 초과·녹화 없음: 요청 전체가 500이 아니라 그 이벤트만 보류."""
    def boom(*a, **k):
        if isinstance(failure, type):
            raise failure("느림")
        failure()
    monkeypatch.setattr(api.agent, "run", boom)
    c = TestClient(api.app, raise_server_exceptions=False)
    r = c.post("/reset", json={"scenario_id": "S1"})
    assert r.status_code == 200
    step = c.get("/trip").json()["steps"][0]
    assert step["decision"] == "hold" and step["reason"].startswith(reason)
    assert step["llm_calls"] == 0


def test_x8_other_errors_are_not_hidden(monkeypatch):
    """코드 버그(제공자 오류가 아닌 예외)는 보류로 숨기지 않는다."""
    def bug(*_a, **_k):
        raise KeyError("버그")
    monkeypatch.setattr(api.agent, "run", bug)
    c = TestClient(api.app, raise_server_exceptions=False)
    assert c.post("/reset", json={"scenario_id": "S1"}).status_code == 500


def _slack(state):
    return Event(event_id="M1", source="slack", source_record_id="C/1", trip_id=state.trip_id, type="channel_message",
                 occurred_at="2027-05-24T14:00:00+09:00", text="저녁 8시로 바꿨어", author="동행자A")


def test_x4c_daily_cap_does_not_block_slack(monkeypatch):
    c = TestClient(api.app)
    assert c.post("/reset", json={"scenario_id": "S1"}).status_code == 200
    s = api._S
    monkeypatch.setitem(s, "mode", "replay")
    api._used_today()
    monkeypatch.setitem(api._USED, "calls", api.DAILY_LLM_CALLS)
    before = len(s["steps"])
    api._process(s, _slack(s["state"]))  # 유료 모델을 부르지 않으니 상한과 상관없이 처리
    assert len(s["steps"]) == before + 1 and api._USED["calls"] == api.DAILY_LLM_CALLS
    flight = Event(event_id="E-CAP", source="email", source_record_id="cap-1", trip_id=s["state"].trip_id,
                   type="flight_arrival_changed", occurred_at="2027-05-24T14:00:00+09:00", flight="KE1207",
                   before="2027-05-24T18:00:00+09:00", after="2027-05-24T20:30:00+09:00", sender_verified=True)
    with pytest.raises(HTTPException) as hit:  # 유료 모델을 부를 수 있는 이벤트는 그대로 막는다
        api._process(s, flight)
    assert hit.value.status_code == 429


@pytest.mark.parametrize(("url", "ok"), [
    ("", True),  # 비우면 이 컴퓨터의 Ollama
    ("http://localhost:11434/v1", True),
    ("http://127.0.0.1:11434/v1", True),
    ("http://192.168.0.20:11434/v1", True),  # 사설망 모델 서버
    ("http://100.101.102.103:11434/v1", True),  # Tailscale
    ("https://models.example.com/v1", True),  # 우리가 운영하는 https 모델 서버
    ("http://8.8.8.8:11434/v1", False),  # 바깥 공개 주소에 http로 대화 원문을 보내지 않는다
    ("http://models.example.com/v1", False),  # 이름은 어디로 풀릴지 몰라 http로 받지 않는다
    ("http://user:pw@127.0.0.1:11434/v1", False),
    ("http://127.0.0.1:11434/v1?key=1", False),
    ("http://127.0.0.1:port/v1", False),
    ("ftp://127.0.0.1/v1", False),
])
def test_x23_local_model_url_must_be_inside(monkeypatch, url, ok):
    monkeypatch.setenv("LOCAL_MODEL_URL", url)
    assert (agent.local_url() is not None) is ok
