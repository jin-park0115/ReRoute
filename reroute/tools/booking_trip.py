"""선택한 예약 카드로 시연 여행을 만든다. 계산에 필요한 미확인 값은 추측하지 않는다."""

from uuid import uuid4
from zoneinfo import ZoneInfo

from reroute.agent.booking_extract import Card
from reroute.pipeline.gmail import _date
from reroute.tools.timeutil import local_time, parse_aware
from reroute.types import Item, TripState


def build_trip(template: TripState, cards: list[Card], selected: dict[str, dict[str, str]]) -> TripState:
    """선택 ID와 사용자 수정값을 검사한다. 운영 정보는 동일한 시연 예약에서만 재사용한다."""
    if not selected:
        raise ValueError("예약을 하나 이상 골라 주세요.")
    by_id = {c.id: c for c in cards}
    items = []
    used = set()
    for cid, edits in selected.items():
        card = by_id.get(cid)
        if not card or card.status == "excluded" or card.kind == "other":
            raise ValueError("선택할 수 없는 예약이에요.")
        if set(edits) - set(card.values) or any(not v.strip() or len(v) > 300 for v in edits.values()):
            raise ValueError("예약 수정값을 확인해 주세요.")
        values = {k: edits.get(k, v.value).strip() for k, v in card.values.items()}
        anchor = card.at or card.deadline
        if not anchor:
            raise ValueError(f"{card.title}의 시각을 확인해 주세요.")
        original = parse_aware(anchor).astimezone(ZoneInfo(template.tz))
        day = _date(values.get("date", ""), original) if "date" in edits else original.date()
        if not day:
            raise ValueError(f"{card.title}의 날짜를 확인해 주세요.")
        try:
            at = local_time(day, values.get("time", ""), template.tz) if card.at else None
            deadline = local_time(day, values.get("deadline", ""), template.tz) if card.deadline else None
        except (ValueError, TypeError):
            raise ValueError(f"{card.title}의 시각 형식을 확인해 주세요.") from None
        title = values.get("title", card.title)
        match = next((i for i in template.items if i.type == card.kind and
                      (getattr(i, "name", None) == card.title or getattr(i, "flight", None) == card.title
                       or card.title.startswith(getattr(i, "name", "\0") + " "))), None)
        if match and match.id in used:
            match = None
        if card.kind in ("flight", "rental") and not match:
            raise ValueError(f"{card.title}의 이동 계산 정보가 부족해요.")
        if match:
            item = match.model_copy(deep=True)
            used.add(item.id)
        else:
            item = Item(id=f"BOOK-{uuid4().hex[:12]}", type="ticket" if card.kind == "ticket" else "appointment")
        if card.kind == "flight":
            if values.get("flight", title) != card.title:
                raise ValueError("편명을 바꾸려면 해당 항공편의 이동 정보를 다시 확인해야 해요.")
            item.flight, item.arrive = values.get("flight", title), at.isoformat()
        elif card.kind == "rental":
            if not at or not deadline:
                raise ValueError("렌터카 픽업과 마감 시각이 필요해요.")
            item.name, item.pickup_at, item.closes = title, at.isoformat(), deadline.strftime("%H:%M")
        elif card.kind == "hotel":
            if not deadline:
                raise ValueError("숙소 체크인 마감이 필요해요.")
            item.name, item.checkin_until = title, deadline.isoformat()
            if at:
                item.checkin_at = at.isoformat()
        else:
            if not at:
                raise ValueError("일정 시작 시각이 필요해요.")
            item.name, item.at = title, at.isoformat()
            item.location = values.get("location")
        items.append(item)
    state = template.model_copy(deep=True)
    state.trip_id = f"TRIP-{uuid4().hex}"
    state.items = items
    state.plan = [i for i in template.plan if i in used]
    state.legs = [leg for leg in template.legs if leg.get("from") in used and leg.get("to") in used]
    state.proposals, state.notified, state.preferences_log, state.ignored_log = [], [], [], []
    if not any(i.type == "flight" for i in items):
        state.alternatives = []
    state.traveler["must_keep"] = [i for i in state.traveler.get("must_keep", []) if i in {x.id for x in items}]
    return state
