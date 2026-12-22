"""선택한 예약과 같은 업체 회신만 해석한다. 원문과 실제 예약번호는 여행에 남기지 않는다."""

import hashlib
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta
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
_NO = re.compile(
    r"불가|어렵|어려|안\s*(?:돼|됩|되)|(?:할|될|드릴|하실)\s*수\s*없|가능하지\s*않"
    r"|(?:드리|(?:연장|변경|조정|확정)\s*(?:하|되))지\s*못")
_DONE = re.compile(r"(?:변경|조정|연장|확정)\s*(?:했|하였|됐|되었|됩니다|처리되었|해\s*드렸|완료)")
_UNCERTAIN = re.compile(r"했는지|됐는지|확인\s*중|완료\s*(?:전|하려면)|잘못|오류|예정|신청|요청|경우|아닙|않|취소"
                        r"|아직|보류|미확정|미승인|대기\s*중|(?:승인|확정)(?:은|이)?\s*아니")
_REQUEST = re.compile(
    r"(?:변경|조정|연장|확정)\s*(?:을?\s*(?:원하|희망|요청(?!하신)|신청)|해\s*주(?:세|시|실|십)|부탁|바랍|할까요|하시려면"
    r"|(?:했|됐|하였|되었)(?:으면|다가|는지|다는)|(?:처리\s*)?완료\s*(?:전|하려면))")
_REVOKES_PRIOR = re.compile(
    r"(?:앞서|기존|이전|먼저|종전|이미|당초).{0,12}확정.{0,18}(?:시간|시각|픽업|인수|마감|연장|변경)\s*(?:으로|로)")
_NO_MORE_CHANGES = re.compile(r"(?:추가\s*변경|재변경|다시\s*변경)")
_PENDING = re.compile(
    r"가능(?:한\s*지|\s*여부)|수\s*있는\s*지"
    r"|(?:연장|변경|조정).{0,18}(?:확인|검토|문의)\s*(?:중|하고\s*있)")
_NEXT_CLAUSE = re.compile(r"(?:했|됐|하였|되었)?(?:으며|고)\s*,?\s+")
_OTHER_TOPIC = re.compile(r"(?:결제|조식|차량|주차|영수증|객실|수하물)")
_ROUTINE_NOTE = re.compile(r"늦지\s*않게|(?:늦을|지연될)\s*경우|요청하신")
_CHANGE_CONDITION = re.compile(
    # ‘기존 요금 유지’나 ‘확정된 금액’은 예약 시각을 바꾸는 조건이 아니다.
    r"(?:미결제|미입금|미납|(?:결제|입금)[^.!?。\n]{0,18}?(?:안\s*되|되지\s*않|실패|미완료|해야|조건))"
    r"[^.!?。\n]{0,40}(?:(?:원래|기존)\s*(?:시각|시간|예약|일정)|돌아|원복|복구|취소|무효"
    r"|(?:시각|시간|예약|일정|변경)[이은는을]?\s*(?:유지|확정)|확정(?:됩|돼|되|입|이에))"
    # 다음 문장에서 ‘확정이 아니다’, ‘확정된 것은 아니다’처럼 변경 자체를 유보할 수 있다.
    r"|[.!?。;\n]\s*(?:다만\s*,?\s*)?(?:아직\s*)?(?:최종\s*)?"
    r"(?:확정(?:되지\s*않|(?:된\s*(?:것[은이]?|건)|[은이])?\s*아(?:닙|니|님|닌))|(?:업체\s*)?승인\s*대기\s*중)")
_NO_CANCEL = re.compile(
    r"(\d{1,2}:\d{2}\s*(?:으로|로)\s*" + _DONE.pattern + r")" + _NEXT_CLAUSE.pattern
    + r"(?:이후\s*)?취소(?:는|가)?\s*불가(?:합니다|입니다|해요)?(?=[.!。]|$)")
_OPTIONAL = re.compile(
    r"(?:연장|변경|조정)\s*[이도]?\s*가능"
    r"|(?:(?:연장|변경|조정)\s*(?:할|(?:해|도와)\s*드릴)|늦춰\s*드릴)\s*(?:수\s*있|까요)")
