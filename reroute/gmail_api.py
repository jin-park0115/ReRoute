"""시연 Gmail로 만든 여행: 예약 메일 → 예약 카드(#113), 이후 소식(메일·공항 운항정보·업체 회신 마감) → 같은 여행의 관문·에이전트(api._process)."""
import dataclasses
import logging
import os
import threading
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from time import monotonic

from dotenv import load_dotenv
from google.auth.exceptions import GoogleAuthError
from googleapiclient.errors import Error as GmailError
from httplib2 import HttpLib2Error

from reroute import flight_check, personal_gmail
from reroute import flight_monitor as monitor
from reroute.agent import agent, booking_extract, booking_news
from reroute.pipeline import booking_sync, gmail, vendor_replies
from reroute.tools import schedule
from reroute.tools.flight_match import departure_day, matching_flights, resolve_flight
from reroute.tools.loader import load_trip_state
from reroute.tools.timeutil import parse_aware
from reroute.types import Event, TripState

log = logging.getLogger(__name__)
_lock = threading.Lock()
# 소식(지연·회신)은 최근 메일만, 예약 확정은 여행 몇 달 전에 오므로 1년까지 거슬러 찾는다
_NEWS_QUERY = "in:inbox newer_than:30d"
_BOOKING_QUERY = "in:inbox newer_than:1y {예약 예매 확정 이티켓 e-ticket reservation booking confirmation itinerary}"


def _now():
    return datetime.now(UTC)


_reader = None


def _read(mail: gmail.Mail):
    """규칙이 못 읽은 확인된 메일만 모델로(#157). 공개 서버는 녹화만 재생하고, 녹화에 없으면 보류된다."""
    global _reader
    if _reader is None:
        from reroute.agent.local_mail import observe
        from reroute.agent.mail_read import Reader
        _reader = Reader(agent.make_model("cached"), observer=observe)
    return _reader(mail)


def receive_push(mails: list[gmail.Mail]):
    """Gmail 푸시가 받은 메일. 여행은 세션을 열 때 news()로 가져간다."""
    with _lock:
        _keep(mails)


_received: dict[str, gmail.Mail] = {}
_seen: dict[str, set[str]] = {_NEWS_QUERY: set(), _BOOKING_QUERY: set()}  # 검색어별로 이미 내려받은 메시지 ID
_polled = float("-inf")
_polling = threading.Lock()
_readings: dict[str, booking_extract.Reading] = {}


def trip_enabled() -> bool:
    """서버가 시연 Gmail로 여행을 만들지(REROUTE_GMAIL_TRIP=1). 꺼져 있으면 예제 예약 메일로 시연한다."""
    load_dotenv()
    return os.getenv("REROUTE_GMAIL_TRIP") == "1"


def _keep(mails: list[gmail.Mail]):
    # 수신 서버가 DKIM·DMARC 통과를 남긴 메일만 받는다(발신자 사칭 차단). 업체 회신은 등록 발신자 확인까지 거친 것만 item이 남는다
    for mail in mails:
        if mail.signed and mail.received_at.tzinfo:
            _received[mail.record_id] = mail if mail.verified else mail.model_copy(update={"item": None})


def received() -> list[gmail.Mail]:
    """확인된 시연 메일(받은 순서). 푸시가 꺼져 있으면 25초마다 직접 조회한다."""
    global _polled
    with _polling:  # 동시에 온 요청은 진행 중인 조회를 기다린다(먼저 빈 목록을 돌려주지 않게)
        if os.getenv("GMAIL_PUSH_ENABLED") != "1" and monotonic() - _polled >= 25:
            _polled = monotonic()
            try:
                mails = [m for q, n in ((_NEWS_QUERY, 50), (_BOOKING_QUERY, 100))
                         for m in gmail.read_gmail(q, limit=n, interactive=False, seen=_seen[q])]
            except (GoogleAuthError, GmailError, HttpLib2Error, OSError, RuntimeError, ValueError, KeyError, TypeError):
                log.warning("Gmail 조회 실패: 다음 요청에서 다시 시도")
                mails = []
            with _lock:
                _keep(mails)
    with _lock:
        return sorted(_received.values(), key=lambda m: m.received_at)


