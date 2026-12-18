"""S3의 녹화에 없는 수하물 답변도 한 번만 처리한다."""

import pytest
from fastapi.testclient import TestClient

from reroute import api
from reroute.agent import agent
from reroute.agent.cache import CacheMiss


@pytest.mark.parametrize("bag", [True, False])
def test_cached_answer_recomputes_ground_only_on_miss(monkeypatch, bag):
    monkeypatch.setenv("REROUTE_MODE", "cached")
    client = TestClient(api.app)
    assert client.post("/reset", json={"scenario_id": "S3"}).is_success
    calls = []

    def miss(*args, **kwargs):
        calls.append("miss")
        raise CacheMiss("녹화 없음")

    monkeypatch.setattr(agent, "run_event", miss)
    response = client.post("/chat", json={"text": "수하물 있어" if bag else "수하물 없어"})
    assert response.status_code == 200
    trip = response.json()["trip"]
    assert trip["traveler"]["checked_bag"] is bag
    assert len(trip["steps"]) == 2
    assert trip["steps"][-1]["decision"] == ("intervene" if bag else "resume_silent")
    assert len(trip["proposals"]) == int(bag)
    assert calls == (["miss"] if bag else [])


def test_choose_resumed_proposal(monkeypatch):
    monkeypatch.setenv("REROUTE_MODE", "cached")
    client = TestClient(api.app)
    assert client.post("/reset", json={"scenario_id": "S3"}).is_success
    assert client.post("/chat", json={"text": "수하물 있어"}).is_success
    options = client.post("/chat", json={"text": "이동 대안 보여줘"}).json()["card"]["travel_options"]
    assert options[0]["recommended"]
    card = client.post("/chat", json={"text": "첫 번째 걸로 해줘"}).json()["card"]
    assert card["travel"]["cost"] == options[0]["cost"]
    response = client.post("/chat/confirm", json={"card_id": card["card_id"], "ok": True})
    assert response.status_code == 200
    assert response.json()["trip"]["proposals"][0]["status"] == "approved"
