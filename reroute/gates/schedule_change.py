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
# 묻는 말(…할까·볼까·어때)과 "…할지 생각해 보자"는 제안. "괜찮아 8시로 하자"는 확정이라 괜찮은 넣지 않는다
PROPOSED = re.compile(r"\?|어때|어떠|[가-힣](?<!니)까(?:요)?(?=[\s?!.~]|$)|생각해\s*보|고민해\s*보|[가-힣]지\s*(?:생각|고민|얘기)")
UNSETTLED = re.compile(r"미확정|확정\s*(?:안|아니|전)|안\s*정했|못\s*정했|미정")  # 확정이라는 말이 있어도 아직 아님
CONFIRMED = re.compile(r"하자|로 해|로 하|바꾸자|로 바꿔|바꿨|정했|(?<!미)확정|미루자|당기자|옮기자|보자|만나자|취소됐|취소했|없던 일로")
CANCEL = re.compile(r"취소|없던 일로|못 가겠|못 갈|안 갈래|안 가기로")
MOVE = re.compile(r"미루|미뤄|미룰|당기|당겨|당길|옮기|옮겨|바꾸|바꿔|바꿨|변경")
MEET = re.compile(r"보자|만나자|약속 잡|추가")
LATE_CLUE = re.compile(r"늦을|늦어|늦겠|못 맞출")
# "버스 40분 늦어"처럼 지연 시간을 알리는 말은 #28 지연 계산(extract_fact)이 맡는다
DELAY_REPORT = re.compile(r"\d+\s*분\s*(?:정도\s*)?(?:연착|지연|늦(?:어|을|는|겠|대|었)|늦게\s*도착)")
# 약속·입장권이 아닌 예약(항공·렌터카·숙소) 이야기는 약속 변경으로 읽지 않는다(#28 단서·지시 규칙으로)
OTHER_BOOKING = re.compile(r"비행기|항공|렌터카|렌트|픽업|숙소|체크인|체크아웃|호텔|숙박|기차|열차|KTX|버스|택시|배편|페리|"
                           r"공연|마감|영업|오픈")
PAST = re.compile(r"어제|그제|그저께|아까|지난번|지난주")  # 지난 일 이야기는 일정 변화가 아니다
NEGATED = re.compile(r"(미루|당기|옮기|바꾸|취소하)지\s*(말|마|않)|그대로\s*(하자|가자|보자)"
                     r"|그대로(?:야|임|이야|예요|에요|래|다)?(?=[\s.!~]|$)")
# 취소를 부정하는 말: 취소로 읽지 않고("약속 취소 아냐 9시로 하자" → 9시 변경) 나머지는 그대로 읽는다
CANCEL_NEGATED = re.compile(r"취소(?:는|를|가|도)?\s*(?:안\s*(?:해|하|됐|돼|할)|하지\s*(?:마|말|않)|아냐|아니|아님|없)")
REFERS = {  # 기존 항목을 가리키는 말 → 항목 종류
    "appointment": re.compile(r"저녁|약속|밥|식사"),
    "ticket": re.compile(r"박물관|입장|전시"),
}
DAY_WORDS = {"오늘": 0, "내일": 1, "낼": 1, "모레": 2, "내일모레": 2, "낼모레": 2, "글피": 3}
DAY_RE = re.compile(r"(?:내일|낼)\s*모레|오늘|내일|낼(?=\s)|모레|글피")
WEEKDAY = re.compile(r"(다음\s*주|담주|이번\s*주)?\s*([월화수목금토일])요일")
MONTH_DAY = re.compile(r"(?:(\d{1,2})\s*월\s*)?(\d{1,2})\s*일(?!요일)")
# 시각이 둘 이상: "8시나 9시", "7~8시"처럼 고르지 못하면 단서로만. "8시 말고 9시"·"8시에서 9시로"는 마지막 시각
RANGE = re.compile(r"\d{1,2}\s*(?:시\s*)?[~\-]\s*\d{1,2}\s*시")
ALTERNATIVE = re.compile(r"^\s*(?:에\s*)?이?나(?:\s|$)|또는|아니면")
# 시각만 있고 가리키는 말이 없을 때, 약속 이야기로 볼 만한 말(없으면 "3시에 낮잠 잘래" 같은 사적 대화)
MEETISH = re.compile(r"보자|만나|볼까|어때|어떠|하자|로 해|로 하|미루|미뤄|미룰|당기|당겨|당길|옮기|옮겨|옮길|바꾸|바꿔|바꿨|바꿀|약속")
CLOCK = re.compile(r"(오전|오후|아침|점심|저녁|밤|새벽)?\s*(\d{1,2})\s*시(?!간)\s*(반|(\d{1,2})\s*분)?")  # "3시간"은 시각 아님
SHIFT = re.compile(r"(?:(\d+)\s*시간\s*(?:(반)|(\d+)\s*분)?|(\d+)\s*분)\s*(?:(?:정도|더|만)\s*)*"
                   r"(늦게|뒤로|미루|일찍|먼저|당겨|앞당)")
