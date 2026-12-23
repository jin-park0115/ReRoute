"""메일 받기 (#112): 예제 .eml 파일(기본) 또는 지메일(읽기 전용)의 메일 → 기존 Event. 그다음은 기존 관문 그대로.

python -m reroute.pipeline.gmail            # sample-data/emails/ 예제 메일
python -m reroute.pipeline.gmail --gmail    # 시연 전용 지메일 계정 (GMAIL_CREDENTIALS_FILE 필요)

메일 종류는 코드 규칙으로 가른다: 항공편 시각 변경 → flight_arrival_changed, 등록 업체의 회신 → vendor_reply.
예약 확정 메일은 #113(예약 카드)이 읽으므로 이벤트로 만들지 않고, 여행과 무관한 메일도 버린다.
기록에는 원문 전체·메일 주소를 남기지 않는다: body는 판단에 쓴 문장만, sender는 등록된 이름만.
"""

import argparse
import base64
import hashlib
import html
import json
import os
import re
from datetime import UTC, date, datetime, timedelta
from email import message_from_bytes, policy
from email.utils import parseaddr, parsedate_to_datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from pydantic import BaseModel, Field

from reroute.tools import clock
from reroute.tools.loader import DATA, ROOT, load_trip_state
from reroute.tools.timeutil import local_time
from reroute.types import Event, TripState

EMAILS = DATA / "emails"
TOKEN = ROOT / "runs" / "gmail" / "token.json"  # runs/는 git에 안 올라간다
SCOPES = ["https://www.googleapis.com/auth/gmail.readonly"]
BODY_MAX = 300

_TIME = r"(\d{1,2}:\d{2})"
# 편명: 항공사 코드 두 글자(영문 하나 이상) + 숫자 3~4자리. 숫자만 있는 예약번호는 아니다
_FLIGHT_NO = r"(?<![A-Z0-9])((?:[A-Z]{2}|[A-Z]\d|\d[A-Z])\d{3,4})(?!\d)"
_FLIGHT_CHANGE = [  # 편명, 변경 전, 변경 후
    re.compile(rf"{_FLIGHT_NO}편.*?{_TIME}\s*에서\s*{_TIME}\s*(?:으로|로)\s*(?:변경|정정)"),
    re.compile(rf"[Ff]light\s+{_FLIGHT_NO}.*?from\s+{_TIME}\s+to\s+{_TIME}"),
]
_FLIGHT_NAMED = re.compile(rf"{_FLIGHT_NO}\s*편|[Ff]light\s+{_FLIGHT_NO}")
# 줄이 나뉜 표: "변경 전 18:00" / "변경 후 20:30" (기존 표기 포함). 줄에 출발·도착이 같이 있으면 도착 시각
_TABLE_BEFORE = re.compile(r"(?:변경\s*전|기존)")
_TABLE_AFTER = re.compile(r"(?:변경\s*후|변경된?\s*시각)")
_CANCEL = [  # 편명. 이미 일어난 결항만("결항 시"·"결항 없이"는 아님). 시각 계산 없이 보류(사람 확인)
    re.compile(rf"{_FLIGHT_NO}\s*편.*?(?:결항\s*(?:되었|됐|되어|이\s*확정|확정|처리)|운항\s*(?:이\s*)?취소\s*(?:되었|됐|되어))"),
    re.compile(rf"[Ff]light\s+{_FLIGHT_NO}.*?\b(?:has\s+been|was|is)\s+cancell?ed\b", re.IGNORECASE),
]
# 예약 확정 메일. 시연 수신함(to_event)과 로그인 사용자 메일함(personal_gmail)이 같이 쓴다
_BOOKING = re.compile(r"예약\s*(?:이\s*)?(?:확정|완료)|예매\s*(?:가\s*)?완료|e-?(?:티켓|ticket)|이티켓|(?:reservation|booking)\s+confirm",
                      re.IGNORECASE)
_MONTHS = {m: i for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun",
                                       "jul", "aug", "sep", "oct", "nov", "dec"], 1)}