_BOUNDARY = re.compile(r"\s*(?:이후|이전|보다|넘|부터|뒤|전(?:에|\s)|후(?:에|\s))")
_OFFER = re.compile(r"가능|할\s*수\s*있|제안|권해|권장|추천|괜찮")
_ADVICE = re.compile(r"수하물|이동|문의|연락|권장|권해|입실|도착|확인해")


class Link(BaseModel, extra="forbid"):
    received: AwareDatetime
    approved_cutoff_received: AwareDatetime | None = Field(default=None, exclude_if=lambda v: v is None)
    ref: str = Field(pattern=r"^(?:[a-f0-9]{64})?$")
    thread: str = Field(pattern=r"^(?:[a-f0-9]{64})?$")


def _key(item_id, mail, value):
    if not value or not mail.sender_key:
        return ""
    return hashlib.sha256(f"{item_id}:{mail.sender_key}:{value}".encode()).hexdigest()


def _refs(subject, body):
    return {code.upper() for code in _SUBJECT_REF.findall(subject) + booking_sync._REF.findall(subject + "\n" + body)}


def body_text(mail):
    # 모의 수신 시각·인용·서명은 제안 시각이 아니다.
    lines = []
    for line in mail.text.splitlines():
        if line.lstrip().startswith(("--", ">")) or gmail._REPLY_HEAD.search(line.rstrip()):
            break
        lines.append(line)
    text = "\n".join(lines)[:4000]
    text = re.sub(r"^\s*\[ReRoute 모의 상황[^\]]*\]", "", text)
    # 예약 시각을 먼저 시:분으로 통일해야 '오후 2시 30분'의 오후도 함께 반영된다.
    text = re.sub(r"(?<!\d)" + booking_sync._TIME + r"(?!\d|간)",
                  lambda m: "{:02d}:{:02d}".format(*booking_sync._clock(m)), text)
    text = re.sub(r"저녁\s*(?=(?:0?[1-9]|1[0-2]):)", "오후 ", text)
    text = re.sub(r"(\d:\d\d\s*[aApP][mM])(?=[가-힣])", r"\1 ", text)
    # 예약번호 없이 기존 파서로 넘어가도, 확정 시각 뒤의 취소 금지는 시각 변경 거절로 보지 않는다.
    return _NO_CANCEL.sub(r"\1", gmail._24h(text).strip())


def _time_clause(text):
    """‘변경했으며 결제는 확인 중’처럼 완료 뒤에 붙은 별도 문의는 시각 판정에서 뺀다."""
    done = _DONE.search(text)
    if done and (join := _NEXT_CLAUSE.match(text, done.end())):
        tail = text[join.end():]
        # 변경 자체의 승인·철회 조건은 남긴다.
        if _OTHER_TOPIC.match(tail) and not re.search(r"승인|확정|취소|이\s*변경", tail):
            return text[:done.end()]
    if done:
        # 방문 안내의 ‘않게·경우’ 등만 제외하고, 뒤에 남은 미확정·철회 표현은 검사한다.
        return text[:done.end()] + _ROUTINE_NOTE.sub("", text[done.end():])
    return text


def change_request(text):
    """기존 예약 파서가 고른 변경 문장만 검사한다. 뒤에 붙은 문의 안내는 무시한다."""
    if _CHANGE_CONDITION.search(text):
        return True
    for line in re.split(r"[.!?。]\s+|[;\n]", text):
        done = booking_sync._PLACE.search(line) or booking_sync._DATE_DONE.search(line) or booking_sync._DONE.search(line)
        if done:
            # “변경 요청에 따라 … 변경했습니다”에서 실제 변경 동사부터 살핀다.
            verbs = list(re.finditer(r"변경|조정|연장|확정", done[0]))
            if not verbs:
                return False
            start = done.start() + verbs[-1].start()
            clause = _time_clause(line[start:])
            return bool(_REQUEST.match(clause) or _OPTIONAL.match(clause) or _PENDING.search(clause)
                        or _UNCERTAIN.search(clause))
    return False


