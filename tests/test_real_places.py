"""#233 S34: 실제 장소 수치로 지연 → 리무진 승인 → Slack 합의 → 약속 승인까지 이어지는지 확인한다."""

from datetime import datetime
from threading import Event

import pytest
from fastapi.testclient import TestClient
from test_hard import model

from eval.check_scenarios import check_scenario
from eval.grade import grade
from reroute import api
from reroute.agent import agent
from reroute.pipeline import runner, slack, slack_source, slack_watch
from reroute.tools.alternatives import find_alternatives
from reroute.tools.calc import propagate_delay
from reroute.tools.loader import (
    apply_overrides,
    load_all_scenarios,
    load_scenario_inputs,
    load_trip_state,
)

ROW = next(s for s in load_all_scenarios("dev") if s["scenario_id"] == "S34")


def test_replay_matches_answers(monkeypatch, tmp_path):
    monkeypatch.setattr(agent, "make_model", model)
    assert not check_scenario(ROW)
    out = runner.replay("S34", runs_dir=tmp_path)
    result = grade(ROW, out["log"])
    assert result["correct"] and result["at_risk_match"], result
    assert not result["missing_required_citations"] and not result["unsupported_claims"]
    assert out["final_state"].proposals[0].alternative_id == "ALT-LIMO"
    assert sum(line["llm_calls"] for line in out["log"][1:]) == 0  # Slack 대화는 모델을 부르지 않는다


@pytest.mark.parametrize(("budget", "rejected", "pick"), [
    (10000, 0, "ALT-LIMO"), (50000, 0, "ALT-TAXI"), (50000, 1, "ALT-TAXI"), (50000, 2, "ALT-LIMO"),
])
def test_budget_and_rejections_change_the_pick(budget, rejected, pick):
    state, (notice, *_) = load_scenario_inputs("S34")
    state.traveler["max_extra_cost"] = budget
    state.preferences_log = [{"reason": "cost", "count": rejected, "chosen": "ALT-LIMO"}] if rejected else []
    options = find_alternatives(state, propagate_delay(state, notice), {})
    assert options[0].passed and options[0].id == pick
    assert {a.id: a.arrive.strftime("%H:%M") for a in options} == {"ALT-TAXI": "21:37", "ALT-LIMO": "22:18"}


def test_ride_then_slack_agreement_then_meeting(monkeypatch):
    for key in ("SUPABASE_URL", "SUPABASE_PUBLISHABLE_KEY", "REROUTE_SLACK_LIVE"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("REROUTE_MODE", "cached")
    monkeypatch.setattr(agent, "make_model", model)
    monkeypatch.setattr(api.tools_read, "_RECORDS", {})
    session = {"personalized": True}
    monkeypatch.setattr(api, "_S", session)
    api._initialize(session, "S34", None)
    talk = [(e.author, e.text) for e in load_scenario_inputs("S34")[1] if e.source == "slack"]
    start = int(datetime.fromisoformat("2027-05-24T14:30:00+09:00").timestamp())

    def read(channel, trip, cursor, since, signal, until, *, verified=None):
        n = cursor or 0
        if verified is not None:
            verified.update(f"SLK-{start + i * 60}.000001" for i in range(n))
        batch = [{"ts": f"{start + i * 60}.000001", "user": who, "text": text}
                 for i, (who, text) in enumerate(talk[n:n + 1], n)]
        return slack.to_events(batch, channel.id, trip), n + len(batch)

    monkeypatch.setattr(slack_source, "read", read)
    with TestClient(api.app) as client:
        ride, = session["state"].proposals
        assert client.post("/approve", json={"proposal_id": ride.proposal_id}).is_success
        watch = session["slack_watch"] = slack_watch.Watch()
        watch.channel = slack_source.Channel("C123", "그룹 DM", live=True)
        watch.signal, watch.started_at, watch.generation = Event(), session["scenario_time"], "test"
        for _ in talk[:-1]:
            assert watch.refresh_before_approval(session["state"])
            # 동의가 하나 나와도 반대가 남아 있으면 확인 카드를 띄우지 않는다
            assert not [n for n in client.get("/slack/watch").json()["notices"] if "card" in n]
        assert watch.refresh_before_approval(session["state"])
        notice, = client.get("/slack/watch").json()["notices"]
        reply = client.post("/chat/confirm", json={"card_id": notice["card"]["card_id"], "ok": True})
    assert reply.status_code == 200, reply.text
    data = reply.json()
    for fact in ("20:45 → 22:40", "리무진 버스", "22:18", "22분 여유"):
        assert fact in data["reply"], data["reply"]
    assert data["llm_calls"] == 0
    assert [p.alternative_id for p in session["state"].proposals] == ["ALT-LIMO"]


@pytest.mark.parametrize("changes", [
    {"alternatives": {}},
    {"alternatives": [{"id": "ALT-TAXI", "name": "택시", "cost": 38500, "transfers": 0}]},
    {"alternatives": [{"id": "ALT-TAXI", "name": "택시", "cost": -1, "transfers": 0, "travel_min": 47}]},
    {"alternatives": [{"id": "A", "name": "택시", "cost": 1, "transfers": 0, "travel_min": 1}] * 2},
    {"legs": [{"from": "FLT-1", "to": "missing", "travel_min": 10}]},
])
def test_invalid_lists_are_rejected(changes):
    with pytest.raises(ValueError):
        apply_overrides(load_trip_state().model_dump(mode="json"), changes)