class Mail(BaseModel):
    """읽은 메일. 발신 주소는 확인에만 쓰고 담지 않는다."""
    record_id: str
    sender: str  # 확인된 발신자의 등록 이름, 아니면 "미확인 발신자"
    verified: bool
    signed: bool = False  # 수신 서버가 From 도메인을 인증함: DMARC 통과, 없으면 같은 도메인의 DKIM(등록 발신자가 아니어도). 항공사·숙소 실제 예약 메일 판별용
    item: str | None = None  # 등록 업체면 담당 예약 항목
    subject: str
    text: str
    received_at: datetime
    sender_key: str = Field(default="", exclude=True)
    thread_key: str = Field(default="", exclude=True)
    reply_only: bool = Field(default=False, exclude=True)
    notice: Any = Field(default=None, exclude=True)  # 규칙이 못 읽어 모델이 읽은 결과(`mail_read.Reader`의 반환값). 개인 Gmail만
    booking: Any = Field(default=None, exclude=True)  # 모델이 읽은 예약 변경 소식(agent.booking_news)


def load_senders() -> dict[str, dict]:
    senders = json.loads((EMAILS / "senders.json").read_text(encoding="utf-8"))["senders"]
    if local := os.environ.get("GMAIL_SENDERS_FILE"):  # 시연 계정용 실제 주소는 로컬 파일에만
        senders |= json.loads((ROOT / local).read_text(encoding="utf-8"))["senders"]  # .env의 상대 경로는 저장소 기준
    return {addr.lower(): info for addr, info in senders.items()}


def _authenticated(results: str, domain: str) -> bool:
    """수신 서버의 인증 결과가 From 도메인을 보증하는지. DMARC 결과가 있으면 통과해야 하고,
    없으면(none 포함) From과 같은 도메인의 DKIM 서명만 인정한다. 다른 도메인의 dkim=pass는 사칭 메일에도 붙는다."""
    # 보낸 사람이 정하는 글자(봉투 주소 등)에 'dmarc=pass'를 넣을 수 있어 따옴표·주석을 지우고 각 항목의 맨 앞만 본다
    results = re.sub(r'"(?:\\.|[^"\\])*"', "", results)
    while (bare := re.sub(r"\([^()]*\)", " ", results)) != results:
        results = bare
    checks = [(m[1].lower(), m[2].lower(), part) for part in results.split(";")
              if (m := re.match(r"\s*(dmarc|dkim)\s*=\s*(\w+)", part, re.IGNORECASE))]
    dmarc = [result for method, result, _ in checks if method == "dmarc" and result != "none"]
    if dmarc:
        return all(result == "pass" for result in dmarc)
    for method, result, part in checks:
        # Gmail은 header.d 없이 header.i=@도메인만 남기기도 한다
        signer = (re.search(r"\sheader\.d\s*=\s*([\w.-]+)", part, re.IGNORECASE)
                  or re.search(r"\sheader\.i\s*=\s*[^\s@]*@([\w.-]+)", part, re.IGNORECASE))
        if method == "dkim" and result == "pass" and domain and signer and signer[1].lower() == domain:
            return True
    return False


def parse_mail(raw: bytes, senders: dict[str, dict]) -> Mail:
    msg = message_from_bytes(raw, policy=policy.default)
    addr = parseaddr(str(msg["From"] or ""))[1].lower()
    info = senders.get(addr)
    # 표시 이름·From은 누구나 쓸 수 있다: 등록 주소이면서 수신 서버가 From 도메인을 인증한 메일만 확인됨.
    # 받은 서버가 맨 위에 붙인 결과만 본다(아래쪽 헤더는 보낸 쪽이 넣었을 수 있다)
    signed = _authenticated(str(msg.get("Authentication-Results", "")), addr.rpartition("@")[2])
    subject = str(msg["Subject"] or "")
    item = info.get("item") if info else None
    if info and signed:
        # 시연 계정 하나가 두 역할을 맡을 때 등록된 제목만 업체 회신으로 분리한다.
        item = info.get("subject_items", {}).get(subject.strip(), item)
    return Mail(
        record_id="mail-" + hashlib.sha256(str(msg["Message-ID"] or raw[:500]).encode()).hexdigest()[:12],
        sender=info["label"] if info and signed else "미확인 발신자",  # 사칭 메일에 업체 이름을 붙이지 않는다
        verified=bool(info) and signed,
        sender_key=hashlib.sha256(addr.encode()).hexdigest() if info and signed else "",
        signed=signed,
        item=item,
        subject=subject,
        text=_text(msg),
        received_at=parsedate_to_datetime(str(msg["Date"])),
    )


