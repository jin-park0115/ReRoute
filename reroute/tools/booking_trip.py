"""선택한 예약 카드로 시연 여행을 만든다. 계산에 필요한 미확인 값은 추측하지 않는다."""

import re
from uuid import uuid4
from zoneinfo import ZoneInfo

from reroute.agent.booking_extract import Card, hhmm, times
from reroute.pipeline.gmail import _date
from reroute.tools.timeutil import parse_aware
from reroute.trip_history import airport_code
from reroute.types import Item, TripState

RENTAL_CLOSES = "21:00"  # 렌터카 예약 메일에 영업 마감이 없을 때 쓰는 값(팀 결정)


def _same_airport(cards: list[Card], template: TripState) -> bool:
    """고른 항공권이 예제 여행과 같은 공항(코드)에 내리는지. 운영 정보(수하물·셔틀·이동 구간)는 그 공항 것뿐이다."""
    airport = next((i.location for i in template.items if i.type == "flight"), None)
    # ponytail: 공항 코드("CJU")가 적힌 항공권만 알아본다. 다른 공항의 운영 정보가 생기면 공항별로 고른다
    return bool(airport) and any(c.kind == "flight" and "location" in c.values
                                 and re.search(rf"\b{airport}\b", c.values["location"].value.upper()) for c in cards)


def build_trip(template: TripState, cards: list[Card], selected: dict[str, dict[str, str]], *,
               personal: bool = False) -> TripState:
    """개인 여행은 편명과 지점명까지 일치해도 시연 예약의 운영 조건을 쓰지 않는다."""
    if not selected:
        raise ValueError("예약을 하나 이상 골라 주세요.")
    by_id = {c.id: c for c in cards}
    if personal:
        template = TripState(trip_id=template.trip_id, tz=template.tz, traveler=template.traveler, items=[])
    known_airport = _same_airport([by_id[cid] for cid in selected if cid in by_id], template)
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
        read = [hhmm(card.values[k].value) if k in card.values else None for k in ("time", "deadline")]
        shown = next((t for t in times(original.date(), *read, template.tz) if t), original)
        # "밤 12시"·새벽 마감은 예약일 다음 날로 읽혔다: 메일에 적힌 예약일로 되돌려 다시 계산한다
        day = _date(values.get("date", ""), original) if "date" in edits else original.date() - (shown.date() - original.date())
        if not day:
            raise ValueError(f"{card.title}의 날짜를 확인해 주세요.")
        try:
            at, deadline = times(day, (hhmm(values.get("time")) or "?") if card.at else None,
                                 (hhmm(values.get("deadline")) or "?") if card.deadline else None, template.tz)
        except (ValueError, TypeError):
            raise ValueError(f"{card.title}의 시각 형식을 확인해 주세요.") from None
        title = values.get("title", card.title)
        match = next((i for i in template.items if i.type == card.kind and
                      (getattr(i, "name", None) == card.title or getattr(i, "flight", None) == card.title
                       or card.title.startswith(getattr(i, "name", "\0") + " "))), None)
        if match and match.id in used:
            match = None
        match_named = match is not None
        if not match and card.kind in ("flight", "rental", "hotel") and known_airport:
            # ponytail: 실제 메일함의 예약은 예제와 이름이 다르다. 같은 공항에 내리는 여행이면 예제의 운영 정보
            # (수하물·셔틀 이동·영업시간·이동 구간)를 빌려 쓴다. 공항·업체 정보를 실제로 읽게 되면 교체
            match = next((i for i in template.items if i.type == card.kind and i.id not in used), None)
        if personal:
            item = Item(id=f"BOOK-{uuid4().hex[:12]}", type="appointment" if card.kind == "event" else card.kind)
        elif match:
            item = match.model_copy(deep=True)
            used.add(item.id)
        else:
            # 이동 계산 정보가 없는 항공권(예: 돌아오는 편)·렌터카(다른 공항)는 시각만 있는 일정으로 둔다
            item = Item(id=f"BOOK-{uuid4().hex[:12]}", type=card.kind if card.kind in ("ticket", "hotel") else "appointment")
        if card.kind == "flight" and (personal or match):
            if not at:
                raise ValueError("항공편 도착 시각이 필요해요.")
            if personal and (location := values.get("location")):
                code = airport_code(location)
                item.location = code or location
                if code:
                    item.arrival_airport = code
            original = card.values["flight"].value if "flight" in card.values else card.title
            if values.get("flight", original) != original:
                raise ValueError("편명을 바꾸려면 해당 항공편의 이동 정보를 다시 확인해야 해요.")
            item.flight, item.arrive = original, at.isoformat()
        elif card.kind == "rental" and (personal or match):
            if not at:
                raise ValueError("렌터카 픽업 시각이 필요해요.")
            item.name, item.pickup_at = title, at.isoformat()
            # 개인 예약은 새 항목이므로 메일에서 확인한 지점 주소만 지도에 쓴다.
            item.location = values.get("location") or getattr(item, "location", None)
            if not personal and not match_named:  # 로컬 시연에서만 마감 가정값 사용
                item.opens, item.closes = None, RENTAL_CLOSES
            if deadline:
                # 자정을 넘긴 마감은 "24:00"으로 둔다: "00:00"·"01:00"이면 그날 새벽에 닫은 것으로 계산된다
                item.closes = "24:00" if deadline.date() > day else deadline.strftime("%H:%M")
        elif card.kind == "hotel":
            if not deadline:
                raise ValueError("숙소 체크인 마감이 필요해요.")
            item.name, item.checkin_until = title, deadline.isoformat()
            item.location = values.get("location")  # 메일의 숙소 주소. 숙소까지 이동시간 조회에 쓴다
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