def booking_cards(mode: str, period: tuple[date, date] | None = None) -> tuple[list[dict], list[gmail.Mail]]:
    """Gmail의 예약 메일 → 예약 카드. 한 번 읽은 메일은 모델을 다시 부르지 않는다.
    period: 사용자가 정한 여행 기간. 없으면 받은 항공권의 도착일로 짐작한다(예제 여행 날짜와 무관)."""
    template = load_trip_state()
    targets = booking_extract.booking_mails(received(), template)
    reader = None
    with _polling:  # 같은 메일을 두 요청이 동시에 모델로 읽지 않게
        for mail in targets:
            if mail.record_id in _readings:
                continue
            try:
                reader = reader or booking_extract.structured(agent.make_model(mode))
                _readings[mail.record_id] = booking_extract.read_mail(mail, reader)
            except Exception:  # 녹화 없음(공개 서버)·모델 오류인 메일 한 통은 카드에서만 빠진다
                log.warning("예약 메일 한 통을 읽지 못함", exc_info=True)
    # ponytail: 예약 메일 읽기 호출은 api의 하루 상한에 세지 않는다. 메일당 한 번뿐이라 메일 수가 곧 상한
    if period is None:
        period = booking_extract.flight_period(booking_extract.cards_for(targets, _readings, template))
    cards = booking_extract.cards_for(targets, _readings, template, period)
    return [c.model_dump(mode="json") for c in cards], targets


def accept(event: Event, state: TripState) -> bool:
    """이 여행의 소식인지와 예전 Inbox의 안전 검사: 하루 넘게 바뀌거나, 도착이 아니거나, 앞당겨진 첫 안내는 받지 않는다."""
    if event.type == "vendor_reply":  # 이 여행에서 문의를 보내고 회신을 기다리는 업체의 회신만
        return any(i.id == event.item and getattr(i, "vendor_status", None) == "waiting" for i in state.items)
    if event.flight not in {i.flight for i in state.items if i.type == "flight"}:
        return False
    if event.type != "flight_arrival_changed":
        return True  # 결항·재발권·읽지 못한 항공사 메일은 관문이 보류(사람 확인)로 처리한다
    return (event.after != event.before and abs(event.after - event.before) < timedelta(days=1)
            and (event.after > event.before or bool(state.notified))
            and any(word in event.body.lower() for word in ("도착", "arrival", "arrive")))


def news(s: dict, *, mails: list[gmail.Mail] | None = None) -> Iterator[Event]:
    """Gmail로 만든 여행이 아직 처리하지 않은 소식 메일 → 이벤트. 처리한 메일 ID는 api가 s["gmail_seen"]에 남긴다.
    한 건씩 내준다: 앞 메일(10:40→12:40)을 처리한 뒤에 다음 메일(12:40→20:40)을 읽어야 연속 지연으로 알아본다."""
    state, seen = s["state"], s.setdefault("gmail_seen", set())
    if mails is None and "instance_id" in s:
        mails = []  # 개인 여행은 인증한 요청에서 받은 메일만 사용한다.
    for mail in received() if mails is None else mails:
        if mail.record_id in seen:
            continue
        if mails is not None and mail.reply_only:
            if not vendor_replies.consume(s, mail) and mail.booking:
                _booking_mail(s, mail, "", personal=True)
            seen.add(mail.record_id)
            continue
        if mails is not None and not mail.verified:
            # 일정·제안·위험 계산에는 쓰지 않고 사용자에게 물어본다
            answered = flight_check.ask(s, mail, accept)
            seen.add(mail.record_id)
            if answered:
                yield answered
            elif mail.record_id not in flight_check.pending(s) and _since_trip(s, mail):
                _booking_mail(s, mail, "", personal=True)
            continue
        original = mail
        if mail.item:
            mail = mail.model_copy(update={"text": gmail.reply_text(mail.text)})
        try:
            event, why = gmail.to_event(mail, state, read=_read if mails is None else None)
        except (ValueError, OverflowError):
            event, why = None, ""
        if mail.notice and event is not None and event.type == "flight_mail_unread":
            event, why = None, ""  # 모델도 시각을 못 읽었다: 규칙이 못 읽은 메일처럼 직접 확인을 안내한다
        # 항공 공지와 이미 문의 중인 업체는 기존 관문을 거친다. 추가 검색 결과는 새 예약으로 해석하지 않는다.
        if (mails is not None and (event is None or event.type == "vendor_reply" and not accept(event, state))
                and vendor_replies.consume(s, original)):
            seen.add(mail.record_id)
            continue
        if event is None and mail.verified:
            _booking_mail(s, mail, why, personal=mails is not None)
        elif event is not None and event.type == "flight_rebooked" and (notice := _rebooked(mail, state)):
            s.setdefault("booking_notices", []).append(notice)
        elif event is not None and mail.verified and (
                event.type == "booking_cancelled" or (event.type == "vendor_reply" and not accept(event, state))):
            # 모델이 읽은 예약 취소·문의하지 않은 업체의 변경 안내도 일정 맞추기로 본다(관문 판단은 그대로)
            _booking_mail(s, mail, why, source="vendor_reply" if event.type == "vendor_reply" else "email",
                          personal=mails is not None)
        if not event or not accept(event, state):
            seen.add(mail.record_id)
            continue
        if event.type == "flight_cancelled" and event.sender_verified:
            day = gmail.cancellation_day(mail, event.flight, state.tz)
            candidates = matching_flights(state, event)
            if day and all(departure_day(i) is not None for i in candidates):
                matches = matching_flights(state, event, day=day)
                if not matches:  # 같은 편명의 다른 운항일
                    seen.add(mail.record_id)
                    continue
                if len(matches) == 1:
                    # 제안의 원래 지연 키는 도착일이다. 출발일로 고른 예약의 도착 시각을 연결한다.
                    event.before = parse_aware(matches[0].arrive)
            # 날짜가 없거나 예약이 여럿이면 before를 비워 관문에서 보류만 한다.
        yield event
    yield from _airport(s)
    yield from _timeouts(state, seen)


