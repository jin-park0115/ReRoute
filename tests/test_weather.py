"""S25 야외 일정과 기상 예보. 네트워크나 실제 모델을 쓰지 않는다."""

import json
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from eval.grade import grade
from reroute import api
from reroute.pipeline.runner import replay
from reroute.tools import resolve, weather
from reroute.tools.loader import load_all_scenarios, load_scenario_inputs
from reroute.tools.timeutil import parse_aware
from reroute.types import TripState


@pytest.fixture
def example():
    state, (event,) = load_scenario_inputs("S25")
    item = next(i for i in state.items if i.id == "APT-1")
    return state, event, item


def revise(event, values):
    event.forecast["hourly"]["time"] = event.forecast["hourly"]["time"][:len(values)]
    event.forecast["hourly"]["precipitation_probability"] = values
    event.body = weather.Forecast.parse(event.forecast).text(event.tz)


@pytest.mark.parametrize("pct,alerts", [(30, 0), (59, 0), (60, 1), (70, 1)])
def test_threshold_and_partial_overlap(example, pct, alerts):
    state, event, item = example
    revise(event, [0, pct, 0, 0, 0])
    assert len(weather.rain_risk(state, event.forecast)) == alerts
    decision = weather.handle(event, state)
    assert decision.decision == ("intervene" if alerts else "silent_no_impact")
    assert len(decision.weather) == alerts
    assert decision.llm_calls == 0
    item.at = "2027-05-25T10:00:00+09:00"  # 11시에 끝나면 11~12시 예보와 겹치지 않는다.
    assert not weather.rain_risk(state, event.forecast)
    item.at = "2027-05-25T03:00:00+00:00"  # 현지 12시 시작
    assert not weather.rain_risk(state, event.forecast)


@pytest.mark.parametrize("field,value", [
    ("outdoor", False), ("outdoor", "true"), ("location", "제주 공항"), ("status", "cancelled"),
    ("at", "2027-05-24T10:30:00+09:00"),
])
def test_only_explicit_outdoor_here(example, field, value):
    state, event, item = example
    setattr(item, field, value)
    assert weather.handle(event, state).decision == "silent_no_impact"


def test_alternative_uses_whole_interval_and_leaves_schedule_unchanged(example):
    state, event, _item = example
    before = state.model_dump(exclude={"notified"})
    result = weather.handle(event, state)
    advice, = result.weather
    assert advice.suggested_start.isoformat() == "2027-05-25T12:00:00+09:00"
    assert advice.suggested_pct == 30
    assert any("11:30~12:30" in c and "70% 제외" in c for c in advice.comparisons)
    assert any("13:30~14:30" in c and "박물관" in c for c in advice.comparisons)
    assert not result.proposal and not result.drafts
    assert state.model_dump(exclude={"notified"}) == before


@pytest.mark.parametrize("reason", ["must_keep", "conflict", "missing", "rain"])
def test_no_unsafe_suggestion(example, reason):
    state, event, item = example
    if reason == "must_keep":
        state.traveler["must_keep"] = [item.id]
    if reason == "conflict":
        ticket = next(i for i in state.items if i.id == "TKT-1")
        ticket.at, ticket.duration_min = "2027-05-25T12:30:00+09:00", 120
    if reason == "missing":
        revise(event, [70, 70, None, None, 10])
    if reason == "rain":
        revise(event, [70, 70, 60, 60, 60])
    decision = weather.handle(event, state)
    assert decision.decision == "intervene"
    assert decision.weather[0].suggested_start is None


def test_reception_restart_new_item_and_newer_forecast(example):
    state, event, item = example
    weather.handle(event, state)
    state = TripState.model_validate_json(state.model_dump_json())
    event.event_id, event.source_record_id = "again", "other"
    event.occurred_at += timedelta(minutes=10)
    assert weather.handle(event, state).decision == "silent_duplicate"
    assert len(state.notified) == 1
    ambiguous = event.model_copy(deep=True)
    revise(ambiguous, [30] * 5)
    assert weather.handle(ambiguous, state).decision == "hold"
    state.items.append(item.model_copy(update={"id": "APT-2"}))
    assert weather.handle(event, state).at_risk == ["APT-2"]
    newer = event.model_copy(deep=True)
    newer.forecast["issued_at"] = "2027-05-25T09:10:00+09:00"
    revise(newer, [30] * 5)
    assert weather.handle(newer, state).decision == "silent_no_impact"
    assert weather.handle(event, state).decision == "silent_duplicate"


