"""예제 항공편과 기존 예약 조건으로 만드는 읽기 전용 예약 준비 카드."""

import json
from datetime import date
from typing import Any
from zoneinfo import ZoneInfo

from reroute.tools.loader import DATA
from reroute.tools.timeutil import as_utc, parse_aware
from reroute.types import Alternative, Event, TripState

# 가상 편명에서 항공사를 추정하지 않는다. 예제에 명시한 별도 검색처만 제공한다.
SEARCH = {"KE": {"name": "대한항공", "url": "https://www.koreanair.com/contents/booking/book-and-manage"}}


def flight_rows() -> list[dict]:
    return json.loads((DATA / "flights.json").read_text(encoding="utf-8"))["flights"]


def flight_route(state: TripState, event: Event) -> tuple[list[dict], dict, date] | None:
    """비교와 카드 모두 동일한 여행·운항일·노선을 확인한다."""
    # 출발 공항이 없는 기존 알림에서는 노선을 추정하지 않는다.
    origin = event.departure_airport
    if not origin or event.type != "flight_arrival_changed" or not event.sender_verified:
        return None
    booked = next((i for i in state.items if i.type == "flight" and i.status != "cancelled"
                   and i.flight == event.flight), None)
    if booked is None or state.trip_id != event.trip_id or event.after is None:
        return None
    zone = ZoneInfo(state.tz)
    day = parse_aware(booked.arrive).astimezone(zone).date()
    if event.before is not None and parse_aware(event.before).astimezone(zone).date() != day:
        return None
    flights = flight_rows()
    original = [f for f in flights if f["flight"] == booked.flight
                and (f["from"], f["to"]) == (origin, booked.location)
                and parse_aware(f["arrive"]).astimezone(zone).date() == day]
    if len(original) != 1:
        return None
    return flights, original[0], day


def booking_conditions(original: dict, trip_id: str, traveler: dict) -> dict:
    """입력값 우선. 예제 예약은 해당 여행의 원래 편에만 사용한다."""
    sample = original.get("sample_booking", {})
    if sample.get("trip_id") != trip_id:
        sample = {}
    count = traveler.get("passengers", sample.get("passengers"))
    seat = traveler.get("seat_preference", sample.get("seat_preference"))
    bag = traveler.get("checked_bag")
    return {
        "passengers": count if type(count) is int and count > 0 else None,
        "seat_preference": seat.strip() if isinstance(seat, str) and seat.strip() else None,
        "checked_bag": bag if isinstance(bag, bool) else None,
    }


def booking_card(state: TripState, notice: Event, choice: Alternative) -> dict[str, Any] | None:
    """공항 도착을 기준으로 원래 노선과 후보를 대조한다. 숙소 도착은 쓰지 않는다."""
    if choice.kind != "flight" or not choice.passed or not choice.depart or not choice.airport_arrive:
        return None
    route = flight_route(state, notice)
    if not route:
        return None
    rows, original, day = route
    if choice.depart.astimezone(ZoneInfo(state.tz)).date() != day:
        return None
    matches = [row for row in rows if row["flight"] == choice.flight
               and (row["from"], row["to"]) == (original["from"], original["to"])
               and as_utc(row["depart"]) == as_utc(choice.depart)
               and as_utc(row["arrive"]) == as_utc(choice.airport_arrive)]
    if len(matches) != 1:
        return None
    row = matches[0]
    terms = booking_conditions(original, state.trip_id, state.traveler)
    count = terms["passengers"]
    if not count or count > row["seats_left"] or choice.cost != count * (row["change_fee"] + row["fare_diff"]):
        return None
    return {
        "flight": row["flight"], "airline": row["airline"], "origin": row["from"], "destination": row["to"],
        "depart": choice.depart.isoformat(), "airport_arrive": choice.airport_arrive.isoformat(),
        **terms, "seats_left": row["seats_left"], "extra_cost": choice.cost,
        "search": SEARCH.get(row.get("search_provider")), "demo": True,
    }
