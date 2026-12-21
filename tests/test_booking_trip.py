import json

import pytest
from fastapi.testclient import TestClient

from reroute.agent.booking_extract import Card
from reroute.api import app
from reroute.tools.booking_trip import build_trip
from reroute.tools.loader import ROOT, load_trip_state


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
