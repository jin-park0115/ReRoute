from datetime import datetime, timedelta

import httpx
import pytest

from reroute.agent import indoor_chat
from reroute.pipeline import indoor_routes, routes
from reroute.tools.indoor import recommend_indoor
from reroute.types import Item, TripState

NOW = datetime.fromisoformat("2027-05-25T09:00:00+09:00")
A, B, C = ({"latitude": 33.0 + i / 10, "longitude": 126.0 + i / 10} for i in range(3))


@pytest.fixture
def keys(monkeypatch):
    monkeypatch.setattr(routes, "allowed", lambda: True)
    monkeypatch.setenv("REROUTE_KAKAO_REST_KEY", "fake")
    monkeypatch.setenv("REROUTE_GOOGLE_PLACES_KEY", "fake")


def kakao(monkeypatch, summary, seen=None):
    def get(url, **kwargs):
        if seen is not None:
            seen.append((url, kwargs["params"]))
        return httpx.Response(200, request=httpx.Request("GET", url), json={"routes": [{"summary": summary}]})

    monkeypatch.setattr(httpx, "get", get)


def test_taxi_current_and_future(keys, monkeypatch):
    seen = []
    kakao(monkeypatch, {"duration": 600, "fare": {"taxi": 9000, "toll": 500}}, seen)
    assert routes.taxi(A, B, NOW + timedelta(minutes=5), NOW)["basis"] == "현재 교통"
    assert routes.taxi(A, B, NOW + timedelta(hours=2), NOW) == {
        "mode": "택시", "minutes": 10, "fare": 9500, "basis": "출발 시각 예측", "provider": "카카오내비"}
    assert seen[0][0] == routes.KAKAO and "departure_time" not in seen[0][1]
    assert seen[1] == (routes.KAKAO_FUTURE, {**seen[0][1], "departure_time": "202705251100"})


def test_missing_fare_is_unknown_not_zero(keys, monkeypatch):
    kakao(monkeypatch, {"duration": 600})
    assert routes.taxi(A, B, NOW, NOW)["fare"] is None
    monkeypatch.setattr(httpx, "post", lambda url, **kw: httpx.Response(
        200, request=httpx.Request("POST", url), json={"routes": [{"duration": "120s"}]}))
    assert routes.transit(A, B, NOW) == {
        "mode": "대중교통", "minutes": 2, "fare": None, "basis": "출발 시각 예측", "provider": "Google Routes"}


def test_failure_and_blocked_return_none(keys, monkeypatch):
    def down(url, **kwargs):
        raise httpx.ConnectError("down")

    monkeypatch.setattr(httpx, "get", down)
    monkeypatch.setattr(httpx, "post", down)
    assert routes.taxi(A, B, NOW, NOW) is None and routes.transit(A, B, NOW) is None
    kakao(monkeypatch, {"duration": 0, "fare": {"taxi": 1, "toll": 0}})
    assert routes.taxi(A, B, NOW, NOW) is None
    monkeypatch.setattr(routes, "allowed", lambda: False)
    monkeypatch.setattr(httpx, "get", lambda *a, **kw: pytest.fail("network"))
    assert routes.leg(A, B, NOW, NOW) is None


def test_point_uses_stored_coords_only():
    assert routes.point(Item(id="a", type="x", coords=A)) == A
    assert routes.point(Item(id="a", type="x", lat=33, lng=126)) == {"latitude": 33.0, "longitude": 126.0}
    assert routes.point(Item(id="a", type="x", location="애월")) is None
    assert routes.point(Item(id="a", type="x", coords={"latitude": 99, "longitude": 1})) is None


def test_two_legs_use_shared_lookup(monkeypatch):
    calls = []

    def leg(origin, destination, departure, now):
        calls.append((origin, destination, departure))
        if destination == "fail":
            return None
        return {"mode": "택시", "minutes": 10, "fare": 1000, "basis": "현재 교통", "provider": "카카오내비"}

    monkeypatch.setattr(routes, "leg", leg)
    row = {"coords": B, "one_way_min": None, "visit_min": 30, "price_krw": 0}
    indoor_routes.enrich([row], A, NOW, NOW, C)
    assert calls == [(A, B, NOW), (B, C, NOW + timedelta(minutes=40))]
    assert row["one_way_min"] == row["return_min"] == 10 and row["price_krw"] == 2000
    untouched = {"coords": B, "one_way_min": None, "visit_min": 30, "price_krw": 0}
    indoor_routes.enrich([untouched], A, NOW, NOW, "fail")
    assert untouched["one_way_min"] is None and "mode" not in untouched


def plan():
    def item(i, at, **kw):
        return Item(id=i, type="appointment", at=at, location="제주 애월", **kw)

    return TripState(trip_id="t", tz="Asia/Seoul", traveler={}, items=[
        item("hotel", "2027-05-24T20:00:00+09:00", coords=A),
        item("gone", "2027-05-25T09:30:00+09:00", status="cancelled"),
        item("walk", "2027-05-25T10:30:00+09:00", duration_min=60, outdoor=True),
        item("lunch", "2027-05-25T12:00:00+09:00", coords=C),
        item("tomorrow", "2027-05-26T09:00:00+09:00", coords=B),
    ])


def test_neighbors_prev_any_day_next_same_day():
    state = plan()
    before, after = indoor_chat._neighbors(state, state.items[2])
    assert (before.id, after.id) == ("hotel", "lunch")
    state.items[3].status = "cancelled"
    assert indoor_chat._neighbors(state, state.items[2])[1] is None


