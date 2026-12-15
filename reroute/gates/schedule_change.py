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
LATER = re.compile(r"미루|미뤄|미룰|늦게|뒤로")
EARLIER = re.compile(r"당기|당겨|당길|일찍|앞당|먼저")
PART_OF_DAY = {"저녁": (17, 24), "밤": (17, 24), "점심": (11, 15), "아침": (5, 11), "오전": (0, 12), "오후": (12, 24)}
# 한글 숫자: "여덟 시", "한 시간", "삼십 분" → 숫자로 바꿔 같은 규칙으로 읽는다
KOR_HOURS = {"열두": 12, "열한": 11, "열": 10, "아홉": 9, "여덟": 8, "일곱": 7, "여섯": 6, "다섯": 5,
             "네": 4, "세": 3, "두": 2, "한": 1}
KOR_MINUTES = {"오십": 50, "사십": 40, "삼십": 30, "이십": 20, "십오": 15, "십": 10, "오": 5}
_KOR_HOUR = re.compile(r"(?<![가-힣])(" + "|".join(KOR_HOURS) + r")\s*(?=시)")
_KOR_MIN = re.compile(r"(?<![가-힣])(" + "|".join(KOR_MINUTES) + r")\s*(?=분)")


def _digits(text: str) -> str:
    text = _KOR_HOUR.sub(lambda m: str(KOR_HOURS[m.group(1)]), text)
    return _KOR_MIN.sub(lambda m: str(KOR_MINUTES[m.group(1)]), text)


def has_schedule_words(text: str) -> bool:
    """channel_filter가 '일정 단서 없음(사적 대화)'으로 버리기 전에 쓰는 검사."""
    text = _digits(text)
    return bool(CLOCK.search(text) or SHIFT.search(text) or MOVE.search(text)
                or (CANCEL.search(text) and any(r.search(text) for r in REFERS.values())))


def detect(event: Event, state: TripState) -> ScheduleChange | None:
    """일정 변화가 있으면 결과, 없으면 None(기존 #28 처리로 넘어감)."""
    quote = getattr(event, "text", None) or ""
    text = _digits(quote)
    if PAST.search(text) or NEGATED.search(text):
        return None
    zone = ZoneInfo(state.tz)
    sent = parse_aware(event.occurred_at).astimezone(zone)
    status = "proposed" if PROPOSED.search(text) else "confirmed" if CONFIRMED.search(text) else "clue"
    who = getattr(event, "author", None)
    target, ambiguous = _target(text, state, sent, _day(text, sent))
    if ambiguous:  # 같은 날 약속이 여러 개라 어느 것인지 모름 → 단서로만, 아무것도 바꾸지 않는다
        return ScheduleChange(change="changed", status="clue", item="약속(여러 개 중 어느 것인지 불분명)",
                              who=who, quote=quote)

    if CANCEL.search(text) and target is not None:
        return ScheduleChange(change="cancelled", status=status, item_id=target.id, item=_name(target),
                              before=_at(target, zone), who=who, quote=quote)

    shift = SHIFT.search(text)
    clock = CLOCK.search(text)
    if target is not None and shift:
        before = _at(target, zone)
        after = before + timedelta(minutes=_shift_minutes(shift)) if before else None
        return _change(target, before, after, status, who, quote, zone)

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
                                  who=who, quote=quote)
        when = _clock_time(clock, day or (before.date() if before else sent.date()), zone, reference=before)
        return _change(target, before, when, status, who, quote, zone, text)

    if target is not None and (MOVE.search(text) or LATE_CLUE.search(text)):
        # 바뀐다는 말은 있는데 시각을 못 읽음 → 단서로만 남기고 일정은 건드리지 않는다
        return ScheduleChange(change="changed", status="clue", item_id=target.id, item=_name(target),
                              before=_at(target, zone), who=who, quote=quote)
    return None


def _change(target: Item, before, after, status, who, quote, zone, text: str = "") -> ScheduleChange | None:
    if after is None:
        status = "clue"
    elif before is not None and after == before:
        return None  # 이미 그 시각 → 변화 없음
    elif before is not None and ((LATER.search(text) and after < before) or (EARLIER.search(text) and after > before)):
        status = "clue"  # "미루자"인데 더 이른 시각처럼 말과 방향이 반대 → 잘못 읽었을 수 있어 단서로만
    return ScheduleChange(change="changed", status=status, item_id=target.id, item=_name(target),
                          before=before, after=after, who=who, quote=quote)


def _target(text: str, state: TripState, sent: datetime, day) -> tuple[Item | None, bool]:
    """(가리키는 기존 항목, 여러 개라 불분명한지). 명시한 말이 없으면 그날 약속 하나를 고른다."""
    zone = ZoneInfo(state.tz)
    kind = next((k for k, words in REFERS.items() if words.search(text)), None)
    if kind is None and not (CLOCK.search(text) or SHIFT.search(text) or LATE_CLUE.search(text)):
        return None, False
    live = [i for i in state.items if i.type == (kind or "appointment") and i.status != "cancelled"]
    on_day = [i for i in live if (t := _at(i, zone)) and t.date() == (day or sent.date())]
    cands = (on_day or live) if kind else on_day  # 명시한 말이 있으면 다른 날 항목도 후보(새 일정 판단용)
    if len(cands) > 1:  # "저녁"·"점심"처럼 때를 말했으면 그 시간대 항목만
        part = next((v for w, v in PART_OF_DAY.items() if w in text), None)
        if part:
            cands = [i for i in cands if (t := _at(i, zone)) and part[0] <= t.hour < part[1]] or cands
    if len(cands) == 1:
        return cands[0], False
    return None, len(cands) > 1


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
    if hour == 12 and m.group(1) in ("밤", "새벽", "오전"):  # 자정. "밤 12시"는 그날 밤이 지난 다음 날 00:00
        hour, day = 0, day + timedelta(days=1) if m.group(1) == "밤" else day
    elif m.group(1) in PM and hour < 12 or m.group(1) == "점심" and hour < 6:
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