def _booking_mail(s: dict, mail: gmail.Mail, why: str, source: str = "email", *, personal: bool) -> None:
    """확인된 메일 중 일정 맞추기 대상: 예약 변경·취소·철회·장소 변경 메일(규칙)을 먼저 보고, 아니면 새 예약 메일(나중에 모델로 읽음).
    취소 메일에도 '예약'이란 말이 있어 새 예약으로 읽히지 않게 변경 규칙을 먼저 본다."""
    body = vendor_replies.body_text(mail) if personal and s.get("vendor_links") else mail.text
    text = f"{mail.subject}\n{body}"
    notice = booking_sync.update_notice(text, s["state"], s.setdefault("provenance", {}),
                                        mail.received_at, "EVT-" + mail.record_id.upper(), item_id=mail.item, source=source)
    if personal and notice and notice.kind in ("time_change", "place_change") and vendor_replies.change_request(text):
        return
    if notice is None and mail.booking and mail.booking != booking_news.UNREAD:
        notice = mail.booking
    if notice is not None:
        if personal and not mail.verified:
            notice = dataclasses.replace(notice, verified=False)
        s.setdefault("booking_notices", []).append(notice)
    elif mail.booking:
        s.setdefault("booking_unread", []).append(mail.subject)
    elif personal and mail.verified:
        # 개인 메일은 시연 모델·공용 캐시·재시도 큐로 보내지 않는다.
        reading = None
        if new_booking := why.startswith("예약 메일"):
            try:
                reading = personal_gmail.read_booking(mail)
            except (ValueError, OverflowError):
                pass
        if reading:
            _append_booking(s.setdefault("booking_notices", []), mail, reading, s["state"])
        else:
            _note_unread(s, mail, new_booking)
    elif why.startswith("예약 메일"):
        s.setdefault("booking_inbox", []).append(mail)


def _since_trip(s: dict, mail: gmail.Mail) -> bool:
    """여행을 만든 뒤에 온 메일인지. 그 전 메일은 만들 때 이미 봤다."""
    since = s.get("scenario_time") or s.get("created_at")
    return not since or mail.received_at > since


