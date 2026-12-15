"""동행 채널 대화 → 일정 변화 감지 (#119). 코드 규칙으로만 읽고 AI는 부르지 않는다.

channel_filter가 민감 정보·사적 대화·예약 변경 지시를 먼저 거른 뒤, 통과한 메시지만 여기로 온다.
- 시각: "8시", "저녁 7시 반", "내일 10시", "모레", "30분 늦게", "1시간 일찍"을 메시지 시각과 tz로 파이썬이 계산
- 항목: 저녁·약속·밥·식사 → 약속 항목, 박물관·입장·전시 → 입장권. 다른 날짜이거나 장소가 있으면 새 일정
- 상태: 물음·'어때' → 제안, '하자'·'로 해'·'정했어' → 확정, 나머지와 애매한 것 → 단서(일정은 건드리지 않음)
감지만 한다. 일정을 실제로 바꾸는 일은 #33 확인 카드(edit_item·add_item)가 맡는다.
"""

import re
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from reroute.tools.timeutil import parse_aware
from reroute.types import Event, Item, ScheduleChange, TripState

# ponytail: 예제 대화 수준의 규칙. 표현이 늘면 목록을 늘리고, 못 읽는 말은 단서로 남긴다
PROPOSED = re.compile(r"\?|어때|어떠|어떨까|할까|될까|괜찮|가능해")
CONFIRMED = re.compile(r"하자|로 해|로 하|바꿨|정했|확정|미루자|당기자|옮기자|보자|만나자|취소됐|취소했|없던 일로")
CANCEL = re.compile(r"취소|없던 일로|못 가겠|못 갈|안 갈래|안 가기로")
MOVE = re.compile(r"미루|미뤄|미룰|당기|당겨|당길|옮기|옮겨|바꾸|바꿔|바꿨|변경")
MEET = re.compile(r"보자|만나자|약속 잡|추가")
LATE_CLUE = re.compile(r"늦을|늦어|늦겠|못 맞출")
PAST = re.compile(r"어제|그제|그저께|아까|지난번|지난주")  # 지난 일 이야기는 일정 변화가 아니다
NEGATED = re.compile(r"(미루|당기|옮기|바꾸|취소하)지\s*(말|마|않)|그대로\s*(하자|가자|보자)")
REFERS = {  # 기존 항목을 가리키는 말 → 항목 종류
    "appointment": re.compile(r"저녁|약속|밥|식사"),
    "ticket": re.compile(r"박물관|입장|전시"),
}
DAY_WORDS = {"오늘": 0, "내일": 1, "모레": 2, "글피": 3}
CLOCK = re.compile(r"(오전|오후|아침|점심|저녁|밤|새벽)?\s*(\d{1,2})\s*시(?!간)\s*(반|(\d{1,2})\s*분)?")  # "3시간"은 시각 아님
SHIFT = re.compile(r"(?:(\d+)\s*시간\s*(반)?|(\d+)\s*분)\s*(?:정도\s*)?(늦게|뒤로|미루|일찍|먼저|당겨|앞당)")
PLACE = re.compile(r"([가-힣A-Za-z]+(?:\s[가-힣A-Za-z]+)?)\s*에서\s*(?:보자|만나)")
PM = ("오후", "저녁", "밤")


def has_schedule_words(text: str) -> bool:
    """channel_filter가 '일정 단서 없음(사적 대화)'으로 버리기 전에 쓰는 검사."""
    return bool(CLOCK.search(text) or SHIFT.search(text) or MOVE.search(text)
                or (CANCEL.search(text) and any(r.search(text) for r in REFERS.values())))


