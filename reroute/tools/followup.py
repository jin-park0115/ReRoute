"""승인된 예제 렌터카 요청의 회신 처리. 실제 예약 변경이나 발송은 없다."""

import re
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from reroute.gates.recheck import source_record
from reroute.pipeline.state import find_proposal, move
from reroute.tools.calc import after_pickup, confirmed_pickup, pickup_card
from reroute.tools.timeutil import add_minutes, as_utc, local_time, parse_aware
from reroute.types import Citation, Decision, Event, Item, Proposal, TripState


def _rental(state: TripState, item_id: str) -> Item:
    for item in state.items:
        if item.id == item_id and item.type == "rental":
            return item
    raise ValueError("해당 여행에 없는 렌터카 예약")


def _deadline(state: TripState, car: Item, proposal: Proposal) -> datetime:
    if confirmed_pickup(car):
        # 과거 승인이나 다른 차량의 경고로 확정된 예약을 다시 열 수 없다.
        record = source_record(proposal, state) or {}
        alert = record.get("pickup_alerts", {}).get(car.id)
        previous = getattr(car, "vendor_proposal_id", None)
        if (not alert or not previous or previous == proposal.proposal_id or not alert.get("request")
                or car.id not in (proposal.rental_item_ids or []) or alert.get("proposal") != previous
                or car.id in record.get("repeated_pickups", []) or not getattr(car, "pickup_at", None)
                or alert.get("revision") != car.revision or not alert.get("pickup")
                or as_utc(alert["pickup"]) != as_utc(car.pickup_at)):
            raise ValueError("현재 픽업의 새 위험과 승인 대상 확인 필요")
    elif car.status not in ("booked", "at_risk") or getattr(car, "vendor_status", "not_requested") != "not_requested":
        raise ValueError("요청할 수 없는 렌터카 예약")
    day = parse_aware(car.pickup_at).astimezone(ZoneInfo(state.tz)).date()
    return local_time(day, "22:00", state.tz)


def request_targets(state: TripState, proposal: Proposal, approved_at: datetime) -> list[str] | None:
    """대상이 모호하면 승인 보류. 마감이 지났으면 None을 돌려 이동만 승인한다."""
    targets = proposal.rental_item_ids
    if targets is None:
        targets = [i.id for i in state.items if i.type == "rental"]
        if len(targets) > 1:
            raise ValueError("업체 요청 대상 확인 필요")
    if len(set(targets)) != len(targets):
        raise ValueError("중복된 업체 요청 대상")
    # 마감이 지난 차량 뒤에 잘못된 대상이 있어도 놓치지 않도록 먼저 전부 검증한다.
    deadlines = [_deadline(state, _rental(state, item_id), proposal) for item_id in targets]
    if any(as_utc(approved_at) >= as_utc(deadline) for deadline in deadlines):
        return None
    return targets


def register_followup(
    state: TripState, item_id: str, proposal_id: str, approved_at: datetime,
) -> Event:
    """#20 승인 확인 후 호출한다. 반환된 마감 이벤트는 실행기가 예약한다."""
    car = _rental(state, item_id)
    proposal = find_proposal(state, proposal_id)
    if proposal is None or proposal.status != "approved":
        raise ValueError("승인된 변경 요청이 필요합니다")
    if proposal.rental_item_ids is None and sum(i.type == "rental" for i in state.items) > 1:
        raise ValueError("업체 요청 대상 확인 필요")
    if proposal.rental_item_ids is not None and item_id not in proposal.rental_item_ids:
        raise ValueError("승인한 요청 대상이 아닙니다")
    proposal_id = proposal.proposal_id
    deadline = _deadline(state, car, proposal)
    if as_utc(approved_at) >= as_utc(deadline):
        raise ValueError("회신 마감이 지난 요청")
    key = f"timeout-{item_id}-{proposal_id}"
    timeout = Event(
        event_id=key, source="vendor_reply", source_record_id=key, type="reply_timeout",
        trip_id=state.trip_id, item=item_id, proposal_id=proposal_id, body=None,
        occurred_at=deadline, tz=state.tz,
    )
    # Item의 확장 필드에 보관해 상태를 직렬화한 뒤에도 회신을 이어 간다.
    if confirmed_pickup(car):
        # 기존 요청은 확정으로 보존하고 새 승인에 대해서만 별도 회신 대기를 시작한다.
        car.vendor_history = [*getattr(car, "vendor_history", []), {
            "proposal_id": car.vendor_proposal_id, "status": car.vendor_status,
            "pickup_at": car.pickup_at, "revision": car.revision,
        }]
        car.vendor_status = "not_requested"
        car.status = "at_risk"
    move(car, "vendor_status", "waiting")
    car.vendor_proposal_id = proposal_id
    car.vendor_requested_at = approved_at.isoformat()
    car.reply_deadline = deadline.isoformat()
    if car.status == "booked":
        move(car, "status", "at_risk")
    car.home_card = "업체 확인 대기"
    return timeout


