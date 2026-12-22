"""선택한 예약과 같은 업체 회신만 해석한다. 원문과 실제 예약번호는 여행에 남기지 않는다."""

import hashlib
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from pydantic import AwareDatetime, BaseModel, Field

from reroute.pipeline import booking_sync, gmail
from reroute.tools import schedule
from reroute.tools.timeutil import parse_aware

_SUBJECT_REF = re.compile(r"[\[(]([A-Z0-9]{2,}-[A-Z0-9-]{2,})[\])]", re.IGNORECASE)
_REPLY = re.compile(r"답변|회신|입실\s*안내|변경\s*(?:확인|안내)|^\s*(?:re|답장)\s*:", re.IGNORECASE)
_TOPIC = re.compile(r"인수|픽업|렌[터트]카|체크인|입실|숙소|저녁|식당|마지막\s*주문|예약\s*시간")
_DAY = re.compile(r"(?<!\d)(?:(\d{4})\s*[년./-]\s*)?(\d{1,2})\s*(?:월\s*|[./-])(\d{1,2})일?(?!\d)|다음\s*날|익일|내일")
_CLOCK = re.compile(r"(?<!\d)([01]?\d|2[0-3]):([0-5]\d)(?!\d)")
_CUTOFF = re.compile(r"마감|마지막\s*주문|라스트\s*오더|영업\s*종료")
_NO = re.compile(r"불가|어렵|어려|안\s*(?:돼|됩|되)|할\s*수\s*없|가능하지\s*않")
_DONE = re.compile(r"(?:변경|조정|연장|확정)\s*(?:했|됐|되었|해\s*드렸|완료)")
_OFFER = re.compile(r"가능|할\s*수\s*있|제안|권해|권장|추천|괜찮")
_ADVICE = re.compile(r"수하물|이동|문의|연락|권장|권해|입실|도착|확인해")


class Link(BaseModel, extra="forbid"):
    received: AwareDatetime
    ref: str = Field(pattern=r"^(?:[a-f0-9]{64})?$")
    thread: str = Field(pattern=r"^(?:[a-f0-9]{64})?$")


def _key(item_id, mail, value):
    if not value or not mail.sender_key:
        return ""
    return hashlib.sha256(f"{item_id}:{mail.sender_key}:{value}".encode()).hexdigest()


def _refs(subject, body):
    return {code.upper() for code in _SUBJECT_REF.findall(subject) + booking_sync._REF.findall(subject + "\n" + body)}


def _body(mail):
    # 모의 수신 시각·인용·서명은 제안 시각이 아니다.
    lines = []
    for line in mail.text.splitlines():
        if line.lstrip().startswith(("--", ">")) or gmail._REPLY_HEAD.search(line.rstrip()):
            break
        lines.append(line)
    text = "\n".join(lines)[:4000]
    return gmail._24h(re.sub(r"^\s*\[ReRoute 모의 상황[^\]]*\]", "", text)).strip()


def links(state, selected, mails):
    """build_trip이 선택한 순서대로 만든 개인 예약에만 연결한다."""
    originals = {m.record_id: m for m in mails if m.verified and m.signed and m.sender_key}
    result = {}
    for source, item in zip(selected, state.items, strict=True):
        mail = originals.get(source)
        if not mail or item.type not in ("appointment", "hotel", "rental"):
            continue
        refs = _refs(mail.subject, _body(mail))
        if len(refs) > 1 or not (refs or mail.thread_key):
            continue
        result[item.id] = Link(received=mail.received_at, ref=_key(item.id, mail, next(iter(refs), "")),
                               thread=_key(item.id, mail, mail.thread_key))
    return result


@dataclass(frozen=True)
class Reply:
    received: datetime
    times: tuple[datetime, ...]


def _day(match, base, received):
    if match[0] == "내일":
        return received.date() + timedelta(days=1)
    if not match[2]:
        return base.date() + timedelta(days=1)
    year = int(match[1] or (base.year + (base.month == 12 and int(match[2]) == 1)))
    return base.date().replace(year=year, month=int(match[2]), day=int(match[3]))


