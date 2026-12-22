"""첫 추천 설명: 직접 고른 취향만 말하고, 맞추지 못하면 이유를 말한다."""

import json
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from reroute import api
from reroute.agent import agent
from reroute.tools import first_pick
from reroute.tools.loader import load_scenario_inputs


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("REROUTE_MODE", "cached")
    c = TestClient(api.app)
    assert c.post("/reset", json={"scenario_id": "S1"}).status_code == 200
    return c


def _why(client, **options):
    for name, value in options.items():
        assert client.post("/options", json={"name": name, "value": value}).status_code == 200
    return client.post("/onboarding/done").json()["steps"][0]["shown"].get("why")


@pytest.mark.parametrize("options, title, detail", [
    ({"preferred_transport": "limousine"}, "리무진이 좋다고 하셔서 리무진 버스를 추천해요.",
     "22:10 도착, 5,500원. 체크인 마감까지 50분 남아요."),
    ({"preferred_transport": "taxi", "max_extra_cost": 10000}, "택시가 편하다고 하셨지만, 1만 원 한도를 넘어서 리무진 버스를 추천해요.",
     "22:10 도착, 5,500원. 체크인 마감까지 50분 남아요. 택시는 42,000원으로 30분 빨라요."),
    ({"preferred_transport": "public", "heavy_luggage": False}, "대중교통이 좋다고 하셨지만, 시내버스는 환승이 2번이라 리무진 버스를 추천해요.",
     "22:10 도착, 5,500원. 체크인 마감까지 50분 남아요."),
    ({"max_extra_cost": 10000}, "정하신 1만 원 안에서 리무진 버스를 추천해요.",
     "22:10 도착, 5,500원. 체크인 마감까지 50분 남아요. 택시는 42,000원으로 30분 빨라요."),
])
def test_explains_first_pick_from_onboarding(client, options, title, detail):
    assert _why(client, **options) == {"title": title, "detail": detail}


def test_nothing_is_claimed_without_a_choice(client):
    assert _why(client) is None  # 기본 예산 5만 원을 고르셨다고 하지 않는다


def test_unrelated_choice_claims_nothing(client):
    assert _why(client, buffer_min=30) is None


def _decision(options=None, edit=None, picks=()):
    state, events = load_scenario_inputs("S1")
    state.traveler.update(options or {})
    api._transport_modes(state)
    for i, chosen in enumerate(picks, 1):
        state.preferences_log.append({"proposal_id": f"P{i}", "reason": "custom", "chosen": chosen, "count": i})
    if edit:
        edit(state)
    event = next(e for e in events if e.type == "flight_arrival_changed")
    return state, agent.personalized_ground(event, state)


def test_repeated_choice_is_named_only_when_it_is_the_pick():
    state, d = _decision(picks=["ALT-LIMO", "ALT-LIMO"])
    assert first_pick.explain(state, d, set())["title"] == "앞에서 리무진 버스를 고르셔서 이번에도 추천해요."
    state, d = _decision(picks=["ALT-LIMO"])
    assert first_pick.explain(state, d, set()) is None


def test_unknown_transport_kind_is_not_guessed():
    state, d = _decision({"preferred_transport": "public"})
    next(a for a in state.alternatives if a["id"] == "ALT-LIMO").pop("mode")
    assert first_pick.explain(state, d, {"preferred_transport"}) is None


def test_missing_kind_and_several_reasons():
    def drop_bus(state):
        state.alternatives = [a for a in state.alternatives if a["id"] != "ALT-BUS"]
    state, d = _decision({"preferred_transport": "public"}, drop_bus)
    assert "지금 비교할 대중교통 편이 없어서 택시를" in first_pick.explain(state, d, {"preferred_transport"})["title"]
    state, d = _decision({"preferred_transport": "public", "heavy_luggage": True})
    assert first_pick.explain(state, d, {"preferred_transport"})["title"] == (
        "대중교통이 좋다고 하셨지만, 시내버스는 환승이 2번이고, 짐이 무거울 때 타기 어려워서 택시를 추천해요.")


def test_deadline_and_midnight():
    options, explicit = {"preferred_transport": "taxi"}, {"preferred_transport"}
    state, d = _decision(options)
    pick = next(a for a in d.alternatives if a.id == d.proposal.alternative_id)
    hotel = next(i for i in state.items if i.type == "hotel")
    hotel.checkin_until = pick.arrive.isoformat()
    assert first_pick.explain(state, d, explicit)["detail"].endswith("체크인 마감 시각에 도착해요.")
    hotel.checkin_until = None
    assert first_pick.explain(state, d, explicit)["detail"] == "21:40 도착, 42,000원."
    pick.arrive += timedelta(hours=3)
    assert first_pick.explain(state, d, explicit)["detail"].startswith("다음 날 00:40 도착")


def test_flight_or_missing_proposal_has_no_explanation():
    state, d = _decision({"preferred_transport": "taxi"})
    next(a for a in d.alternatives if a.id == d.proposal.alternative_id).kind = "flight"
    assert first_pick.explain(state, d, {"preferred_transport"}) is None
    d.proposal = None
    assert first_pick.explain(state, d, {"preferred_transport"}) is None


def test_ranking_and_calls_are_unchanged(client, monkeypatch):
    kept = client.get("/trip").json()["steps"][0]
    monkeypatch.setattr(agent, "run", lambda *a, **k: pytest.fail("설명은 모델을 부르지 않는다"))
    _why(client, preferred_transport="taxi")
    step = client.get("/trip").json()["steps"][0]
    assert step["llm_calls"] == kept["llm_calls"]
    assert [(a["id"], a["cost"], a["arrive"]) for a in step["shown"]["alternatives"]] == [
        (a["id"], a["cost"], a["arrive"]) for a in kept["shown"]["alternatives"]]
    assert "예약했" not in json.dumps(step["shown"]["why"], ensure_ascii=False)
