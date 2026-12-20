from datetime import date, timedelta

import httpx
import pytest
from fastapi.testclient import TestClient

from reroute import api, external
from reroute.pipeline import indoor_search, routes

Q = "다음 일정까지 2시간 남는데 근처 어디 갈까?"
NEXT = {"latitude": 33.46, "longitude": 126.33}


def place(i, name):
    return {"id": f"g{i}", "coords": {"latitude": 33.4 + i / 100, "longitude": 126.3}, "kind": "museum",
            "name": name, "area": "제주 애월", "indoor": True, "hours": {"2027-05-25": ["09:00", "18:00"]},
            "one_way_min": 3, "visit_min": 40, "price_krw": 0, "tags": ["박물관"],
            "source": f"https://maps.google.com/?cid={i}", "example": False}


@pytest.fixture
def setup(monkeypatch):
    c = TestClient(api.app)
    assert c.post("/reset", json={"scenario_id": "S25"}).is_success
    next(i for i in api._S["state"].items if i.id == "APT-1").coords = NEXT
    found = {"rows": [place(1, "해안 박물관"), place(2, "작은 미술관")], "legs": [], "fare": 3000}
    monkeypatch.setattr(indoor_search, "search", lambda area, day, center=None, radius=3000.0: [dict(r) for r in found["rows"]])

    def leg(origin, destination, departure, now):
        found["legs"].append((origin, destination))
        if found["fare"] == "fail":
            return None
        return {"mode": "택시", "minutes": 10, "fare": found["fare"], "basis": "현재 교통", "provider": "카카오내비"}

    monkeypatch.setattr(routes, "leg", leg)
    return c, found


def ask(c, text=Q):
    return c.post("/chat", json={"text": text}).json()


def confirm(c, card):
    return c.post("/chat/confirm", json={"card_id": card["card_id"], "ok": True})


def test_recommend_then_add_only_after_approval(setup):
    c, found = setup
    before = len(api._S["state"].items)
    card = ask(c)["card"]
    assert card["action"]["type"] == "add_item" and "_context" not in card and card["buttons"]
    assert "해안 박물관" in card["text"] and "6,000원" in card["text"] and "지역 중심(추정)" in card["text"]
    assert found["legs"][1][1] == NEXT  # 후보 → 다음 일정 좌표
    assert len(api._S["state"].items) == before
    assert confirm(c, card).is_success
    added = api._S["state"].items[-1]
    assert added.name == "해안 박물관" and added.opens == "09:00"
    assert confirm(c, card).status_code == 404  # 중복 승인


def test_pick_second(setup):
    c, _ = setup
    ask(c)
    card = ask(c, "2번")["card"]
    assert card["action"]["item"]["name"] == "작은 미술관"


def test_route_failure_and_missing_fare(setup):
    c, found = setup
    found["fare"] = "fail"
    out = ask(c)
    assert out["card"] is None and "찾지 못했어요" in out["reply"]
    found["fare"] = None
    api._S["state"].traveler.pop("max_extra_cost", None)
    card = ask(c)["card"]
    assert "운임 미확인" in card["text"] and "가격 미확인" in card["text"]
    api._S["state"].traveler["max_extra_cost"] = 10000
    card = ask(c)["card"]  # 운임을 모르면 예산 안이라고 단정하지 않고 확인 필요로 보여 준다
    assert card["buttons"] == ["일정에 추가", "취소"] and card["card_id"]  # 화면이 그릴 수 있는 카드
    assert "가격 미확인(예산 10,000원 안인지 확인 필요)" in card["text"]
    found["fare"] = 20000  # 가격이 확인됐고 예산을 넘으면: 예산 안 후보가 없으니 참고로 보여 주고 직접 고르게
    before = len(api._S["state"].items)
    card = ask(c)["card"]
    assert card["buttons"] == ["예산 넘어도 추가", "취소"] and card["action"]["over_budget"] is True
    assert "예산(10,000원) 안에서 다녀올 수 있는 곳은 없어요" in card["text"]
    assert "총 40,000원 · 예산보다 30,000원 이상 더 들어요" in card["text"]
    assert len(api._S["state"].items) == before  # 고르기 전에는 바꾸지 않는다
    assert confirm(c, card).is_success  # 예산 초과를 알고 고른 카드는 재확인에서 막지 않는다
    assert api._S["state"].items[-1].name == "해안 박물관"


