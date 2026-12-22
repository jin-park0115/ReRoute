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
    monkeypatch.setattr(routes, "clock", lambda: NOW)  # 실제 시각을 시연 시각에 맞춘다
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
    assert routes.taxi(A, B, NOW + timedelta(minutes=5), NOW)["basis"] == "조회 시점 교통"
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


@pytest.mark.parametrize("answer, reason", [
    (httpx.ReadTimeout("slow https://example.test?start_x=126.5"), "ReadTimeout"),
    (httpx.Response(500, text="down"), "HTTP 500"),
    (httpx.Response(400, json={"code": -10, "msg": "API limit has been exceeded."}), "HTTP 400, 코드 -10"),
    (httpx.Response(200, json={"status": "NO_RESULT"}), "status NO_RESULT"),
    (httpx.Response(200, json={}), "KeyError"),
])
def test_kakao_transit_failure_is_logged_without_coordinates(keys, monkeypatch, caplog, answer, reason):
    def get(url, **kwargs):
        if isinstance(answer, Exception):
            raise answer
        answer.request = httpx.Request("GET", url, params=kwargs["params"])
        return answer

    monkeypatch.setattr(httpx, "get", get)
    monkeypatch.setattr(httpx, "post", lambda url, **kw: httpx.Response(
        200, request=httpx.Request("POST", url), json={"routes": [{"duration": "120s"}]}))
    assert routes.transit(A, B, NOW)["provider"] == "Google Routes"
    assert [r.getMessage() for r in caplog.records if r.name == routes.__name__] == [
        f"카카오맵 대중교통 실패, Google Routes로 조회 ({reason})"]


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


def test_demo_clock_far_departure_uses_future_and_timetable(keys, monkeypatch):
    """시연 시계(now)가 2027이어도 실제 시각이 2026이면 택시는 미래 예측, 버스는 같은 요일·시각 시간표."""
    real = datetime.fromisoformat("2026-12-19T15:30:00+09:00")  # 토요일
    monkeypatch.setattr(routes, "clock", lambda: real)
    seen, sent = [], []
    kakao(monkeypatch, {"duration": 720, "fare": {"taxi": 15000, "toll": 0}}, seen)
    assert routes.taxi(A, B, NOW, NOW)["basis"] == "출발 시각 예측"
    assert seen[0] == (routes.KAKAO_FUTURE, {**seen[0][1], "departure_time": "202705250900"})

    def post(url, json, **kw):
        sent.append(json["departureTime"])
        return httpx.Response(200, request=httpx.Request("POST", url), json={"routes": [{"duration": "1800s"}]})

    monkeypatch.setattr(httpx, "post", post)
    monkeypatch.delenv("REROUTE_KAKAO_REST_KEY")  # 시간표 대체는 Google 조회에만 있다
    used = routes.external._USED["calls"]
    assert routes.transit(A, B, NOW)["basis"] == "동일 요일·시각 시간표 기준(추정)"
    assert sent == ["2026-12-22T09:00:00+09:00"]  # 2027-05-25는 화요일: 다음 화요일 09:00
    assert routes.external._USED["calls"] == used + 1  # 바꾼 시각으로 한 번만 조회
    sent.clear()
    routes.transit(A, B, datetime.fromisoformat("2027-05-22T15:00:00+09:00"))  # 같은 토요일, 시각은 이미 지남
    assert sent == ["2026-12-26T15:00:00+09:00"]
    sent.clear()
    near = real + timedelta(days=2)
    assert routes.transit(A, B, near)["basis"] == "출발 시각 예측" and sent == [near.isoformat()]
    monkeypatch.setattr(httpx, "post", lambda url, **kw: httpx.Response(200, request=httpx.Request("POST", url), json={}))
    assert routes.transit(A, B, NOW) is None  # 시간표가 없으면 숫자를 만들지 않는다


def test_leg_cache_splits_current_and_future(keys, monkeypatch):
    calls = []
    monkeypatch.setattr(routes, "taxi", lambda o, d, t, n: calls.append(t) or {"mode": "택시", "minutes": 5, "fare": 1, "basis": "b", "provider": "p"})
    when = NOW + timedelta(minutes=10, seconds=30)
    routes.leg(A, B, when, NOW)
    routes.leg(A, B, when, NOW)
    assert len(calls) == 1  # 같은 기준이면 캐시
    monkeypatch.setattr(routes, "clock", lambda: NOW + timedelta(seconds=40))  # 이제 '곧 출발'
    routes.leg(A, B, when, NOW)
    assert len(calls) == 2


