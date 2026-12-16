"""이벤트 정규화 (#16): 메일·문자·사용자·업체·채널 입력 → 공통 Event + 처리 상태 + 비교 키."""

from datetime import UTC, date, datetime
from typing import Any, Literal
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict

from reroute.types import Event, TripState

Kind = Literal["flight_change", "flight_info", "user", "vendor", "channel"]
Status = Literal["accept", "hold", "unrelated"]  # unrelated = 현재 예약에 반영하지 않음

_FLIGHT_TYPES = {"flight_arrival_changed": "flight_change", "gate_changed": "flight_info"}
_VENDOR_TYPES = {"vendor_reply", "reply_timeout"}


class ChangeKey(BaseModel):
    """#17 채널 간 중복 비교용. 원본 ID와 무관하게 같은 변경이면 같은 값."""
    model_config = ConfigDict(frozen=True)

    trip_id: str
    flight: str
    flight_date: date  # 현지 운항일
    before: datetime  # UTC
    after: datetime  # UTC


class Normalized(BaseModel):
    event: Event
    kind: Kind | None
    status: Status
    reason: str | None = None
    key: ChangeKey | None = None


MAIL_HOLD = {"flight_cancelled": "항공편 결항 · 직접 확인 필요",
             "flight_change_unclear": "출발 변경일 수 있음 · 직접 확인 필요"}


def normalize(raw: dict[str, Any] | Event, state: TripState) -> Normalized:
    event = Event.model_validate(raw)
    for name in ("occurred_at", "before", "after"):
        t = getattr(event, name)
        if t is not None and t.tzinfo is None:
            raise ValueError(f"{event.event_id}: {name}에 시간대가 없습니다")

    kind = _kind(event)

    def result(status: Status, reason: str | None = None, key: ChangeKey | None = None) -> Normalized:
        return Normalized(event=event, kind=kind, status=status, reason=reason, key=key)

    if event.trip_id != state.trip_id:
        return result("unrelated", "다른 여행")
    if event.type in MAIL_HOLD:  # 메일 어댑터(#112): 계산하지 않고 사람에게 확인을 맡긴다
        return result("hold", MAIL_HOLD[event.type] if event.sender_verified else "미확인 발신자의 항공편 통지")
    if kind is None:
        return result("hold", f"알 수 없는 이벤트 유형: {event.source}/{event.type}")

    if kind in ("flight_change", "flight_info"):
        if not event.sender_verified:
            return result("hold", "미확인 발신자의 항공편 통지")
        tz = ZoneInfo(event.tz)
        when = event.before or event.after
        day = when.astimezone(tz).date() if when else None
        if not any(_is_flight(i, event.flight, day, tz) for i in state.items):
            return result("unrelated", "등록 항공편과 편명·운항일 불일치")
        if kind == "flight_info":
            return result("accept")
        if event.before is None or event.after is None:
            return result("hold", "변경 시각 미확정")
        return result("accept", key=ChangeKey(
            trip_id=event.trip_id, flight=event.flight, flight_date=day,
            before=event.before.astimezone(UTC), after=event.after.astimezone(UTC),
        ))

    if kind == "vendor":
        item = getattr(event, "item", None)
        if not any(i.id == item for i in state.items):
            return result("unrelated", f"등록되지 않은 예약 항목: {item}")
        if event.type == "vendor_reply" and not event.sender_verified:
            return result("hold", "미확인 업체 발신자")

    return result("accept")  # user·channel: 출처 구분만. 채널 메시지는 실행기가 관문 전에 #28 필터로 보낸다


def _kind(event: Event) -> Kind | None:
    if event.type in _FLIGHT_TYPES:
        return _FLIGHT_TYPES[event.type]
    if event.type in _VENDOR_TYPES:
        return "vendor"
    return {"user": "user", "slack": "channel"}.get(event.source)


def _is_flight(item: Any, flight: str | None, day: date | None, tz: ZoneInfo) -> bool:
    if item.type != "flight" or getattr(item, "flight", None) != flight:
        return False
    if day is None:
        return True
    return datetime.fromisoformat(item.arrive).astimezone(tz).date() == day
