"""실제 장소 검색(#297). 지도 응답은 가짜로 바꿔 끼운다: 실제 API를 부르지 않는다."""

from datetime import datetime

import httpx
import pytest
from fastapi.testclient import TestClient

from reroute import external
from reroute.api import app
from reroute.pipeline import place_search as ps
from reroute.tools.loader import load_trip_state
from reroute.tools.timeutil import parse_aware
from reroute.types import Item

AT, NOW = "2027-05-25T10:00:00+09:00", parse_aware("2027-05-24T09:00:00+09:00")  # 화요일
DAY = [{"open": {"day": d, "hour": 9, "minute": 0}, "close": {"day": d, "hour": 18, "minute": 0}} for d in (0, 2, 3, 4, 5, 6)]


def doc(i, name, kind, x="129.06", y="35.16"):
    return {"id": str(i), "place_name": name, "category_name": kind, "x": x, "y": y, "address_name": "부산 어딘가",
            "road_address_name": "", "place_url": f"http://place.map.kakao.com/{i}"}


@pytest.fixture
def maps(monkeypatch):
    """docs: 검색어 → 카카오 결과, google: 이름 → 구글 장소, seconds: 길찾기 초."""
    fake = {"calls": [], "seconds": 600, "google": {}, "google_status": 200, "docs": {
        "부산": [{"x": "129.0592", "y": "35.1577"}],
        "미술관": [doc(1, "가 미술관", "문화,예술 > 문화시설 > 미술관"), doc(2, "나 미술관(휴관중)", "문화,예술 > 문화시설 > 미술관")],
        "카페": [doc(3, "별다방 서면점", "음식점 > 카페 > 커피전문점 > 별다방"), doc(4, "다 커피", "음식점 > 카페 > 커피전문점"),
               doc(5, "라 커피", "음식점 > 카페")],
        "수목원": [doc(6, "수목원 게스트하우스", "여행 > 숙박 > 게스트하우스")]}}

    def send(method, url, *, params=None, json=None, **_):
        fake["calls"].append((url, params or json))
        req = httpx.Request(method, url)
        if "dapi.kakao" in url:
            if fake["docs"] is None:
                return httpx.Response(500, request=req)
            return httpx.Response(200, json={"documents": fake["docs"].get(params["query"], [])}, request=req)
        if "navi" in url:
            return httpx.Response(200, request=req, json={"routes": [{"result_code": 0, "summary": {"duration": fake["seconds"], "distance": 5000},
                                  "sections": [{"roads": [{"vertexes": [129.0, 35.1, 129.1, 35.2]}]}]}]})
        found = fake["google"].get(json["textQuery"])
        return httpx.Response(fake["google_status"], json={"places": [found] if found else []}, request=req)

    monkeypatch.setenv("REROUTE_PLACES_LIVE", "1")
    monkeypatch.setenv("REROUTE_KAKAO_REST_KEY", "k")
    monkeypatch.setenv("REROUTE_GOOGLE_PLACES_KEY", "g")
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.setattr(httpx, "get", lambda url, **k: send("GET", url, **k))
    monkeypatch.setattr(httpx, "post", lambda url, **k: send("POST", url, **k))
    monkeypatch.setattr(ps, "_paused", float("-inf"))
    monkeypatch.setattr(external, "_CACHE", {})
    monkeypatch.setattr(external, "_USED", {"day": None, "calls": 0})
    ps._FOUND.clear()
    return fake


def google(name, periods=DAY, **more):
    return {"displayName": {"text": name}, "location": {"latitude": 35.16, "longitude": 129.06}, "businessStatus": "OPERATIONAL",
            "regularOpeningHours": {"periods": periods}, **more}


def trip(*items, **taste):
    state = load_trip_state()
    state.items, state.traveler = list(items), {"buffer_min": 0, **taste}
    return state


def visit(at, **more):
    return Item(id="USR-9", type="appointment", name="점심 약속", at=at, duration_min=60,
                coords={"latitude": 35.1577, "longitude": 129.0592}, **more)


def names(out):
    return [p["name"] for p in out["places"]]


def test_mixes_interests_and_drops_chains_closed_and_other_kinds(maps):
    maps["google"]["가 미술관"] = google("가 미술관", priceRange={"endPrice": {"currencyCode": "KRW", "units": "9000"}})
    out = ps.recommend(trip(place_interests=["cafe", "art"]), parse_aware(AT), NOW, near="부산")
    assert names(out) == ["가 미술관", "다 커피", "라 커피"] and out["total"] == out["checked"] == 3 and out["area"] == "부산"
    first, second, _ = out["places"]
    assert (first["opens"], first["closes"], first["price_tier"], first["match"]) == ("09:00", "18:00", "low", "미술·전시")
    assert second["hours_known"] is False and second["price_tier"] is None  # 모르는 값은 만들지 않는다
    assert ps.recommend(trip(), parse_aware(AT), NOW, "nature", "부산")["reason"] == "자료 없음"  # 분류가 숙박이면 뺀다