def _text(msg) -> str:
    part = msg.get_body(preferencelist=("plain", "html"))
    if part is None:
        return ""
    body = part.get_content()
    if part.get_content_type() == "text/html":
        body = _html_text(body)
    return "\n".join(line.strip() for line in body.splitlines() if line.strip())


def to_event(mail: Mail, state: TripState, *, read=None) -> tuple[Event | None, str]:
    """이벤트(관문으로 보낼 것) 또는 None과 사유.

    read: 규칙이 못 읽은 확인된 발신자 메일을 모델로 읽는 함수(`mail_read.Reader`, #157). 없으면 규칙만."""
    mail = mail.model_copy(update={"text": new_text(mail.text)})  # 모델 읽기·예약 판별도 새 본문만 (#265)
    tz = ZoneInfo(state.tz)
    received = mail.received_at.astimezone(tz)
    base = {
        "event_id": "EVT-" + mail.record_id.upper(), "source": "email", "source_record_id": mail.record_id,
        "sender": mail.sender, "sender_verified": mail.verified, "tz": state.tz,
        "occurred_at": received.isoformat(), "trip_id": state.trip_id,
    }
    text = _24h(mail.text)
    whole = _24h(mail.subject) + "\n" + text

    def changed(flight: str, before: str, after: str, line: str, body: str) -> tuple[Event, str]:
        # 날짜: 그 줄 → 같은 편명·같은 원래 도착 시각의 등록 항공편 → 메일 전체 → 받은 날
        # (메일 꼬리의 "…기준 정보" 날짜보다 등록 항공편이 먼저)
        day = _date(line, received) or _flight_day(state, flight, before, received) or _date(whole, received) or received.date()
        start = local_time(day, before.zfill(5), state.tz)
        end = local_time(day, after.zfill(5), state.tz)
        if start - end > timedelta(hours=12):  # 이전 지연이 줄어든 정정과 자정 통과를 구별
            end = local_time(day + timedelta(days=1), after.zfill(5), state.tz)
        known = _arrivals(state, flight, day)
        if known and start not in known:  # 같은 날 같은 편인데 원래 시각이 도착 시각이 아님: 출발 변경일 수 있다
            # 도착 공지면 앞 공지가 아직 안 온 것일 수 있다: 시각을 남겨 뒤에 이어 본다 (#351)
            times = ({"before": start.isoformat(), "after": end.isoformat()}
                     if re.search(r"도착|arriv", body, re.IGNORECASE) else {})
            return Event.model_validate({**base, "type": "flight_change_unclear", "flight": flight,
                                         "body": body[:BODY_MAX], **times}), "출발 변경일 수 있음(보류)"
        return Event.model_validate({**base, "type": "flight_arrival_changed", "flight": flight,
                                     "before": start.isoformat(), "after": end.isoformat(),
                                     "body": body[:BODY_MAX]}), "항공편 시각 변경"

    lines = [line.lstrip("> ").strip() for line in text.splitlines()]
    for line in lines:
        for pattern in _FLIGHT_CHANGE:
            if m := pattern.search(line):
                return changed(*m.groups(), line, line)
    flight = _FLIGHT_NAMED.search(whole) or re.search(_FLIGHT_NO, whole)
    before, after = _row_time(_TABLE_BEFORE, lines), _row_time(_TABLE_AFTER, lines)
    if flight and before and after:
        body = " / ".join(x for x in lines if _TABLE_BEFORE.search(x) or _TABLE_AFTER.search(x))
        return changed(next(g for g in flight.groups() if g), before, after, "", body)
    # 예약 메일의 "결항 시 환불" 안내는 결항이 아니다. 회신 제목(Re: 예약 확정)은 예전 메일의 제목이라 보지 않는다
    if (_BOOKING.search(mail.subject) and not _REPLY_SUBJECT.match(mail.subject)) or _BOOKING.search(mail.text):
        return None, "예약 메일(#113 예약 카드에서 읽음)"
    for line in lines:
        for pattern in _CANCEL:
            if m := pattern.search(line):
                return Event.model_validate({**base, "type": "flight_cancelled", "flight": m[1],
                                             "body": line[:BODY_MAX]}), "항공편 결항(보류)"
    if mail.item:
        return Event.model_validate({**base, "type": "vendor_reply", "item": mail.item, "body": reply_text(mail.text)}), "업체 회신"
    if mail.notice:
        return _from_reading(mail.notice, base, changed)
    if read and mail.verified:
        return _from_reading(read(mail), base, changed)
    return None, "여행 소식 아님"


