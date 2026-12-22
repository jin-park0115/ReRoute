"""날씨 추천: 외부 예보·지도·모델은 모두 가짜다."""

from datetime import UTC, datetime, timedelta
from threading import Barrier, Thread

import httpx
import pytest
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage

from reroute import api, external
from reroute import weather_monitor as wm
from reroute.agent import chat_undo, indoor_chat, routie, weather_pick
from reroute.pipeline import booking_sync, indoor_search
from reroute.pipeline import open_meteo as meteo
from reroute.tools.weather import Forecast, option_check
from reroute.types import Item
from tests.test_routie import _call, _calls, _model

NOW = datetime(2027, 5, 25, 0, tzinfo=UTC)  # 서울 09시
AT = "2027-05-25T11:00:00+09:00"
MUSEUM, GALLERY, CAFE = ({"id": i, "name": n, "area": "서귀포", "indoor": True, "hours": {"2027-05-25": ["09:00", "20:00"]},
                          "one_way_min": 5, "return_min": 6, "visit_min": 40, "price_krw": p, "fare": 8600, "mode": "택시",
                          "admission": 0 if p else None, "basis": "예측",
                          "tags": [t], "source": f"https://maps.google.com/?cid={i}", "example": False}
                         for i, n, t, p in (("a", "감귤 박물관", "박물관", None), ("g", "바다 갤러리", "미술", None),
                                            ("c", "언덕 카페", "카페", 8600)))