def test_normal_card_turning_over_budget_is_blocked(setup):
    c, found = setup
    api._S["state"].traveler["max_extra_cost"] = 10000
    card = ask(c)["card"]  # 왕복 6,000원: 예산 안
    assert card["buttons"][0] == "일정에 추가"
    before = len(api._S["state"].items)
    found["fare"] = 20000  # 승인 직전 다시 보니 예산 초과: 동의 없이 넣지 않는다
    assert confirm(c, card).status_code == 409
    assert len(api._S["state"].items) == before


def test_over_budget_unknown_total_and_floor_change(setup):
    c, found = setup
    for row in found["rows"]:
        row["price_krw"] = None
    found["fare"] = 6000
    api._S["state"].traveler["max_extra_cost"] = 10000
    card = ask(c)["card"]
    assert "총 미확인 · 확인된 비용만 최소 12,000원" in card["text"] and "총 총" not in card["text"] and "안인지 확인 필요" not in card["text"]
    found["fare"] = 8000
    out = confirm(c, card).json()["reply"]
    assert "운임 16,000원" in out and "안인지 확인 필요" not in out


def test_over_budget_floor_change_when_total_unknown(setup, monkeypatch):
    c, found = setup
    for row in found["rows"]:
        row["price_krw"] = None
    fare = {"out": 12000}  # 오는 길 운임은 미확인: 운임 합계도 미확인이라 하한만 비교할 수 있다
    monkeypatch.setattr(routes, "leg", lambda o, d, t, n: {"mode": "택시", "minutes": 10, "basis": "b", "provider": "p",
                                                           "fare": None if d == NEXT else fare["out"]})
    api._S["state"].traveler["max_extra_cost"] = 10000
    card = ask(c)["card"]
    assert card["action"]["over_budget"]
    fare["out"] = 15000
    out = confirm(c, card).json()["reply"]
    assert "최소 12,000원 → 15,000원" in out


def test_within_budget_hides_over_budget(setup, monkeypatch):
    c, found = setup
    api._S["state"].traveler["max_extra_cost"] = 10000
    # 해안 박물관은 왕복 40,000원, 작은 미술관은 6,000원: 예산 안 후보가 있으면 초과 후보는 보이지 않는다
    monkeypatch.setattr(routes, "leg", lambda o, d, t, n: {
        "mode": "택시", "minutes": 10, "basis": "b", "provider": "p",
        "fare": 20000 if o == found["rows"][0]["coords"] or d == found["rows"][0]["coords"] else 3000})
    out = ask(c)
    assert "작은 미술관" in out["card"]["text"] and "해안 박물관" not in out["card"]["text"]
    assert out["card"]["buttons"][0] == "일정에 추가" and "over_budget" not in out["card"]["action"]


def test_changed_schedule_or_price_blocks_approval(setup):
    c, found = setup
    card = ask(c)["card"]
    found["fare"] = 5000  # 같은 장소·시각이면 운임만 바뀌어도 승인하고, 바뀐 비용을 알린다
    out = confirm(c, card)
    assert out.is_success and "총 10,000원 · 운임 10,000원 · 입장료 0원" in out.json()["reply"]
    assert c.post("/reset", json={"scenario_id": "S25"}).is_success  # 빈 시간이 채워졌으니 처음 상태로
    next(i for i in api._S["state"].items if i.id == "APT-1").coords = NEXT
    card = ask(c)["card"]
    next(i for i in api._S["state"].items if i.id == "APT-1").at = "2027-05-25T10:00:00+09:00"
    count = len(api._S["state"].items)
    assert confirm(c, card).status_code == 409 and len(api._S["state"].items) == count