def _clock(value) -> str | None:
    """모델이 옮긴 시각 글자('오후 8:30', '20:30')를 코드가 HH:MM으로."""
    m = re.search(_TIME, _24h(value.value)) if value else None
    return m[1].zfill(5) if m else None


def _from_reading(got, base: dict, changed) -> tuple[Event | None, str]:
    """모델이 읽고 코드가 원문과 맞춰 본 값 → 규칙과 같은 이벤트. 값이 모자라면 보류(사람 확인)."""
    def hold(kind: str, why: str, flight: str | None = None, body: str = "") -> tuple[Event, str]:
        return Event.model_validate({**base, "type": kind, "flight": flight, "body": body[:BODY_MAX]}), why

    if got is None:
        return hold("flight_mail_unread", "항공사 메일 읽기 실패(보류)")
    notice, v = got
    found = re.search(_FLIGHT_NO, re.sub(r"[\s-]", "", v["flight"].value)) if "flight" in v else None  # "KE 1207"도 KE1207
    flight = found[1] if found else None
    quotes = " / ".join(dict.fromkeys(x.quote for x in v.values()))
    if notice.kind == "time_change":
        before, after = _clock(v.get("before")), _clock(v.get("after"))
        if not (flight and before and after):
            return hold("flight_mail_unread", "시각 변경 값 확인 필요(보류)", flight, quotes)
        # 관문·녹화 조회가 읽는 형식으로 적고, 근거가 된 원문 줄을 붙인다
        body = f"{flight}편 도착 시각 {before}에서 {after}로 변경 (메일: {quotes})"
        return changed(flight, before, after, v["date"].value if "date" in v else "", body)
    if notice.kind == "cancelled" and flight:
        return hold("flight_cancelled", "항공편 결항(보류)", flight, quotes)
    if notice.kind in ("rebooked", "booking_cancelled"):
        return hold("flight_rebooked" if notice.kind == "rebooked" else "booking_cancelled",
                    "항공편 변경(보류)" if notice.kind == "rebooked" else "예약 취소(보류)", flight, quotes)
    if notice.kind == "booking":
        return None, "예약 메일(#113 예약 카드에서 읽음)"
    return None, "여행 소식 아님"


def flight_booking(mail: Mail, tz: str, *, read=None) -> dict | None:
    """예약 메일에서 홈에 필요한 항공편 정보만 읽는다. 시연 양식은 규칙, 그 밖은 read(모델, #157)."""
    if not mail.verified or mail.item:
        return None
    if _BOOKING.search(mail.subject + "\n" + mail.text) and (found := _booking_rule(mail, tz)):
        return found
    got = read(mail) if read else None
    if not got or got[0].kind != "booking":
        return None
    v = got[1]
    codes = [re.search(r"\b([A-Z]{3})\b", v[k].value) if k in v else None for k in ("origin", "destination")]
    found = re.search(_FLIGHT_NO, v["flight"].value) if "flight" in v else None
    depart, arrive = _clock(v.get("depart")), _clock(v.get("arrive"))
    day = _date(v["date"].value, mail.received_at) if "date" in v else None
    if not (found and all(codes) and depart and arrive and day):
        return None
    start, end = local_time(day, depart, tz), local_time(day, arrive, tz)
    if start >= end:
        return None
    return {"flight": found[1], "departure_airport": codes[0][1], "location": codes[1][1],
            "depart": start.isoformat(), "arrive": end.isoformat()}


