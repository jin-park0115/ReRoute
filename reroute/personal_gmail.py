"""로그인한 Google 계정의 여행 메일만 읽는다. 시연 수신함·캐시·모델과 공유하지 않는다."""
import base64
import hashlib
import re
from datetime import UTC, datetime
from time import monotonic
from urllib.parse import quote

import httpx
from fastapi import HTTPException, Request

from reroute import flight_monitor
from reroute.agent import booking_extract as bx
from reroute.pipeline import gmail
from reroute.tools.loader import load_trip_state

_BASE = "https://gmail.googleapis.com/gmail/v1/users/me/"
_BOOKING = "in:inbox smaller:5M newer_than:1y {예약 예매 확정 이티켓 e-ticket reservation booking confirmation itinerary}"
_NEWS = "in:inbox smaller:5M newer_than:30d {지연 결항 변경 취소 delayed cancelled canceled rescheduled}"
_RECONNECT = "로그인한 계정으로 Gmail 읽기를 다시 허용해 주세요."


def _get(client, path, **params):
    response = client.get(path, params=params)
    if response.status_code in (401, 403):
        raise HTTPException(403, _RECONNECT)
    response.raise_for_status()
    return response.json()


def inbox(request: Request, store, *, news=False) -> list[gmail.Mail]:
    """개인 토큰은 이 요청에만 사용한다. 메일을 찾기 전에 Supabase 계정과 실제 메일함을 대조한다."""
    token = request.headers.get("X-Gmail-Access", "")
    if not token or not token.isascii() or any(c.isspace() for c in token) or not store.google_email:
        raise HTTPException(403, _RECONNECT)
    try:
        with httpx.Client(base_url=_BASE, headers={"Authorization": f"Bearer {token}"},
                          timeout=5, follow_redirects=False) as client:
            address = _get(client, "profile")["emailAddress"]
            if not isinstance(address, str) or address.casefold() != store.google_email.casefold():
                raise HTTPException(403, _RECONNECT)
            result = _get(client, "messages", q=_NEWS if news else _BOOKING, maxResults=8 if news else 25)
            deadline = monotonic() + (12 if news else 42)
            senders = gmail.load_senders()
            mails = []
            for row in result.get("messages", []):
                if monotonic() >= deadline:
                    raise HTTPException(503, "Gmail 조회가 지연되고 있어요. 다시 시도해 주세요.")
                mid = row["id"]
                if not re.fullmatch(r"[a-zA-Z0-9_-]+", mid):
                    continue
                message = _get(client, "messages/" + quote(mid, safe=""), format="raw")
                try:
                    mail = gmail.parse_mail(base64.urlsafe_b64decode(message["raw"]), senders)
                    mail.received_at = datetime.fromtimestamp(int(message["internalDate"]) / 1000, UTC)
                except (ValueError, LookupError, OverflowError, TypeError, AttributeError, OSError):
                    continue
                # 메일 헤더의 Message-ID가 같아도 다른 계정의 선택과 섞지 않는다.
                mail.record_id = "mail-" + hashlib.sha256(f"{store.owner}:{mid}".encode()).hexdigest()[:24]
                if mail.signed and (not news or mail.verified):
                    mails.append(mail)
            return sorted(mails, key=lambda m: m.received_at)
    except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError, OSError):
        raise HTTPException(503, "내 Gmail을 읽지 못했어요. 잠시 뒤 다시 시도해 주세요.") from None


def read_booking(mail: gmail.Mail) -> bx.Reading | None:
    """명시된 날짜와 시각만 추출한다. 본문이나 첨부 파일을 외부 모델로 보내지 않는다."""
    subject = mail.subject
    body = gmail.new_text(mail.text)
    if re.match(r"^\s*(re|답장|회신)\s*:", subject, re.IGNORECASE):
        return None
    if not re.search(r"예약\s*(확정|완료)|예매\s*완료|e-?ticket|이티켓|(?:reservation|booking)\s+confirm", subject + "\n" + body, re.IGNORECASE):
        return None
    if re.search(r"취소|결항|변경|cancel|reschedul", subject, re.IGNORECASE):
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
        location = field(r"(?:지점|픽업 장소|location)\s*[:：]\s*([^\n]{1,70})")
        title = location
    elif re.search("체크인|체크인 마감|check.in|숙소|호텔", subject + body, re.IGNORECASE):
        kind, label = "hotel", r"체크인|check.in"
        location = field(r"(?:주소|address)\s*[:：]\s*([^\n]{1,80})")
        title = field(r"(?:호텔|숙소|hotel)\s*[:：]\s*([^\n]{1,60})")
    else:
        kind, label = "event", r"예약 일시|이용 일시|관람|공연|일시"
        location = field(r"장소\s*[:：]\s*([^\n]{1,70})")
        title = location
    when = rf"(?:{label})(?:\s*일시)?\s*[:：]?\s*"
    day = r"(?:\d{4}년\s*)?\d{1,2}월\s*\d{1,2}일|[A-Za-z]{3,9}\s+\d{1,2}(?:,?\s+\d{4})?"
    date = field(when + f"({day})")
    time = field(when + f"(?:{day})" + r"\s+(\d{1,2}:\d{2})\b(?!\s*[ap]m)")
    deadline = field(r"(?:체크인 마감|영업 종료|인수 마감)\s*[:：]\s*(\d{1,2}:\d{2})")
    if not date or not time or (kind == "hotel" and not deadline):
        return None
    return bx.Reading(kind=kind, title=title or bx.Value(value=subject[:60], quote=subject[:60]),
                      flight=flight, location=location, date=date, time=time, deadline=deadline)


def bookings(request: Request, store, period=None):
    template = load_trip_state()
    mails, readings = [], {}
    for mail in inbox(request, store):
        try:
            if not (reading := read_booking(mail)):
                continue
            card = bx.classify(mail, reading, template, period)
        except (ValueError, OverflowError):
            continue
        if card.at and (reading.kind != "flight" or "flight" in card.values):
            mails.append(mail)
            readings[mail.record_id] = reading
    if period is None:
        period = bx.flight_period(bx.cards_for(mails, readings, template))
    cards = bx.cards_for(mails, readings, template, period)
    known = {m.record_id for m in mails if m.verified}
    for card in cards:
        if period is None or (card.id not in known and card.status != "excluded"):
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
