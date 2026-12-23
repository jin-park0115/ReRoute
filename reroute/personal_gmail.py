"""로그인한 Google 계정의 여행 메일만 읽는다. 시연 수신함·캐시·모델과 공유하지 않는다."""
import base64
import hashlib
import logging
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from time import monotonic
from urllib.parse import quote

import httpx
from fastapi import HTTPException, Request

from reroute import flight_monitor, gmail_session
from reroute.agent import booking_extract as bx
from reroute.pipeline import gmail
from reroute.tools.loader import load_trip_state

log = logging.getLogger(__name__)
_BASE = "https://gmail.googleapis.com/gmail/v1/users/me/"
_BOOKING = "in:inbox smaller:5M newer_than:1y {예약 예매 확정 이티켓 e-ticket reservation booking confirmation itinerary}"
_NEWS = "in:inbox smaller:5M newer_than:30d {지연 결항 변경 정정 취소 delayed cancelled canceled rescheduled}"
_REPLIES = ('in:inbox smaller:5M newer_than:30d '
            '{subject:회신 subject:답변 subject:입실 subject:체크인 subject:인수 subject:픽업 '
            'subject:저녁 "마지막 주문" "픽업 가능" "입실 가능" "인수 가능"}')
_RECONNECT = "로그인한 계정으로 Gmail 읽기를 다시 허용해 주세요."
NEWS_BATCH = 8


@dataclass
class NewsPoll:
    """여행별 조회 시점의 처리 기록. 원문이나 Gmail 원본 ID는 남기지 않는다."""
    seen: frozenset[str]
    skipped: set[str] = field(default_factory=set)
    vendors: bool = False
    trip: dict | None = None  # 메일을 모델로 읽을 때 견줄 여행(잠금 안에서 복사한 것)


def news_ids(fetch, added=None, *, query=_NEWS) -> list[str]:
    """검색 결과의 ID만 페이지 끝까지 모아 오래된 순으로 반환한다."""
    args = {"q": query, "maxResults": 100}
    ids = {}
    tokens = set()
    while True:
        page = fetch(**args)
        for row in page.get("messages", []):
            mid = row["id"]
            if (added is None or mid in added) and re.fullmatch(r"[a-zA-Z0-9_-]+", mid):
                ids[mid] = None
        token = page.get("nextPageToken")
        if not token or (added is not None and len(ids) == len(added)):
            return list(reversed(ids))
        if token in tokens:
            raise ValueError("Gmail 검색 페이지가 반복됩니다.")
        tokens.add(token)
        args["pageToken"] = token


def record_id(owner, mid):
    return "mail-" + hashlib.sha256(f"{owner}:{mid}".encode()).hexdigest()[:24]


def _batches(page, owner, news, senders):
    """변경 메일을 먼저 읽고, 남은 자리에만 최근 업체 회신을 채운다."""
    if news is None:
        for row in page(q=_BOOKING, maxResults=25).get("messages", []):
            yield row["id"], False
        return
    batch = set()
    queries = [_NEWS]
    if news.vendors and senders:
        # 업체 외의 답장은 본문을 받기 전 검색 단계에서 먼저 거른다.
        queries.append(_REPLIES + " {" + " ".join(f"from:{address}" for address in senders) + "}")
    for query in queries:
        try:
            ids = news_ids(page, query=query)
        except (HTTPException, httpx.HTTPError, ValueError, KeyError):
            if query != _NEWS and batch:
                return  # 이미 읽은 공지는 전달한다. 회신은 다음 조회에서 재시도한다.
            raise
        for mid in reversed(ids):
            if mid in batch or record_id(owner, mid) in news.seen:
                continue
            batch.add(mid)
            yield mid, query != _NEWS
            if len(batch) >= NEWS_BATCH:
                return


def _get(client, path, **params):
    response = client.get(path, params=params)
    if response.status_code in (401, 403):
        raise HTTPException(403, _RECONNECT)
    response.raise_for_status()
    return response.json()


