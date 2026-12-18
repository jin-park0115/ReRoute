"""#220의 내부 기준·중복·해제·제안 보류·화면 전달을 외부 호출 없이 검증한다."""

import json
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from eval.grade import grade
from reroute import api
from reroute.pipeline import open_meteo
from reroute.pipeline.runner import replay
from reroute.tools import weather
from reroute.tools.loader import load_all_scenarios, load_scenario_inputs
from reroute.tools.weather_risk import classify


def sample(**changes):
    return {"precipitation_mm": 0, "wind_ms": 2, "gust_ms": 5, **changes}


@pytest.mark.parametrize("key,label,notice,limit", [
    ("precipitation_mm", "폭우", 10, 30), ("wind_ms", "강풍", 10, 14), ("gust_ms", "돌풍", 15, 20),
])
def test_thresholds(key, label, notice, limit):
    for value, level in [(notice - .1, "none"), (notice, "caution"), (limit - .1, "caution"), (limit, "high")]:
        risk = classify(5, [sample(**{key: value})])
        assert risk.severity == level
        assert (label in risk.hazards) == (level != "none")
        assert risk.restrict_travel == (level == "high")


@pytest.mark.parametrize("sid,kind,level,at", [
    ("S26", "폭우", "caution", None), ("S27", "강풍", "caution", "09:30"), ("S28", "모의 태풍", "high", None),
])
def test_replay_and_evidence(sid, kind, level, at, tmp_path):
    case = next(s for s in load_all_scenarios("dev") if s["scenario_id"] == sid)
    run = replay(sid, "cached", tmp_path)
    assert grade(case, run["log"])["correct"]
    log, = run["log"]
    assert log["at_risk"] == ["APT-1"] and log["llm_calls"] == 0
    step, = json.loads(run["path"].with_suffix(".state.json").read_text(encoding="utf8"))["steps"]
    advice, = step["shown"]["weather"]
    assert advice["severity"] == level and kind in advice["hazards"]
    assert advice["provider"] == "예제" and advice["evidence"] and kind in log["reason"]
    assert advice["restrict_travel"] == (level == "high")
    assert (advice["suggested_start"] or "")[11:16] == (at or "")
    assert not run["final_state"].proposals
    if sid == "S28":
        assert "모의 태풍" in step["event"]["body"] and "실제 발령 아님" in log["reason"]
        assert not advice["comparisons"]


def set_metrics(event, row):
    event.forecast["hourly"]["metrics"] = [row for _ in event.forecast["hourly"]["time"]]
    event.body = weather.Forecast.parse(event.forecast).text(event.tz)


def test_repeated_wind_correction_and_return():
    state, (event,) = load_scenario_inputs("S27")
    for minute, gust, expected in [(0, 18, "intervene"), (1, 18, "silent_duplicate"), (2, 20, "intervene"),
                                   (3, 5, "silent_no_impact"), (4, 20, "intervene")]:
        event.forecast["issued_at"] = f"2027-05-25T09:0{minute}:00+09:00"
        set_metrics(event, sample(gust_ms=gust))
        d = weather.handle(event, state)
        assert d.decision == expected
        if d.weather:
            assert d.weather[0].restrict_travel == (gust == 20)
    old = event.model_copy(deep=True)
    old.forecast["issued_at"] = "2027-05-25T09:01:00+09:00"
    set_metrics(old, sample())
    assert weather.handle(old, state).decision == "silent_duplicate"


@pytest.mark.parametrize("bad", [None, {}, sample(wind_ms=-1), sample(gust_ms=True),
                                 sample(precipitation_mm=float("nan"))])
def test_missing_or_invalid_does_not_mean_safe(bad):
    state, (event,) = load_scenario_inputs("S27")
    event.forecast["hourly"]["metrics"][3] = bad
    del event.body
    assert weather.handle(event, state).decision == "hold"
    assert not state.notified


def test_candidate_has_its_own_wind_check():
    state, (event,) = load_scenario_inputs("S27")
    event.forecast["hourly"]["metrics"][0] = sample(gust_ms=23)
    event.body = weather.Forecast.parse(event.forecast).text(event.tz)
    advice, = weather.handle(event, state).weather
    assert advice.suggested_start.hour == 10
    assert any("09:30" in s and "돌풍" in s and "제외" in s for s in advice.comparisons)


def test_mock_warning_blocks_chat_recommendation_and_never_becomes_live():
    state, (event,) = load_scenario_inputs("S28")
    weather.handle(event, state)
    item = next(i for i in state.items if i.id == "APT-1")
    result = api.chat.reply("애월 해안 산책 12시로 바꿔줘", state, None, event.occurred_at)
    assert not result["card"] and "보류" in result["reply"]
    item.weather_area = event.forecast["area"]
    event.weather_item = item.id
    assert weather.handle(event, state).decision == "hold"


def test_live_digest_and_missing_hour():
    state, (event,) = load_scenario_inputs("S27")
    item = next(i for i in state.items if i.id == "APT-1")
    item.weather_area = event.forecast["area"]
    f = weather.Forecast.parse(event.forecast)
    first = open_meteo.event_for(state, item, f, event.occurred_at)
    assert weather.handle(first, state).weather[0].provider == "Open-Meteo"
    f.issued_at += timedelta(minutes=1)
    refresh = open_meteo.event_for(state, item, f, event.occurred_at)
    assert first.source_record_id == refresh.source_record_id
    window_end = weather.as_utc(item.at) + timedelta(hours=1)
    f.metrics[window_end] = sample(gust_ms=24)
    severe = open_meteo.event_for(state, item, f, event.occurred_at)
    assert first.source_record_id != severe.source_record_id
    assert weather.handle(severe, state).weather[0].restrict_travel
    del f.metrics[window_end]
    assert f.window(weather.as_utc(item.at), window_end) is None


def test_severe_correction_blocks_an_open_card(monkeypatch):
    monkeypatch.setattr(api, "_S", {})
    monkeypatch.setattr(api, "_mode", lambda _: "cached")
    client = TestClient(api.app)
    trip = client.post("/reset", json={"scenario_id": "S27"}).json()
    response = client.post("/chat", json={"text": "애월 해안 산책 10시로 바꿔줘"}).json()
    card = response["card"]
    _, (event,) = load_scenario_inputs("S27")
    event.forecast["issued_at"] = "2027-05-25T09:02:00+09:00"
    set_metrics(event, sample(gust_ms=26))
    weather.handle(event, api._S["state"])
    res = client.post("/chat/confirm", json={"card_id": card["card_id"], "ok": True})
    assert res.status_code == 409 and "이전 카드" in res.json()["reply"]
    assert res.json()["trip"]["items"] == trip["items"]