PLACE = re.compile(r"([가-힣A-Za-z]{1,15}(?:\s[가-힣A-Za-z]{1,15})?)\s*에서\s*(?:보자|만나)")
PM = ("오후", "저녁", "밤")
PERSONAL_PLACE = re.compile(r"네\s|네$|집|씨|님")  # "김철수네 집"처럼 사람 이름이 붙은 장소는 이름을 남기지 않는다
LATER = re.compile(r"미루|미뤄|미룰|늦게|뒤로")
EARLIER = re.compile(r"당기|당겨|당길|일찍|앞당|먼저")
PART_OF_DAY = {"저녁": (17, 24), "밤": (17, 24), "점심": (11, 15), "아침": (5, 11), "오전": (0, 12), "오후": (12, 24)}
# 한글 숫자: "여덟 시", "한 시간", "삼십 분" → 숫자로 바꿔 같은 규칙으로 읽는다
KOR_HOURS = {"열두": 12, "열한": 11, "열": 10, "아홉": 9, "여덟": 8, "일곱": 7, "여섯": 6, "다섯": 5,
             "네": 4, "세": 3, "두": 2, "한": 1}
KOR_MINUTES = {"오십": 50, "사십": 40, "삼십": 30, "이십": 20, "십오": 15, "십": 10, "오": 5}
_KOR_HOUR = re.compile(r"(?<![가-힣])(" + "|".join(KOR_HOURS) + r")\s*(?=시(?:간|반|에|로|까지|쯤|부터|정도|\s|$|[?!.,~]))")
_KOR_MIN = re.compile(r"(?<![가-힣])(" + "|".join(KOR_MINUTES) + r")\s*(?=분)")


def _digits(text: str) -> str:
    text = _KOR_HOUR.sub(lambda m: str(KOR_HOURS[m.group(1)]), text)
    return _KOR_MIN.sub(lambda m: str(KOR_MINUTES[m.group(1)]), text)


def has_schedule_words(text: str) -> bool:
    """channel_filter가 '일정 단서 없음(사적 대화)'으로 버리기 전에 쓰는 검사."""
    text = _digits(text)
    if PAST.search(text):  # 지난 일 이야기는 감지하지 않으니 통과시키지 않는다(#28 단서 규칙으로)
        return False
    refers = any(r.search(text) for r in REFERS.values())
    # "머리 바꿨어"(바꾸다만)·"3시에 낮잠 잘래"(시각만)는 일정 이야기가 아니다
    return bool(SHIFT.search(text) or (CLOCK.search(text) and (refers or MEETISH.search(text)))
                or (refers and (MOVE.search(text) or CANCEL.search(text))))