def _booking_rule(mail: Mail, tz: str) -> dict | None:
    text = _24h(reply_text(mail.text))
    route = re.search(r"편명:\s*([A-Z0-9]{2}\d{3,4})\s+[^()]+\(([A-Z]{3})\)\s*→\s*[^()]+\(([A-Z]{3})\)", text)
    if not route:
        return None
    times = {}
    for label in ("출발", "도착"):
        match = re.search(rf"{label}:\s*(\d{{4}}년\s*\d{{1,2}}월\s*\d{{1,2}}일)\s+(\d{{2}}:\d{{2}})", text)
        if not match:
            return None
        times[label] = local_time(_date(match[1], mail.received_at), match[2], tz)
    if times["출발"] >= times["도착"]:
        return None
    return {"flight": route[1], "departure_airport": route[2], "location": route[3],
            "depart": times["출발"].isoformat(), "arrive": times["도착"].isoformat()}


def _24h(text: str) -> str:
    """'오후 6:00'·'6:00 PM'·'오후 6시'를 '18:00'으로. 시각은 코드가 해석한다."""
    return clock.hhmm(text)


def _row_time(label: re.Pattern, lines: list[str]) -> str | None:
    """표의 한 줄에서 시각. 출발·도착이 같이 있으면 도착 시각."""
    for line in lines:
        if m := label.search(line):
            rest = line[m.end():]
            if t := re.search(rf"도착[^\d\n]{{0,6}}{_TIME}", rest) or re.search(_TIME, rest):
                return t[1]
    return None


def _arrivals(state: TripState, flight: str, day) -> set[datetime]:
    """그날 같은 편의 알려진 도착 시각: 예약 시각과 이미 받은 변경 시각(연속 공지는 직전 변경 시각에서 출발)."""
    tz = ZoneInfo(state.tz)
    times = {datetime.fromisoformat(str(i.arrive)) for i in state.items
             if i.type == "flight" and i.flight == flight and getattr(i, "arrive", None)}
    times |= {datetime.fromisoformat(r["key"]["after"]) for r in state.notified
              if r.get("key") and r["key"].get("flight") == flight}
    return {t for t in times if t.astimezone(tz).date() == day}


def _flight_day(state: TripState, flight: str, before: str, received: datetime):
    """날짜 없는 공지: 같은 편명이고 원래 도착 시각이 같은 등록 항공편의 날짜(출발 시각 변경과 헷갈리지 않게).
    운항일 이틀 전부터 당일까지 받은 메일만. 운항일이 지난 뒤의 공지는 같은 편명의 다른 날 항공편일 수 있다."""
    tz = ZoneInfo(state.tz)
    for item in state.items:
        arrive = getattr(item, "arrive", None)
        if item.type == "flight" and item.flight == flight and arrive:
            local = datetime.fromisoformat(str(arrive)).astimezone(tz) if isinstance(arrive, str) else arrive.astimezone(tz)
            if local.strftime("%H:%M") == before.zfill(5) and 0 <= (local.date() - received.date()).days <= 2:
                return local.date()
    return None


_KO_DATE = r"(?:(\d{4})년\s*)?(\d{1,2})월\s*(\d{1,2})일"
_EN_DATE = r"\b([A-Z][a-z]{2})[a-z]*\.?\s+(\d{1,2})(?:,?\s+(\d{4}))?\b"


def cancellation_day(mail: Mail, flight: str, tz: str) -> date | None:
    """결항 대상 편명과 함께 적힌 날짜 또는 운항일만 쓴다. 수신일·메일 꼬리로 추정하지 않는다."""
    days = set()
    received = mail.received_at.astimezone(ZoneInfo(tz))
    for line in [mail.subject, *new_text(mail.text).splitlines()]:  # 인용은 뺀 새 본문만 (#265)
        if line.strip().startswith("--"):
            break
        numbers = set(re.findall(_FLIGHT_NO, line))
        if numbers - {flight}:
            return None
        labeled = re.search(r"운항일|탑승일|출발일|flight date", line, re.IGNORECASE)
        if not labeled and (flight not in numbers or re.search(r"발송|접수|기준|환불|기한|까지|예약일", line)):
            continue
        for match in re.finditer(rf"{_KO_DATE}|{_EN_DATE}|\d{{4}}-\d{{2}}-\d{{2}}", line):
            raw = match[0]
            try:
                day = date.fromisoformat(raw) if "-" in raw else _date(raw, received)
            except (ValueError, OverflowError):
                return None
            if day:
                days.add(day)
    return next(iter(days)) if len(days) == 1 else None