def test_real_travel_time_and_hours_decide(maps):
    before = visit("2027-05-25T08:30:00+09:00")  # 09:30에 끝난다
    out = ps.recommend(trip(before), parse_aware(AT), NOW, "art")
    assert out["area"] == "점심 약속" and out["places"][0]["travel_min"] == 10 and not out["places"][0]["travel_assumed"]
    external._CACHE.clear()
    maps["seconds"] = 31 * 60
    assert names(ps.recommend(trip(before), parse_aware(AT), NOW, "art")) == []
    maps["google"]["가 미술관"] = google("가 미술관")
    external._CACHE.clear()
    monday = parse_aware("2027-05-31T10:00:00+09:00")
    assert names(ps.recommend(trip(), monday, NOW, "art", "부산")) == []  # 월요일 휴관
    assert names(ps.recommend(trip(), parse_aware("2027-05-25T17:30:00+09:00"), NOW, "art", "부산")) == []  # 18시에 닫는다


def test_google_must_be_the_same_place(maps):
    for other, lat, known in (("다른 미술관", 35.16, False), ("가 미술관 별관", 35.1604, False), ("부산 가 미술관", 35.16, True),
                              ("가 미술관", 35.1624, False)):
        external._CACHE.clear()
        maps["google"]["가 미술관"] = google(other) | {"location": {"latitude": lat, "longitude": 129.06}}
        assert ps.recommend(trip(), parse_aware(AT), NOW, "art", "부산")["places"][0]["hours_known"] is known, other


def test_same_name_nearby_does_not_depend_on_result_order():
    place = {"id": "KAKAO-1", "name": "가 미술관", "location": "부산 중구", "category": "art", "coords": {"latitude": 35.16, "longitude": 129.06}}
    far = google("가 미술관") | {"location": {"latitude": 35.1624, "longitude": 129.06}}  # 약 267m
    here, twin = google("가 미술관", businessStatus="CLOSED_TEMPORARILY"), google("부산 가 미술관")
    for rows, expected in (([far, here], here), ([here, far], here), ([here, twin], None), ([twin, here], None)):
        with pytest.MonkeyPatch.context() as mp:
            mp.setenv("REROUTE_GOOGLE_PLACES_KEY", "g")
            mp.setattr(external, "cached", lambda *a, rows=rows, **k: rows)
            assert ps._google(place) is expected


@pytest.mark.parametrize("at, ok", [("2027-05-27T00:05", False), ("2027-05-27T00:28", False), ("2027-05-27T00:29", True)])
def test_buffer_counts_across_midnight(maps, monkeypatch, at, ok):
    monkeypatch.setenv("REROUTE_MODE", "cached")
    maps["google"]["가 미술관"] = google("가 미술관", [{"open": {"day": 0, "hour": 0, "minute": 0}}])  # 24시간
    maps["seconds"] = 0
    c = TestClient(app)
    c.post("/reset", json={"scenario_id": "S1"})
    pick = c.get("/places/recommendations", params={"at": "2027-05-25T10:00", "category": "art", "near": "부산"}).json()["places"][0]
    c.post("/options", json={"name": "buffer_min", "value": 30})
    assert c.post("/items", json={"name": "저녁", "at": "2027-05-26T22:59"}).status_code == 200  # 23:59에 끝난다
    found = c.get("/places/recommendations", params={"at": at, "category": "art", "near": "부산"}).json()["places"]
    assert bool(found) is ok
    assert (c.post("/items", json={"name": "x", "at": at, "place_id": pick["id"]}).status_code == 200) is ok


def test_buffer_before_next_day_item_and_after_late_landing(maps):
    late = Item(id="F", type="flight", flight="KE1", arrive="2027-05-25T23:58:00+09:00", arrival_airport="PUS")
    next_day = visit("2027-05-26T00:10:00+09:00")
    for item, at in ((late, "2027-05-26T00:05:00+09:00"), (next_day, "2027-05-25T23:00:00+09:00")):
        state = trip(item, buffer_min=30)
        assert ps.recommend(state, parse_aware(at), NOW, "cafe", "부산")["places"] == [], at
    # 전날 저녁에 끝난 일정은 다음 날 아침의 출발지가 아니다
    assert ps.rules._neighbors(trip(visit("2027-05-24T19:00:00+09:00")), parse_aware(AT), parse_aware(AT))[0] is None


