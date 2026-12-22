"""장소 추천(#297): 온보딩 취향 + 앞뒤 일정으로 규칙 추천. 모델·지도 호출 없음.

S1 시연 여행: 5/25 14:00 제주 박물관 입장권(TKT-1), 그 전 아침은 숙소(HTL-1)에서 출발한다.
기대 순위는 sample-data/place_candidates.json의 가정 이동시간(숙소+입장권)으로 손으로 계산한 값이다.
"""

import pytest
from fastapi.testclient import TestClient

from reroute.agent import agent
from reroute.api import app
from reroute.tools.loader import load_all_scenarios

URL = "/places/recommendations"


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("REROUTE_MODE", "cached")
    c = TestClient(app)
    assert c.post("/reset", json={"scenario_id": "S1"}).status_code == 200  # 녹화 재생은 여기서만

    def boom(*a, **k):
        raise AssertionError("장소 추천은 에이전트를 부르지 않는다")
    monkeypatch.setattr(agent, "run", boom)
    assert c.post("/options", json={"name": "buffer_min", "value": 0}).status_code == 200
    return c


def ids(r) -> list[str]:
    assert r.status_code == 200
    return [p["id"] for p in r.json()["places"]]


def set_options(client, **options):
    for name, value in options.items():
        r = client.post("/options", json={"name": name, "value": value})
        assert r.status_code == 200, r.json()


def test_default_is_shortest_travel_and_same_every_time(client):
    first = client.get(URL, params={"at": "2027-05-25T10:00"})
    # 동문시장·민속자연사박물관 15+10=25(같으면 id 순), 도립미술관 20+20=40. 탑동(25)은 11시에 열어 10시에는 빠진다
    assert ids(first) == ["DONGMUN-MARKET", "FOLK-MUSEUM", "ART-MUSEUM"]
    assert client.get(URL, params={"at": "2027-05-25T10:00"}).json() == first.json()
    place = first.json()["places"][0]
    assert place | {"source": None} == {"id": "DONGMUN-MARKET", "name": "동문재래시장", "location": "제주시",
                                        "category": "shopping", "match": None, "price_tier": "low", "duration_min": 60,
                                        "travel_min": 25, "travel_assumed": True, "source": None}
    assert first.json()["reason"] is None


def test_interests_come_first(client):
    set_options(client, place_interests=["sea"])
    assert ids(client.get(URL, params={"at": "2027-05-25T10:00"})) == ["HAMDEOK-BEACH", "HYEOPJAE-BEACH", "DONGMUN-MARKET"]


def test_budget_drops_pricier_places(client):
    set_options(client, place_budget="low")
    # 함덕 카페(mid)·아쿠아플라넷(high)과 가격을 모르는 감귤박물관이 빠진다
    assert ids(client.get(URL, params={"at": "2027-05-25T10:00", "category": "cafe"})) == ["HYEOPJAE-CAFE"]
    assert ids(client.get(URL, params={"at": "2027-05-25T10:00", "category": "activity"})) == []


def test_category_filter(client):
    assert ids(client.get(URL, params={"at": "2027-05-25T10:00", "category": "cafe"})) == ["HAMDEOK-CAFE", "HYEOPJAE-CAFE"]
    assert client.get(URL, params={"at": "2027-05-25T10:00", "category": "bar"}).status_code == 422
    assert client.get(URL, params={"at": "내일"}).status_code == 422


def test_travel_and_buffer_boundary(client):
    # 느긋하게(90분): 12:00~13:30, 입장권 14:00까지 30분. 입장권까지 30분 이내인 곳만 된다
    set_options(client, pace="slow")
    r = client.get(URL, params={"at": "2027-05-25T12:00"})
    assert ids(r) == ["DONGMUN-MARKET", "FOLK-MUSEUM", "TAPDONG-SHOP"]
    assert {p["duration_min"] for p in r.json()["places"]} == {90}
    # 여유 30분을 더하면 가장 가까운 곳(10분)도 40분이 필요해 들어갈 곳이 없다
    set_options(client, buffer_min=30)
    assert client.get(URL, params={"at": "2027-05-25T12:00"}).json() == {"places": [], "reason": "자료 없음", "total": 18, "available": 0,
                                                                          "pace": "slow", "place_budget": "any"}


