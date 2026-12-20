"""공개 서버 외부 API 게이트: 시연 암호 없이 열되 하루 상한·캐시, CI는 언제나 꺼짐."""

from datetime import date, datetime

import httpx
import pytest
from fastapi.testclient import TestClient

from reroute import api, external, weather_monitor
from reroute.pipeline import indoor_routes, indoor_search, routes


@pytest.fixture
def public(monkeypatch):
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.setenv("REROUTE_PUBLIC", "1")
    monkeypatch.setenv("REROUTE_GOOGLE_PLACES_KEY", "fake")
    calls = []

    def post(url, **kwargs):
        calls.append(url)
        return httpx.Response(200, json={"places": []}, request=httpx.Request("POST", url))

    monkeypatch.setattr(httpx, "post", post)
    return calls


def test_public_calls_without_key_once_then_cache(public):
    # 시연 화면은 시연 암호를 보내지 않는다: 공개 서버도 암호 없이 부르고 같은 조회는 캐시
    assert indoor_search.search("제주시", date(2027, 5, 25)) == []
    assert indoor_search.search("제주시", date(2027, 5, 25)) == []
    assert len(public) == 1


def test_limit_stops_calls(public, monkeypatch):
    monkeypatch.setenv("REROUTE_DAILY_MAP_CALLS", "1")
    indoor_search.search("제주시", date(2027, 5, 25))
    external._CACHE.clear()
    assert indoor_search.search("제주시", date(2027, 5, 25)) is None
    assert external.limited()
    row = {"coords": {"latitude": 33.4, "longitude": 126.4}, "one_way_min": None, "visit_min": 40, "price_krw": 0}
    for name in ("taxi", "transit"):
        monkeypatch.setattr(routes, name, lambda *a: pytest.fail("상한이면 부르지 않아요"))
    when = datetime(2027, 5, 25, 10)
    indoor_routes.enrich([row], {"latitude": 33.5, "longitude": 126.5}, when, when)
    assert "mode" not in row  # 값을 만들어 내지 않는다
    assert len(public) == 1


def test_ci_always_off(public, monkeypatch):
    monkeypatch.setenv("CI", "true")
    monkeypatch.setenv("REROUTE_WEATHER_LIVE", "1")
    assert not indoor_search.enabled()
    assert not weather_monitor.enabled()


@pytest.mark.parametrize("key", [None, "wrong"])
def test_public_map_open_without_demo_key(public, monkeypatch, key):
    monkeypatch.setenv("REROUTE_DEMO_KEY", "secret")
    seen = []
    monkeypatch.setattr(api, "_gmail_news", lambda s, demo_key: seen.append(external.allowed()))
    headers = {"X-Demo-Key": key} if key else {}
    assert TestClient(api.app).get("/trip", headers=headers).is_success
    assert seen and set(seen) == {True}


def test_cache_prunes_and_spend_per_request(monkeypatch):
    monkeypatch.setattr(external, "CACHE_MAX", 2)
    for n in range(3):
        external.cached(("k", n), lambda n=n: n)
    assert list(external._CACHE) == [("k", 1), ("k", 2)]  # 상한을 넘으면 오래된 것부터
    external._CACHE[("k", 1)] = (external._CACHE[("k", 1)][0] - external.CACHE_SEC, 1)
    external.cached(("k", 3), lambda: 3)
    assert ("k", 1) not in external._CACHE  # 만료된 항목은 지운다
    used = external._USED["calls"]
    assert external.cached(("k", 4), lambda: external.spend() and external.spend() and 4, spend_once=False) == 4
    assert external._USED["calls"] == used + 2  # 실제 요청 수만큼 센다


def test_map_usage_reports_count(public, monkeypatch):
    monkeypatch.setenv("REROUTE_DAILY_MAP_CALLS", "5")
    external.spend()
    body = TestClient(api.app).get("/map-usage").json()
    assert body["used"] == 1 and body["limit"] == 5 and body["remaining"] == 4 and body["enabled"]
    assert body["google_key"] is True and "fake" not in str(body)  # 키 값은 내보내지 않는다


def test_radius_follows_free_time():
    from reroute.pipeline.indoor_search import radius_for
    assert radius_for(40) == 3000.0 and radius_for(60) == 5000.0 and radius_for(180) == 35000.0 and radius_for(600) == 50000.0