def detect(event: Event, state: TripState) -> ScheduleChange | None:
    """일정 변화가 있으면 결과, 없으면 None(기존 #28 처리로 넘어감)."""
    text = getattr(event, "text", None) or ""
    if PAST.search(text) or NEGATED.search(text):
        return None
    zone = ZoneInfo(state.tz)
    sent = parse_aware(event.occurred_at).astimezone(zone)
    status = "proposed" if PROPOSED.search(text) else "confirmed" if CONFIRMED.search(text) else "clue"
    who = getattr(event, "author", None)
    target = _target(text, state, sent)

    if CANCEL.search(text) and target is not None:
        return ScheduleChange(change="cancelled", status=status, item_id=target.id, item=_name(target),
                              before=_at(target, zone), who=who, quote=text)

    shift = SHIFT.search(text)
    clock = CLOCK.search(text)
    if target is not None and shift:
        before = _at(target, zone)
        after = before + timedelta(minutes=_shift_minutes(shift)) if before else None
        return _change(target, before, after, status, who, text, zone)

    day = _day(text, sent)
    if clock:
        place = PLACE.search(text)
        before = _at(target, zone) if target is not None else None
        # 새 일정: 가리키는 항목이 없거나, 옮기자는 말 없이 다른 날짜·다른 장소를 말할 때
        other_day = day is not None and before is not None and day != before.date()
        other_place = place is not None and not _explicit(text, target)
        if target is None or (not MOVE.search(text) and (other_day or other_place)):
            if not (MEET.search(text) or PROPOSED.search(text) or CONFIRMED.search(text)):
                return None
            when = _clock_time(clock, day or sent.date(), zone, reference=None)
            label = place.group(1) if place else "새 약속"
            return ScheduleChange(change="new", status=status if when else "clue", item=label, after=when,
                                  who=who, quote=text)
        when = _clock_time(clock, day or (before.date() if before else sent.date()), zone, reference=before)
        return _change(target, before, when, status, who, text, zone)

    if target is not None and (MOVE.search(text) or LATE_CLUE.search(text)):
        # 바뀐다는 말은 있는데 시각을 못 읽음 → 단서로만 남기고 일정은 건드리지 않는다
        return ScheduleChange(change="changed", status="clue", item_id=target.id, item=_name(target),
                              before=_at(target, zone), who=who, quote=text)
    return None


def _change(target: Item, before, after, status, who, text, zone) -> ScheduleChange | None:
    if after is None:
        status = "clue"
    elif before is not None and after == before:
        return None  # 이미 그 시각 → 변화 없음
    return ScheduleChange(change="changed", status=status, item_id=target.id, item=_name(target),
                          before=before, after=after, who=who, quote=text)


def _target(text: str, state: TripState, sent: datetime) -> Item | None:
    """대화가 가리키는 기존 일정 항목. 명시한 말이 없으면 같은 날 약속 하나를 고른다."""
    for kind, words in REFERS.items():
        if words.search(text):
            return next((i for i in state.items if i.type == kind and i.status != "cancelled"), None)
    if CLOCK.search(text) or SHIFT.search(text) or LATE_CLUE.search(text):
        same_day = [i for i in state.items if i.type == "appointment" and i.status != "cancelled"
                    and (t := _at(i, ZoneInfo(state.tz))) and t.date() == sent.date()]
        return same_day[0] if len(same_day) == 1 else None
    return None


def _explicit(text: str, target: Item | None) -> bool:
    if target is None:
        return False
    words = REFERS.get(target.type)
    return bool(words and words.search(text))


def _day(text: str, sent: datetime):
    for word, plus in DAY_WORDS.items():
        if word in text:
            return (sent + timedelta(days=plus)).date()
    if m := re.search(r"(\d{1,2})\s*일", text):
        try:
            return sent.date().replace(day=int(m.group(1)))
        except ValueError:
            return None
    return None


def _clock_time(m: re.Match, day, zone, reference: datetime | None) -> datetime | None:
    hour = int(m.group(2))
    minute = 30 if m.group(3) == "반" else int(m.group(4) or 0)
    if hour > 24 or minute > 59:
        return None
    if m.group(1) in PM and hour < 12:
        hour += 12
    elif m.group(1) is None and hour < 12 and reference is not None:
        # "8시"처럼 오전·오후가 없으면 기존 일정 시각에 가까운 쪽 (19:00 저녁 약속 → 20:00)
        am = datetime(day.year, day.month, day.day, hour, minute, tzinfo=zone)
        pm = am + timedelta(hours=12)
        return min((am, pm), key=lambda t: abs(t - reference))
    elif m.group(1) is None and 1 <= hour <= 7:
        hour += 12  # 기준 일정이 없을 때 "7시에 보자"는 새벽보다 저녁으로 읽는다
    hour %= 24
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=zone)


def _shift_minutes(m: re.Match) -> int:
    minutes = int(m.group(1)) * 60 + (30 if m.group(2) else 0) if m.group(1) else int(m.group(3))
    return -minutes if m.group(4) in ("일찍", "먼저", "당겨", "앞당") else minutes


def _at(item: Item, zone) -> datetime | None:
    value = getattr(item, "at", None)
    return parse_aware(value).astimezone(zone) if value else None


def _name(item: Item) -> str:
    return getattr(item, "name", None) or item.id