def test_overlap_past_and_hours_are_excluded(client):
    assert ids(client.get(URL, params={"at": "2027-05-25T13:30"})) == []  # 입장권 14:00과 겹침
    assert client.get(URL, params={"at": "2027-05-23T10:00"}).json()["reason"] == "자료 없음"  # 지난 시각
    # 21:30~22:30: 탑동(20시 마감)·애월 식당(21시 마감)은 영업시간 밖
    late = ids(client.get(URL, params={"at": "2027-05-25T21:30"}))
    assert "TAPDONG-SHOP" not in late and "AEWOL-REST" not in late


def test_pick_recommendation_adds_item_with_place_details(client):
    set_options(client, pace="fast")
    r = client.post("/items", json={"name": "아무 이름", "at": "2027-05-25T10:00", "place_id": "HAMDEOK-BEACH"})
    assert r.status_code == 200, r.json()
    item = next(i for i in r.json()["trip"]["items"] if i.get("place_id") == "HAMDEOK-BEACH")
    assert (item["name"], item["location"], item["duration_min"]) == ("함덕해수욕장", "조천읍", 30)
    # 이미 넣은 곳은 다시 추천하지 않는다
    assert "HAMDEOK-BEACH" not in ids(client.get(URL, params={"at": "2027-05-25T11:00"}))
    bad = client.post("/items", json={"name": "카페", "at": "2027-05-25T11:00", "place_id": "NOPE"})
    assert (bad.status_code, bad.json()) == (400, {"error": "알 수 없는 장소예요."})
    # place_id 없이 넣는 기존 방식은 그대로
    assert client.post("/items", json={"name": "카페", "at": "2027-05-25T11:00"}).status_code == 200


def test_options_are_validated(client):
    for name, value, error in [
        ("place_interests", ["sea", "sea"], "가고 싶은 곳을 목록에서 중복 없이 골라 주세요"),
        ("place_interests", ["bar"], "가고 싶은 곳을 목록에서 중복 없이 골라 주세요"),
        ("place_interests", None, "가고 싶은 곳을 목록에서 중복 없이 골라 주세요"),
        ("pace", "very", "여행 속도는 느긋하게·보통·알차게 중 하나예요"),
        ("place_budget", 10000, "장소 예산은 1만 원 이하·3만 원 이하·더 써도 됨·상관없음 중 하나예요"),
    ]:
        r = client.post("/options", json={"name": name, "value": value})
        assert (r.status_code, r.json()) == (400, {"error": error})
    set_options(client, place_interests=[], pace="normal", place_budget="any")


@pytest.mark.parametrize("options", [{"place_interests": ["food"]}, {"pace": "fast"}, {"place_budget": "mid"},
                                     {"must_keep": ["APT-1"]}])
def test_place_tastes_are_trip_only_not_shared(options):
    # 여행별 취향이라 공통 취향(travel_preferences 제약 7개)에는 넣지 않는다(#303 리뷰)
    from fastapi import HTTPException

    from reroute import travel_preferences as prefs
    with pytest.raises(HTTPException):
        prefs.check_preferences(options)


# --- 상재 리뷰(#303) 재현 테스트 -----------------------------------------------------------

def _delayed_s1(after: str):
    from reroute.tools.loader import load_trip_state
    state = load_trip_state("S1")
    state.notified.append({"key": {"trip_id": state.trip_id, "flight": "KE1207", "flight_date": "2027-05-24",
                                   "after": after}})
    return state


@pytest.mark.parametrize("hhmm, reason", [
    ("19:40", "KE1207 도착(20:30) 전이라 갈 수 없어요."),  # 방문 중에 도착
    ("18:00", "KE1207 도착(20:30) 전이라 갈 수 없어요."),  # 도착 전에 방문이 끝남
])
def test_delayed_arrival_blocks_places_before_landing(hhmm, reason):
    from datetime import datetime
    from zoneinfo import ZoneInfo

    from reroute.tools import place_recommendations as pr
    state = _delayed_s1("2027-05-24T20:30:00+09:00")
    now = datetime(2027, 5, 24, 9, tzinfo=ZoneInfo("Asia/Seoul"))
    at = datetime.fromisoformat(f"2027-05-24T{hhmm}:00+09:00")
    beach = pr.find_place(pr.load_candidates(), "HAMDEOK-BEACH")
    assert pr.check_place(state, beach, at, 60, now) == (reason, None)  # 추천과 POST /items가 같은 검사를 쓴다
    assert pr.recommend_places(state, at, now, pr.load_candidates(), "sea")["places"] == []
    # 알림이 없으면 원래 도착(18:00) 뒤 19:40은 추천된다(렌터카 인수 19:00 이후)
    from reroute.tools.loader import load_trip_state
    assert pr.check_place(load_trip_state("S1"), beach, datetime.fromisoformat("2027-05-24T19:40:00+09:00"), 60, now)[0] is None