def _date(line: str, received: datetime):
    """메일 속 날짜. 연도가 있으면 그대로, 없으면 받은 날 기준 다가올 날짜(일주일 넘게 지난 날이면 다음 해)."""
    if m := re.search(_KO_DATE, line):
        year, month, day = m[1], int(m[2]), int(m[3])
    elif (m := re.search(_EN_DATE, line)) and m[1].lower() in _MONTHS:
        year, month, day = m[3], _MONTHS[m[1].lower()], int(m[2])
    else:
        return None
    if year:
        return date(int(year), month, day)
    found = date(received.year, month, day)
    return found.replace(year=received.year + 1) if found < received.date() - timedelta(days=7) else found


_REPLY_SUBJECT = re.compile(r"\s*(?:re|답장|회신)\s*:", re.IGNORECASE)
_REPLY_HEAD = re.compile(r"(?:작성|wrote):$")  # 이 줄 아래 > 인용이 예전 메일
_ORIGINAL_HEAD = re.compile(r"^-+\s*(?:original message|원본 메일)", re.IGNORECASE)  # 아래는 인용 표시 없는 예전 메일
_FORWARD_HEAD = re.compile(r"^-+\s*(?:forwarded message|전달된 메일)", re.IGNORECASE)
_MAIL_HEADER = re.compile(r"(?:from|to|cc|date|subject|보낸\s*사람|받는\s*사람|날짜|제목)\s*:", re.IGNORECASE)
_QUOTES = re.compile(r"(?:>\s?)*")


def _html_text(body: str) -> str:
    """HTML → 줄. 태그를 지우면 인용 경계가 사라지므로 <blockquote> 안의 줄은 깊이만큼 > 를 붙인다 (#265)."""
    out, depth = [], 0
    for tag, text in re.findall(r"(<[^>]*>)|([^<]+)", body):
        if tag:
            if re.match(r"</?\s*blockquote\b", tag, re.IGNORECASE):
                depth = max(depth + (-1 if tag[1] == "/" else 1), 0)
            out.append("\n")
        else:
            out.append("\n".join("> " * depth + line if line.strip() else line
                                 for line in html.unescape(text).splitlines()))
    return "".join(out)


def _depth(line: str) -> int:
    return _QUOTES.match(line)[0].count(">")


def new_text(text: str) -> str:
    """이번 메일에 새로 쓴 본문 (#265). 회신의 > 인용·'…작성:' 줄은 건너뛰고(인용 뒤에 새로 쓴 글은 남김),
    'Original Message' 아래는 예전 메일이라 뺀다. 전달 메일은 전달한 메일이 곧 소식이라 남기되,
    전달 본문 전체에 붙은 인용 단계만 벗기고 그 안의 예전 인용은 다시 뺀다(발신자 확인은 관문이 한다)."""
    lines = text.splitlines()
    for i, line in enumerate(lines):
        if _FORWARD_HEAD.match(line):
            sent = lines[i + 1:]
            body = [x for x in sent if x.strip(" >") and not _MAIL_HEADER.match(x.lstrip("> "))]
            base = min(map(_depth, body), default=0)
            sent = [re.sub(rf"^(?:>\s?){{{base}}}", "", x) for x in sent]
            return "\n".join(x for x in (new_text("\n".join(lines[:i])), new_text("\n".join(sent))) if x)
    kept, old = [], False
    for line in lines:
        if _ORIGINAL_HEAD.match(line):
            break
        if _REPLY_HEAD.search(line):  # '…작성:' 다음 줄부터는 예전 메일. 기호 없이 이어져도 새 글이 아니다
            old = True
        elif line.startswith(">"):  # 인용 기호가 끝난 뒤에 쓴 줄은 새 글이다(아래에 답장)
            old = False
        elif not old:
            kept.append(line)
    return "\n".join(kept)


def reply_text(text: str) -> str:
    """회신 본문만: 서명(--)·인용(>)·원래 메일 머리 앞까지."""
    kept = []
    for line in text.splitlines():
        if line.startswith((">", "--")) or re.search(r"(작성|wrote):$", line):
            break
        kept.append(line)
    return " ".join(kept)[:BODY_MAX]