def test_price_over_budget_is_refused_when_saving(maps, monkeypatch):
    monkeypatch.setenv("REROUTE_MODE", "cached")
    price = lambda won: {"priceRange": {"endPrice": {"currencyCode": "KRW", "units": won}}}
    maps["google"]["가 미술관"] = google("가 미술관", **price("9000"))
    c = TestClient(app)
    c.post("/reset", json={"scenario_id": "S1"})
    c.post("/options", json={"name": "place_budget", "value": "low"})
    query = {"at": "2027-05-25T10:00", "category": "art", "near": "부산"}
    pick = c.get("/places/recommendations", params=query).json()["places"][0]
    body = {"name": "x", "at": "2027-05-25T10:00", "place_id": pick["id"]}
    # 실제 저장 순서 그대로다: 추천 때 받은 캐시를 지우지 않는다(상재 리뷰)
    maps["google"]["가 미술관"] = google("가 미술관", **price("90000"))
    refused = c.post("/items", json=body)
    assert refused.status_code == 400 and "예산" in refused.json()["error"]
    maps["google"]["가 미술관"] = google("가 미술관", businessStatus="CLOSED_TEMPORARILY")
    closed = c.post("/items", json=body)
    assert closed.status_code == 400 and "영업하지 않아요" in closed.json()["error"]
    maps["google_status"] = 500  # 새로 못 받으면 마지막으로 받은 값으로 검사한다
    assert "영업하지 않아요" in c.post("/items", json=body).json()["error"]
    maps["google_status"] = 200
    maps["google"]["가 미술관"] = google("가 미술관", **price("9000"))
    assert c.post("/items", json=body).status_code == 200


def test_directions_follow_the_day(maps):
    ps.recommend(trip(visit("2027-05-25T12:00:00+09:00")), parse_aware(AT), NOW, "art")
    asked = [p for url, p in maps["calls"] if "navi" in url]
    assert [(p["origin"], p["destination"]) for p in asked] == [("129.06,35.16", "129.0592,35.1577")]  # 장소 → 다음 일정


def test_google_limit_pauses_and_keeps_recommending(maps):
    maps["google_status"] = 429
    assert len(ps.recommend(trip(), parse_aware(AT), NOW, "cafe", "부산")["places"]) == 2
    count = sum("googleapis" in url for url, _ in maps["calls"])
    ps.recommend(trip(), parse_aware(AT), NOW, "art", "부산")
    assert sum("googleapis" in url for url, _ in maps["calls"]) == count


def test_no_place_to_start_from_asks_area_without_searching(maps):
    out = ps.recommend(trip(), parse_aware(AT), NOW)
    assert out["need_area"] and not maps["calls"]
    busy = ps.recommend(trip(visit(AT)), parse_aware(AT), NOW)
    assert "겹쳐" in busy["reason"] and not maps["calls"]
    flight = Item(id="F", type="flight", arrive="2027-05-24T18:00:00+09:00", arrival_airport="CJU")
    assert ps._center(trip(flight), parse_aware(AT), 60, None)[0] == "제주 시내"


@pytest.mark.parametrize("periods, start, expected", [
    ([{"open": {"day": 0, "hour": 0, "minute": 0}}], "10:00", {"hours_known": True}),  # 24시간
    ([{"open": {"day": 2, "hour": 11}, "close": {"day": 3, "hour": 2}}], "20:00", {"hours_known": True, "opens": "11:00", "closes": "23:59"}),
    ([{"open": {"day": 2, "hour": 11}, "close": {"day": 2, "hour": 15}}, {"open": {"day": 2, "hour": 17}, "close": {"day": 2, "hour": 21}}],
     "18:00", {"hours_known": True, "opens": "17:00", "closes": "21:00"}),
])
def test_hours_shapes(periods, start, expected):
    at = datetime.fromisoformat(f"2027-05-25T{start}:00+09:00")
    assert ps._hours({"regularOpeningHours": {"periods": periods}}, at, 60) == expected


def test_pick_is_checked_again_and_added_with_its_location(maps, monkeypatch):
    monkeypatch.setenv("REROUTE_MODE", "cached")
    c = TestClient(app)
    assert c.post("/reset", json={"scenario_id": "S1"}).status_code == 200
    query = {"at": "2027-05-25T10:00", "category": "art", "near": "부산"}
    maps["google"]["가 미술관"] = google("가 미술관")
    pick = c.get("/places/recommendations", params=query).json()["places"][0]
    body = {"name": pick["name"], "at": "2027-05-25T17:30", "place_id": pick["id"]}
    late = c.post("/items", json=body)
    assert late.status_code == 400 and "18:00" in late.json()["error"]
    added = c.post("/items", json=body | {"at": "2027-05-25T10:00"}).json()["trip"]["items"][-1]
    assert added["name"] == "가 미술관" and added["place_coords"] == {"latitude": 35.16, "longitude": 129.06}
    assert c.post("/items", json=body | {"place_id": "KAKAO-999"}).status_code == 400
    external._CACHE.clear()
    maps["docs"] = None
    assert c.get("/places/recommendations", params=query | {"at": "2027-05-26T10:00", "near": ""}).status_code == 503  # 가짜로 채우지 않는다