def links(state, selected, mails):
    """build_trip이 선택한 순서대로 만든 개인 예약에만 연결한다."""
    originals = {m.record_id: m for m in mails if m.verified and m.signed and m.sender_key}
    result = {}
    for source, item in zip(selected, state.items, strict=True):
        mail = originals.get(source)
        if not mail or item.type not in ("appointment", "hotel", "rental"):
            continue
        refs = _refs(mail.subject, body_text(mail))
        if len(refs) > 1 or not (refs or mail.thread_key):
            continue
        result[item.id] = Link(received=mail.received_at, ref=_key(item.id, mail, next(iter(refs), "")),
                               thread=_key(item.id, mail, mail.thread_key))
    return result


@dataclass(frozen=True)
class Reply:
    received: datetime
    times: tuple[datetime, ...]
    arrival_day: date | None = None


def _day(match, base, received):
    if match[0] == "내일":
        return received.date() + timedelta(days=1)
    if not match[2]:
        return base.date() + timedelta(days=1)
    year = int(match[1] or (base.year + (base.month == 12 and int(match[2]) == 1)))
    return base.date().replace(year=year, month=int(match[2]), day=int(match[3]))


def _hotel_base(state, item_id, current):
    """연장 전 숙박일을 저장된 변경 이력에서 찾는다. 다른 날짜로 옮긴 숙박은 따라가지 않는다."""
    original = current
    for change in reversed(getattr(state, "schedule_log", [])):
        if change["item_id"] != item_id:
            continue
        if not change.get("before") or not change.get("after") or parse_aware(change["after"]) != current:
            break
        before = parse_aware(change["before"]).astimezone(current.tzinfo)
        if before.date() == current.date():
            current = before
            continue
        if before.hour >= 18 and current.hour < 6 and current.date() == before.date() + timedelta(days=1):
            return before
        break
    return original


def _read(text, base, received, *, hotel):
    """거절과 대안을 한 통에 줄 수 있어 시각별로 분리한다. 날짜가 모호하면 제안하지 않는다."""
    day = base.date()
    valid = {day, day + timedelta(days=1)}
    dates = list(_DAY.finditer(text))
    if any(_day(m, base, received) not in valid for m in dates):
        return None  # 다른 날짜를 기존 파서가 예약일로 잘못 붙이지 않도록 한다.
    # 결제 조건과 미확정 안내는 다음 문장에 올 수도 있어 문장을 나누기 전에 확인한다.
    conditional = _CHANGE_CONDITION.search(text)
    rows = {}
    for line in re.split(r"[.!?。]\s+|[;\n]", text):
        marks = list(_CLOCK.finditer(line))
        before = line[:marks[0].start()] if marks else line
        if _NO.search(before) and not _NO_MORE_CHANGES.search(before):
            rows.setdefault("denied", [])
            if _REVOKES_PRIOR.search(before):
                rows["withdrawn"] = []
        if not marks:
            for match in _DAY.finditer(line):
                day = _day(match, base, received)
            continue
        cursor = 0
        prior_cutoff = None
        for n, mark in enumerate(marks):
            prefix = line[cursor:mark.start()]
            for match in _DAY.finditer(prefix):
                day = _day(match, base, received)
            cursor = mark.end()
            suffix = line[cursor:marks[n + 1].start() if n + 1 < len(marks) else None]
            at = base.replace(year=day.year, month=day.month, day=day.day, hour=int(mark[1]), minute=int(mark[2]),
                              second=0, microsecond=0)
            cutoff = prior_cutoff or _CUTOFF.search(prefix[-14:]) or (hotel and "연장" in suffix)
            # “1월 15일 22:00에서 00:30”의 날짜는 이전 마감에 붙는다. 새 시각의 명시 날짜가 우선이다.
            implicit_day = not dates or (prior_cutoff and not _DAY.search(prefix) and day == base.date())
            if hotel and implicit_day and at.hour < 6 and (base.hour >= 18 or prior_cutoff and prior_cutoff.hour >= 18):
                at += timedelta(days=1)
            prior_cutoff = at if cutoff and re.match(r"\s*에서", suffix) else None
            if re.match(r"\s*(?:도착|출발|에서|부터|기준)", suffix) or re.search(r"(?:공항|항공편)\s*(?:도착)?\s*$", prefix):
                continue
            clause = _time_clause(suffix)
            firm = _DONE.search(clause) and not re.search(r"문의|가능", clause)
            if conditional and firm:
                kind = "advice"
            elif _NO.search(clause):
                # '23:00 이후 입실 불가'는 허용 범위의 경계다. '23:00까지 연장 불가'는 해당 시각의 거절이다.
                if _BOUNDARY.match(suffix):
                    rows.setdefault("advice", [])
                    continue
                kind = "denied"
            elif _PENDING.search(clause):
                kind = "pending"
            elif _OPTIONAL.search(clause):
                kind = "offer"
            elif _REQUEST.search(clause) or (_UNCERTAIN.search(clause) and (firm or cutoff or "변경" in clause)):
                kind = "advice"
            elif cutoff or re.match(r"\s*(?:에\s*)?(?:마감|영업 종료|마지막 주문)", suffix):
                kind = "cutoff_change" if firm else "cutoff"
            elif firm:
                kind = "confirmed"
            elif _OFFER.search(suffix) or (re.fullmatch(r"\s*(?:또는|혹은|/|,)\s*", suffix)
                                           and _OFFER.search(line[cursor:]) and not _NO.search(line[cursor:])):
                kind = "offer"
            else:
                continue
            rows.setdefault(kind, []).append(at)
    if not rows and _ADVICE.search(text) and not re.search(r"변경|연장|조정", text):
        rows["advice"] = []
    return {kind: Reply(received, tuple(dict.fromkeys(times))) for kind, times in rows.items()}