def test_naive_toll_and_timezone_keys(keys, monkeypatch):
    real = datetime.fromisoformat("2026-12-19T15:30:00+09:00")
    monkeypatch.setattr(routes, "clock", lambda: real)
    seen, sent = [], []
    kakao(monkeypatch, {"duration": 600, "fare": {"taxi": 9000}}, seen)
    naive = datetime(2027, 5, 25, 9, 0)
    assert routes.taxi(A, B, naive, naive)["fare"] is None  # 통행료가 빠지면 0원이 아니라 미확인
    assert seen[0][1]["departure_time"] == "202705250900"  # 시간대 없는 시각은 서울 시각
    monkeypatch.setattr(httpx, "post", lambda url, json, **kw: sent.append(json["departureTime"]) or httpx.Response(
        200, request=httpx.Request("POST", url), json={"routes": [{"duration": "60s"}]}))
    routes.transit(A, B, datetime(2026, 12, 20, 10, 0))
    assert sent == ["2026-12-20T10:00:00+09:00"]  # Google에도 시간대를 붙여 보낸다
    seoul, utc = (datetime.fromisoformat(f"2027-05-25T09:00:00+0{h}:00") for h in (9, 0))
    assert routes.slot(seoul) != routes.slot(utc)  # 9시간 다른 출발은 캐시가 겹치지 않는다
    assert routes.slot(seoul)[2] and not routes.slot(real + timedelta(days=1))[2]  # 시간표 대체 여부도 키에


def test_slot_changes_at_seven_day_boundary(monkeypatch):
    edge = NOW - routes.TIMETABLE
    monkeypatch.setattr(routes, "clock", lambda: edge - timedelta(seconds=1))
    far = routes.slot(NOW)
    monkeypatch.setattr(routes, "clock", lambda: edge)
    assert far[2] and routes.slot(NOW)[2] is None  # 경계를 넘으면 실제 시각 조회로, 캐시도 따로


@pytest.mark.parametrize("value, limit", [("", 200), ("5", 5), ("many", 0)])
def test_daily_limit_bad_config_closes(monkeypatch, value, limit):
    monkeypatch.setenv("REROUTE_DAILY_MAP_CALLS", value)
    assert routes.external.daily_limit() == limit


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
    assert indoor_routes.compare_text(row) == "가는 길 차 10분 · 대중교통 약 25분(예상)(오는 길은 다를 수 있어요)"
    indoor_routes.enrich([row], A, NOW, NOW, C, "transit")
    assert row["mode"] == "대중교통" and row["one_way_min"] == row["return_min"] == 25 and row["price_krw"] == 3000
    assert row["steps"] == {"out": [], "back": []}
    indoor_routes.enrich([row], A, NOW, NOW, "fail", "transit")  # 대중교통 실패: 택시로 대신하지 않고 비운다
    assert row["one_way_min"] is None and row["mode"] is None


@pytest.mark.parametrize(("hour", "basis", "steps", "ok"), [
    (20, routes.NO_TIMETABLE, [{}], True), (21, routes.NO_TIMETABLE, [{}], False),  # 21:00 출발 → 22:00 돌아오는 길
    (21, "출발 시각 예측", [{}], True), (21, routes.NO_TIMETABLE, [], True)])  # 시간표가 있거나 걸어가면 막차와 무관
def test_night_return_without_timetable_is_not_recommended(monkeypatch, hour, basis, steps, ok):
    monkeypatch.setattr(routes, "leg_for_mode", lambda *a, **k: {
        "mode": "대중교통", "minutes": 30, "fare": 1500, "basis": basis, "provider": "카카오맵", "steps": steps})
    start = NOW.replace(hour=hour)
    row = {"coords": B, "one_way_min": None, "visit_min": 30, "price_krw": 0}
    indoor_routes.enrich([row], A, start, start, C, "transit")
    assert (row["one_way_min"] is not None) == ok
    assert ("막차" in indoor_routes.transit_reason(row, start, None, "Asia/Seoul")) != ok


def test_enrich_routes_nearest_first(monkeypatch):
    seen = []
    monkeypatch.setattr(routes, "leg", lambda o, d, t, n: seen.append(d) or {
        "mode": "택시", "minutes": 5, "fare": 1000, "basis": "현재 교통", "provider": "카카오"})
    monkeypatch.setattr(routes, "leg_for_mode", lambda *a, **k: None)
    far = [{"coords": {"latitude": A["latitude"] + 0.1 * i, "longitude": A["longitude"]},
            "one_way_min": None, "visit_min": 30, "price_krw": 0, "name": f"far{i}"} for i in (1, 2, 3)]
    near = {"coords": dict(A), "one_way_min": None, "visit_min": 30, "price_krw": 0, "name": "near"}
    rows = [*far, near]  # 구글 인기순: 먼 곳이 앞
    indoor_routes.enrich(rows, A, NOW, NOW, C)
    assert rows[0]["name"] == "near" and near["one_way_min"] == 5 and far[2]["one_way_min"] is None