def _note_unread(s: dict, mail: gmail.Mail, new_booking: bool) -> None:
    """규칙이 못 읽은 개인 메일은 사용자가 직접 보게 알린다(메일마다 한 번). 여행을 만들기 전 메일은 만들 때 이미 봤고,
    우리 예약 이야기가 아닌 메일(광고 등)은 알리지 않는다."""
    told = s.setdefault("booking_told", {})
    if mail.record_id in told or not _since_trip(s, mail):
        return
    if not (new_booking and not personal_gmail.not_new_booking(mail)
            or booking_sync.mentions(f"{mail.subject}\n{mail.text}", s["state"], s.setdefault("provenance", {}))):
        return
    told[mail.record_id] = None
    s.setdefault("booking_unread", []).append(mail.subject)


def _append_booking(notices, mail, reading, state):
    try:
        card = booking_extract.classify(mail, reading, state)
    except (ValueError, OverflowError, StopIteration):
        return
    if notice := booking_sync.from_card(card, mail.received_at, "EVT-" + mail.record_id.upper()):
        notices.append(dataclasses.replace(notice, note=booking_sync.multi_note(f"{mail.subject}\n{mail.text}")))


def booking_notices(s: dict, mode: str) -> list[booking_sync.Notice]:
    """쌓인 일정 맞추기 소식. 새 예약 메일은 예약 카드(#113)와 같은 읽기로 읽는다(메일당 모델 한 번, 읽은 메일은 기억)."""
    notices = s.pop("booking_notices", [])
    inbox = s.pop("booking_inbox", [])
    tries = s.setdefault("booking_tries", {})
    reader = None
    for mail in inbox:
        if mail.record_id not in _readings:
            try:
                reader = reader or booking_extract.structured(agent.make_model(mode))
                _readings[mail.record_id] = booking_extract.read_mail(mail, reader)
            except Exception:  # 녹화 없음·모델 오류: 일정은 바꾸지 않고 다음에 다시 읽는다(세 번까지, H8)
                log.warning("여행 중 예약 메일 한 통을 읽지 못함", exc_info=True)
                tries[mail.record_id] = tries.get(mail.record_id, 0) + 1
                if tries[mail.record_id] < 3:
                    s.setdefault("booking_inbox", []).append(mail)
                continue
        _append_booking(notices, mail, _readings[mail.record_id], s["state"])
    return notices


def _rebooked(mail: gmail.Mail, state: TripState) -> booking_sync.Notice | None:
    """재예약 메일(#157 모델 읽기): 새 편명·도착 시각과, 같은 날 여행에 있는 다른 편(원래 편)이 하나일 때만."""
    reading = _reader.memo.get(mail.record_id) if _reader else None
    if not reading:
        return None
    v = reading[1]
    new = gmail.re.search(gmail._FLIGHT_NO, v["flight"].value) if "flight" in v else None
    arrive = gmail._clock(v.get("arrive"))
    day = gmail._date(v["date"].value, mail.received_at) if "date" in v else None
    if not (new and arrive and day):
        return None
    at = gmail.local_time(day, arrive, state.tz)
    old = [i for i in state.items if i.type == "flight" and i.status != "cancelled" and i.flight != new[1]
           and parse_aware(i.arrive).astimezone(at.tzinfo).date() == day]
    if len(old) != 1:
        return None
    return booking_sync.Notice("rebooked", "flight", new[1], mail.received_at, "EVT-" + mail.record_id.upper(), at,
                               flight=old[0].flight, new_flight=new[1])


def trip_booking(mails: list[gmail.Mail], state: TripState) -> dict | None:
    """여행의 항공편을 예약 메일에서 다시 읽어(규칙만, 모델 없음) 공항 운항정보 감시를 건다. 감시 대상이 아니면 None."""
    bookings = {}
    for mail in mails:
        try:
            row = gmail.flight_booking(mail, state.tz)
        except (ValueError, OverflowError):
            continue
        if row:
            key = row["flight"], parse_aware(row["arrive"])
            bookings.setdefault(key, {})[(row["depart"], row["departure_airport"], row["location"])] = row
    booking = None
    for item in state.items:
        if item.type != "flight" or item.status == "cancelled":
            continue
        # 같은 편명의 다른 날 메일이나 선택하지 않은 항공권의 출발 정보를 빌리지 않는다.
        rows = bookings.get((item.flight, parse_aware(item.arrive)), {})
        if len(rows) != 1:
            continue
        row = next(iter(rows.values()))
        if getattr(item, "depart", None) and parse_aware(item.depart) != parse_aware(row["depart"]):
            continue
        item.depart = row["depart"]
        item.departure_airport = row["departure_airport"]
        item.arrival_airport = row["location"]  # 예제에서 빌린 지역 대신 일치하는 예약 원문 기준
        booking = booking or row
    if booking:
        monitor.track(booking)
    return booking