def test_no_search_no_fake_places(setup, monkeypatch):
    c, _ = setup
    monkeypatch.setattr(indoor_search, "search", lambda *a, **kw: None)
    out = ask(c)
    assert out["card"] is None and "조회하지 못했어요" in out["reply"]
    assert ask(c, "실내 대안 보여줘")["card"]  # 날씨 흐름은 그대로


@pytest.mark.parametrize("bus, taxi", [("ok", "ok"), ("fail", "ok"), ("ok", "nofare"), ("fail", "fail")])
def test_airport_bus_vs_taxi(monkeypatch, bus, taxi):
    c = TestClient(api.app)
    assert c.post("/reset", json={"scenario_id": "S25"}).is_success
    state = api._S["state"]
    next(i for i in state.items if i.id == "APT-1").at = "2027-05-25T08:00:00+09:00"
    next(i for i in state.items if i.id == "APT-1").coords = NEXT
    monkeypatch.setattr(routes, "allowed", lambda: True)  # CI에서는 게이트가 닫혀 있어 직접 연다
    seen = []

    def result(kind, mode, fare):
        seen.append(kind)
        if kind == "fail":
            return None
        return {"mode": mode, "minutes": 30, "fare": None if kind == "nofare" else fare,
                "basis": "현재 교통", "provider": "p"}

    monkeypatch.setattr(routes, "transit", lambda o, d, t: result(bus, "대중교통", 1500) if d != NEXT else None)
    monkeypatch.setattr(routes, "taxi", lambda o, d, t, n: result(taxi, "택시", 20000) if o == NEXT else None)
    before = state.model_dump()
    out = ask(c, "공항까지 버스랑 택시 비교해줘")
    text = out["reply"]
    assert out["card"] is None and len(seen) == 2 and "제주공항" in text and "직전 일정 위치" in text
    assert ("1,500원" in text) == (bus == "ok") and ("대중교통: 조회 실패" in text) == (bus == "fail")
    assert ("운임 미확인" in text) == (taxi == "nofare") and "운임 0원" not in text
    assert ("보류" in text) == (bus == taxi == "fail")
    assert api._S["state"].model_dump() == before


def test_free_phrase_and_start_after_ongoing(setup):
    c, found = setup
    state = api._S["state"]
    hotel = next(i for i in state.items if i.id == "HTL-1")
    hotel.at, hotel.duration_min, hotel.coords = "2027-05-25T08:30:00+09:00", 50, {"latitude": 33.45, "longitude": 126.31}
    card = ask(c, "다음 일정까지 시간 비는데 근처 어디 갈까")["card"]
    assert card["action"]["item"]["at"] == "2027-05-25T09:30:00+09:00"  # 09:20 종료 + 이동 10분, 분 단위
    assert found["legs"][0][0] == hotel.coords and "직전 일정 위치" in card["text"]


def test_recheck_is_fresh_and_same_slot(setup, monkeypatch):
    c, _ = setup
    card = ask(c)["card"]
    now = api._now
    monkeypatch.setattr(api, "_now", lambda s: now(s) + timedelta(minutes=11))  # 카드의 출발 시각(10분 뒤)이 지남
    assert confirm(c, card).status_code == 409
    monkeypatch.setattr(api, "_now", now)
    card = ask(c)["card"]
    fresh = []
    leg = routes.leg
    monkeypatch.setattr(routes, "leg", lambda *a: fresh.append((external.FRESH.get(), a[2])) or leg(*a))
    monkeypatch.setattr(api, "_now", lambda s: now(s) + timedelta(minutes=9))  # 읽는 동안 9분 지나도
    assert confirm(c, card).is_success  # 카드에 적은 같은 출발 시각으로 재확인해 통과
    assert fresh and all(f is True for f, _ in fresh)  # 승인 직전은 캐시 대신 새로 조회
    assert api._S["state"].items[-1].at == card["action"]["item"]["at"]