@pytest.mark.parametrize("bad", ["untrusted", "wrong_trip", "pct", "length", "time", "future", "quote"])
def test_invalid_weather_held_without_consuming_notification(example, bad):
    state, event, _ = example
    if bad == "untrusted":
        event.sender_verified = False
    if bad == "wrong_trip":
        event.trip_id = "OTHER"
    if bad == "pct":
        event.forecast["hourly"]["precipitation_probability"][0] = 101
    if bad == "length":
        event.forecast["hourly"]["time"].pop()
    if bad == "time":
        event.forecast["hourly"]["time"][0] = "2027-05-25T10:30"
    if bad == "future":
        event.forecast["issued_at"] = "2027-05-25T12:00:00+09:00"
    if bad == "quote":
        event.body = "비가 오지 않아요"
    assert weather.handle(event, state).decision == "hold"
    assert state.notified == []


def test_chat_overlap_uses_latest_weather_for_new_slot_after_restart(example):
    state, event, item = example
    weather.handle(event, state)
    state = TripState.model_validate_json(state.model_dump_json())
    wanted = parse_aware("2027-05-25T13:30:00+09:00")
    conflict, options = resolve.for_change(state, item.id, wanted, event.occurred_at)
    assert conflict.kind == "overlap"
    assert "15:00" in options[0].label and "40%" in options[0].label
    assert "40%" in options[0].card["text"]
    assert not weather.option_note(state, item, parse_aware("2027-05-25T15:30:00+09:00"), event.occurred_at)
    item.outdoor = False
    assert not weather.option_note(state, item, wanted, event.occurred_at)


def test_record_and_api_match_without_agent(tmp_path, monkeypatch):
    monkeypatch.setattr(api.agent, "run", lambda *a, **kw: pytest.fail("날씨는 모델에 전달하지 않음"))
    result = replay("S25", "cached", tmp_path)
    scenario = next(s for s in load_all_scenarios("dev") if s["scenario_id"] == "S25")
    score = grade(scenario, result["log"])
    assert score["correct"] and score["at_risk_match"]
    assert score["unsupported_claims"] == 0 and not score["missing_required_citations"]
    step, = json.loads(result["path"].with_suffix(".state.json").read_text(encoding="utf-8"))["steps"]
    assert "expected" not in step["event"]
    assert result["log"][0]["llm_calls"] == 0
    assert "70%" in result["log"][0]["reason"] and "30%" in result["log"][0]["reason"]
    monkeypatch.setattr(api, "_S", {})
    monkeypatch.setattr(api, "_mode", lambda key: "replay")
    monkeypatch.setattr(api, "_used_today", lambda: api.DAILY_LLM_CALLS)
    response = TestClient(api.app).post("/reset", json={"scenario_id": "S25"})
    assert response.status_code == 200
    assert response.json()["steps"][0]["shown"] == step["shown"]


def test_chat_uses_displayed_name_and_keeps_time_until_user_confirms(monkeypatch):
    monkeypatch.setattr(api, "_S", {})
    # 모델 상한에 도달해도 예보에 나온 이름과 시각만으로 확인 카드를 만들 수 있다.
    monkeypatch.setattr(api, "_mode", lambda key: "replay")
    monkeypatch.setattr(api, "_used_today", lambda: api.DAILY_LLM_CALLS)
    client = TestClient(api.app)
    trip = client.post("/reset", json={"scenario_id": "S25"}).json()
    clash = client.post("/chat", json={"text": "애월 해안 산책 13시 30분으로 바꿔줘"}).json()
    assert "박물관" in clash["reply"] and "40%" in clash["reply"]
    picked = client.post("/chat", json={"text": "첫 번째 걸로"}).json()["card"]
    assert "15:00" in picked["text"] and "40%" in picked["text"]
    cancelled = client.post("/chat/confirm", json={"card_id": picked["card_id"], "ok": False}).json()
    assert cancelled["trip"]["items"] == trip["items"]
    out = client.post("/chat", json={"text": "애월 해안 산책 12시로 바꿔줘"}).json()
    assert out["trip"]["items"] == trip["items"]
    assert "30%" in out["card"]["text"] and out["llm_calls"] == 0
    accepted = client.post("/chat/confirm", json={"card_id": out["card"]["card_id"], "ok": True}).json()
    moved = next(i for i in accepted["trip"]["items"] if i["id"] == "APT-1")
    assert moved["at"] == "2027-05-25T12:00:00+09:00"


def test_ambiguous_name_does_not_choose_item(example):
    state, event, item = example
    state.items.append(item.model_copy(update={"id": "APT-2"}))
    out = api.chat.reply("애월 해안 산책 12시로 바꿔줘", state, None, event.occurred_at)
    assert not out["card"] and "어떤 일정" in out["reply"]
    guessed = api.chat.Intent(kind="edit", item_id=item.id, minutes=90)
    assert api.chat._guard(guessed, "애월 해안 산책 90분 미뤄줘", state, event.occurred_at).item_id is None