def _read(text, base, received):
    """거절과 대안을 한 통에 줄 수 있어 시각별로 분리한다. 날짜가 모호하면 제안하지 않는다."""
    day = base.date()
    valid = {day, day + timedelta(days=1)}
    if any(_day(m, base, received) not in valid for m in _DAY.finditer(text)):
        return {}
    rows = {}
    for line in re.split(r"[.!?。]\s+|[;\n]", text):
        if not _CLOCK.search(line):
            for match in _DAY.finditer(line):
                day = _day(match, base, received)
            continue
        marks = list(_CLOCK.finditer(line))
        cursor = 0
        for n, mark in enumerate(marks):
            prefix = line[cursor:mark.start()]
            for match in _DAY.finditer(prefix):
                day = _day(match, base, received)
            cursor = mark.end()
            suffix = line[cursor:marks[n + 1].start() if n + 1 < len(marks) else None]
            at = base.replace(year=day.year, month=day.month, day=day.day, hour=int(mark[1]), minute=int(mark[2]),
                              second=0, microsecond=0)
            if re.match(r"\s*(?:도착|출발|에서|부터|기준)", suffix) or re.search(r"(?:공항|항공편)\s*(?:도착)?\s*$", prefix):
                continue
            if _CUTOFF.search(prefix[-14:]) or re.match(r"\s*(?:에\s*)?(?:마감|영업 종료|마지막 주문)", suffix):
                kind = "cutoff"
            elif _NO.search(suffix):
                kind = "denied"
            elif _DONE.search(suffix) and not re.search(r"문의|예정|요청|아닙|않|취소|신청|가능|경우", suffix):
                kind = "confirmed"
            elif _OFFER.search(suffix) or (re.fullmatch(r"\s*(?:또는|혹은|/|,)\s*", suffix)
                                           and _OFFER.search(line[cursor:]) and not _NO.search(line[cursor:])):
                kind = "offer"
            else:
                continue
            rows.setdefault(kind, []).append(at)
    if _NO.search(text) and "denied" not in rows:
        rows["denied"] = []
    if not rows and _ADVICE.search(text):
        rows["advice"] = []
    return {kind: Reply(received, tuple(dict.fromkeys(times))) for kind, times in rows.items()}


def consume(s, mail):
    """업체 회신은 한 번만 처리한다. 불일치한 회신도 업체명으로 다시 추측하지 않는다."""
    links = s.get("vendor_links")
    if not links or not mail.verified or not mail.signed or not mail.sender_key:
        return False
    body = _body(mail)
    subject = mail.subject
    refs = _refs(subject, body)
    ref = next(iter(refs), "")
    keys = [key for key, link in links.items()
            if (link.ref and refs and _key(key, mail, ref) == link.ref
                or not refs and link.thread and _key(key, mail, mail.thread_key) == link.thread)]
    if booking_sync._CANCELLED.search(body) or booking_sync._WITHDRAWN.search(body):
        return False  # 예약 취소·철회는 기존 일정 맞추기에서 처리한다.
    topic = _TOPIC.search(subject + body)
    reply = _REPLY.search(subject) and (topic or keys)
    update = (topic and refs and (_DONE.search(body) or _OFFER.search(body) or _NO.search(body))
              and not re.search(r"예약\s*확정|신규\s*예약", subject))
    if not (reply or update):
        return False
    if len(keys) != 1 or len(refs) > 1 or not body:
        return True
    key, = keys
    state = s["state"]
    item = next((i for i in state.items if i.id == key and i.status != "cancelled"), None)
    if not item or mail.received_at <= links[key].received or not (at := booking_sync._value(item)):
        return True
    zone = ZoneInfo(state.tz)
    try:
        fresh = _read(body, at.astimezone(zone), mail.received_at.astimezone(zone))
    except (ValueError, OverflowError):
        return True
    if not fresh:
        return True
    saved = s.setdefault("vendor_replies", {}).setdefault(key, {})
    for kind, reply in fresh.items():
        if kind in saved and saved[kind].received > reply.received:
            continue
        saved[kind] = reply
        # 호텔은 기존 동기화 대상이 입실 시각이 아닌 체크인 마감이다.
        if kind == "confirmed" and len(reply.times) == 1 and item.type != "hotel":
            # 명시적으로 확정된 변경만 기존 사용자 확인 절차로 보낸다.
            notice = booking_sync.Notice("time_change", "event" if item.type == "appointment" else item.type,
                                         item.name, mail.received_at, "EVT-" + mail.record_id.upper(),
                                         at=reply.times[0], item_id=key, source="vendor_reply")
            s.setdefault("booking_notices", []).append(notice)
    return True