def test_overlapping_next_item_has_no_gap(setup):
    c, found = setup
    state = api._S["state"]
    hotel = next(i for i in state.items if i.id == "HTL-1")
    walk = next(i for i in state.items if i.id == "APT-1")
    hotel.at, hotel.duration_min = "2027-05-25T08:30:00+09:00", 180  # 산책(10:30) 뒤까지 이어짐
    out = ask(c)
    assert out["card"] is None and f"{walk.name}까지 빈 시간이 없어요" in out["reply"] and not found["legs"]


def test_airport_counts_toward_cap(monkeypatch):
    c = TestClient(api.app)
    assert c.post("/reset", json={"scenario_id": "S25"}).is_success
    next(i for i in api._S["state"].items if i.id == "APT-1").coords = NEXT
    next(i for i in api._S["state"].items if i.id == "APT-1").at = "2027-05-25T08:00:00+09:00"
    monkeypatch.setattr(routes, "allowed", lambda: True)
    monkeypatch.setattr(routes, "transit", lambda *a: pytest.fail("상한이면 부르지 않아요"))
    monkeypatch.setattr(routes, "taxi", lambda *a: pytest.fail("상한이면 부르지 않아요"))
    monkeypatch.setenv("REROUTE_DAILY_MAP_CALLS", "0")
    assert "두 경로 모두 조회하지 못해" in ask(c, "공항까지 버스랑 택시 비교해줘")["reply"]


def test_typhoon_blocks_nearby(monkeypatch):
    c = TestClient(api.app)
    assert c.post("/reset", json={"scenario_id": "S28"}).is_success
    monkeypatch.setattr(indoor_search, "search", lambda *a, **kw: pytest.fail("이동 제한이면 찾지 않아요"))
    out = ask(c)
    assert out["card"] is None and "근처 장소 추천은 보류해요" in out["reply"]


def test_unknown_admission_fare_change_is_reported(setup):
    c, found = setup
    for row in found["rows"]:
        row["price_krw"] = None  # 입장료 미확인이면 총비용도 미확인
    api._S["state"].traveler.pop("max_extra_cost", None)
    card = ask(c)["card"]
    found["fare"] = 9000  # 운임만 바뀜: 막지 않고 바뀐 운임을 알린다
    out = confirm(c, card)
    assert out.is_success and "총 미확인 · 운임 18,000원 · 입장료 미확인" in out.json()["reply"]


def test_split_hours_use_matching_row_and_estimated_return(setup):
    c, found = setup
    next(i for i in api._S["state"].items if i.id == "APT-1").coords = None
    morning = place(1, "해안 박물관")
    morning["hours"] = {"2027-05-25": ["06:00", "07:00"]}  # 같은 장소의 이른 영업 구간
    found["rows"] = [morning, place(1, "해안 박물관")]
    card = ask(c)["card"]
    assert card["action"]["item"]["opens"] == "09:00" and "제주 애월 중심(추정)" in card["text"]


def test_places_cache_is_per_center(monkeypatch):
    monkeypatch.setattr(indoor_search, "enabled", lambda: True)
    monkeypatch.setenv("REROUTE_GOOGLE_PLACES_KEY", "fake")
    centers = []

    def post(url, json=None, **kw):
        centers.append(json["locationRestriction"]["circle"]["center"])
        return httpx.Response(200, json={"places": []}, request=httpx.Request("POST", url))

    monkeypatch.setattr(httpx, "post", post)
    day = date(2027, 5, 25)
    indoor_search.search("제주 애월", day, {"latitude": 33.4, "longitude": 126.3})
    indoor_search.search("제주 애월", day, {"latitude": 33.5, "longitude": 126.4})
    assert len(centers) == 2  # 다른 위치의 결과를 재사용하지 않는다


