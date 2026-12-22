"""문장 없이 부르는 교통 실행 함수가 reply 경로와 같은 결과를 내고 세션을 바꾸지 않는다."""

from copy import deepcopy

import pytest
from fastapi.testclient import TestClient

from reroute import api
from reroute.agent import travel_choices


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("REROUTE_MODE", "cached")
    client = TestClient(api.app)
    assert client.post("/reset", json={"scenario_id": "S1"}).is_success
    return client


def _same(a, b):
    """카드 id는 매번 새로 만들므로 빼고 비교한다."""
    def strip(out):
        out = {k: v for k, v in out.items() if k != "intent"}
        if out.get("card"):
            out["card"] = {k: v for k, v in out["card"].items() if k != "card_id"}
        return out
    assert strip(a) == strip(b)


def _pure(fn, s, **kwargs):
    before = deepcopy(s)
    out = fn(s, **kwargs)
    assert s == before
    return out


@pytest.mark.parametrize("text,kwargs", [
    ("택시로 바꾸면 호텔엔 몇 시쯤 도착해?", {"modes": ["택시"], "include_margin": True}),
    ("택시랑 리무진 비용 차이 얼마야?", {"modes": ["택시", "리무진"]}),
])
def test_lodging_transport_matches_reply(client, text, kwargs):
    s = api._S
    out = _pure(travel_choices.lodging_transport, s, **kwargs)
    _same(out, travel_choices.reply(s, text))
    assert "숙소 도착 예상" in out["reply"]


def test_lodging_transport_rejects_unknown_mode(client):
    with pytest.raises(ValueError):
        travel_choices.lodging_transport(api._S, modes=["자전거"])
    assert travel_choices.lodging_transport(api._S, modes=[]) is None


def test_lodging_transport_followup_uses_same_context(client):
    """패치(_travel_info)를 api가 저장한 뒤의 후속 질문이 reply 경로와 같다."""
    via_reply = client.post("/chat", json={"text": "택시로 바꾸면 호텔엔 몇 시쯤 도착해?"}).json()
    context = api._S["travel_info"]
    follow = client.post("/chat", json={"text": "그럼 리무진은?"}).json()["reply"]
    assert client.post("/reset", json={"scenario_id": "S1"}).is_success
    s = api._S
    out = travel_choices.lodging_transport(s, modes=["택시"], include_margin=True)
    assert out["reply"] == via_reply["reply"]
    # 대화 id만 다르고 api가 저장하는 문맥은 같다.
    s["chat"].append({"id": context[0]})
    s["travel_info"] = (context[0], *out["_travel_info"])
    assert s["travel_info"] == context
    assert travel_choices.reply(s, "그럼 리무진은?")["reply"] == follow


def test_transport_options_matches_reply(client):
    s = api._S
    out = _pure(travel_choices.transport_options, s)
    _same(out, travel_choices.reply(s, "이동 대안 보여줘"))
    assert out["card"] and out["_choice_ids"]


def test_cheaper_option_matches_reply(client):
    client.post("/chat", json={"text": "이동 대안 보여줘"})
    s = api._S
    out = _pure(travel_choices.transport_options, s, cheaper_only=True)
    _same(out, travel_choices.reply(s, "더 싼 거 있어?"))
