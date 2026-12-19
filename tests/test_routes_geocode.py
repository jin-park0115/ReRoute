import httpx
import pytest

from reroute import external
from reroute.pipeline import routes


@pytest.fixture(autouse=True)
def keys(monkeypatch):
    monkeypatch.setattr(routes, "allowed", lambda: True)
    monkeypatch.setenv("REROUTE_KAKAO_REST_KEY", "fake")
    external._CACHE.clear()
    yield
    external._CACHE.clear()


def serve(monkeypatch, answers):
    seen = []

    def get(url, **kwargs):
        seen.append(url.rsplit("/", 1)[-1])
        assert kwargs["params"]["query"] == "제주시 해안로 1"  # 주소 글자만 보낸다
        return httpx.Response(200, request=httpx.Request("GET", url), json={"documents": answers[url.rsplit("/", 1)[-1]]})

    monkeypatch.setattr(httpx, "get", get)
    return seen


ONE = [{"x": "126.52", "y": "33.51"}]


def test_address_match(monkeypatch):
    seen = serve(monkeypatch, {"address.json": ONE})
    assert routes.geocode(" 제주시 해안로 1 ") == {"latitude": 33.51, "longitude": 126.52}
    assert routes.geocode("제주시 해안로 1") and seen == ["address.json"]  # 같은 주소는 캐시


def test_keyword_fallback_and_ambiguity(monkeypatch):
    serve(monkeypatch, {"address.json": [], "keyword.json": ONE})
    assert routes.geocode("제주시 해안로 1")["latitude"] == 33.51
    external._CACHE.clear()
    serve(monkeypatch, {"address.json": [], "keyword.json": ONE * 2})
    assert routes.geocode("제주시 해안로 1") is None  # 여러 곳이면 고르지 않는다


def test_blocked_missing_or_failing(monkeypatch):
    monkeypatch.setattr(httpx, "get", lambda *a, **kw: (_ for _ in ()).throw(httpx.ConnectError("down")))
    assert routes.geocode("제주시 해안로 1") is None
    serve(monkeypatch, {"address.json": ONE})
    assert routes.geocode("제주시 해안로 1")  # 실패는 저장하지 않아 다음에 다시 조회한다
    assert routes.geocode(None) is None and routes.geocode("숙소") is None
    monkeypatch.setattr(routes, "allowed", lambda: False)
    external._CACHE.clear()
    monkeypatch.setattr(httpx, "get", lambda *a, **kw: pytest.fail("network"))
    assert routes.geocode("제주시 해안로 1") is None


def google(monkeypatch, places):
    monkeypatch.setenv("REROUTE_GOOGLE_PLACES_KEY", "fake")
    monkeypatch.setattr(httpx, "post", lambda url, **kw: httpx.Response(
        200, request=httpx.Request("POST", url), json={"places": places}))


def test_google_fallback_when_kakao_fails(monkeypatch):
    def denied(url, **kwargs):
        return httpx.Response(403, request=httpx.Request("GET", url), json={})

    monkeypatch.setattr(httpx, "get", denied)
    spot = {"location": {"latitude": 33.48, "longitude": 126.49}}
    google(monkeypatch, [spot])
    assert routes.geocode("제주시 해안로 1") == {"latitude": 33.48, "longitude": 126.49}
    external._CACHE.clear()
    google(monkeypatch, [spot, spot])
    assert routes.geocode("제주시 해안로 1") is None  # 두 곳이면 고르지 않는다


def test_kakao_ambiguous_does_not_fall_back(monkeypatch):
    serve(monkeypatch, {"address.json": ONE * 2})
    monkeypatch.setattr(httpx, "post", lambda *a, **kw: pytest.fail("google"))
    assert routes.geocode("제주시 해안로 1") is None


def test_leg_is_gated_cached_and_capped(monkeypatch):
    from datetime import datetime

    calls = []
    monkeypatch.setattr(routes, "taxi", lambda *a: calls.append(1) or {"minutes": 15})
    a, b, when = {"latitude": 33.4, "longitude": 126.3}, {"latitude": 33.5, "longitude": 126.5}, datetime(2027, 5, 25, 10)
    assert routes.leg(a, b, when, when) == routes.leg(a, b, when, when) == {"minutes": 15}
    assert len(calls) == 1  # 같은 구간·출발 시각은 캐시
    external._USED["calls"] = external.daily_limit()
    assert routes.leg(a, {"latitude": 33.6, "longitude": 126.6}, when, when) is None and len(calls) == 1  # 상한
    monkeypatch.setattr(routes, "allowed", lambda: False)
    external._CACHE.clear()
    external._USED["calls"] = 0
    assert routes.leg(a, b, when, when) is None and len(calls) == 1  # 게이트 닫힘


def test_each_paid_request_counts(monkeypatch):
    monkeypatch.setenv("REROUTE_DAILY_MAP_CALLS", "1")
    monkeypatch.setenv("REROUTE_GOOGLE_PLACES_KEY", "fake")
    serve(monkeypatch, {"address.json": [], "keyword.json": []})
    monkeypatch.setattr(httpx, "post", lambda *a, **kw: pytest.fail("한도를 넘어 Google을 부르면 안 돼요"))
    assert routes.geocode("제주시 해안로 1") is None  # 카카오 주소 검색 1회로 한도 소진
    assert external.limited()