def token(request: Request, store) -> str:
    """이 로그인 사용자의 Gmail 세션 쿠키에 묶인 토큰. 없거나 끝났거나 주인이 다르면 빈 값"""
    found = gmail_session.lookup(request.cookies.get(gmail_session.COOKIE), store.owner)
    return found[0] if found else ""


def inbox(request: Request, store, *, news: NewsPoll | None = None) -> list[gmail.Mail]:
    """서버 세션의 토큰을 이 요청에만 쓴다. 메일을 찾기 전에 Supabase 계정과 실제 메일함을 대조한다."""
    access = token(request, store)
    if not access or not access.isascii() or any(c.isspace() for c in access) or not store.google_email:
        raise HTTPException(403, _RECONNECT)
    try:
        with httpx.Client(base_url=_BASE, headers={"Authorization": f"Bearer {access}"},
                          timeout=5, follow_redirects=False) as client:
            address = _get(client, "profile")["emailAddress"]
            if not isinstance(address, str) or address.casefold() != store.google_email.casefold():
                raise HTTPException(403, _RECONNECT)
            deadline = monotonic() + (12 if news else 42)

            def page(**params):
                if monotonic() >= deadline:
                    raise HTTPException(503, "Gmail 조회가 지연되고 있어요. 다시 시도해 주세요.")
                return _get(client, "messages", **params)

            senders = gmail.load_senders()
            mails = []
            for mid, reply_only in _batches(page, store.owner, news, senders):
                if monotonic() >= deadline:
                    if news and (mails or news.skipped):
                        break  # 읽은 것부터 판정하고 나머지는 다음 조회에서 이어 간다.
                    raise HTTPException(503, "Gmail 조회가 지연되고 있어요. 다시 시도해 주세요.")
                if not re.fullmatch(r"[a-zA-Z0-9_-]+", mid):
                    continue
                rid = record_id(store.owner, mid)
                try:
                    message = _get(client, "messages/" + quote(mid, safe=""), format="raw")
                except httpx.HTTPStatusError as exc:
                    if not news or exc.response.status_code != 404:
                        if reply_only and mails:
                            break
                        raise
                    news.skipped.add(rid)
                    continue
                except (httpx.HTTPError, HTTPException):
                    if reply_only and mails:
                        break
                    raise
                try:
                    mail = gmail.parse_mail(base64.urlsafe_b64decode(message["raw"]), senders)
                    mail.received_at = datetime.fromtimestamp(int(message["internalDate"]) / 1000, UTC)
                except (ValueError, LookupError, OverflowError, TypeError, AttributeError, OSError):
                    if news:
                        news.skipped.add(rid)
                    continue
                # 메일 헤더의 Message-ID가 같아도 다른 계정의 선택과 섞지 않는다.
                mail.record_id = rid
                mail.reply_only = reply_only
                if message.get("threadId"):
                    mail.thread_key = record_id(store.owner, message["threadId"])
                # 등록 안 된 발신자의 변경 메일은 일정에 쓰지 않고 '발신자 미확인' 안내로만 쓴다(gmail_api.news)
                if mail.signed and (not news or mail.verified or not reply_only):
                    mails.append(mail)
                elif news:
                    news.skipped.add(rid)
            return sorted(mails, key=lambda m: m.received_at)
    except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError, OSError):
        raise HTTPException(503, "내 Gmail을 읽지 못했어요. 잠시 뒤 다시 시도해 주세요.") from None


_AI_READ: dict[str, bx.Reading | None] = {}  # ponytail: 프로세스 메모리(사용자 해시가 든 메일 ID별). 재시작하면 다시 읽음


def not_new_booking(mail: gmail.Mail) -> bool:
    """회신·취소·변경·지연 메일은 새 예약으로 읽지 않는다(변경은 일정 맞추기가 따로 본다).
    지연 공지를 예약으로 읽으면 같은 편이 여러 장이 되어 어느 예약의 소식인지 정하지 못한다."""
    if (re.match(r"^\s*(re|답장|회신)\s*:", mail.subject, re.IGNORECASE)
            or re.search(r"취소|결항|변경|정정|지연|cancel|reschedul|delay", mail.subject, re.IGNORECASE)):
        return True
    event, _ = gmail.to_event(mail, load_trip_state())  # 제목이 평범해도 본문이 항공편 시각 변경·결항이면 공지다
    return event is not None and event.type.startswith("flight_")