def detect(event: Event, state: TripState, agreed: dict[str, datetime] | None = None) -> ScheduleChange | None:
    """일정 변화가 있으면 결과, 없으면 None(기존 #28 처리로 넘어감).

    agreed: 대화에서 이미 확정됐지만 아직 반영(#33) 전인 시각 {항목 ID: 시각}. "30분 더 늦게"는 그 시각 기준으로 계산한다.
    """
    quote = getattr(event, "text", None) or ""
    text = _digits(quote)
    if PAST.search(text) or NEGATED.search(text) or DELAY_REPORT.search(text):
        return None
    clock, part, unsure = _pick_clock(text)
    shift = SHIFT.search(text)
    action = clock or shift or CANCEL.search(text) or MOVE.search(text)
    if OTHER_BOOKING.search(text) and _about_other_booking(text, action.start() if action else len(text)):
        return None
    zone = ZoneInfo(state.tz)
    sent = parse_aware(event.occurred_at).astimezone(zone)
    status = ("clue" if UNSETTLED.search(text) else "proposed" if PROPOSED.search(text)
              else "confirmed" if CONFIRMED.search(text) else "clue")
    cancel = CANCEL.search(text) and not CANCEL_NEGATED.search(text)
    day = _day(text, sent)
    who = getattr(event, "author", None)
    target, ambiguous = _target(text, state, sent, day)
    if ambiguous:  # 같은 날 약속이 여러 개라 어느 것인지 모름 → 단서로만, 아무것도 바꾸지 않는다
        return ScheduleChange(change="changed", status="clue", item="약속(여러 개 중 어느 것인지 불분명)",
                              who=who, quote=quote)

    if cancel and target is not None:
        when = _at(target, zone)
        if day is not None and when is not None and when.date() != day:  # "내일 약속 취소"인데 약속은 오늘
            return ScheduleChange(change="cancelled", status="clue", item=f"{_name(target)}(말한 날짜와 다름)",
                                  who=who, quote=quote)
        return ScheduleChange(change="cancelled", status=status, item_id=target.id, item=_name(target),
                              before=when, who=who, quote=quote)

    agreed = agreed or {}
    if target is not None and shift:
        before = _at(target, zone)  # 기록에 남는 '전'은 지금 일정
        # "30분 더 늦게"만 이미 확정된 변경 위에 더한다. "30분 늦게 보자"를 되풀이·맞장구쳐도 같은 변화 1건
        start = (agreed.get(target.id) if "더" in shift.group(0) else None) or before
        after = start + timedelta(minutes=_shift_minutes(shift)) if start else None
        return _change(target, before, after, status, who, quote, zone, start=start)

    if clock:
        place = PLACE.search(text)
        before = _at(target, zone) if target is not None else None
        start = (agreed.get(target.id) or before) if target is not None else None
        # 새 일정: 가리키는 항목이 없거나, 옮기자는 말 없이 다른 날짜·다른 장소를 말할 때
        other_day = day is not None and before is not None and day != before.date()
        other_place = place is not None and not _explicit(text, target)
        if target is None or (not MOVE.search(text) and (other_day or other_place)):
            if not (MEET.search(text) or PROPOSED.search(text) or CONFIRMED.search(text)):
                return None
            when = None if unsure else _clock_time(clock, day or sent.date(), zone, reference=None, part=part)
            label = place.group(1) if place and not PERSONAL_PLACE.search(place.group(1)) else "새 약속"
            return ScheduleChange(change="new", status=status if when else "clue", item=label, after=when,
                                  who=who, quote=quote)
        # 날짜는 원래 일정 기준("24시"를 두 번 말해도 같은 날 자정), 오전·오후 판단은 확정된 변경 기준
        when = None if unsure else _clock_time(clock, day or (before.date() if before else sent.date()), zone,
                                               reference=start, part=part)
        return _change(target, before, when, status, who, quote, zone, text, start=start)

    if target is not None and (MOVE.search(text) or LATE_CLUE.search(text)):
        # 바뀐다는 말은 있는데 시각을 못 읽음 → 단서로만 남기고 일정은 건드리지 않는다
        return ScheduleChange(change="changed", status="clue", item_id=target.id, item=_name(target),
                              before=_at(target, zone), who=who, quote=quote)
    return None


def _change(target: Item, before, after, status, who, quote, zone, text: str = "", start=None) -> ScheduleChange | None:
    start = start or before  # 방향 검사 기준: 이미 확정된 변경 시각(없으면 지금 일정)
    if after is None:
        status = "clue"
    elif before is not None and after == before:
        if start == before:
            return None  # 이미 그 시각 → 변화 없음
        # 확정된 변경(예: 9시)을 원래 시각(8시 45분)으로 되돌림 → 그것도 변화로 남겨야 다음 계산이 맞다
    elif start is not None and after != start and (
            (LATER.search(text) and after < start) or (EARLIER.search(text) and after > start)):
        status = "clue"  # "미루자"인데 더 이른 시각처럼 말과 방향이 반대 → 잘못 읽었을 수 있어 단서로만
    return ScheduleChange(change="changed", status=status, item_id=target.id, item=_name(target),
                          before=before, after=after, who=who, quote=quote)