def test_live_forecast_checked_on_next_item(setup, monkeypatch):
    """실시간 예보는 다음 일정 ID로 저장된다: 그 일정 ID로 빈 시간대를 검사해야 한다."""
    from reroute.agent import nearby_chat
    from reroute.tools import weather

    c, _ = setup
    walk = next(i for i in api._S["state"].items if i.id == "APT-1")
    walk.weather_area = walk.location
    seen = []
    monkeypatch.setattr(weather, "option_check", lambda state, item, start, now: seen.append(item) or ("모의 태풍", True))
    out = ask(c)
    assert out["card"] is None and "근처 장소 추천은 보류해요" in out["reply"]
    assert seen[0].id == "APT-1" and seen[0].weather_area == walk.location and seen[0].at != walk.at
    assert walk.at == next(i for i in api._S["state"].items if i.id == "APT-1").at  # 원본은 그대로
    assert nearby_chat.GAP not in {i.id for i in api._S["state"].items}


@pytest.mark.parametrize("limit, calls", [(1, 1), (2, 2)])
def test_airport_spends_per_real_request(monkeypatch, limit, calls):
    c = TestClient(api.app)
    assert c.post("/reset", json={"scenario_id": "S25"}).is_success
    next(i for i in api._S["state"].items if i.id == "APT-1").coords = NEXT
    next(i for i in api._S["state"].items if i.id == "APT-1").at = "2027-05-25T08:00:00+09:00"
    monkeypatch.setattr(routes, "allowed", lambda: True)
    monkeypatch.setenv("REROUTE_DAILY_MAP_CALLS", str(limit))
    monkeypatch.setenv("REROUTE_GOOGLE_PLACES_KEY", "fake")
    monkeypatch.setenv("REROUTE_KAKAO_REST_KEY", "fake")
    sent = []

    def fake(url, **kw):
        sent.append(url)
        return httpx.Response(500, request=httpx.Request("GET", url))

    monkeypatch.setattr(httpx, "get", fake)
    monkeypatch.setattr(httpx, "post", fake)
    ask(c, "공항까지 버스랑 택시 비교해줘")
    assert len(sent) == calls  # 남은 한도만큼 실제로 요청한다(한도만 깎이고 요청은 안 하는 일 없음)


def test_airport_before_first_item_uses_next_area(monkeypatch):
    c = TestClient(api.app)
    assert c.post("/reset", json={"scenario_id": "S25"}).is_success  # 시연 시작은 첫 일정(10:30) 전
    monkeypatch.setattr(routes, "allowed", lambda: True)
    found = {"minutes": 30, "fare": 1500, "basis": "b", "provider": "p"}
    monkeypatch.setattr(routes, "transit", lambda o, d, t: {**found, "mode": "대중교통"})
    monkeypatch.setattr(routes, "taxi", lambda o, d, t, n: {**found, "mode": "택시"})
    text = ask(c, "공항까지 버스랑 택시 비교해줘")["reply"]
    assert "제주 애월 중심(추정)" in text and "조회 실패" not in text


def test_known_fare_over_budget_and_estimated_hours(setup):
    c, found = setup
    for row in found["rows"]:
        row["price_krw"] = None  # 입장료 미확인
    found["fare"] = 6000  # 왕복 12,000원: 운임만으로 예산 초과
    api._S["state"].traveler["max_extra_cost"] = 10000
    card = ask(c)["card"]
    assert card["action"]["over_budget"] and "예산보다 2,000원 이상 더 들어요" in card["text"]  # 확인된 운임만으로 계산
    found["fare"] = 1000
    for row in found["rows"]:
        row["hours_note"] = "영업시간은 같은 요일 기준(추정)"
    card = ask(c)["card"]
    assert "같은 요일 기준(추정)" in card["text"]
    assert "opens" not in card["action"]["item"]  # 추정 영업시간은 확정 제약으로 저장하지 않는다


def test_one_known_leg_fare_over_budget(setup, monkeypatch):
    c, found = setup
    # 가는 길만 운임 확인, 오는 길(다음 일정 좌표로) 미확인. 스레드 순서와 무관하게 목적지로 정한다
    monkeypatch.setattr(routes, "leg", lambda o, d, t, n: {"mode": "택시", "minutes": 10, "fare": None if d == NEXT else 12000,
                                                           "basis": "b", "provider": "p"})
    for row in found["rows"]:
        row["price_krw"] = None
    api._S["state"].traveler["max_extra_cost"] = 10000
    card = ask(c)["card"]
    assert card["action"]["over_budget"] and "예산보다 2,000원 이상 더 들어요" in card["text"]


