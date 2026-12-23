"""지도 제공사와 로컬 모델을 대체해 미확인 장소의 경계를 검사한다."""

from datetime import UTC, datetime
from types import SimpleNamespace

import httpx
import pytest

from reroute import external
from reroute.pipeline import map_places as places
from reroute.types import Item

POINT = {"latitude": 33.39, "longitude": 126.23}
PARK = places.Target("USR-1", 1, "한림공원 산책", "제주", True)


@pytest.fixture
def queries(monkeypatch):
    calls = []
    monkeypatch.setattr(places.routes, "allowed", lambda: True)
    monkeypatch.setattr(places.routes, "taxi_places", lambda q, **kw: calls.append(q) or [])
    return calls


@pytest.mark.parametrize("label,point", [
    ("한림공원 · 부산 강서구", POINT),
    ("한림공원 · 제주 제주시", {"latitude": 37.56, "longitude": 126.97}),
    ("한림공원 · 제주 제주시", {"latitude": 0, "longitude": 0}),
    ("한림공원", POINT),
])
def test_unverified_region_address_or_point_not_shown(queries, monkeypatch, label, point):
    monkeypatch.setattr(places.routes, "taxi_places", lambda q, **kw: [(label, point)])
    assert places.lookup(PARK) == {}


def test_ambiguous_never_uses_first_or_fallback(queries, monkeypatch):
    rows = [("한림공원 · 제주 A", POINT), ("한림공원 주차장 · 제주 B", POINT)]
    monkeypatch.setattr(places.routes, "taxi_places", lambda q, **kw: rows)
    got = places.lookup(PARK)
    assert len(got["choices"]) == 2 and not got["automatic"]
    rows.pop(0)
    assert not places.lookup(PARK)["automatic"]


def test_overseas_links_are_created_from_trip_only(queries):
    assert places.lookup(places.Target("a", 1, "센소지", "도쿄", True)) == {"maps_query": "도쿄 센소지"}
    assert not queries


@pytest.mark.parametrize("name", ["민수랑 한림공원", "010 1234 5678", "빌린 장소 (가상)", "010-1234-5678", "예약자 홍길동", "예약번호 1234", "메일@test.com"])
def test_unsafe_place_not_sent(name):
    assert places.target({}, Item(id="a", type="appointment", name=name)) is None


def test_title_model_must_quote_and_never_supply_coordinates(queries, monkeypatch):
    t = places.Target("a", 1, "한림공원에서 사진 찍기", "제주", True)
    result = places.PlaceName(name="임의 장소")
    mock = SimpleNamespace(with_structured_output=lambda *a, **kw: SimpleNamespace(invoke=lambda _: result))
    monkeypatch.setattr(places.agent, "local_model", lambda: mock)
    assert places.lookup(t) == {}
    assert not queries
    result.name = "한림공원"
    monkeypatch.setattr(places.routes, "taxi_places", lambda q, **kw: queries.append(q) or [("한림공원 · 제주", POINT)])
    assert not places.lookup(t)["automatic"]
    assert queries == ["제주 한림공원"]


def test_disabled_and_failure(queries, monkeypatch):
    with monkeypatch.context() as m:
        m.setattr(places.routes, "allowed", lambda: False)
        assert places.lookup(PARK) == {}
    assert not queries
    assert places.lookup(PARK) == {}
    assert queries == ["제주 한림공원"]


def test_saved_address_is_used_without_sending_title(queries, monkeypatch):
    address = "제주 제주시 한림로 300"
    item = Item(id="a", type="hotel", name="여행 예약자 홍길동", location=address)
    t = places.target({"label": "제주 여행"}, item)
    monkeypatch.setattr(places.routes, "taxi_places", lambda q, **kw: queries.append(q) or [(address, POINT)])
    assert places.lookup(t)["automatic"]
    assert queries == [address]
    item.status = "cancelled"
    assert places.target({}, item) is None


def test_another_city_cannot_be_auto_applied(queries, monkeypatch):
    t = places.Target("hotel", 1, "부산호텔", "제주", False)
    assert places.lookup(t) == {}
    assert not queries


def test_hidden_or_cancelled_place_is_not_searchable():
    for item in (Item(id="a", type="flight"), Item(id="b", type="hotel", name="가상 숙소"),
                 Item(id="c", type="rental", name="테스트렌터카", place_coords=POINT)):
        assert places.target({}, item) is None


