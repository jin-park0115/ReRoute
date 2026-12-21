"""지도 제공사와 로컬 모델을 대체해 미확인 장소의 경계를 검사한다."""

from types import SimpleNamespace

import pytest

from reroute.pipeline import map_places as places
from reroute.types import Item

POINT = {"latitude": 33.39, "longitude": 126.23}
PARK = places.Target("USR-1", 1, "한림공원 산책", "제주", True)


@pytest.fixture
def queries(monkeypatch):
    calls = []
    monkeypatch.setattr(places.routes, "allowed", lambda: True)
    monkeypatch.setattr(places.routes, "taxi_places", lambda q: calls.append(q) or [])
    return calls


@pytest.mark.parametrize("label,point", [
    ("한림공원 · 부산 강서구", POINT),
    ("한림공원 · 제주 제주시", {"latitude": 37.56, "longitude": 126.97}),
    ("한림공원 · 제주 제주시", {"latitude": 0, "longitude": 0}),
    ("한림공원", POINT),
])
def test_unverified_region_address_or_point_not_shown(queries, monkeypatch, label, point):
    monkeypatch.setattr(places.routes, "taxi_places", lambda q: [(label, point)])
    assert places.lookup(PARK) == {}


def test_ambiguous_never_uses_first_or_fallback(queries, monkeypatch):
    rows = [("한림공원 · 제주 A", POINT), ("한림공원 주차장 · 제주 B", POINT)]
    monkeypatch.setattr(places.routes, "taxi_places", lambda q: rows)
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
    monkeypatch.setattr(places.routes, "taxi_places", lambda q: queries.append(q) or [("한림공원 · 제주", POINT)])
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
    monkeypatch.setattr(places.routes, "taxi_places", lambda q: queries.append(q) or [(address, POINT)])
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
    monkeypatch.setattr(places.routes, "taxi_places", lambda q: rows)
    found = places.lookup(t)
    assert [c["label"] for c in found["choices"]] == [rows[0][0]]
    assert not found["automatic"]