STEP = {"line": "201", "from": "가 정류장", "to": "나 정류장",
        "depart": "2027-05-25T01:08:00Z", "arrive": "2027-05-25T01:20:00Z"}


@pytest.fixture
def transit(setup, monkeypatch):
    c, found = setup
    found["modes"] = []

    def by_mode(origin, destination, departure, now, mode, detail=False):
        found["modes"].append((mode, detail))
        if found.get("transit") == "fail" and detail:
            return None
        if found.get("transit") == "slow" and detail:  # 노선은 있지만 오래 걸림
            return {"mode": "대중교통", "minutes": 300, "fare": 1500, "basis": "출발 시각 예측",
                    "provider": "Google Routes", "steps": [STEP]}
        return {"mode": "대중교통", "minutes": 12, "fare": 1500, "basis": "출발 시각 예측", "provider": "Google Routes",
                **({"steps": [STEP]} if detail else {})}

    monkeypatch.setattr(routes, "leg_for_mode", by_mode)
    return c, found


def test_compare_then_transit_card_then_approve(transit):
    c, found = transit
    before = len(api._S["state"].items)
    first = ask(c)["card"]
    assert "가는 길 차 10분 · 대중교통 약 12분(시간표 기준)" in first["text"] and "대중교통으로" in first["text"]
    picked = ask(c, "대중교통으로")["card"]
    assert "201 승차" in picked["text"] and "배차·지연은 반영하지 않았어요" in picked["text"]
    assert "대중교통 12분" in picked["text"] and "3,000원" in picked["text"]  # 왕복 운임 1500×2
    assert len(api._S["state"].items) == before  # 수단만 바꿨다: 일정은 그대로
    assert confirm(c, first).status_code == 409  # 이전(차 기준) 카드는 승인하지 않는다
    found["modes"].clear()
    assert confirm(c, picked).is_success
    assert ("transit", True) in found["modes"] and ("taxi", False) not in found["modes"]  # 같은 수단으로 재확인
    assert api._S["state"].items[-1].name == "해안 박물관"


def test_pick_second_then_transit(transit):
    c, _ = transit
    ask(c)
    ask(c, "2번")
    assert "작은 미술관" in ask(c, "대중교통으로")["card"]["text"]


def test_transit_late_says_when(transit):
    c, found = transit
    found["transit"] = "slow"
    ask(c)
    out = ask(c, "1번 대중교통으로")
    assert out["card"] is None and "300분" in out["reply"] and "늦어요" in out["reply"] and "그대로" in out["reply"]


def test_transit_failure_keeps_schedule(transit):
    c, found = transit
    found["transit"] = "fail"
    before = len(api._S["state"].items)
    ask(c)
    out = ask(c, "1번 대중교통으로")
    assert out["card"] is None and "경로를 확인하지 못했어요" in out["reply"] and "그대로" in out["reply"]
    assert len(api._S["state"].items) == before


def test_changed_mode_or_admission(setup, monkeypatch):
    c, found = setup
    card = ask(c)["card"]
    found["rows"][0]["price_krw"] = 500  # 입장료만 바뀜: 승인하고 알린다
    out = confirm(c, card)
    assert out.is_success and "입장료 500원" in out.json()["reply"]
    assert c.post("/reset", json={"scenario_id": "S25"}).is_success
    next(i for i in api._S["state"].items if i.id == "APT-1").coords = NEXT
    found["rows"][0]["price_krw"] = 0
    card = ask(c)["card"]
    # 택시가 실패해 대중교통으로 바뀌면 같은 제안이 아니다
    monkeypatch.setattr(routes, "leg", lambda *a: {"mode": "대중교통", "minutes": 10, "fare": 3000, "basis": "b", "provider": "p"})
    assert confirm(c, card).status_code == 409