def test_seogwipo_must_be_in_the_correct_city(queries, monkeypatch):
    t = places.Target("a", 1, "서귀포공원", "제주", True)
    rows = [("서귀포공원 · 제주특별자치도 서귀포시", POINT), ("서귀포공원 · 제주 제주시", POINT)]
    monkeypatch.setattr(places.routes, "taxi_places", lambda q, **kw: rows)
    found = places.lookup(t)
    assert [c["label"] for c in found["choices"]] == [rows[0][0]]
    assert not found["automatic"]


@pytest.mark.parametrize("city,wrong,right", [
    ("제주 서귀포 여행", "제주시", "서귀포시"), ("제주 제주시 여행", "서귀포시", "제주시"),
])
def test_city_is_more_specific_than_province(city, wrong, right, queries, monkeypatch):
    item = Item(id="x", type="hotel", name="푸른호텔", weather_area="제주")
    target = places.target({"label": city}, item)
    rows = [("푸른호텔 · 제주특별자치도 " + wrong + " 바다로", POINT)]
    monkeypatch.setattr(places.routes, "taxi_places", lambda q, **kw: queries.append(q) or rows)
    assert places.lookup(target) == {}
    rows[0] = ("푸른호텔 · 제주특별자치도 " + right + " 바다로", POINT)
    assert places.lookup(target)["automatic"]
    assert all(q.startswith(right.removesuffix("시")) for q in queries)


def test_title_context_is_never_a_query(queries, monkeypatch):
    monkeypatch.setattr(places.agent, "local_model", lambda: pytest.fail("개인 문맥 전달"))
    for name in ("홍길동 생일파티 강남카페", "홍길동 환영 강남카페", "김친구와 강남카페"):
        item = Item(id="a", type="appointment", name=name)
        t = places.target({"label": "서울 여행"}, item)
        if t:
            places.lookup(t)
    assert queries == ["서울 강남카페"]


def test_automatic_lookup_charges_each_request_and_reserves_transit(monkeypatch):
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.setenv("REROUTE_DAILY_MAP_CALLS", "8")
    monkeypatch.setenv("REROUTE_KAKAO_REST_KEY", "fake")
    monkeypatch.setenv("REROUTE_GOOGLE_PLACES_KEY", "fake")
    calls = []

    def fake(url, **kwargs):
        calls.append(url)
        return httpx.Response(200, request=httpx.Request("GET", url),
                              json={"documents": [], "status": "OK", "routes": [{"properties": {"totalTime": 600}}]})

    monkeypatch.setattr(httpx, "get", fake)
    monkeypatch.setattr(httpx, "post", fake)
    places.lookup(PARK)
    places.lookup(PARK)
    assert len(calls) == 2 and external.usage()["remaining"] == 6
    # 새 날짜에 다른 이동 요청이 먼저 한도를 거의 다 쓴 경우
    external._USED.update(day=None)
    for _ in range(7):
        assert external.spend()
    places.lookup(PARK)
    assert len(calls) == 2 and external.usage()["remaining"] == 1
    assert places.routes.transit(POINT, POINT, datetime.now(UTC))
    assert calls[-1] == places.routes.KAKAO_TRANSIT and external.usage()["remaining"] == 0


@pytest.mark.parametrize("name,query,title,automatic", [
    ("제주산방식당 함덕점", "제주산방식당 함덕점", "산방식당 함덕점", True),
    ("교래옹달샘", "제주 교래옹달샘", "교래옹달샘", True),
    ("한라렌터카 픽업", "제주 한라렌터카", "제주한라렌트카", False),  # 이름이 다르면 사용자가 고른다
])
def test_booking_mail_name_is_searched_whole(name, query, title, automatic, queries, monkeypatch):
    monkeypatch.setattr(places.agent, "local_model", lambda: pytest.fail("예약 업체 이름에는 모델이 필요 없다"))
    monkeypatch.setattr(places.routes, "taxi_places",
                        lambda q, **kw: queries.append(q) or [(title + " · 제주특별자치도 제주시 조천읍", POINT)])
    for item in (Item(id="BOOK-1", type="appointment", name=name),
                 Item(id="USR-1", type="appointment", name=name, added_by="booking_mail")):
        found = places.lookup(places.target({"label": "제주 여행"}, item))
        assert found["choices"] and found["automatic"] is automatic
    assert queries == [query] * 2


def test_booking_mail_name_does_not_fall_back_or_send_people(queries):
    def look(name):
        t = places.target({"label": "제주 여행"}, Item(id="MAIL-1", type="hotel", name=name))
        return places.lookup(t) if t else {}
    assert look("골든튤립 제주 성산호텔") == {}  # "성산호텔"로 다시 찾아 다른 호텔을 보여 주지 않는다
    assert look("예약자 홍길동") == {}
    assert queries == ["골든튤립 제주 성산호텔"]