def _pickup_time(car: Item, text: str, tz: str) -> datetime | None:
    """예제 업체의 긍정 회신 형식만 인정하고 조건부·모호한 문장은 보류한다."""
    match = re.fullmatch(
        r"(?:예약 (?P<ref>[A-Z]+-\d+) 픽업을 )?(\d{1,2})월\s*(\d{1,2})일\s*"
        r"(\d{2}:\d{2})(?:으로 변경| 픽업) 가능합니다[.]?(?: 추가 요금은 없습니다[.]?)?",
        text,
    )
    if not match:
        # 지점의 표 형식 회신은 등록한 예약번호까지 일치해야 한다.
        match = re.fullmatch(
            r"예약번호:\s*([A-Z]+-\d+)\s*\|\s*인수일시:\s*(\d{1,2})/(\d{1,2}) (\d{2}:\d{2})\s*\|\s*변경 가능",
            text,
        )
        if not match or match[1] != getattr(car, "reservation_id", None):
            return None
    ref, month, day, clock = match.groups()
    if ref and ref != getattr(car, "reservation_id", ref):
        return None
    tomorrow = parse_aware(car.pickup_at).astimezone(ZoneInfo(tz)).date() + timedelta(days=1)
    if (int(month), int(day)) != (tomorrow.month, tomorrow.day):
        return None
    try:
        return local_time(tomorrow, clock, tz)
    except ValueError:
        return None


def handle_followup(state: TripState, event: Event) -> Decision:
    """처리할 회신은 현재 여행·예약·승인에만 연결한다. 중복 이벤트는 무시한다."""
    if event.trip_id != state.trip_id or event.type not in ("reply_timeout", "vendor_reply"):
        raise ValueError("대상 여행의 회신 이벤트가 아닙니다")
    car = _rental(state, event.item)
    if getattr(car, "vendor_status", None) != "waiting":
        return Decision(decision="silent_duplicate", reason="대기 중인 업체 요청 없음")
    proposal_id = car.vendor_proposal_id
    proposal = find_proposal(state, proposal_id)
    if getattr(car, "vendor_history", None) and getattr(event, "proposal_id", None) != proposal_id:
        return Decision(decision="hold", reason="재요청 회신의 제안 ID 확인 필요")
    if (proposal is None or proposal.status != "approved"
            or (proposal.rental_item_ids is not None and car.id not in proposal.rental_item_ids)
            or getattr(event, "proposal_id", proposal_id) != proposal_id
            or as_utc(event.occurred_at) < as_utc(car.vendor_requested_at)):
        return Decision(decision="hold", reason="회신 대상 또는 승인 시각 확인 필요")

    due = as_utc(event.occurred_at) >= as_utc(car.reply_deadline)
    text = (getattr(event, "body", None) or "").strip()
    if event.type == "reply_timeout":
        if not due or event.source != "vendor_reply":
            return Decision(decision="hold", reason="회신 마감 조건 미충족")
        outcome = "timeout"
        reason = "22:00까지 확인 불가. 리무진·시내버스 등 대중교통 대안 안내"
        citations = []
    elif not event.sender_verified or event.source not in ("email", "vendor_reply") or due:
        return Decision(decision="hold", reason="업체 발신자 또는 회신 시각 확인 필요")
    elif re.fullmatch(r"(?:해당 )?일정 변경 불가합니다[.]?", text):
        outcome = "declined"
        reason = "업체가 변경을 거절했습니다. 다른 이동 대안 안내"
        citations = [Citation(source_record_id=event.source_record_id, quote=text)]
    else:
        pickup = _pickup_time(car, text, state.tz)
        if pickup is None:
            return Decision(decision="hold", reason="픽업 가능 여부와 일시 확인 대기")
        done = add_minutes(pickup, car.duration_min)
        risks, steps = after_pickup(state, car, done)
        steps.insert(0, f"{pickup:%m/%d %H:%M} 픽업, {done:%H:%M} 인수 완료")
        if sum(i.type == "rental" for i in state.items) > 1:
            steps.insert(0, car.name)
        move(car, "status", "rescheduled")
        move(car, "vendor_status", "confirmed")
        car.pickup_at = pickup.isoformat()
        car.revision += 1
        car.home_card = pickup_card(state, car, risks)
        return Decision(decision="intervene" if risks else "resume_resolved",
                        reason=" → ".join(steps), at_risk=risks,
                        citations=[Citation(source_record_id=event.source_record_id, quote=text)])

    move(car, "status", "unresolved")
    move(car, "vendor_status", outcome)
    car.home_card = "미해결"
    return Decision(decision="intervene", reason=reason, at_risk=[car.id], citations=citations)
