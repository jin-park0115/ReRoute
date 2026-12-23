import json

import pytest
from fastapi.testclient import TestClient

from reroute.agent.booking_extract import Card, Value
from reroute.api import app
from reroute.tools.booking_trip import build_trip
from reroute.tools.loader import ROOT, load_trip_state
from reroute.trip_history import airport_code


def cards():
    raw = json.loads((ROOT / "frontend/public/records/bookings.json").read_text(encoding="utf-8"))
    return [Card.model_validate(c) for c in raw["cards"]]


def test_selected_cards_build_independent_trip():
    source = cards()
    template = load_trip_state()
    selected = {c.id: {} for c in source if c.status == "sure"}
    trip = build_trip(template, source, selected)
    assert trip.trip_id != template.trip_id
    assert len(trip.items) == len(selected)
    assert {i.type for i in trip.items} == {"flight", "rental", "hotel", "ticket"}
    assert {i.id for i in trip.items} >= {"FLT-1", "CAR-1", "HTL-1"}
    assert template.items[0].arrive == "2027-05-24T18:00:00+09:00"
    assert not trip.proposals and not trip.notified


@pytest.mark.parametrize("text,code", [
    ("제주(CJU)", "CJU"), ("Jeju (CJU)", "CJU"), ("CJU", "CJU"), ("CJU\n제주", "CJU"), ("CJU 제주공항", "CJU"), ("제주", "CJU"),
    ("제주국제공항", "CJU"), ("인천공항 제2터미널", "ICN"), ("서울/김포", "GMP"), ("부산(김해)", "PUS"), ("KIX\n오사카", "KIX"),
    ("서울", None), ("도쿄", None), ("김포 → 제주", None), ("GMP 김포 → CJU 제주", None), ("", None),
])
def test_arrival_airport_written_in_any_form(text, code):
    """표로 된 항공권은 도착지가 "CJU"와 "제주" 두 줄이거나 "제주"만 읽힌다. 모르는 곳은 적힌 글자 그대로 둔다."""
    assert airport_code(text) == code
    if not text:
        return
    flight = next(c for c in cards() if c.kind == "flight")
    flight.values["location"] = Value(value=text, quote=text)
    item, = build_trip(load_trip_state(), [flight], {flight.id: {}}, personal=True).items
    assert (item.location, getattr(item, "arrival_airport", None)) == (code or text, code)


def test_edits_and_exclusions():
    source = cards()
    hotel = next(c for c in source if c.kind == "hotel")
    trip = build_trip(load_trip_state(), source, {hotel.id: {"deadline": "22:00"}})
    assert trip.items[0].checkin_until == "2027-05-24T22:00:00+09:00"
    assert trip.items[0].location == hotel.values["location"].value  # 메일의 숙소 주소를 남긴다
    assert trip.plan == ["HTL-1"]
    for selection in ({}, {"unknown": {}}, {hotel.id: {"deadline": "25:00"}}, {hotel.id: {"unknown": "x"}}):
        with pytest.raises(ValueError):
            build_trip(load_trip_state(), source, selection)


def test_time_read_with_date_still_builds():
    # 모델이 시각 칸을 "2027년 1월 17일 17:40"처럼 날짜째 읽어도 여행 만들기가 막히지 않는다
    source = cards()
    hotel = next(c for c in source if c.kind == "hotel")
    trip = build_trip(load_trip_state(), source, {hotel.id: {"deadline": "2027년 5월 24일 22:00"}})
    assert trip.items[0].checkin_until == "2027-05-24T22:00:00+09:00"


def test_bookings_need_gmail(monkeypatch):
    # 예제 메일로 대신하지 않는다: Gmail이 연결되지 않은 서버는 예약 목록도 여행 만들기도 503
    from reroute import gmail_api
    monkeypatch.setattr(gmail_api, "trip_enabled", lambda: False)
    client = TestClient(app)
    assert client.get("/bookings").status_code == 503
    assert client.post("/trip", json={"selected": {"x": {}}}).status_code == 503


def test_create_trip_api_validates_selection(gmail_inbox):
    client = TestClient(app)
    assert client.get("/bookings").status_code == 200
    assert client.post("/trip", json={"selected": {"unknown": {}}}).status_code == 422
    hotel = next(c for c in cards() if c.kind == "hotel")
    response = client.post("/trip", json={"selected": {hotel.id: {}}})
    assert response.status_code == 200
    assert [i["id"] for i in response.json()["items"]] == ["HTL-1"]


def test_created_trip_places_booked_addresses_on_the_map(gmail_inbox, monkeypatch):
    # 메일 주소로 찾은 좌표만 지도에 쓴다. 못 찾은 곳(None)은 비워 두고 이름으로 짐작하지 않는다
    from reroute.pipeline import routes
    asked = []
    monkeypatch.setattr(routes, "geocode", lambda text: asked.append(text) or ({"latitude": 33.25, "longitude": 126.56} if text else None))
    picked = {c.id: {} for c in cards() if c.status == "sure"}
    items = TestClient(app).post("/trip", json={"selected": picked}).json()["items"]
    hotel = next(i for i in items if i["type"] == "hotel")
    assert hotel["location"] in asked and hotel["place_coords"] == {"latitude": 33.25, "longitude": 126.56}
    assert all(not i.get("place_coords") for i in items if i["type"] == "flight")
    assert all(not i.get("place_coords") for i in items if not i.get("location"))