def events_from(mails: list[Mail], state: TripState) -> tuple[list[Event], list[tuple[str, str]]]:
    """받은 순서대로 이벤트와 (메일 ID, 버린 사유). 같은 메일을 두 번 읽어도 한 번만."""
    events, skipped, seen = [], [], set()
    for mail in sorted(mails, key=lambda m: m.received_at):
        if mail.record_id in seen:
            skipped.append((mail.record_id, "같은 메일 다시 읽음"))
            continue
        seen.add(mail.record_id)
        event, reason = to_event(mail, state)
        if event:
            events.append(event)
        else:
            skipped.append((mail.record_id, reason))
    return events, skipped


def read_folder(folder: Path = EMAILS) -> list[Mail]:
    senders = load_senders()
    return [parse_mail(path.read_bytes(), senders) for path in sorted(folder.glob("*.eml"))]


def gmail_service(*, interactive: bool = False):
    """시연 전용 계정의 메일함을 읽기 전용 권한으로. 처음 한 번 브라우저 로그인, 토큰은 runs/gmail/에만."""
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from google_auth_oauthlib.flow import InstalledAppFlow
    from googleapiclient.discovery import build

    token = TOKEN if interactive else ROOT / (os.getenv("GMAIL_TOKEN_FILE") or TOKEN)
    creds = Credentials.from_authorized_user_file(token, SCOPES) if token.exists() else None
    if creds and creds.expired and creds.refresh_token:
        creds.refresh(Request())
    if not creds or not creds.valid:
        if not interactive:
            raise RuntimeError("Gmail 인증 필요")
        secret = os.environ.get("GMAIL_CREDENTIALS_FILE")
        if not secret:
            raise SystemExit("GMAIL_CREDENTIALS_FILE(.env)에 OAuth 클라이언트 파일 경로가 필요합니다")
        creds = InstalledAppFlow.from_client_secrets_file(str(ROOT / secret), SCOPES).run_local_server(port=0)
    if interactive:
        TOKEN.parent.mkdir(parents=True, exist_ok=True)
        TOKEN.write_text(creds.to_json(), encoding="utf-8")
    return build("gmail", "v1", credentials=creds, cache_discovery=False).users()


def read_message(box, message_id: str, senders: dict, *, interactive: bool = False) -> Mail:
    message = box.get(userId="me", id=message_id, format="raw").execute()
    mail = parse_mail(base64.urlsafe_b64decode(message["raw"]), senders)
    if not interactive:
        mail.received_at = datetime.fromtimestamp(int(message["internalDate"]) / 1000, UTC)
    return mail


def read_gmail(query: str = "newer_than:7d", limit: int = 20, *, interactive: bool = True,
               seen: set[str] | None = None) -> list[Mail]:
    """검색 결과에서 아직 읽지 않은 메시지를 가져온다."""
    box = gmail_service(interactive=interactive).messages()
    senders = load_senders()
    ids = box.list(userId="me", q=query, maxResults=limit).execute().get("messages", [])
    mails = []
    for m in ids:
        if seen is not None and m["id"] in seen:
            continue
        try:
            mail = read_message(box, m["id"], senders, interactive=interactive)
            mails.append(mail)
        except (ValueError, TypeError, LookupError, AttributeError, OverflowError):
            if interactive:
                raise
    if seen is not None:
        seen.clear()
        seen.update(m["id"] for m in ids)
    return mails


def main(argv: list[str] | None = None) -> int:
    """메일을 이벤트로 바꾸고 관문(#16~#18)까지만 돌려 본다. AI는 부르지 않는다."""
    from dotenv import load_dotenv

    from reroute.gates.prefilter import gate_in

    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--gmail", action="store_true", help="예제 파일 대신 지메일(읽기 전용)")
    p.add_argument("--query", default="newer_than:7d", help="지메일 검색어")
    args = p.parse_args(argv)
    load_dotenv(ROOT / ".env")
    state = load_trip_state()
    mails = read_gmail(args.query) if args.gmail else read_folder()
    events, skipped = events_from(mails, state)
    for event in events:
        gate = gate_in(event, state)
        result = "에이전트로" if gate["pass"] else f"{gate['decision']} · {gate['reason']}"
        print(f"{event.source_record_id}\t{event.type}\t{result}")
    for record_id, reason in skipped:
        print(f"{record_id}\t-\t{reason}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
