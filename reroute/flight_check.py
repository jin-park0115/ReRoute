"""등록 안 된 발신자의 항공편 변경 메일을 사용자에게 물어보고, 확인한 값만 소식으로 바꾼다. AI 호출 없음.

메일 문장은 쓰지 않는다: 편명과 시각만 보여 주고, 확인하면 코드가 만든 문장으로 이벤트를 만든다.
확인은 그 메일 한 통에만 적용한다(발신자를 믿지 않는다). 뒤에 온 등록 항공사 메일이 우선한다."""

import re
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from reroute.pipeline import gmail
from reroute.tools.flight_match import matching_flights
from reroute.tools.timeutil import parse_aware
from reroute.types import Event, Item, TripState

_TYPES = ("flight_arrival_changed", "flight_cancelled", "flight_change_unclear", "flight_mail_unread")
_YES = re.compile(r"(?:네|응|어|예)?[\s,]*(?:그\s*(?:메일|시각|시간)\s*)?(?:맞아|맞아요|맞습니다|맞네|맞네요|맞음)[.!~\s]*")
_YES_CANCEL = re.compile(r"(?:네|응|어|예)?[\s,]*결항(?:이|된\s*거)?\s*(?:맞아|맞아요|맞습니다|맞네|맞네요|맞음)[.!~\s]*")
_NO = re.compile(r"(?:아니|아냐|아니야|아니에요|아니요|아닙니다)[.!~\s]*")


def _kind(event: Event) -> str:
    return {"flight_arrival_changed": "delay", "flight_cancelled": "cancelled"}.get(event.type, "unclear")


def ask(s: dict, mail: gmail.Mail, accept) -> Event | None:
    """물어볼 메일이면 남긴다. 서버를 다시 켜기 전에 이미 답한 메일이면 그 답을 다시 적용할 이벤트를 돌려준다."""
    state = s["state"]
    try:
        event, _ = gmail.to_event(mail, state)
        if not event or event.type not in _TYPES:
            return None
        day = gmail.cancellation_day(mail, event.flight, state.tz) if event.type == "flight_cancelled" else None
    except (ValueError, OverflowError):
        return None
    matches = matching_flights(state, event, day=day)
    if not accept(event, state) or len(matches) != 1:
        return None
    return ask_event(s, matches[0], event)


def ask_event(s: dict, flight: Item, event: Event) -> Event | None:
    """예약이 정해진 소식을 묻는다. 서버 감지(gmail_watch)는 원문 없이 이 소식만 넘긴다."""
    state = s["state"]
    for row in s.get("booking_told", {}):
        kind, _, rest = row.partition(":")
        rid, _, answer = rest.partition("|")
        if rid != event.source_record_id or kind not in ("flight-no", "flight-ok"):
            continue
        if kind == "flight-no":
            return None
        after, _, at = answer.partition("|")
        return _confirmed(state, flight, event, parse_aware(after) if after else None, parse_aware(at))
    adopted = getattr(s.get("gmail_chains"), "adopted", {}).get(flight.id)
    if (flight.id in s.get("cancelled_arrivals", ()) or adopted and (
            adopted.occurred_at >= event.occurred_at
            or event.type == "flight_arrival_changed" and adopted.after == event.after)):
        return None  # 이미 아는 소식
    waiting = s.setdefault("unverified_flights", {})
    if flight.id not in waiting or waiting[flight.id].occurred_at <= event.occurred_at:
        waiting[flight.id] = event
    return None


def pending(s: dict) -> dict[str, tuple[Item, Event]]:
    """메일 ID → (예약, 물어볼 소식)."""
    items = {i.id: i for i in s["state"].items if i.status != "cancelled"}
    return {e.source_record_id: (items[i], e) for i, e in s.get("unverified_flights", {}).items() if i in items}


def rows(s: dict) -> list[dict]:
    return [{"id": rid, "flight": e.flight, "kind": _kind(e), "received": e.occurred_at.isoformat(),
             "arrive": parse_aware(flight.arrive).isoformat(),
             **({"after": e.after.isoformat()} if _kind(e) == "delay" else {})}
            for rid, (flight, e) in pending(s).items()]


