"""항공 공지를 여행의 실제 예약 항목과 연결한다."""

from datetime import date
from zoneinfo import ZoneInfo

from reroute.tools.timeutil import parse_aware
from reroute.types import Event, Item, TripState


def departure_day(item: Item) -> date | None:
    """운항일은 예약에 표시된 출발지 날짜다. 여행지 시간대로 변환하지 않는다."""
    try:
        if day := getattr(item, "operating_date", None):
            return date.fromisoformat(str(day))
        if depart := getattr(item, "depart", None):
            return parse_aware(depart).date()
    except (ValueError, TypeError, AttributeError):
        return None
    return None


def matching_flights(state: TripState, event: Event, *, day: date | None = None) -> list[Item]:
    """결항 원문의 운항일은 현지 출발일, 기존 지연 제안의 근거는 변경 전 도착일로 찾는다."""
    if event.trip_id != state.trip_id or not event.flight:
        return []
    candidates = [
        item
        for item in state.items
        if item.type == "flight"
        and item.status != "cancelled"
        and getattr(item, "flight", None) == event.flight
    ]
    if day is not None:
        return [item for item in candidates if departure_day(item) == day]
    when = event.before or (event.after if event.type == "gate_changed" else None)
    if not when:
        return candidates
    zone = ZoneInfo(state.tz)
    arrival_day = parse_aware(when).astimezone(zone).date()
    return [item for item in candidates if parse_aware(item.arrive).astimezone(zone).date() == arrival_day]


def resolve_flight(state: TripState, event: Event) -> Item | None:
    """예약이 하나로 정해질 때만 계산·승인한다."""
    matches = matching_flights(state, event)
    return matches[0] if len(matches) == 1 else None