def reading(mail: gmail.Mail, ai=None) -> bx.Reading | None:
    """AI(ai)가 있으면 AI가 메일을 읽고 예약인지·무슨 예약인지 정한다. 값은 classify가 원문 인용과 맞춰 본 것만 남긴다.
    AI가 없거나(설정·하루 상한) 실패하면 규칙(read_booking)으로 읽는다."""
    if not_new_booking(mail):
        return None
    if ai is not None:
        if mail.record_id in _AI_READ:
            return _AI_READ[mail.record_id]
        try:
            got = ai(mail.model_copy(update={"text": gmail.new_text(mail.text)[:4000]}))  # 인용한 본문 줄만, 긴 광고 메일은 자름
        except Exception:  # 모델 오류는 규칙으로 대신한다
            log.warning("예약 메일 AI 읽기 실패: 규칙으로 읽음", exc_info=True)
            got = None
        if got is not None:
            _AI_READ[mail.record_id] = None if got.kind == "other" else got
            return _AI_READ[mail.record_id]
    return read_booking(mail)


def read_booking(mail: gmail.Mail) -> bx.Reading | None:
    """규칙으로 명시된 날짜와 시각만 추출한다(AI를 못 쓸 때의 예비)."""
    subject = mail.subject
    body = gmail.new_text(mail.text)
    if not_new_booking(mail):
        return None
    if not gmail._BOOKING.search(subject + "\n" + body):  # "예약이 확정되었습니다"·"e-티켓"도
        return None

    def field(pattern):
        match = re.search(pattern, body, re.IGNORECASE | re.MULTILINE)
        if match:
            value = match[1].strip()
            return bx.Value(value=value, quote=match[0].strip())
        return None

    flight = field(r"(?:편명|flight(?: no\.?)?)\s*[:：]?\s*((?:[A-Z]{2}|[A-Z]\d|\d[A-Z])\d{3,4})\b")
    if flight:
        kind, label = "flight", r"도착|arrival"
        location = field(r"(?:→|->)\s*([^\n()]{0,50}\([A-Z]{3}\))")
        title = flight
    elif re.search("렌터카|렌트카|car rental", subject + body, re.IGNORECASE):
        kind, label = "rental", r"인수|픽업|pick[- ]?up"
        location = field(r"(?:지점\s*주소|주소|지점|픽업 장소|location|address)\s*[:：]\s*([^\n]{1,80})")
        title = field(r"(?:업체|지점|회사)\s*[:：]\s*([^\n]{1,60})") or location
    elif re.search("체크인|체크인 마감|check.in|숙소|호텔", subject + body, re.IGNORECASE):
        kind, label = "hotel", r"체크인|check.in"
        location = field(r"(?:주소|address)\s*[:：]\s*([^\n]{1,80})")
        title = field(r"(?:호텔|숙소|hotel)\s*[:：]\s*([^\n]{1,60})") or field(r"^(.{2,40}?)\s*예약이\s*(?:확정|완료)")
    else:
        kind, label = "event", r"예약 일시|이용 일시|관람|공연|일시"
        location = field(r"(?:주소|장소|address)\s*[:：]\s*([^\n]{1,80})")
        title = field(r"(?:식당|매장|업체|공연|전시|장소)\s*[:：]\s*([^\n]{1,60})") or location
    when = rf"(?:{label})(?:\s*일시)?\s*[:：]?\s*"
    day = r"(?:\d{4}년\s*)?\d{1,2}월\s*\d{1,2}일|[A-Za-z]{3,9}\s+\d{1,2}(?:,?\s+\d{4})?"
    date = field(when + f"({day})")
    # 시각 한 개: "14:30"·"오후 2:30"·"오후 2시 30분"·"2:30 PM". 오전·오후 읽기는 bx.hhmm이 한다("8시"처럼 모르면 읽지 않는다)
    one = r"(?:(?:오전|오후|저녁|밤|낮|점심|새벽|아침)\s*)?\d{1,2}(?::\d{2}|시(?!간)(?:\s*(?:\d{1,2}\s*분|반))?)(?:\s*[ap]\.?m\b\.?)?|정오|자정"
    time = field(when + f"(?:{day})" + rf"\s+({one})")
    # 마감: 이름 붙은 줄, 아니면 "체크인 15:00~22:00"·"영업시간: 08:00~21:00"처럼 범위의 끝
    deadline = (field(rf"(?:체크인 마감|영업 종료|인수 마감)\s*[:：]\s*({one})")
                or field(when + f"(?:{day})" + rf"\s+(?:{one})\s*[~\-–]\s*({one})")
                or field(rf"(?:영업|운영)\s*시간\s*[:：]\s*(?:{one})\s*[~\-–]\s*({one})"))
    if deadline and not bx.hhmm(deadline.value):
        deadline = None
    if not date or not time or not bx.hhmm(time.value) or (kind == "hotel" and not deadline):
        return None
    return bx.Reading(kind=kind, title=title or bx.Value(value=subject[:60], quote=subject[:60]),
                      flight=flight, location=location, date=date, time=time, deadline=deadline)