def _target(text: str, state: TripState, sent: datetime, day) -> tuple[Item | None, bool]:
    """(가리키는 기존 항목, 여러 개라 불분명한지). 명시한 말이 없으면 그날 약속 하나를 고른다."""
    zone = ZoneInfo(state.tz)
    kind = next((k for k, words in REFERS.items() if words.search(text)), None)
    if kind is None and not (SHIFT.search(text) or LATE_CLUE.search(text)
                             or (CLOCK.search(text) and MEETISH.search(text))):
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
    """말한 날짜. 여러 번 말하면 마지막("오늘 말고 내일" → 내일)."""
    found = []  # (위치, 날짜)
    for m in DAY_RE.finditer(text):
        found.append((m.start(), (sent + timedelta(days=DAY_WORDS[re.sub(r"\s", "", m.group(0))])).date()))
    for m in WEEKDAY.finditer(text):
        want, today = "월화수목금토일".index(m.group(2)), sent.date()
        monday = today - timedelta(days=today.weekday())
        if m.group(1) and "이번" not in m.group(1):  # 다음 주·담주
            found.append((m.start(), monday + timedelta(days=7 + want)))
        elif m.group(1):  # 이번 주
            found.append((m.start(), monday + timedelta(days=want)))
        else:  # 요일만: 오늘 이후 가장 가까운 그 요일
            found.append((m.start(), today + timedelta(days=(want - today.weekday()) % 7)))
    for m in MONTH_DAY.finditer(text):
        day, year = int(m.group(2)), sent.year
        if m.group(1):  # "6월 30일". 이미 지난 달이면 내년
            month = int(m.group(1))
            if (month, day) < (sent.month, sent.day):
                year += 1
        else:
            month = sent.month
            if day < sent.day:  # 이미 지난 날짜면 다음 달 ("31일에 3일 보자" → 다음 달 3일)
                year, month = (year + 1, 1) if month == 12 else (year, month + 1)
        try:
            found.append((m.start(), sent.date().replace(year=year, month=month, day=day)))
        except ValueError:
            pass
    return max(found)[1] if found else None


def _pick_clock(text: str):
    """(쓸 시각, 오전·오후 말, 고를 수 없는지). 여러 시각이면 마지막(고친 시각), 오전·오후 말은 앞에서 물려받는다."""
    clocks = list(CLOCK.finditer(text))
    if not clocks:
        return None, None, False
    last = clocks[-1]
    part = next((c.group(1) for c in reversed(clocks) if c.group(1)), None)
    gap = text[clocks[0].end():last.start()]
    unsure = bool(RANGE.search(text) or (len(clocks) > 1 and ALTERNATIVE.search(gap)))
    return last, part, unsure


def _about_other_booking(text: str, pos: int) -> bool:
    """시각·취소 말 바로 앞의 주어가 다른 예약(비행기·숙소…)이면 True. "비행기 늦어서 저녁 9시로"는 저녁 약속."""
    before = text[:pos]
    other = max((m.end() for m in OTHER_BOOKING.finditer(before)), default=-1)
    ours = max((m.end() for r in REFERS.values() for m in r.finditer(before)), default=-1)
    if other < 0 and ours < 0:  # 앞에 주어가 없으면 문장 전체로
        return not any(r.search(text) for r in REFERS.values())
    return other > ours


def _clock_time(m: re.Match, day, zone, reference: datetime | None, part: str | None = None) -> datetime | None:
    hour = int(m.group(2))
    minute = 30 if m.group(3) == "반" else int(m.group(4) or 0)
    part = m.group(1) or part
    if hour > 24 or minute > 59:
        return None
    if hour == 24 or (hour == 12 and part == "밤"):  # 자정은 그날 밤이 지난 다음 날 00:00
        hour, day = 0, day + timedelta(days=1)
    elif hour == 12 and part in ("새벽", "오전"):
        hour = 0
    elif part in PM and hour < 12 or part == "점심" and hour < 6:
        hour += 12
    elif part is None and hour < 12 and reference is not None:
        # "8시"처럼 오전·오후가 없으면 기존 일정 시각에 가까운 쪽 (19:00 저녁 약속 → 20:00)
        am = datetime(day.year, day.month, day.day, hour, minute, tzinfo=zone)
        pm = am + timedelta(hours=12)
        return min((am, pm), key=lambda t: abs(t - reference))
    elif part is None and 1 <= hour <= 7:
        hour += 12  # 기준 일정이 없을 때 "7시에 보자"는 새벽보다 저녁으로 읽는다
    hour %= 24
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=zone)


def _shift_minutes(m: re.Match) -> int:
    if m.group(1):
        minutes = int(m.group(1)) * 60 + (30 if m.group(2) else int(m.group(3) or 0))
    else:
        minutes = int(m.group(4))
    return -minutes if m.group(5) in ("일찍", "먼저", "당겨", "앞당") else minutes


def _at(item: Item, zone) -> datetime | None:
    value = getattr(item, "at", None)
    return parse_aware(value).astimezone(zone) if value else None


def _name(item: Item) -> str:
    return getattr(item, "name", None) or item.id