def _airport(s: dict) -> list[Event]:
    """같은 편의 직전 유효 시각과 비교한다. 과거에 본 시각이라도 재지연·정시 복귀일 수 있다."""
    booking = s.get("gmail_booking")
    if not booking or not monitor.active or not (f := monitor.Flight.booking(booking)):
        return []
    job = monitor.active.read(f)
    r = job and not job.failures and job.report
    if not r or f.depart.date() != monitor.clock().date():
        return []
    cancelled = r.status == "cancelled"
    # 비고에 지연이 남아도 도착 시각이 원래대로 정정될 수 있다. 빈 시각만 건너뛴다.
    if not cancelled and r.arrival is None:
        return []
    rid = f"kac-{f.key}-" + ("cancelled" if cancelled else f"{r.checked.astimezone(UTC):%Y%m%dT%H%M%S%f}")
    if rid in s.get("gmail_seen", ()):
        return []
    common = {"event_id": "EVT-" + rid, "source": "kac", "source_record_id": rid, "sender_verified": True,
              "trip_id": s["state"].trip_id, "flight": f.number, "occurred_at": r.checked}
    event = Event(**common, type="flight_cancelled" if cancelled else "flight_arrival_changed",
                  before=f.arrive, after=r.arrival)
    item = resolve_flight(s["state"], event)
    if not item or item.id in s.get("cancelled_arrivals", set()):
        return []
    notice = schedule._latest_arrival_notice(s["state"], item)
    previous = parse_aware(notice["key"]["after"]) if notice else f.arrive
    observed = parse_aware(notice["occurred_at"]) if notice else None
    # 서버 재시작 후 승인한 견적의 최신 운항정보만 복원된 경우도 있다.
    saved = s.get("taxi_arrival")
    if (saved and saved.flight_id == item.id and saved.scheduled == f.arrive
            and (not observed or (saved.observed_at and saved.observed_at > observed))):
        previous, observed = saved.latest, saved.observed_at
    last = s.get("kac_checked", {}).get(f.key)
    if (last and r.checked <= last) or (observed and r.checked < observed):
        return []
    if cancelled:
        event.body = f"{f.number}편 공항 운항정보: 결항"
        return [event]
    if r.arrival == previous:
        # 변경이 없는 조회도 뒤늦게 도착한 과거 보고를 거를 기준이다.
        s.setdefault("kac_checked", {})[f.key] = r.checked
        return []
    previous = previous.astimezone(f.arrive.tzinfo)
    if previous.date() == f.arrive.date():  # 자정을 넘긴 지연도 원래 운항일의 예약에 연결한다.
        event.before = previous
    event.body = f"{f.number}편 공항 도착 시각 {previous:%H:%M}에서 {r.arrival:%H:%M}로 변경"
    return [event]


def pending_airport_change(s: dict, flight_id: str) -> Event | None:
    """택시 요금 조회 중 감시 결과가 바뀌었는지 확인한다. 새 보고 처리는 다음 세션 요청에 맡긴다."""
    for event in _airport(s):
        item = resolve_flight(s["state"], event)
        if item and item.id == flight_id:
            return event
    return None


def _timeouts(state: TripState, seen: set) -> list[Event]:
    """회신 마감이 지난 업체 문의 → 회신 없음 이벤트(followup.register_followup과 같은 ID)."""
    now = _now()
    return [Event(event_id=key, source="vendor_reply", source_record_id=key, type="reply_timeout", trip_id=state.trip_id,
                  item=i.id, proposal_id=i.vendor_proposal_id, body=None, occurred_at=i.reply_deadline, tz=state.tz)
            for i in state.items
            if getattr(i, "vendor_status", None) == "waiting" and getattr(i, "reply_deadline", None)
            and now >= datetime.fromisoformat(i.reply_deadline)
            and (key := f"timeout-{i.id}-{i.vendor_proposal_id}") not in seen]