def consume(s, mail):
    """업체 회신은 한 번만 처리한다. 불일치한 회신도 업체명으로 다시 추측하지 않는다."""
    links = s.get("vendor_links")
    if not links or not mail.verified or not mail.signed or not mail.sender_key:
        return False
    body = body_text(mail)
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
    update = (topic and refs and (_DONE.search(body) or _OFFER.search(body) or _OPTIONAL.search(body) or _NO.search(body))
              and not re.search(r"예약\s*확정|신규\s*예약", subject))
    if not (reply or update):
        return False
    if not body:
        return True  # 인용된 원문만 남은 답장
    if len(keys) != 1 or len(refs) > 1:
        # 번호가 명시적으로 다르거나 여러 예약과 겹치면 이름만으로 연결하지 않는다.
        return bool(refs or keys)
    key, = keys
    state = s["state"]
    item = next((i for i in state.items if i.id == key and i.status != "cancelled"), None)
    if not item or mail.received_at <= links[key].received or not (at := booking_sync._value(item)):
        return True
    zone = ZoneInfo(state.tz)
    try:
        base = at.astimezone(zone)
        if item.type == "hotel":
            base = _hotel_base(state, key, base)
        fresh = _read(body, base, mail.received_at.astimezone(zone), hotel=item.type == "hotel")
    except (ValueError, OverflowError):
        return True
    if fresh is None:
        return True
    place = booking_sync._PLACE.search(body)
    if place and not _UNCERTAIN.search(body, place.start()) and not change_request(body):
        notice = booking_sync.update_notice(body, state, s.get("provenance", {}), mail.received_at,
                                            "EVT-" + mail.record_id.upper(), item_id=key, source="vendor_reply")
        if notice:
            s.setdefault("booking_notices", []).append(notice)
            return True
    if not fresh:
        return False
    # 복원 후 예전 연장이 최신 확정보다 먼저 도착해도 되돌리는 카드를 만들지 않는다.
    approved = links[key].approved_cutoff_received
    if approved and mail.received_at < approved:
        fresh.pop("cutoff_change", None)
        fresh.pop("cutoff", None)
    change = fresh.pop("cutoff_change", None)
    if change:
        fresh["cutoff"] = change
        if item.type == "hotel":
            fresh["confirmed"] = change
    saved = s.setdefault("vendor_replies", {}).setdefault(key, {})
    for kind, reply in fresh.items():
        if kind == "denied":
            # 다른 시각의 불가 회신이 와도 먼저 철회된 시각을 다시 승인할 수 없다.
            denied = s.setdefault("vendor_denials", {}).setdefault(key, {})
            for when in reply.times:
                denied[when] = max(reply.received, denied.get(when, reply.received))
        if kind in saved and saved[kind].received > reply.received:
            continue
        if kind == "cutoff" and item.type == "hotel":
            reply = Reply(reply.received, reply.times, base.date())
        saved[kind] = reply
        # 호텔은 기존 동기화 대상이 입실 시각이 아닌 체크인 마감이다.
        if kind == "confirmed" and len(reply.times) == 1 and (item.type != "hotel" or reply is change):
            # 명시적으로 확정된 변경만 기존 사용자 확인 절차로 보낸다.
            notice = booking_sync.Notice("time_change", "event" if item.type == "appointment" else item.type,
                                         item.name, mail.received_at, "EVT-" + mail.record_id.upper(),
                                         at=reply.times[0], item_id=key, source="vendor_reply")
            s.setdefault("booking_notices", []).append(notice)
    return True