def test_enrich_budget_retries_one_by_transit(monkeypatch):
    monkeypatch.setattr(routes, "leg", lambda o, d, t, n: {
        "mode": "택시", "minutes": 10, "fare": 20000, "basis": "현재 교통", "provider": "카카오"})
    calls = []

    def by_mode(o, d, t, n, mode, detail=False):
        calls.append(mode)
        return {"mode": "대중교통", "minutes": 25, "fare": 1500, "basis": "출발 시각 예측", "provider": "Google"}

    monkeypatch.setattr(routes, "leg_for_mode", by_mode)
    pricey = {"coords": dict(A), "one_way_min": None, "visit_min": 30, "price_krw": 50000, "admission": 50000}
    unknown = {"coords": dict(A), "one_way_min": None, "visit_min": 30, "price_krw": None}  # 입장료 미확인
    cheap = {"coords": B, "one_way_min": None, "visit_min": 30, "price_krw": 2000}
    indoor_routes.enrich([pricey, unknown, cheap], A, NOW, NOW, C, budget=10000)
    assert unknown["mode"] == "택시"  # 입장료가 확인된 곳을 먼저 다시 본다
    # 입장료만으로 넘는 곳은 건너뛰고 다음 곳만 대중교통 왕복으로 바꾼다
    assert pricey["mode"] == "택시" and cheap["mode"] == "대중교통"
    assert cheap["fare"] == 3000 and cheap["price_krw"] == 5000 and cheap["one_way_min"] == 25
    assert indoor_routes.compare_text(cheap).startswith("가는 길 차 10분 · 대중교통 약 25분")  # 택시 시간 보존
    slow = {"coords": B, "one_way_min": None, "visit_min": 30, "price_krw": 2000}
    indoor_routes.enrich([slow], A, NOW, NOW, C, budget=10000, deadline=NOW + timedelta(minutes=60))
    assert slow["mode"] == "택시" and slow["fare"] == 40000  # 대중교통 25+30+25분은 늦어서 택시 값을 남긴다
    calls.clear()
    row = {"coords": B, "one_way_min": None, "visit_min": 30, "price_krw": 2000}
    indoor_routes.enrich([row], A, NOW, NOW, C, budget=50000)  # 택시로 예산 안이면 다시 보지 않는다
    assert row["mode"] == "택시" and calls == ["transit"]  # 비교용 가는 편 1회뿐


def test_transit_reason_names_the_cause(monkeypatch):
    monkeypatch.setattr(routes.external, "limited", lambda: False)
    start = datetime.fromisoformat("2027-05-25T09:17:00+09:00")
    deadline = datetime.fromisoformat("2027-05-25T10:30:00+09:00")
    row = {"one_way_min": 13, "return_min": 52, "visit_min": 40}
    text = indoor_routes.transit_reason(row, start, deadline, "Asia/Seoul")
    assert "오는 길 52분" in text and "11:02에 돌아와" in text and "(10:30)보다 32분 늦어요" in text
    assert indoor_routes.transit_reason({**row, "return_min": None}, start, deadline, "Asia/Seoul") == "대중교통 경로를 확인하지 못했어요."
    assert indoor_routes.transit_reason(None, start, deadline, "Asia/Seoul") == "이 장소를 다시 찾지 못했어요."
    assert indoor_routes.transit_reason({**row, "return_min": 5}, start, deadline, "Asia/Seoul") == ""
    assert "원래 일정 끝(10:30)" in indoor_routes.transit_reason(row, start, deadline, "Asia/Seoul", "원래 일정 끝")
    monkeypatch.setattr(routes.external, "limited", lambda: True)
    assert "늦어요" in indoor_routes.transit_reason(row, start, deadline, "Asia/Seoul")  # 조회는 됐으니 한도 탓이 아니다
    assert "한도" in indoor_routes.transit_reason({**row, "one_way_min": None}, start, deadline, "Asia/Seoul")


def test_transit_reason_is_timetable_estimate():
    row = {"id": "p", "name": "전시관", "area": "제주 애월", "indoor": True, "mode": "대중교통",
           "hours": {"2027-05-25": ["09:00", "18:00"]}, "one_way_min": 10, "return_min": 20,
           "visit_min": 60, "price_krw": 0, "tags": [], "source": "x", "example": False, "coords": B}
    found = recommend_indoor(plan(), "walk", NOW, [row], travel_allowed=True,
                             deadline=datetime.fromisoformat("2027-05-25T12:30:00+09:00"))["options"]
    assert found[0]["max_stay_min"] == 90 and "시간표 기준 추정" in found[0]["reason"]


