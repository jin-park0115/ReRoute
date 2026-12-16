"""항공 공지를 여행의 실제 예약 항목과 연결한다."""

from zoneinfo import ZoneInfo

from reroute.tools.timeutil import parse_aware
from reroute.types import Event, Item, TripState


def matching_flights(state: TripState, event: Event) -> list[Item]:
    """지연으로 자정을 넘어도 운항일은 변경 전 도착 시각의 여행 현지 날짜다."""
    if event.trip_id != state.trip_id or not event.flight:
        return []
    zone = ZoneInfo(state.tz)
    when = event.before or (event.after if event.type == "gate_changed" else None)
    day = parse_aware(when).astimezone(zone).date() if when else None
    return [
        item
        for item in state.items
        if item.type == "flight"
        and item.status != "cancelled"
        and getattr(item, "flight", None) == event.flight
        and (day is None or parse_aware(item.arrive).astimezone(zone).date() == day)
    ]


def resolve_flight(state: TripState, event: Event) -> Item | None:
    """예약이 하나로 정해질 때만 계산·승인한다."""
    matches = matching_flights(state, event)
    return matches[0] if len(matches) == 1 else None