def _arrival(s, day, zone):
    state = s["state"]
    flights = [i for i in state.items if i.type == "flight" and getattr(i, "arrive", None)
               and parse_aware(i.arrive).astimezone(zone).date() == day]
    if len(flights) != 1:
        return None
    flight, = flights
    chains = s.get("gmail_chains")
    if flight.status == "cancelled" or flight.id in s.get("cancelled_arrivals", ()) or chains and flight.id in chains.unclear:
        return None
    if chains and flight.id in chains.adopted:
        return chains.adopted[flight.id].after.astimezone(zone)
    return parse_aware(schedule._latest_after(state, flight)).astimezone(zone)


def summary(s, now):
    """시각 차이만 계산한다. 수하물이나 이동 시간이 없어도 도착 가능하다고 단정하지 않는다."""
    state = s["state"]
    out = []
    for item in state.items:
        rows = s.get("vendor_replies", {}).get(item.id)
        if not rows or item.status == "cancelled" or not (at := booking_sync._value(item)):
            continue
        zone = ZoneInfo(state.tz)
        day = at.astimezone(zone).date()
        arrival = _arrival(s, day, zone)
        messages = []
        if (offer := rows.get("offer")) and not any(
                rows[k].received > offer.received for k in ("confirmed", "denied") if k in rows):
            label = {"rental": "픽업", "hotel": "입실"}.get(item.type, "예약")
            for when in offer.times:
                if when <= now:
                    continue
                text = f"{when:%m/%d %H:%M} {label} 가능 · 업체 확정 필요"
                if arrival and when <= arrival:
                    text += f" · 항공편이 {arrival:%H:%M} 도착 예정이라 이용하기 어려워요."
                messages.append(text)
        if (cutoff := rows.get("cutoff")) and len(cutoff.times) == 1 and (limit := cutoff.times[0]) > now:
            label = {"rental": "인수 마감", "hotel": "체크인 마감"}.get(item.type, "마감")
            text = f"{label} {limit:%m/%d %H:%M}"
            if arrival:
                minutes = int((limit - arrival).total_seconds() // 60)
                gap = f"{minutes}분 남음" if minutes > 0 else "마감 전 도착 어려움"
                text += f" · 항공편 도착 예정 {arrival:%H:%M} 기준 {gap} (수하물·이동 시간 제외)"
            messages.append(text)
        if (denied := rows.get("denied")) and not any(
                rows[k].received > denied.received for k in ("confirmed", "offer") if k in rows):
            times = ", ".join(t.strftime("%m/%d %H:%M") for t in denied.times)
            messages.append(f"{times} 요청 불가 · 업체 회신을 확인해 주세요.".strip())
        if not messages and ("advice" in rows or "confirmed" in rows and item.type == "hotel") and at > now:
            messages.append("업체가 보낸 이용 안내를 Gmail에서 확인해 주세요.")
        if messages:
            latest = max(row.received for row in rows.values()).astimezone(zone)
            out.append({"item_id": item.id, "name": item.name, "received": latest.strftime("%m/%d %H:%M"), "messages": messages})
    return out