def _confirmed(state: TripState, flight: Item, asked: Event, after: datetime | None, at: datetime) -> Event:
    """사용자가 확인한 소식. after가 없으면 결항. 변경 전 시각은 예약 시각으로 둔다."""
    zone, before = ZoneInfo(state.tz), parse_aware(flight.arrive)
    body = (f"{asked.flight}편 도착 시각 {before.astimezone(zone):%H:%M}에서 {after.astimezone(zone):%H:%M}으로 변경"
            if after else f"{asked.flight}편이 결항되었습니다.")
    rid = asked.source_record_id + "-OK"
    return Event(event_id="EVT-" + rid.upper(), source="email", source_record_id=rid, sender="직접 확인",
                 sender_verified=True, user_confirmed=True, trip_id=state.trip_id, tz=state.tz, flight=asked.flight,
                 type="flight_arrival_changed" if after else "flight_cancelled",
                 before=before, after=after, occurred_at=at, body=body)


def confirm(s: dict, rid: str, after: datetime | None, now: datetime) -> Event:
    """맞다고 했거나(after 없음) 항공사 앱에서 본 시각을 넣었다. 잘못된 값이면 ValueError."""
    flight, asked = pending(s)[rid]
    booked = parse_aware(flight.arrive)
    if after is None:
        if _kind(asked) == "unclear":
            raise ValueError("항공사 앱에서 본 도착 시각을 알려 주세요.")
        # 메일을 받은 때의 소식이다. 그 뒤에 온 등록 항공사 메일이 이긴다
        return _confirmed(s["state"], flight, asked, asked.after if _kind(asked) == "delay" else None, asked.occurred_at)
    if after == booked:
        raise ValueError("예약한 도착 시각과 같아요. 바뀐 게 없다면 '아니에요'를 눌러 주세요.")
    if abs(after - booked) >= timedelta(days=1):
        raise ValueError("예약한 도착 시각과 하루 넘게 달라요. 날짜를 확인해 주세요.")
    return _confirmed(s["state"], flight, asked, after, now)


def settle(s: dict, rid: str, event: Event | None) -> None:
    """답을 남긴다(None은 아니라는 답). 재시작 뒤 같은 메일을 다시 읽어도 또 묻지 않는다."""
    flight, _ = pending(s)[rid]
    s["unverified_flights"].pop(flight.id)
    row = f"flight-no:{rid}" if event is None else \
        f"flight-ok:{rid}|{event.after.isoformat() if event.after else ''}|{event.occurred_at.isoformat()}"
    s.setdefault("booking_told", {})[row] = None


def official(s: dict, flight_id: str, event: Event) -> None:
    """등록 항공사 메일이 왔다: 그보다 먼저 사용자가 확인한 값은 물린다."""
    if getattr(event, "user_confirmed", False):
        if event.type == "flight_cancelled":
            s.setdefault("user_cancelled", {})[flight_id] = event.occurred_at
        return
    if (at := s.get("user_cancelled", {}).get(flight_id)) and at <= event.occurred_at:
        del s["user_cancelled"][flight_id]
        if event.type != "flight_cancelled":
            s.get("cancelled_arrivals", set()).discard(flight_id)
    chains = s.get("gmail_chains")
    notices = chains.notices.get(flight_id, {}) if chains else {}
    for rid, mine in list(notices.items()):
        # 확인한 시각에서 이어지는 공지(12:40 → 13:20)면 남겨 두어야 앞뒤가 이어진다
        if not getattr(mine, "user_confirmed", False) or mine.occurred_at > event.occurred_at or event.before == mine.after:
            continue
        del notices[rid]
        if mine.after == event.after:  # 같은 시각을 공식 메일이 확인했다
            for step in s["steps"]:
                if step["after_event"] == mine.event_id and "news" in step:
                    step["news"].pop("user_confirmed", None)


def said(s: dict, text: str) -> tuple[str, str] | None:
    """루티에게 '맞아'·'아니야'로 답했다 → (메일 ID, yes|no|cancel?|time?). 다른 질문이 떠 있으면 그 답으로 둔다."""
    asked = pending(s)
    last = s["chat"][-1] if s.get("chat") else None
    if len(asked) != 1 or s.get("chat_options") or last and last["role"] == "assistant" and (
            last.get("card") or last["text"].rstrip().endswith("?")):
        return None
    (rid, (_, event)), = asked.items()
    text = text.strip()
    if _NO.fullmatch(text):
        return rid, "no"
    if _YES_CANCEL.fullmatch(text) and _kind(event) == "cancelled":
        return rid, "yes"
    if _YES.fullmatch(text):
        return rid, {"delay": "yes", "cancelled": "cancel?"}.get(_kind(event), "time?")
    return None