@pytest.mark.parametrize("at, blocked", [
    ("2027-05-23T18:00", False), ("2027-05-24T19:40", True), ("2027-05-25T00:10", True), ("2027-05-25T00:30", False)])
def test_arrival_pushed_past_midnight_blocks_from_planned_day(at, blocked):
    from datetime import datetime
    from zoneinfo import ZoneInfo

    from reroute.tools import place_recommendations as pr
    state = _delayed_s1("2027-05-25T00:30:00+09:00")
    state.items = [i for i in state.items if i.type == "flight"]
    now = datetime(2027, 5, 22, 9, tzinfo=ZoneInfo("Asia/Seoul"))
    beach = pr.find_place(pr.load_candidates(), "HAMDEOK-BEACH")
    error = pr.check_place(state, beach, datetime.fromisoformat(f"{at}:00+09:00"), 30, now)[0]
    assert ("도착(00:30) 전" in (error or "")) is blocked, error


def test_buffer_kept_when_travel_time_is_unknown(client):
    client.post("/options", json={"name": "buffer_min", "value": 30})
    assert client.post("/items", json={"name": "점심", "at": "2027-05-26T14:00"}).status_code == 200  # 끝나는 시각을 모르면 시작을 기준으로 본다
    for at, ok in (("2027-05-26T14:29", False), ("2027-05-26T14:30", True)):
        assert ("HAMDEOK-BEACH" in ids(client.get(URL, params={"at": at, "category": "sea"}))) is ok
        r = client.post("/items", json={"name": "함덕", "at": at, "place_id": "HAMDEOK-BEACH"})
        assert (r.status_code == 200) is ok, r.json()


def test_time_change_after_pick_still_checks_hours(client):
    # 함덕 언덕카페는 10시 개점: 추천을 고른 뒤 09:30으로 바꿔도 place_id가 있으면 서버가 막는다
    r = client.post("/items", json={"name": "함덕 언덕카페", "at": "2027-05-25T09:30", "place_id": "HAMDEOK-CAFE"})
    assert r.status_code == 400


# --- 코덱스 리뷰(#297) 재현 테스트 ---------------------------------------------------------

def test_hotel_checkin_deadline_excludes(client):
    # 5/24 22:30에 60분이면 23:30에 끝나 숙소 체크인 마감(23:00)을 넘긴다
    assert ids(client.get(URL, params={"at": "2027-05-24T22:30"})) == []


def test_flight_arrival_or_car_pickup_inside_visit_excludes(client):
    # 18:30~19:30 방문 안에 19:00 렌터카 인수가 있다
    assert ids(client.get(URL, params={"at": "2027-05-24T18:30"})) == []


def test_post_rechecks_travel_and_duplicates(client):
    # 협재해수욕장은 입장권(14:00)까지 45분: 12:30~13:30 방문은 30분밖에 없어 안 된다
    r = client.post("/items", json={"name": "협재", "at": "2027-05-25T12:30", "place_id": "HYEOPJAE-BEACH"})
    assert (r.status_code, r.json()) == (400, {"error": "제주 박물관 입장권까지 이동 45분(가정)과 여유 0분이 들어갈 시간이 없어요."})
    assert client.post("/items", json={"name": "x", "at": "2027-05-25T09:00", "place_id": "DONGMUN-MARKET"}).status_code == 200
    dup = client.post("/items", json={"name": "x", "at": "2027-05-25T16:00", "place_id": "DONGMUN-MARKET"})
    assert (dup.status_code, dup.json()) == (400, {"error": "동문재래시장은 이미 일정에 있어요."})
    # 지우면 다시 추천·추가할 수 있다
    assert client.delete("/items/USR-1").status_code == 200
    assert "DONGMUN-MARKET" in ids(client.get(URL, params={"at": "2027-05-25T10:00"}))