def test_estimated_timetable_steps_are_labeled():
    from reroute.pipeline import indoor_routes
    step = {"line": "201", "from": "가", "to": "나", "depart": "2026-12-22T00:08:00Z", "arrive": "2026-12-22T00:20:00Z"}
    row = {"steps": {"out": [step], "back": [step]}, "basis": "동일 요일·시각 시간표 기준(추정)"}
    assert "같은 요일 시간표로 추정" in indoor_routes.steps_text(row, "Asia/Seoul")
    assert "추정" not in indoor_routes.steps_text({**row, "basis": "출발 시각 예측"}, "Asia/Seoul")


KAKAO_BUS = {"status": "OK", "routes": [{
    "properties": {"totalTime": 2105, "transfers": 1, "fare": {"value": 1150}},
    "steps": [
        {"properties": {"type": "BUS", "stops": [{"name": "공항"}, {"name": "중간"}, {"name": "환승"}], "vehicles": [{"name": "302"}, {"name": "315"}]}},
        {"properties": {"type": "WALKING", "stops": [{"name": "환승"}]}},
        {"properties": {"type": "BUS", "stops": [{"name": "환승2"}, {"name": "시청"}], "vehicles": [{"name": "325"}]}}]}]}


def test_transit_uses_kakao_map_in_korea(keys, monkeypatch):
    seen = []

    def get(url, **kw):
        seen.append((url, kw["params"]))
        return httpx.Response(200, request=httpx.Request("GET", url), json=KAKAO_BUS)

    monkeypatch.setattr(httpx, "get", get)
    monkeypatch.setattr(httpx, "post", lambda *a, **k: pytest.fail("국내는 Google을 부르지 않는다"))
    found = routes.transit(A, B, NOW, detail=True)
    assert seen == [(routes.KAKAO_TRANSIT, {"start_x": A["longitude"], "start_y": A["latitude"],
                                            "end_x": B["longitude"], "end_y": B["latitude"]})]
    assert (found["minutes"], found["fare"], found["provider"], found["basis"]) == (36, 1150, "카카오맵", routes.NO_TIMETABLE)
    assert [(x["line"], x["from"], x["to"], x["depart"]) for x in found["steps"]] == [
        ("302", "공항", "환승", None), ("325", "환승2", "시청", None)]
    text = indoor_routes.steps_text({"steps": {"out": found["steps"], "back": []}, "basis": found["basis"]}, "Asia/Seoul")
    assert "공항에서 302 승차, 환승 하차" in text and "막차와 배차를 확인" in text and "시간표 기준" not in text


def test_transit_keeps_the_cheapest_route_too(keys, monkeypatch):
    def route(kind, minutes, fare):
        return {"properties": {"type": kind, "totalTime": minutes * 60, "fare": {"value": fare}}, "steps": []}

    monkeypatch.setattr(httpx, "get", lambda url, **kw: httpx.Response(200, request=httpx.Request("GET", url), json={
        "status": "OK", "routes": [route("BUS", 80, 18000), route("SUBWAY", 90, 4750), route("SUBWAY", 84, 4750)]}))
    found = routes.transit(A, B, NOW, detail=True)
    assert (found["kind"], found["fare"]) == ("버스", 18000)
    assert (found["cheaper"]["kind"], found["cheaper"]["minutes"], found["cheaper"]["fare"]) == ("지하철", 84, 4750)
    assert "cheaper" not in routes.transit(A, B, NOW)


@pytest.mark.parametrize("abroad", [True, False])
def test_transit_falls_back_to_google(keys, monkeypatch, abroad):
    """해외는 카카오를 부르지 않고, 국내에서 카카오가 경로를 못 찾으면 Google로 이어 간다."""
    kakao_calls = []

    def get(url, **kw):
        kakao_calls.append(url)
        return httpx.Response(200, request=httpx.Request("GET", url), json={"status": "NO_RESULTS"})

    monkeypatch.setattr(httpx, "get", get)
    monkeypatch.setattr(httpx, "post", lambda url, **kw: httpx.Response(
        200, request=httpx.Request("POST", url), json={"routes": [{"duration": "120s"}]}))
    end = {"latitude": 35.68, "longitude": 139.76} if abroad else B
    assert routes.transit(A if not abroad else end, end, NOW)["provider"] == "Google Routes"
    assert len(kakao_calls) == (0 if abroad else 1)
