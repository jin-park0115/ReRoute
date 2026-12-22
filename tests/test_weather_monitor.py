"""자동 감지의 서버 시계·외부 응답만 대체한다. CI에서 실시간 API를 호출하지 않는다."""

from copy import deepcopy
from datetime import UTC, datetime, timedelta
from threading import Lock

import httpx
import pytest
from fastapi.testclient import TestClient

from reroute import api
from reroute import weather_monitor as wm
from reroute.pipeline import open_meteo as meteo
from reroute.tools.loader import load_scenario_inputs
from reroute.tools.weather import Forecast, option_note

NOW = datetime(2027, 5, 24, 23, tzinfo=UTC)
JEJU, TOKYO = "제주 애월", "일본 도쿄"


def example(tz="Asia/Seoul"):
    state, _ = load_scenario_inputs("S25")
    state.tz = tz
    return {"state": state, "mode": "cached", "steps": []}


def forecast(area, now=NOW, pct=70):
    return Forecast(area, now, {NOW + timedelta(hours=i): pct if i <= 4 else 30 for i in range(1, 10)})


@pytest.fixture
def live(monkeypatch):
    monkeypatch.setenv("REROUTE_WEATHER_LIVE", "1")
    for key in ("CI", "REROUTE_PUBLIC", "RENDER_EXTERNAL_URL"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(meteo.httpx, "get", lambda *a, **kw: pytest.fail("외부 호출 금지"))
    monkeypatch.setattr(api.agent, "run", lambda *a, **kw: pytest.fail("모델 호출 금지"))
    now = [NOW]
    monkeypatch.setattr(wm, "clock", lambda: now[0])
    return now


@pytest.mark.parametrize("case", ["past", "cancelled", "unknown_area", "finished", "disabled"])
def test_restore_skips_inactive_weather_watches(monkeypatch, live, case):
    s = example()
    item = next(i for i in s["state"].items if i.id == "APT-1")
    item.weather_area = JEJU
    if case == "past":
        item.at = NOW.isoformat()
    elif case == "cancelled":
        item.status = "cancelled"
    elif case == "unknown_area":
        item.weather_area = "없는 지역"
    elif case == "finished":
        s["finished_at"] = NOW
    elif case == "disabled":
        monkeypatch.delenv("REROUTE_WEATHER_LIVE")
    wm.restore(s)
    assert not s.get("weather_watches")


@pytest.mark.parametrize("area", [JEJU, TOKYO])
def test_request_sends_only_public_coordinates_and_hourly_options(monkeypatch, live, area):
    def get(url, params, **kwargs):
        assert url == "https://api.open-meteo.com/v1/forecast"
        lat, lon = meteo.AREAS[area]
        assert params == {"latitude": lat, "longitude": lon, "hourly": "precipitation_probability,precipitation,wind_speed_10m,wind_gusts_10m",
                          "wind_speed_unit": "ms", "precipitation_unit": "mm", "timezone": "GMT", "forecast_days": 9}
        assert not kwargs["follow_redirects"] and kwargs["timeout"] <= 10
        return httpx.Response(200, request=httpx.Request("GET", url),
                              json={"latitude": lat, "longitude": lon, "utc_offset_seconds": 0,
                                    "hourly_units": {"precipitation_probability": "%", "precipitation": "mm",
                                                     "wind_speed_10m": "m/s", "wind_gusts_10m": "m/s"},
                                    "hourly": {"time": ["2027-05-25T01:00", "2027-05-25T02:00"],
                                               "precipitation_probability": [None, 60], "precipitation": [0, 11],
                                               "wind_speed_10m": [12, 2], "wind_gusts_10m": [0, 18]}})

    monkeypatch.setattr(meteo.httpx, "get", get)
    result = meteo.fetch(area)
    assert result.hours == {NOW + timedelta(hours=3): 60}
    assert result.metrics[NOW + timedelta(hours=3)] == {"precipitation_mm": 11, "wind_ms": 12, "gust_ms": 18}


def test_ci_never_fetches_but_public_server_may(monkeypatch, live):
    monkeypatch.setenv("REROUTE_PUBLIC", "1")
    assert wm.enabled()  # 무료 예보만 쓰는 감시는 공개 서버에서도 켤 수 있다
    monkeypatch.setenv("CI", "1")
    assert not wm.enabled()
    assert TestClient(api.app).post("/weather/watch", json={"action": "start", "item_id": "APT-1",
                                                           "area": JEJU}).status_code == 404


def test_shared_cache_trip_isolation_and_refresh(monkeypatch, live):
    calls = []
    sessions = [example(), example("Asia/Tokyo"), example()]
    monitor = wm.Monitor(Lock(), lambda: sessions, api._process)
    pct = [70]

    def fetch(area):
        calls.append(area)
        return forecast(area, live[0], 0 if area == TOKYO else pct[0])

    monkeypatch.setattr(meteo, "fetch", fetch)
    for s, area in zip(sessions, (JEJU, TOKYO, JEJU), strict=True):
        wm.start(s, "APT-1", area, NOW)
    monitor.tick()
    assert calls == [JEJU, TOKYO]
    for s, level in zip(sessions, [70, 0, 70], strict=True):
        row, = wm.panel(s)["watches"]
        assert row["peak_pct"] == level
        assert bool(row["advice"]) == (level >= 60)
        assert not s["steps"] and not s["state"].proposals
        assert s["weather_log"][0]["llm_calls"] == 0
    # 개인 세션은 매 요청에서 복사된다.
    sessions[0] = deepcopy(sessions[0])
    wm.stop(sessions[2], "APT-1")
    live[0] += timedelta(minutes=29)
    monitor.tick()
    assert calls == [JEJU, TOKYO]
    live[0] += timedelta(minutes=1)
    monitor.tick()
    assert calls.count(JEJU) == 2
    assert len(sessions[0]["weather_log"]) == 1
    assert wm.panel(sessions[2])["watches"] == []
    assert not sessions[2]["state"].notified
    for value in (30, 90):
        pct[0] = value
        live[0] += meteo.INTERVAL
        monitor.tick()
        row, = wm.panel(sessions[0])["watches"]
        assert row["peak_pct"] == value
        assert bool(row["advice"]) == (value >= 60)
    assert [e["decision"] for e in sessions[0]["weather_log"]] == [
        "intervene", "silent_no_impact", "intervene"]
    assert len(sessions[1]["weather_log"]) == 1


def test_other_schedule_change_rechecks_conflicts_without_repeat(monkeypatch, live):
    s = example()
    wm.start(s, "APT-1", JEJU, NOW)
    monitor = wm.Monitor(Lock(), lambda: [s], api._process)
    monkeypatch.setattr(meteo, "fetch", forecast)
    monitor.tick()
    advice = wm.panel(s)["watches"][0]["advice"]
    assert "T12:00" in advice["suggested_start"]
    ticket = next(i for i in s["state"].items if i.id == "TKT-1")
    ticket.revision += 1
    monitor.tick()
    assert len(s["weather_log"]) == 1
    ticket.at = "2027-05-25T12:00:00+09:00"
    assert wm.panel(s)["watches"][0]["advice"] is None
    monitor.tick()
    assert "T13:00" in wm.panel(s)["watches"][0]["advice"]["suggested_start"]
    assert len(s["weather_log"]) == 2


@pytest.mark.parametrize("operation", ["stop", "evict", "reset", "shutdown"])
def test_late_response_discarded(monkeypatch, live, operation):
    s = example()
    sessions = [s]
    lock = Lock()
    monitor = wm.Monitor(lock, lambda: sessions, api._process)
    wm.start(s, "APT-1", JEJU, NOW)

    def fetch(area):
        assert not lock.locked()
        if operation == "stop":
            wm.stop(s, "APT-1")
        elif operation == "evict":
            sessions.clear()
        elif operation == "reset":
            sessions[0] = example()
            wm.start(sessions[0], "APT-1", area, NOW)
        else:
            monitor.shutdown()
        return forecast(area)

    monkeypatch.setattr(meteo, "fetch", fetch)
    monitor.tick()
    assert not s.get("weather_log")
    assert all(not new.get("weather_log") for new in sessions)


def test_far_future_cancelled_and_expired_do_not_fetch(live):
    s = example()
    item = next(i for i in s["state"].items if i.id == "APT-1")
    item.at = (NOW + timedelta(days=8)).isoformat()
    monitor = wm.Monitor(Lock(), lambda: [s], api._process)
    wm.start(s, item.id, JEJU, NOW)
    monitor.tick()
    assert wm.panel(s)["watches"][0]["status"] == "waiting"
    item.status = "cancelled"
    monitor.tick()
    assert wm.panel(s)["watches"] == []
    item.status = "booked"
    wm.start(s, item.id, TOKYO, NOW)
    live[0] += timedelta(days=8)
    monitor.tick()
    assert not s["weather_watches"]


def test_rate_limit_and_missing_hours(monkeypatch, live):
    s = example()
    wm.start(s, "APT-1", JEJU, NOW)
    monitor = wm.Monitor(Lock(), lambda: [s], api._process)
    attempts = []

    def limited(area):
        attempts.append(area)
        httpx.Response(429, request=httpx.Request("GET", meteo.URL), headers={"Retry-After": "3600"}).raise_for_status()

    monkeypatch.setattr(meteo, "fetch", limited)
    monitor.tick()
    assert wm.panel(s)["watches"][0]["status"] == "error"
    live[0] += meteo.INTERVAL
    monitor.tick()
    assert not monitor.cache.read(TOKYO, live[0]).forecast
    assert attempts == [JEJU]
    incomplete = forecast(JEJU)
    incomplete.hours.pop(NOW + timedelta(hours=3))
    monkeypatch.setattr(meteo, "fetch", lambda area: incomplete)
    live[0] += meteo.INTERVAL
    monitor.tick()
    assert wm.panel(s)["watches"][0]["status"] == "missing"
    assert not s.get("weather_log")


def test_outage_removes_stale_note_and_recovery_keeps_one_alert(monkeypatch, live):
    s = example()
    state = s["state"]
    item = next(i for i in state.items if i.id == "APT-1")
    wm.start(s, item.id, TOKYO, NOW)
    monitor = wm.Monitor(Lock(), lambda: [s], api._process)
    later = NOW + timedelta(hours=7)

    def fetch(area):
        if live[0] == NOW + meteo.INTERVAL:
            raise httpx.ConnectTimeout("연결 실패")
        return forecast(area, live[0])

    monkeypatch.setattr(meteo, "fetch", fetch)
    monitor.tick()
    assert "일본 도쿄" in option_note(state, item, later, NOW)
    live[0] += meteo.INTERVAL
    monitor.tick()
    assert wm.panel(s)["watches"][0]["advice"] is None
    assert not option_note(state, item, later, live[0])
    live[0] += timedelta(minutes=10)
    monitor.tick()
    assert wm.panel(s)["watches"][0]["advice"]["peak_pct"] == 70
    assert "30%" in option_note(state, item, later, live[0])
    assert len(s["weather_log"]) == 1


def test_no_background_task_by_default(monkeypatch):
    monkeypatch.delenv("REROUTE_WEATHER_LIVE", raising=False)
    assert not wm.enabled()
    assert TestClient(api.app).get("/weather/watch").status_code == 404


def test_startup_and_shutdown(monkeypatch, live):
    monkeypatch.setattr(api, "_weather", None)
    monkeypatch.setattr(api, "load_dotenv", lambda: None)
    monkeypatch.setattr(api, "_weather_sessions", list)
    monkeypatch.setattr(api, "_stop_slack", lambda: None)
    monkeypatch.setattr(api.gmail_push, "start", lambda: None)
    monkeypatch.setattr(api.gmail_push, "stop", lambda: None)
    monkeypatch.setattr(api.flight_monitor, "start", lambda: None)
    monkeypatch.setattr(api.flight_monitor, "shutdown", lambda: None)
    with TestClient(api.app):
        worker = api._weather
        assert worker.thread.is_alive()
    assert api._weather is None and not worker.thread.is_alive()


def test_watch_api_with_real_clock_trip(monkeypatch, live):
    monkeypatch.setattr(api, "_S", {})
    monkeypatch.setattr(api, "_weather", wm.Monitor(api._LOCK, api._weather_sessions, api._process))
    monkeypatch.setattr(meteo, "fetch", forecast)
    monkeypatch.setattr(api, "_now", lambda session: live[0])
    client = TestClient(api.app)
    assert client.post("/reset", json={"scenario_id": "weather-live"}).status_code == 200
    trip = client.post("/items", json={"name": "일본 산책", "at": "2027-05-25T10:30:00+09:00"}).json()["trip"]
    target = trip["items"][0]["id"]
    data = {"action": "start", "item_id": target, "area": TOKYO}
    assert client.post("/weather/watch", json={**data, "area": "임의 주소"}).status_code == 422
    assert client.post("/weather/watch", json=data).status_code == 200
    assert api._weather.wake.is_set()
    api._weather.tick()
    panel = client.get("/weather/watch").json()
    assert panel["watches"][0]["advice"]["area"] == TOKYO
    assert len(panel["history"]) == 1
    state = api._S["state"]
    item = state.items[0]
    assert "30%" in option_note(state, item, NOW + timedelta(hours=4), NOW)
    stopped = client.post("/weather/watch", json={"action": "stop", "item_id": target}).json()
    assert stopped["watches"] == []
    assert not option_note(state, item, NOW + timedelta(hours=4), NOW)


def test_earlier_time_expires_even_with_cached_forecast(monkeypatch, live):
    s = example()
    s["state"], (event,) = load_scenario_inputs("S27")
    live[0] = event.occurred_at.astimezone(UTC)
    f = Forecast.parse(event.forecast)
    monkeypatch.setattr(meteo, "fetch", lambda _: f)
    monitor = wm.Monitor(Lock(), lambda: [s], api._process)
    wm.start(s, "APT-1", JEJU, live[0])
    monitor.tick()
    assert "T09:30" in wm.panel(s)["watches"][0]["advice"]["suggested_start"]
    live[0] += timedelta(minutes=25)
    assert wm.panel(s)["watches"][0]["status"] == "checking"
    monitor.tick()
    assert "T10:00" in wm.panel(s)["watches"][0]["advice"]["suggested_start"]


def test_live_small_changes_refresh_card_without_another_notification(monkeypatch, live):
    session = example()
    monitor = wm.Monitor(Lock(), lambda: [session], api._process)
    wm.start(session, "APT-1", JEJU, NOW)
    monkeypatch.setattr(meteo, "fetch", lambda area: forecast(area, live[0], pct))
    for pct in (70, 71, 72):
        monitor.tick()
        panel = wm.panel(session)
        assert len(panel["history"]) == 1
        advice = panel["watches"][0]["advice"]
        assert advice["peak_pct"] == pct and "T12:00" in advice["suggested_start"]
        assert datetime.fromisoformat(advice["issued_at"]) == live[0]
        live[0] += meteo.INTERVAL