@pytest.mark.parametrize("deadline, ok", [("12:00", True), ("11:59", False), (None, False)])
def test_deadline_exact_arrival(deadline, ok):
    row = {"id": "p", "name": "전시관", "area": "제주 애월", "indoor": True,
           "hours": {"2027-05-25": ["09:00", "18:00"]}, "one_way_min": 10, "return_min": 20,
           "visit_min": 60, "price_krw": 0, "tags": [], "source": "x", "example": False, "coords": B}
    limit = datetime.fromisoformat(f"2027-05-25T{deadline}:00+09:00") if deadline else None
    found = recommend_indoor(plan(), "walk", NOW, [row], travel_allowed=True, deadline=limit)["options"]
    assert bool(found) is ok
    if ok:
        assert found[0]["coords"] == B and "다음 일정에 늦지 않게 최대 60분 머물 수 있어요(기본 관람 60분)" in found[0]["reason"]


def test_leg_falls_back_to_transit_when_taxi_fails(keys, monkeypatch):
    def down(url, **kwargs):
        raise httpx.ConnectError("kakao down")

    monkeypatch.setattr(httpx, "get", down)
    monkeypatch.setattr(httpx, "post", lambda url, **kw: httpx.Response(
        200, request=httpx.Request("POST", url), json={"routes": [{"duration": "600s"}]}))
    assert routes.leg(A, B, NOW, NOW)["mode"] == "대중교통"


def test_leg_for_mode_never_swaps_provider(keys, monkeypatch):
    """대중교통은 Google만, 택시는 카카오만. 실패해도 다른 수단으로 대신하지 않는다."""
    def down(url, **kwargs):
        raise httpx.ConnectError("kakao down")

    seen = []

    def post(url, **kw):
        seen.append(kw["headers"]["X-Goog-FieldMask"])
        return httpx.Response(200, request=httpx.Request("POST", url), json={"routes": [{
            "duration": "1500s",
            "legs": [{"steps": [
                {"travelMode": "WALK"},
                {"transitDetails": {"transitLine": {"nameShort": "201"},
                                    "stopDetails": {"departureStop": {"name": "가 정류장"}, "arrivalStop": {"name": "나 정류장"},
                                                    "departureTime": "2027-05-25T01:08:00Z", "arrivalTime": "2027-05-25T01:30:00Z"}}},
            ]}]}]})

    monkeypatch.setattr(httpx, "get", down)
    monkeypatch.setattr(httpx, "post", post)
    when = NOW + timedelta(minutes=7)  # 다른 테스트와 캐시가 겹치지 않게
    assert routes.leg_for_mode(A, B, when, NOW, "taxi") is None and seen == []
    found = routes.leg_for_mode(A, B, when, NOW, "transit", detail=True)
    assert found["mode"] == "대중교통" and found["minutes"] == 25
    assert found["steps"] == [{"line": "201", "from": "가 정류장", "to": "나 정류장",
                               "depart": "2027-05-25T01:08:00Z", "arrive": "2027-05-25T01:30:00Z"}]
    assert "transitDetails" in seen[-1]
    assert "steps" not in routes.leg_for_mode(A, B, when, NOW, "transit")  # 비교용은 상세 없이 따로 캐시
    assert "transitDetails" not in seen[-1]
    row = {"steps": {"out": found["steps"], "back": []}}
    text = indoor_routes.steps_text(row, "Asia/Seoul")
    assert "10:08 가 정류장에서 201 승차, 10:30 나 정류장 하차" in text and "돌아오는 길: 노선 정보 없음" in text


def test_enrich_compare_and_transit_mode(monkeypatch):
    calls = []
    monkeypatch.setattr(routes, "leg", lambda o, d, t, n: {"mode": "택시", "minutes": 10, "fare": 1000, "basis": "현재 교통", "provider": "카카오"})

    def by_mode(o, d, t, n, mode, detail=False):
        calls.append((mode, detail))
        if calls[-1] == ("transit", True) and d == "fail":
            return None
        return {"mode": "대중교통", "minutes": 25, "fare": 1500, "basis": "출발 시각 예측", "provider": "Google",
                **({"steps": []} if detail else {})}

    monkeypatch.setattr(routes, "leg_for_mode", by_mode)
    row = {"coords": B, "one_way_min": None, "visit_min": 30, "price_krw": 0}
    indoor_routes.enrich([row], A, NOW, NOW, C)
    assert row["mode"] == "택시" and row["transit_min"] == 25 and calls == [("transit", False)]
    assert indoor_routes.compare_text(row) == "편도 차 10분 · 대중교통 약 25분(시간표 기준)"
    indoor_routes.enrich([row], A, NOW, NOW, C, "transit")
    assert row["mode"] == "대중교통" and row["one_way_min"] == row["return_min"] == 25 and row["price_krw"] == 3000
    assert row["steps"] == {"out": [], "back": []}
    indoor_routes.enrich([row], A, NOW, NOW, "fail", "transit")  # 대중교통 실패: 택시로 대신하지 않고 비운다
    assert row["one_way_min"] is None and row["mode"] is None


def test_transit_reason_is_timetable_estimate():
    row = {"id": "p", "name": "전시관", "area": "제주 애월", "indoor": True, "mode": "대중교통",
           "hours": {"2027-05-25": ["09:00", "18:00"]}, "one_way_min": 10, "return_min": 20,
           "visit_min": 60, "price_krw": 0, "tags": [], "source": "x", "example": False, "coords": B}
    found = recommend_indoor(plan(), "walk", NOW, [row], travel_allowed=True,
                             deadline=datetime.fromisoformat("2027-05-25T12:30:00+09:00"))["options"]
    assert found[0]["max_stay_min"] == 90 and "시간표 기준 추정" in found[0]["reason"]