@pytest.mark.parametrize("name, value", [
    ("place_interests", [[]]), ("place_interests", [{}]), ("place_interests", "sea"),
    ("pace", []), ("pace", {}), ("place_budget", {}), ("place_budget", []),
])
def test_bad_option_shapes_are_400_not_500(client, name, value):
    assert client.post("/options", json={"name": name, "value": value}).status_code == 400


def test_unknown_travel_is_null_and_sorted_last():
    from reroute.tools import place_recommendations as pr
    from reroute.tools.loader import load_trip_state
    from reroute.tools.timeutil import parse_aware
    state = load_trip_state("S1")
    state.traveler["buffer_min"] = 0
    for i in state.items:  # 앞뒤 일정이 없게: 숙소도 입장권도 취소
        if i.id in ("HTL-1", "TKT-1"):
            i.status = "cancelled"
    now = parse_aware("2027-05-24T10:00:00+09:00")
    data = {"travel_basis": "assumed", "places": [
        {"id": "B", "name": "b", "location": "x", "category": "sea", "price_tier": "low", "source": "t", "travel_min": {}},
        {"id": "A", "name": "a", "location": "x", "category": "sea", "price_tier": None, "source": "t", "travel_min": {}},
    ]}
    out = pr.recommend_places(state, parse_aware("2027-05-25T10:00:00+09:00"), now, data)
    assert [(p["id"], p["travel_min"], p["travel_assumed"]) for p in out["places"]] == [("A", None, False), ("B", None, False)]
    state.traveler["place_budget"] = "low"  # 가격을 모르는 곳은 예산을 정하면 빠진다
    assert [p["id"] for p in pr.recommend_places(state, parse_aware("2027-05-25T10:00:00+09:00"), now, data)["places"]] == ["B"]


# --- 관심사 섞기·휴무 요일·후보 자료 ---------------------------------------------------------

def _recommend(at="2027-05-25T10:00:00+09:00", category=None, **taste):
    from reroute.tools import place_recommendations as pr
    from reroute.tools.loader import load_trip_state
    from reroute.tools.timeutil import parse_aware
    state = load_trip_state("S1")
    state.traveler.update({"buffer_min": 0, **taste})
    now = parse_aware("2027-05-24T10:00:00+09:00")
    return pr.recommend_places(state, parse_aware(at), now, pr.load_candidates(), category)["places"]


def test_interests_are_mixed_regardless_of_pick_order():
    from itertools import permutations
    # 1차례: 바다(함덕 50)·카페(함덕 50)·자연(새별오름 60), 자연이 4곳이어도 한 곳만 먼저 나온다
    for order in permutations(["nature", "cafe", "sea"]):
        places = _recommend(place_interests=list(order))
        assert [(p["id"], p["match"]) for p in places] == [
            ("HAMDEOK-BEACH", "바다"), ("HAMDEOK-CAFE", "카페"), ("SAEBYEOL-OREUM", "자연·산책")]
    # 두 종류면 1곳씩 돈 뒤 2차례로 넘어간다: 자연 2번째는 만장굴(85), 바다 2번째는 협재(75)
    assert [p["id"] for p in _recommend(place_interests=["nature", "sea"])] == ["HAMDEOK-BEACH", "SAEBYEOL-OREUM", "HYEOPJAE-BEACH"]


def test_rest_is_filled_with_other_categories():
    places = _recommend(place_interests=["sea"])
    assert [(p["id"], p["match"]) for p in places] == [("HAMDEOK-BEACH", "바다"), ("HYEOPJAE-BEACH", "바다"), ("DONGMUN-MARKET", None)]
    # 종류를 직접 고르면 관심사가 아니어도 그 종류만 나온다
    assert [(p["id"], p["match"]) for p in _recommend(category="cafe", place_interests=["sea"])] == [
        ("HAMDEOK-CAFE", None), ("HYEOPJAE-CAFE", None)]


def test_interests_only_reorder_and_no_interest_keeps_travel_order(monkeypatch):
    from reroute.tools import place_recommendations as pr
    monkeypatch.setattr(pr, "LIMIT", 99)
    plain = _recommend()
    assert plain == sorted(plain, key=lambda p: (p["travel_min"] is None, p["travel_min"] or 0, p["id"]))
    assert {p["match"] for p in plain} == {None}
    liked = _recommend(place_interests=["nature", "food"])
    assert {p["id"] for p in liked} == {p["id"] for p in plain}