@pytest.fixture
def trip(monkeypatch):
    for key in ("CI", "REROUTE_PUBLIC", "RENDER_EXTERNAL_URL", "REROUTE_KAKAO_REST_KEY", "REROUTE_GOOGLE_PLACES_KEY"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("REROUTE_WEATHER_LIVE", "1")
    monkeypatch.setenv("REROUTE_MODE", "cached")
    monkeypatch.setattr(wm, "clock", lambda: NOW)
    monkeypatch.setattr(api, "_now", lambda s: NOW)
    world = {"rain": lambda hour: 90, "gust": lambda hour: 3, "museum": [MUSEUM, GALLERY], "cafe": [CAFE], "searches": []}

    def fetch(area):
        ends = [NOW + timedelta(hours=h) for h in range(1, 14)]
        return Forecast(area, NOW, {t: world["rain"]((t.hour + 8) % 24) for t in ends},
                        {t: {"precipitation_mm": 1, "wind_ms": 2, "gust_ms": world["gust"]((t.hour + 8) % 24)} for t in ends})

    def places(s, area, day, center=None, radius=0, cafe=False, timeout=3):
        world["searches"].append("cafe" if cafe else "museum")
        rows = world["cafe" if cafe else "museum"]
        return rows and [dict(r) for r in rows]

    monkeypatch.setattr(meteo, "fetch", fetch)
    monkeypatch.setattr(indoor_chat, "_records", places)
    monkeypatch.setattr("reroute.pipeline.indoor_fees.enrich", lambda *a: None)
    monkeypatch.setattr("reroute.pipeline.indoor_routes.enrich", lambda *a: None)
    monkeypatch.setattr(api, "_S", {})
    monkeypatch.setattr(api, "_weather", wm.Monitor(api._LOCK, api._weather_sessions, api._process))
    c = TestClient(api.app)
    assert c.post("/reset", json={"scenario_id": "weather-live"}).is_success
    api._S["state"].traveler.update(max_extra_cost=20000, interests=[])
    api._S["state"].items.append(Item(id="WALK", type="appointment", name="해안 산책", at=AT, duration_min=60,
                                      status="booked", location="서귀포"))
    world["client"] = c
    return world


def row(c):
    c.get("/weather/watch")
    api._weather.tick()
    return c.get("/weather/watch").json()["watches"][0]


def recommend(c, action="initial", **extra):
    data = c.get("/weather/watch").json()
    if action == "retry":
        extra.setdefault("card_id", data["watches"][0]["recommend"]["card"]["card_id"])
    r = c.post("/weather/recommend", json={"trip_key": data["trip_key"], "item_id": "WALK", "action": action,
                                           "key": data["watches"][0]["recommend"]["key"], **extra})
    assert r.is_success, r.text
    return r.json()["watches"][0]["recommend"]


def walk():
    return next(i for i in api._S["state"].items if i.id == "WALK")


def test_outdoor_plan_is_watched_and_recommended_without_asking(trip):
    c = trip["client"]
    first = row(c)
    assert first["area"] == "서귀포" and first["recommend"]["status"] == "needed" and not trip["searches"]
    assert not api._S["chat"]  # 추천 카드와 같은 내용을 대화 글로 또 남기지 않는다
    rec = recommend(c)
    card = rec["card"]
    assert rec["status"] == "ready" and card["kind"] == "place" and "감귤 박물관" in card["title"]
    assert card["selection"] == "rule" and "입장료는 확인하지 못했어요." in card["warnings"]
    assert "_context" not in str(rec) and walk().at == AT  # 승인 전에는 그대로
    before = len(trip["searches"])
    assert recommend(c)["card"]["card_id"] == card["card_id"] and len(trip["searches"]) == before  # 두 번 계산하지 않는다


@pytest.mark.parametrize(("name", "extra", "watched"), [
    ("애월 해변 산책", {}, "제주 애월"), ("카페 정원", {}, None), ("저녁 약속", {}, None), ("산책", {"outdoor": False}, None),
    ("오름 등산", {"coords": {"latitude": 33.26, "longitude": 126.5}}, "서귀포"),
    ("해변 산책", {"coords": {"latitude": 37.8, "longitude": 128.9}}, None),  # 지원 지역 밖
    ("제주시 협재해변 산책", {}, "제주시"),  # 일정 추가 화면의 예시
    ("성산동 공원 산책", {}, None), ("서울 성산동 공원 산책", {}, "서울"), ("성산대교 산책", {"location": "서울"}, "서울"),
    ("성산동 공원 산책", {"coords": {"latitude": 37.565, "longitude": 126.91}}, "서울"),
    ("성산일출봉 산책", {}, "제주 성산"), ("성산 해안 산책", {"location": "제주"}, "제주 성산"),
    ("해변 산책", {"location": "서귀포시 성산읍"}, "제주 성산"), ("해안 산책", {"location": "제주시 애월읍"}, "제주 애월"),
    ("서울숲 산책", {}, "서울"), ("부산시민공원 산책", {}, "부산"), ("나하나 공원 산책", {}, None), ("나하 해변 산책", {}, "일본 나하"),
    ("서울에서 부산 해변 산책", {}, None),  # 어느 쪽인지 모름
])
def test_auto_watch_only_when_clear(trip, name, extra, watched):
    item = Item(id="X", type="appointment", name=name, at=AT, status="booked", **extra)
    api._S["state"].items[:] = [item]
    rows = trip["client"].get("/weather/watch").json()["watches"]
    assert [r["area"] for r in rows] == ([watched] if watched else [])


def test_watch_cannot_be_turned_off(trip):
    c = trip["client"]
    row(c)
    assert c.post("/weather/watch", json={"action": "stop", "item_id": "WALK", "area": ""}).status_code == 422
    walk().weather_off = True  # 예전에 끈 일정도 다시 살펴본다
    api.weather_monitor.stop(api._S, "WALK")
    assert [w["item_id"] for w in c.get("/weather/watch").json()["watches"]] == ["WALK"]


@pytest.mark.parametrize(("extra", "ask"), [
    ({"name": "해변 산책"}, True), ({"name": "서울에서 부산 해변 산책"}, True),
    ({"name": "서귀포 해변 산책"}, False),  # 묻지 않고 감시한다
    ({"name": "저녁 약속"}, False), ({"name": "부산 박물관", "type": "ticket"}, False),
    ({"name": "해변 산책", "coords": {"latitude": 37.8, "longitude": 128.9}}, False),  # 예보하지 않는 지역
    ({"name": "해변 산책", "status": "cancelled"}, False), ({"name": "해변 산책", "at": NOW - timedelta(hours=1)}, False),
])
def test_asks_only_unknown_area(trip, extra, ask):
    api._S["state"].items[:] = [Item(**{"id": "X", "type": "appointment", "at": AT, "status": "booked", **extra})]
    c = trip["client"]
    assert c.get("/weather/watch").json()["asks"] == (["X"] if ask else [])
    if ask:
        data = c.post("/weather/watch", json={"action": "start", "item_id": "X", "area": "부산"}).json()
        assert data["asks"] == [] and [w["area"] for w in data["watches"]] == ["부산"]


def test_fixed_date_example_never_asks(trip):
    api._S["state"].items[:] = [Item(id="X", type="appointment", name="해변 산책", at=AT, status="booked")]
    api._S.update(scenario_id="S25", clock="demo")  # 고정 날짜 예제에는 실제 예보를 붙이지 않는다
    assert trip["client"].get("/weather/watch").json()["asks"] == []


FLIGHT = {"type": "flight", "name": None, "at": None}
MEET = {"id": "X", "type": "appointment", "name": "친구와 약속", "at": AT, "status": "booked"}


def test_unclear_plan_is_asked_only_when_risky(trip, monkeypatch):
    c = trip["client"]
    api._S["state"].items[:] = [Item(**MEET, location="서귀포")]
    trip["rain"] = lambda hour: 10
    assert row(c)["advice"] is None  # 비가 안 오면 물을 것이 없다
    api._S["weather_watches"].clear()
    api._weather.cache = meteo.Cache()
    trip["rain"] = lambda hour: 90
    asked = row(c)
    assert asked["unclear"] and asked["advice"] and asked["recommend"]["status"] == "none"  # 답하기 전에는 추천하지 않는다
    # 답하기 전에는 이동 보류나 다른 추천에 쓰지 않는다
    item = api._S["state"].items[0]
    assert not hasattr(item, "weather_area") and not api._S["state"].notified and not api._S.get("weather_log")
    assert option_check(api._S["state"], item, datetime.fromisoformat(item.at), NOW) == ("", False)
    assert c.post("/weather/watch", json={"action": "outdoor", "item_id": "X"}).is_success
    answered = row(c)
    assert not answered["unclear"] and answered["recommend"]["status"] == "needed" and answered["area"] == "서귀포"
    assert api.trip_history.ITEM_FIELDS >= {"outdoor", "weather_area"}  # 답은 여행과 함께 저장된다


@pytest.mark.parametrize("action", ["outdoor", "indoor"])
def test_answer_keeps_other_recommendation(trip, action):
    c = trip["client"]
    api._S["state"].items.append(Item(**{**MEET, "at": "2027-05-25T15:00:00+09:00"}, location="서귀포"))
    row(c)
    card = recommend(c)["card"]
    c.post("/weather/watch", json={"action": action, "item_id": "X"})
    row(c)
    kept = c.get("/weather/watch").json()["watches"][0]["recommend"]
    assert kept["status"] == "ready" and kept["card"] == card
    assert c.post("/chat/confirm", json={"card_id": card["card_id"], "ok": True}).is_success


def test_indoor_answer_ends_the_question(trip):
    c = trip["client"]
    api._S["state"].items[:] = [Item(**MEET, location="서귀포")]
    row(c)
    assert c.post("/weather/watch", json={"action": "indoor", "item_id": "X"}).json()["watches"] == []
    assert c.get("/weather/watch").json()["watches"] == []
    assert c.post("/weather/watch", json={"action": "indoor", "item_id": "없음"}).status_code == 422


@pytest.mark.parametrize(("others", "area"), [
    ([], None), ([{"location": "서귀포"}], "서귀포"), ([{"location": "서귀포"}, {"location": "부산"}], None),
    ([{"location": "서귀포"}, {"coords": {"latitude": 37.8, "longitude": 128.9}}], None),  # 예보하지 않는 곳에도 간다
    ([{"location": "서귀포"}, {"location": "강릉 경포대"}], None),  # 모르는 곳이 적혀 있으면 한 지역이라고 보지 않는다
    ([{"location": "서귀포"}, {"location": "서울 또는 부산"}], None), ([{"location": "서귀포"}, {"name": "강릉 해변 산책"}], None),
    ([{"location": "서귀포"}, {**FLIGHT, "arrive": AT}], None),  # 두 도시에 걸친 날
    # 자정을 넘기는 항공편은 출발일과 도착일 모두 막는다
    ([{"location": "서귀포"}, {**FLIGHT, "depart": "2027-05-25T23:30:00+09:00", "arrive": "2027-05-26T01:00:00+09:00"}], None),
    ([{"location": "서귀포"}, {**FLIGHT, "depart": "2027-05-24T23:30:00+09:00", "arrive": "2027-05-25T01:00:00+09:00"}], None),
    ([{"location": "서귀포"}, {**FLIGHT, "depart": "2027-05-25T23:30:00+09:00"}], None),
    ([{"location": "서귀포"}, {**FLIGHT, "operating_date": "2027-05-25"}], None),  # 시각을 모르고 날짜만 안다
    ([{"location": "서귀포"}, {**FLIGHT, "depart": "2027-05-26T09:00:00+09:00", "arrive": "2027-05-26T10:00:00+09:00"}], "서귀포"),
    ([{"location": "서귀포"}, {**FLIGHT, "depart": "2027-05-25T23:30:00+09:00", "status": "cancelled"}], "서귀포"),
    ([{"location": "서귀포"}, {}], "서귀포"),  # 장소가 없는 일정은 방해하지 않는다
    ([{"location": "서귀포", "at": NOW + timedelta(days=2)}], None), ([{"location": "서귀포", "status": "cancelled"}], None),
])
def test_plan_without_place_uses_the_only_area_of_that_day(trip, others, area):
    items = [Item(**{"id": f"O{n}", "type": "ticket", "name": "박물관", "at": AT, "status": "booked", **o}) for n, o in enumerate(others)]
    api._S["state"].items[:] = [Item(**MEET), *items]
    c = trip["client"]
    assert [w["area"] for w in c.get("/weather/watch").json()["watches"]] == ([area] if area else [])
    if area:  # 그날의 지역이 바뀌면 예보 지역도 바꾼다
        api._S["state"].items[1].location = "부산"
        assert [w["area"] for w in c.get("/weather/watch").json()["watches"]] == ["부산"]


@pytest.mark.parametrize("place", [
    {"location": "강릉 경포대"}, {"location": "서울 또는 부산"}, {"name": "서울이나 부산에서 친구와 약속"},
    {"coords": {"latitude": 37.8, "longitude": 128.9}},
])
def test_plan_with_unknown_place_never_borrows_an_area(trip, place):
    museum = Item(id="O", type="ticket", name="박물관", at=AT, status="booked", location="서귀포")
    api._S["state"].items[:] = [Item(**{**MEET, **place}), museum]
    assert trip["client"].get("/weather/watch").json()["watches"] == []


def _relocate(item_id, place):
    state = api._S["state"]
    notice = booking_sync.update_notice(f"장소가 '{place}'으로 변경되었습니다", state, {}, NOW, "EVT-P", item_id=item_id)
    api._S["state"], _ = booking_sync.apply(state, {}, booking_sync.plan(notice, state, {}, NOW), NOW)
    assert next(i for i in api._S["state"].items if i.id == item_id).location == place


@pytest.mark.parametrize(("place", "area"), [("부산 해운대", "부산"), ("제주 애월", "제주 애월"), ("강릉 경포대", None)])
@pytest.mark.parametrize("before", ["outdoor", "answered", "picked", "reopened", "named", "named_reopened"])
def test_forecast_area_follows_a_moved_plan(trip, before, place, area):
    """장소가 바뀌면 예전 지역 예보를 버린다. 예보하지 않는 곳이면 확인하지 않는다."""
    c, item = trip["client"], api._S["state"].items[-1]
    if before == "answered":
        item.name = "친구와 약속"
        row(c)
        c.post("/weather/watch", json={"action": "outdoor", "item_id": "WALK"})
    if before.startswith("named"):
        item.name = "서귀포 해안 산책"  # 이름에 예전 지역이 남는다
    if before == "picked":
        item.location = None
        c.post("/weather/watch", json={"action": "start", "item_id": "WALK", "area": "서귀포"})
    assert row(c)["area"] == "서귀포"
    recommend(c)
    _relocate("WALK", place)
    if before == "named_reopened":  # 저장했다 다시 열어도 예전 이름으로 돌아가지 않는다
        moved = api._S["state"].items[-1]
        api._S["state"].items[-1] = Item(**moved.model_dump(mode="json", include=api.trip_history.ITEM_FIELDS))
    if before.endswith("reopened"):
        api._S["weather_watches"], api._S["state"].notified = {}, []  # 저장된 여행에는 감시와 지난 예보가 없다
        wm.restore(api._S)
    data = c.get("/weather/watch").json()
    assert [w["area"] for w in data["watches"]] == ([area] if area else [])
    assert all(w["recommend"]["status"] != "ready" for w in data["watches"])  # 예전 지역으로 만든 추천은 쓰지 않는다
    assert not [r for r in api._S["state"].notified if r.get("weather_item") == "WALK"]


def test_background_check_drops_the_old_area_before_the_screen_opens(trip):
    c = trip["client"]
    row(c)
    _relocate("WALK", "강릉 경포대")
    api._weather.tick()
    assert api._S["weather_watches"] == {} and not api._S["state"].notified


def test_time_change_when_rain_stops(trip):
    trip["rain"] = lambda hour: 90 if hour < 13 else 10
    c = trip["client"]
    row(c)
    card = recommend(c)["card"]
    assert card["kind"] == "time" and card["apply_label"] == "13:00로 옮기기"
    assert any("90%에서 10%" in r for r in card["reasons"])
    out = c.post("/chat/confirm", json={"card_id": card["card_id"], "ok": True})
    assert out.is_success and "T13:00" in walk().at and "상대에게 보낼 문구" in out.json()["reply"]
    assert c.post("/chat/confirm", json={"card_id": card["card_id"], "ok": True}).status_code == 404


def test_reason_excludes_kind_and_survives_other_chat(trip):
    c = trip["client"]
    row(c)
    old = recommend(c)["card"]
    second = recommend(c, "retry", feedback="박물관은 별로야")["card"]
    assert "바다 갤러리" in second["title"]
    count = len(trip["searches"])
    assert recommend(c, "retry", card_id=old["card_id"])["card"] == second and len(trip["searches"]) == count  # 낡은 탭
    third = recommend(c, "retry", feedback="갤러리 말고 카페 가고 싶어")["card"]
    assert "언덕 카페" in third["title"] and "음료값은 따로 들어요." in third["warnings"]
    c.post("/chat", json={"text": "오늘 일정 알려줘"})  # 다른 대화를 해도 카드는 남는다
    out = c.post("/chat/confirm", json={"card_id": third["card_id"], "ok": True})
    assert out.is_success, out.text[:200]
    assert walk().name == "언덕 카페" and "해안 산책 대신 언덕 카페" in out.json()["reply"]
    assert not out.json()["trip"]["weather"]["watches"]


def test_strong_wind_never_sends_people_out(trip, monkeypatch):
    monkeypatch.setattr(weather_pick, "_ask", lambda *a, **k: pytest.fail("모델 호출 금지"))
    trip["gust"] = lambda hour: 25
    c = trip["client"]
    row(c)
    card = recommend(c)["card"]
    assert card["kind"] == "skip" and card["selection"] == "safety" and not trip["searches"]
    assert not card["can_retry"] and "이동은 보류" in recommend(c, "retry")["card"]["title"]
    assert recommend(c, "dismiss")["status"] == "dismissed" and walk().status == "booked"


@pytest.mark.parametrize(("from_hour", "kind"), [(12, "skip"), (13, "place")])
def test_place_must_be_safe_until_return(trip, from_hour, kind):
    """원래 일정(11~12시)은 비뿐이어도 돌아오는 12:11 전에 강풍이 시작되면 권하지 않는다."""
    trip["gust"] = lambda hour: 25 if hour >= from_hour else 3
    trip["museum"] = [{**MUSEUM, "visit_min": 60}]
    trip["cafe"] = []
    c = trip["client"]
    row(c)
    assert recommend(c)["card"]["kind"] == kind


def test_undo_restores_length(trip):
    trip["museum"] = [{**MUSEUM, "visit_min": 60}]
    c = trip["client"]
    row(c)
    card = recommend(c)["card"]
    assert "이동까지 포함하면 12:11에 끝나요(원래 12:00)." in card["warnings"]
    out = c.post("/chat/confirm", json={"card_id": card["card_id"], "ok": True}).json()
    assert "이동 포함 11:00~12:11" in out["reply"] and walk().duration_min == 71
    undo = chat_undo._action(api._S["state"])
    api._S["state"].notified.clear()
    api._S["state"].schedule_log[-1]["before_place"]["weather_area"] = None  # 예보 보류와 별개로 길이만 본다
    result = chat_undo.confirm(api._S["state"], chat_undo._action(api._S["state"]), NOW)
    assert undo and result.ok, result.message
    assert next(i for i in result.state.items if i.id == "WALK").duration_min == 60


def test_must_keep_and_no_place(trip):
    trip["museum"] = trip["cafe"] = []
    c = trip["client"]
    api._S["state"].traveler["must_keep"] = ["WALK"]
    row(c)
    card = recommend(c)["card"]
    assert card["kind"] == "keep" and not card["can_apply"] and not card["can_retry"]
    assert c.post("/chat/confirm", json={"card_id": card["card_id"], "ok": True}).status_code == 409
    assert recommend(c, "dismiss")["status"] == "dismissed"


def test_failed_lookup_is_not_called_no_place(trip):
    trip["museum"] = trip["cafe"] = None
    c = trip["client"]
    row(c)
    reasons = recommend(c)["card"]["reasons"]
    assert any("조회하지 못했어요" in r for r in reasons) and not any("찾지 못했어요" in r for r in reasons)


@pytest.mark.parametrize(("minutes", "ok"), [(7, True), (40, False)])
def test_small_traffic_change_does_not_block_approval(trip, minutes, ok):
    c = trip["client"]
    row(c)
    card = recommend(c)["card"]
    trip["museum"] = [{**MUSEUM, "one_way_min": minutes}]
    assert c.post("/chat/confirm", json={"card_id": card["card_id"], "ok": True}).is_success == ok
    assert (walk().name == "감귤 박물관") == ok


def test_known_fare_over_budget_is_never_picked(trip):
    api._S["state"].traveler["max_extra_cost"] = 5000
    c = trip["client"]
    row(c)
    assert recommend(c)["card"]["kind"] == "skip"


def test_forecast_or_plan_change_expires_card(trip):
    c = trip["client"]
    row(c)
    card = recommend(c)["card"]
    api._S["state"].items.append(Item(id="NEW", type="appointment", name="점심", at="2027-05-25T12:30:00+09:00",
                                      duration_min=60, status="booked"))
    assert c.get("/weather/watch").json()["watches"][0]["recommend"]["status"] in ("expired", "needed", "none")
    assert c.post("/chat/confirm", json={"card_id": card["card_id"], "ok": True}).status_code == 409
    assert walk().name == "해안 산책"


def test_places_are_searched_outside_the_trip_lock(trip, monkeypatch):
    c, seen = trip["client"], []
    real = indoor_chat._records

    def slow(*a, **k):
        other = Thread(target=lambda: seen.append(c.get("/weather/watch").json()["watches"][0]["recommend"]["status"]))
        other.start()
        other.join(5)
        return real(*a, **k)

    monkeypatch.setattr(indoor_chat, "_records", slow)
    row(c)
    assert recommend(c)["status"] == "ready"
    assert seen and set(seen) == {"pending"}


def _pick(trip, model, **kw):
    c = trip["client"]
    advice = row(c)["advice"]
    return weather_pick.pick(api._S, walk(), advice, NOW, mode="replay", model=model, **kw)["view"]


READ = _call("read_situation")  # 1=제외, 2=그대로. 다음 도구 결과부터 3번
CULTURE = _call("search_indoor_places", {"kind": "culture"}, "2")


def _answer(choice, *evidence, i="9"):
    return _call("WeatherChoice", {"choice": choice, "evidence": list(evidence)}, i)


def test_agent_choice_and_reasons_are_used(trip):
    view = _pick(trip, _model(READ, CULTURE, _answer(4, "fare", "travel")))
    assert view["selection"] == "agent" and "바다 갤러리" in view["title"]
    assert view["reasons"] == ["오가는 택시 비용은 약 8,600원이에요.", "택시로 가는 데 5분, 돌아오는 데 6분 걸려요."]


def test_agent_decides_what_to_look_up(trip):
    """규칙은 박물관부터 찾지만, 에이전트가 카페만 알아보면 지도도 카페만 부른다."""
    view = _pick(trip, _model(READ, _call("search_indoor_places", {"kind": "cafe"}, "2"), _answer(3, "indoor")))
    assert view["selection"] == "agent" and "언덕 카페" in view["title"] and trip["searches"] == ["cafe"]


def test_agent_keeps_looking_without_repeating_a_search(trip):
    trip["museum"] = []
    view = _pick(trip, _model(READ, _call("check_time_change", i="1"), CULTURE, CULTURE,
                              _call("search_indoor_places", {"kind": "cafe"}, "4"), _answer(3, "travel")))
    assert "언덕 카페" in view["title"] and trip["searches"] == ["museum", "cafe"]


def test_skip_says_nothing_found_only_after_looking_everywhere(trip):
    trip["museum"] = trip["cafe"] = []
    lost = "조건에 맞는 다른 시간이나 실내 장소를 찾지 못했어요."
    view = _pick(trip, _model(READ, CULTURE, _answer(1, "avoid")))
    assert view["kind"] == "skip" and lost not in view["reasons"] and view["can_retry"]
    view = _pick(trip, _model(READ, _call("check_time_change", i="1"), CULTURE,
                              _call("search_indoor_places", {"kind": "cafe"}, "4"), _answer(1, "avoid")))
    assert view["selection"] == "agent" and lost in view["reasons"]


def test_rejected_kind_is_not_searched(trip):
    view = _pick(trip, _model(READ, _call("search_indoor_places", {"kind": "cafe"}, "2"), CULTURE, _answer(3, "indoor")),
                 feedback=["카페는 싫어"])
    assert view["selection"] == "agent" and trip["searches"] == ["museum"]


def test_answer_sent_with_a_search_is_not_trusted(trip):
    """검색 결과를 보기 전에 찍은 번호는 우연히 맞아도 버린다."""
    view = _pick(trip, _model(READ, _calls(("search_indoor_places", {"kind": "culture"}),
                                           ("WeatherChoice", {"choice": 4, "evidence": ["travel"]}))))
    assert view["selection"] == "rule" and "감귤 박물관" in view["title"]


@pytest.mark.parametrize("failed", [False, True])
def test_refused_or_failed_search_does_not_count_as_looking(trip, failed):
    if failed:
        trip["cafe"] = None
    view = _pick(trip, _model(READ, _call("search_indoor_places", {"kind": "cafe"}, "2"), _answer(1, "avoid")),
                 feedback=[] if failed else ["카페는 싫어"])
    assert view["selection"] == "rule" and view["kind"] == "place" and trip["searches"][-1] == "museum"


def test_searches_asked_together_run_together(trip, monkeypatch):
    both, real = Barrier(2, timeout=5), indoor_chat._records

    def slow(*a, **k):
        both.wait()  # 하나씩 돌면 여기서 시간이 초과돼 추천이 규칙으로 바뀐다
        return real(*a, **k)

    monkeypatch.setattr(indoor_chat, "_records", slow)
    view = _pick(trip, _model(READ, _calls(("search_indoor_places", {"kind": "culture"}), ("search_indoor_places", {"kind": "cafe"})),
                              _answer(3, "indoor")))
    assert view["selection"] == "agent" and sorted(trip["searches"]) == ["cafe", "museum"]


def test_hidden_subagent_cannot_pass_the_model_limit(trip, monkeypatch):
    calls = [_call("task", {"description": "x", "subagent_type": "general-purpose"}),
             *(_call("check_time_change", i=str(n)) for n in range(2, 13)), AIMessage(content="끝")]
    model, left = _model(*calls), [True]
    monkeypatch.setattr(routie, "make_model", lambda mode: model)
    advice = row(trip["client"])["advice"]
    view = weather_pick.pick(api._S, walk(), advice, NOW, mode="replay", reserve=lambda: bool(left and left.pop()))["view"]
    assert view["selection"] == "rule" and len(list(model.messages)) == len(calls) - 1


@pytest.mark.parametrize("reason", ["", "feedback", "interests", "next"])
def test_agent_is_asked_only_when_there_is_something_to_weigh(trip, monkeypatch, reason):
    trip["rain"] = lambda hour: 90 if hour < 13 else 10
    if reason == "interests":
        api._S["state"].traveler["interests"] = ["미술"]
    if reason == "next":
        api._S["state"].items.append(Item(id="NEXT", type="appointment", name="점심", at="2027-05-25T17:00:00+09:00",
                                          duration_min=60, status="booked"))
    asked = []
    monkeypatch.setattr(weather_pick, "_ask", lambda *a, **k: asked.append(1))
    view = _pick(trip, _model(), feedback=["늦추기 싫어"] if reason == "feedback" else [])
    assert bool(asked) == bool(reason) and view["kind"] == "time"


def test_rule_does_not_search_places_when_time_works(trip):
    trip["rain"] = lambda hour: 90 if hour < 13 else 10
    c = trip["client"]
    row(c)
    card = recommend(c)["card"]
    assert card["kind"] == "time" and card["can_retry"] and not trip["searches"]
    assert recommend(c, "retry")["card"]["kind"] == "place" and trip["searches"] == ["museum"]


def test_evidence_can_only_be_a_known_id():
    with pytest.raises(ValueError):
        weather_pick.WeatherChoice(choice=1, evidence=["약 8,600원"])  # 실제 모델이 id 대신 문장을 적던 답


@pytest.mark.parametrize("calls", [
    [READ, CULTURE, _answer(99, "fare")],
    [READ, CULTURE, _answer(5, "fare")],  # 알아보지 않은 카페
    [READ, CULTURE, _answer(3, "less_rain")],  # 그 선택지에 없는 근거
    [READ, _answer(1, "avoid")],  # 아무것도 알아보지 않음
    [_answer(3, "fare")],
    [AIMessage(content="갤러리로 가세요")],
])
def test_unverified_answer_falls_back_to_rule(trip, calls):
    view = _pick(trip, _model(*calls))
    assert view["selection"] == "rule" and "감귤 박물관" in view["title"] and trip["searches"] == ["museum"]


def test_daily_limit_stops_the_model(trip, monkeypatch):
    model = _model(AIMessage(content="부르면 안 됨"))
    monkeypatch.setattr(routie, "make_model", lambda mode: model)
    advice = row(trip["client"])["advice"]
    view = weather_pick.pick(api._S, walk(), advice, NOW, mode="replay", reserve=lambda: False)["view"]
    assert view["selection"] == "rule" and next(model.messages).content == "부르면 안 됨"


def test_kakao_closed_mark_drops_place(monkeypatch):
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.setenv("REROUTE_KAKAO_REST_KEY", "fake")
    monkeypatch.setattr(external, "_CACHE", {})
    monkeypatch.setattr(external, "_USED", {"day": None, "calls": 0})

    def get(url, params, **kw):
        names = {"이중섭미술관": ["이중섭미술관 (휴관중)"], "기당미술관": ["기당미술관", "옆 미술관 (휴관중)"]}[params["query"]]
        return httpx.Response(200, request=httpx.Request("GET", url), json={"documents": [{"place_name": n} for n in names]})

    monkeypatch.setattr(httpx, "get", get)
    at = {"latitude": 33.2, "longitude": 126.5}
    rows = [{"id": n, "name": n, "coords": at} for n in ("이중섭미술관", "기당미술관")]
    assert [r["name"] for r in indoor_search.drop_closed(rows)] == ["기당미술관"]


def test_public_owner_uses_live_model_but_guest_does_not(monkeypatch):
    monkeypatch.setenv("REROUTE_CHAT_LIVE", "1")
    monkeypatch.setattr(api.agent.config, "MODEL_SMALL", "m")
    monkeypatch.setattr(api.agent.config, "MODEL_LARGE", "m")
    monkeypatch.setattr(api, "resolve_mode", lambda: type("M", (), {"mode": "replay"}))
    monkeypatch.setattr(api.trip_memory, "connect", lambda request: "store")
    assert api._live_mode(None, {"instance_id": "x"}, "cached") == ("replay", "store")
    assert api._live_mode(None, {}, "cached") == ("cached", None)