def bookings(request: Request, store, period=None, ai=None):
    """ai: 메일 한 통 → Reading(없으면 규칙만). api가 하루 상한 안에서 만든다."""
    template = load_trip_state()
    mails, readings = [], {}
    for mail in inbox(request, store):
        try:
            if not (got := reading(mail, ai)):
                continue
            card = bx.classify(mail, got, template, period)
        except (ValueError, OverflowError):
            continue
        if card.at and (got.kind != "flight" or "flight" in card.values):
            mails.append(mail)
            readings[mail.record_id] = got
    if period is None:
        period = bx.flight_period(bx.cards_for(mails, readings, template))
    cards = bx.cards_for(mails, readings, template, period)
    known = {m.record_id for m in mails if m.verified}
    for card in cards:
        if card.id not in known and card.status != "excluded":
            card.status, card.reason = "check", "발신자 미확인 · 예약한 곳에서 확인해 주세요."
        elif period is None:
            card.status, card.reason = "check", "보낸 사람과 여행 날짜를 확인해 주세요."
    return [c.model_dump(mode="json") for c in cards], mails


def restored_booking(state):
    for item in state.items:
        if item.type != "flight" or item.status == "cancelled":
            continue
        saved = {key: getattr(item, key, None) for key in ("flight", "depart", "arrive", "departure_airport")}
        saved["location"] = getattr(item, "arrival_airport", None)
        if all(saved.values()):
            flight_monitor.track(saved)
            return saved
    return None


def missing_info(state) -> list[str]:
    """예약 시각과 별개로 이동 가능 여부를 판단하는 데 빠진 정보."""
    items = [i for i in state.items if i.status != "cancelled"]
    cars = [i for i in items if i.type == "rental"]
    flights = [i for i in items if i.type == "flight"]
    missing = []
    if any(getattr(i, "baggage_min_checked", None) is None or getattr(i, "baggage_min_none", None) is None
           or getattr(i, "baggage_assumed", False)
           for i in flights):
        missing.append("공항 수하물 소요 시간")
    if any(not getattr(i, "closes", None) and not getattr(i, "open_24h", False) for i in cars):
        missing.append("렌터카 영업 마감")
    if any(getattr(i, "duration_min", None) is None for i in cars):
        missing.append("차량 인수 소요 시간")
    if flights and any(not any(leg["to"] == car.id and leg.get("travel_min") is not None
                               for leg in state.legs) for car in cars):
        missing.append("공항에서 렌터카까지 이동 시간")
    return missing