def test_weekly_closed_day_excludes():
    from reroute.tools import place_recommendations as pr
    from reroute.tools.loader import load_trip_state
    from reroute.tools.timeutil import parse_aware
    state = load_trip_state("S1")
    state.traveler["buffer_min"] = 0
    now = parse_aware("2027-05-24T10:00:00+09:00")
    museum = pr.find_place(pr.load_candidates(), "ART-MUSEUM")
    assert pr.check_place(state, museum, parse_aware("2027-05-31T10:00:00+09:00"), 60, now) == (
        "제주도립미술관 휴무일(월요일)이라 갈 수 없어요.", None)
    assert pr.check_place(state, museum, parse_aware("2027-05-25T10:00:00+09:00"), 60, now) == (None, 40)
    assert _recommend("2027-05-31T10:00:00+09:00", "art") == []


def test_candidates_cover_every_category():
    from collections import Counter

    from reroute.tools import place_recommendations as pr
    places = pr.load_candidates()["places"]
    counts = Counter(p["category"] for p in places)
    assert set(counts) == set(pr.CATEGORIES) and min(counts.values()) >= 2
    assert len({p["id"] for p in places}) == len(places)
    assert all(set(p["travel_min"]) == {"HTL-1", "TKT-1"} and p["source"] for p in places)
    assert all(day in range(7) for p in places for day in p.get("closed_weekdays", []))


# --- 전체 점검: 모든 예제 여행 × 이틀 동안 매시 × 취향 조합에서 지켜야 할 약속 ----------------------

TASTES = [
    {},
    {"place_interests": ["sea", "food"], "pace": "slow", "place_budget": "low", "buffer_min": 30},
    {"place_interests": ["shopping"], "pace": "fast", "place_budget": "mid", "buffer_min": 15},
]


@pytest.mark.parametrize("scenario_id", [r["scenario_id"] for r in load_all_scenarios("dev")])
def test_sweep_invariants(scenario_id):
    from datetime import timedelta

    from reroute.tools import place_recommendations as pr
    from reroute.tools.loader import load_trip_state
    from reroute.tools.timeutil import parse_aware
    data = pr.load_candidates()
    now = parse_aware("2027-05-24T12:00:00+09:00")
    for taste in TASTES:
        state = load_trip_state(scenario_id)
        state.traveler.update(taste)
        cap = pr.BUDGETS[taste.get("place_budget", "any")]
        for hour in range(48):  # 5/24 00:00 ~ 5/25 23:00
            at = parse_aware("2027-05-24T00:00:00+09:00") + timedelta(hours=hour)
            for category in (None, "cafe"):
                out = pr.recommend_places(state, at, now, data, category)
                assert out == pr.recommend_places(state, at, now, data, category)  # 같은 입력 같은 결과
                assert len(out["places"]) == min(3, out["available"]) and out["available"] <= out["total"]
                places = out["places"]
                assert len(places) <= pr.LIMIT and (out["reason"] is None) == bool(places)
                assert len({p["id"] for p in places}) == len(places)
                stay = pr.stay_minutes(taste.get("pace"))
                for p in places:
                    raw = pr.find_place(data, p["id"])
                    assert category in (None, p["category"])
                    assert at.weekday() not in raw.get("closed_weekdays", [])
                    assert p["match"] == (pr.CATEGORY_LABELS[p["category"]] if p["category"] in taste.get("place_interests", []) else None)
                    assert p["id"] not in pr.taken(state)
                    assert p["duration_min"] == stay
                    assert p["travel_assumed"] == (p["travel_min"] is not None)  # 모르는 값을 가정값으로 보이지 않는다
                    tier = pr.TIERS.get(raw.get("price_tier"))
                    assert (tier or 0) <= cap and (tier is not None or taste.get("place_budget", "any") == "any")
                    # 일정 추가(POST /items)도 같은 검사로 받아 준다
                    assert pr.check_place(state, raw, at, stay, now) == (None, p["travel_min"])


def test_counts_are_what_was_really_checked(client):
    get = lambda **q: client.get(URL, params={"at": "2027-05-25T10:00", **q}).json()
    everything, art, monday = get(), get(category="art"), get(category="art", at="2027-05-31T10:00")
    assert everything["total"] == 18 and 3 <= everything["available"] < 18  # 11시에 여는 곳은 빠진다
    assert art["total"] == 2
    assert monday["total"] == 2 and monday["available"] == 0  # 월요일 휴관
