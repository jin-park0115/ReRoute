"""공개 서버 외부 API 게이트: 시연 암호가 맞은 요청만, 하루 상한, CI는 언제나 꺼짐."""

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


def test_no_key_no_call(public):
    assert indoor_search.search("제주시", date(2027, 5, 25)) is None
    assert public == []


def test_key_calls_once_then_cache(public):
    token = external.DEMO.set(True)
    try:
        assert indoor_search.search("제주시", date(2027, 5, 25)) == []
        assert indoor_search.search("제주시", date(2027, 5, 25)) == []
    finally:
        external.DEMO.reset(token)
    assert len(public) == 1


def test_limit_stops_calls(public, monkeypatch):
    monkeypatch.setenv("REROUTE_DAILY_MAP_CALLS", "1")
    token = external.DEMO.set(True)
    try:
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
    finally:
        external.DEMO.reset(token)
    assert len(public) == 1


def test_ci_always_off(public, monkeypatch):
    monkeypatch.setenv("CI", "true")
    monkeypatch.setenv("REROUTE_WEATHER_LIVE", "1")
    token = external.DEMO.set(True)
    try:
        assert not indoor_search.enabled()
        assert not weather_monitor.enabled()
    finally:
        external.DEMO.reset(token)


@pytest.mark.parametrize("key, expected", [(None, False), ("wrong", False), ("secret", True)])
def test_session_sets_gate_per_request(public, monkeypatch, key, expected):
    monkeypatch.setenv("REROUTE_DEMO_KEY", "secret")
    seen = []
    monkeypatch.setattr(api, "_gmail_news", lambda s, demo_key: seen.append(external.allowed()))
    headers = {"X-Demo-Key": key} if key else {}
    assert TestClient(api.app).get("/trip", headers=headers).is_success
    assert seen and set(seen) == {expected}
    assert not external.DEMO.get()  # 요청이 끝나면 닫힌다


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


def test_demo_key_reaches_route_threads(public, monkeypatch):
    """경로 조회는 스레드에서 돈다: 시연 암호가 맞은 요청이면 스레드 안에서도 게이트가 열려야 한다."""
    seen = []
    monkeypatch.setattr(routes, "taxi", lambda *a: seen.append(external.allowed()) or None)
    monkeypatch.setattr(routes, "transit", lambda *a: None)
    row = {"coords": {"latitude": 33.4, "longitude": 126.4}, "one_way_min": None, "visit_min": 40, "price_krw": 0}
    when = datetime(2027, 5, 25, 10)
    token = external.DEMO.set(True)
    try:
        indoor_routes.enrich([row], {"latitude": 33.5, "longitude": 126.5}, when, when)
    finally:
        external.DEMO.reset(token)
    assert seen == [True]


def test_radius_follows_free_time():
    from reroute.pipeline.indoor_search import radius_for
    assert radius_for(40) == 3000.0 and radius_for(60) == 5000.0 and radius_for(180) == 35000.0 and radius_for(600) == 50000.0