def record_approval(s, suggestion):
    """성공한 숙소 마감 변경만 기록한다. 같은 메일은 복원 시 여유 시간 안내를 다시 계산한다."""
    if suggestion.action == "bulk":
        for part in suggestion.extra["parts"]:
            record_approval(s, part)
        return
    notice = suggestion.notice
    link = s.get("vendor_links", {}).get(suggestion.item_id)
    if (link and suggestion.action == "update" and notice and notice.source == "vendor_reply"
            and notice.item_type == "hotel" and notice.kind == "time_change"):
        link.approved_cutoff_received = notice.observed_at


def _revoked(s, key, when, received):
    """시각 없는 명시적 번복도 수신 시각으로 비교해 뒤늦게 읽은 과거 확정을 막는다."""
    denied = s.get("vendor_denials", {}).get(key, {}).get(when)
    withdrawn = s.get("vendor_replies", {}).get(key, {}).get("withdrawn")
    return (denied is not None and denied >= received) or (withdrawn is not None and withdrawn.received >= received)


def invalidated(s, suggestion):
    """같은 예약과 시각을 업체가 뒤에 거절했으면 묶음 카드도 승인할 수 없다."""
    if suggestion.action == "bulk":
        return any(invalidated(s, part) for part in suggestion.extra["parts"])
    notice = suggestion.notice
    if suggestion.action not in ("update", "offer") or not notice or not notice.at:
        return False
    return _revoked(s, suggestion.item_id, notice.at, notice.observed_at)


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
        # 마감이 다음 날로 넘어가도 승인 전과 같은 도착일의 최신 운항 정보를 쓴다.
        cutoff = rows.get("cutoff")
        arrival = _arrival(s, cutoff.arrival_day if cutoff and cutoff.arrival_day else day, zone)
        messages = []
        # 한 회신에 현재 마감과 연장 문의가 함께 올 수 있다.
        if (pending := rows.get("pending")) and not (cutoff and cutoff.received > pending.received) and not any(
                rows[k].received >= pending.received for k in ("confirmed", "denied", "offer") if k in rows):
            messages.extend(f"{when:%m/%d %H:%M} 변경 가능 여부 · 업체 확인 중" for when in pending.times if when > now)
        if (offer := rows.get("offer")) and not any(
                rows[k].received > offer.received for k in ("confirmed", "denied", "pending") if k in rows):
            label = {"rental": "픽업", "hotel": "입실"}.get(item.type, "예약")
            for when in offer.times:
                if when <= now:
                    continue
                text = f"{when:%m/%d %H:%M} {label} 가능 · 업체 확정 필요"
                if arrival and when <= arrival:
                    text += f" · 항공편이 {arrival:%H:%M} 도착 예정이라 이용하기 어려워요."
                messages.append(text)
        if cutoff and len(cutoff.times) == 1 and (limit := cutoff.times[0]) > now:
            label = {"rental": "인수 마감", "hotel": "체크인 마감"}.get(item.type, "마감")
            text = f"{label} {limit:%m/%d %H:%M}"
            if _revoked(s, item.id, limit, cutoff.received):
                text = f"{label} 시각은 업체에 다시 확인해 주세요."
            elif arrival:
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
