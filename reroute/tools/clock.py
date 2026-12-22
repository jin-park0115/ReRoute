"""사용자가 말한 시각 읽기. 채팅 수정·추가, "이미 바꿨어", 오전·오후 되묻기가 모두 이 파일을 쓴다.

같은 말을 자리마다 다르게 읽지 않게 하려고 모았다. 새 표현은 plain에 넣으면 모든 자리가 함께 읽는다.
업체·예약·항공 메일은 hhmm을 쓴다(pipeline/gmail·booking_sync, agent/booking_extract, personal_gmail).
동행 채널(gates/schedule_change·local_slack)은 말투가 달라 고르는 규칙은 따로 두고, 숫자 바꾸기(digits)와
짐작할 것이 없는 시각(hour24·on)을 같이 쓴다. 비교는 tests/test_one_answer.py.
"""

import re
from datetime import date, datetime, timedelta
from itertools import pairwise

CLOCK = r"(오전|오후|저녁|밤|새벽)?\s*(\d{1,2})\s*시(?!간)\s*(반|(-?\d{1,2})\s*분)?"  # '1시간'은 시각이 아니다. '0시 -10분'은 plain이 쓴 "0시 10분 전"

# 한글 숫자: "여덟 시", "한 시간", "삼십 분" → 숫자로 바꿔 같은 규칙으로 읽는다
KOR_HOURS = {"열두": 12, "열한": 11, "열": 10, "아홉": 9, "여덟": 8, "일곱": 7, "여섯": 6, "다섯": 5,
             "네": 4, "세": 3, "두": 2, "한": 1}
KOR_MINUTES = {"오십": 50, "사십": 40, "삼십": 30, "이십": 20, "십오": 15, "십": 10, "오": 5}
_KOR_HOUR = re.compile(r"(?<![가-힣])(" + "|".join(KOR_HOURS) + r")\s*(?=시(?:간|반|에|로|까지|쯤|부터|정도|\s|$|[?!.,~]))")
_KOR_MIN = re.compile(r"(?<![가-힣])(" + "|".join(KOR_MINUTES) + r")\s*(?=분)")
# 채팅에서만 더 읽는 모양: "일곱시였는데", "일곱 시 약속을"은 위에서 읽는다. "한시름"·"네 시작"은 시각이 아니다
_KOR_HOUR_CHAT = re.compile(r"(?<![가-힣])(" + "|".join(KOR_HOURS) + r")\s*(?=시(?:였|이었|인데|이던|짜리|예약|약속|픽업))")
_COLON = re.compile(r"(?<![\d:])(\d{1,2}):([0-5]\d)(?![\d:])")
_NOON = re.compile(r"(?<![가-힣])(정오|자정)(?=\s|$|[에으로까지쯤,.!?~])")
_AMPM = re.compile(r"(?<![A-Za-z])([ap])\.?m\.?\s*(?=\d{1,2}\s*(?:시(?!간)|:[0-5]\d))", re.IGNORECASE)
_AMPM_AFTER = re.compile(r"(?<![\d:])(\d{1,2}(?:\s*시(?:\s*(?:반|\d{1,2}\s*분))?|:[0-5]\d)?)\s*([ap])\.?m\.?(?![A-Za-z])", re.IGNORECASE)
_HALF = re.compile(r"(?:오전|오후|저녁|밤|새벽|아침)\s*$")
_DAYTIME = re.compile(r"(?<![가-힣])낮\s*(?=(\d{1,2})\s*시(?!간))")
_BEFORE = re.compile(r"(?:(오전|오후|저녁|밤|새벽)\s*)?(?<!\d)(\d{1,2})시\s*(\d{1,2})\s*분\s*전(?=(?:에|으로|까지)?(?![가-힣]))")
_MAIL = re.compile(r"(?:(오전|오후|저녁|밤|새벽|아침|점심|낮)\s*)?(?<![\d:])(\d{1,2})(?::([0-5]\d)(?![\d:])|\s*시(?!간)(?:\s*(반|(\d{1,2})\s*분))?)")
_SHARP = re.compile(r"(시|분|반)\s*정각")


def digits(text: str) -> str:
    """한글 숫자와 영어 오전·오후를 바꾼다: "여덟 시" → "8시", "PM 9:30"·"9:30 pm" → "오후 9:30"."""
    def half(letter: str) -> str:
        return "오전" if letter.lower() == "a" else "오후"

    def after(m: re.Match) -> str:
        said = m[1] if "시" in m[1] or ":" in m[1] else f"{m[1]}시"  # "9pm"
        return m[0] if _HALF.search(m.string[:m.start()]) else f"{half(m[2])} {said}"  # "오전 9시 PM 회의"는 그대로

    text = _KOR_HOUR.sub(lambda m: str(KOR_HOURS[m.group(1)]), text)
    text = _KOR_MIN.sub(lambda m: str(KOR_MINUTES[m.group(1)]), text)
    return _AMPM_AFTER.sub(after, _AMPM.sub(lambda m: half(m[1]) + " ", text))


def _before(m: re.Match) -> str:
    """"7시 10분 전" → "6시 50분". 12시 앞은 오전·오후가 바뀐다.
    0시 앞은 날짜까지 바뀌므로 "0시 -10분"으로 남긴다: 날짜를 정한 뒤에 on이 뺀다("내일 0시 10분 전"은 오늘 23:50)."""
    word, hour, minute = m[1], int(m[2]), int(m[3])
    if not 1 <= minute <= 59:
        return m[0]
    if hour == 0 or hour == 12 and word in ("오전", "새벽"):
        return f"{word} " * bool(word) + f"{m[2]}시 -{minute}분"
    if hour == 12 and word in ("오전", "오후"):
        word = "오전" if word == "오후" else "오후"
    early = 12 if hour == 1 else hour - 1
    return f"{word} " * bool(word) + f"{early:0{len(m[2]) if m[2][0] == '0' else 1}d}시 {60 - minute}분"


def plain(text: str) -> str:
    """시각을 CLOCK이 읽는 한 가지 모양으로 쓴다: "9:30"·"정오"·"일곱 시"·"PM 9시"·"낮 2시". 두 번 불러도 같다."""
    text = _KOR_HOUR_CHAT.sub(lambda m: str(KOR_HOURS[m[1]]), digits(text))
    text = _COLON.sub(lambda m: f"{m[1]}시" + (f" {int(m[2])}분" if int(m[2]) else ""), text)
    text = _NOON.sub(lambda m: "오후 12시" if m[1] == "정오" else "밤 12시", text)
    text = _DAYTIME.sub(lambda m: "오전 " if int(m[1]) in (10, 11) else "오후 ", text)
    return _SHARP.sub(r"\1", _BEFORE.sub(_before, text))


def hhmm(text: str) -> str:
    """메일 글의 분명한 시각을 "20:30"으로 쓴다: "오후 8시 30분"·"8:30 PM"·"20시 30분"·"정오". 메일을 읽는 자리는 모두 이 함수를 쓴다.
    오전·오후를 모르는 "8시"·"8:30"은 그대로 둔다. "밤 12시"·"자정"은 그날 밤이 지난 "24:00"이다(local_time이 다음 날로). "밤 1시"는 "01:00"이고 날짜는 부르는 쪽이 정한다."""
    def write(m: re.Match) -> str:
        part, hour, minute = m[1], int(m[2]), 30 if m[4] == "반" else int(m[3] or m[5] or 0)
        if minute > 59 or hour > 24 or not part and (m[3] or hour < 13):
            return m[0]
        if part == "밤" and hour in (12, 0, 1, 2, 3, 4):
            hour = hour % 12 or (0 if minute else 24)
        elif part and hour <= 12 and not (part in ("낮", "점심") and hour in (10, 11)):
            hour = hour % 12 + (0 if part in ("오전", "새벽", "아침") else 12)
        return f"{hour:02d}:{minute:02d}"

    return _MAIL.sub(write, _NOON.sub(lambda m: "낮 12시" if m[1] == "정오" else "밤 12시", digits(text)))


def find(text: str, hour: int | None = None) -> re.Match | None:
    """말한 시각. 여럿이면 바꿀 시각("8시 약속을 9시로"의 9시), 그런 말이 없으면 처음 시각.
    hour: 이미 읽은 시각. 한 문장에 요청이 둘이면 그 시각을 말한 곳을 찾는다."""
    clocks = list(re.finditer(CLOCK, text))
    if hour is not None:
        clocks = [m for m in clocks if int(m[2]) % 12 == hour % 12] or clocks
    return next((m for m in reversed(clocks) if re.match(r"\s*(?:으로|로)", text[m.end():])), clocks[0] if clocks else None)


def target(text: str) -> re.Match | None:
    """새 시각. "8시 약속을 9시까지 미뤄줘"·"7시에서 9시로 바꿨어"의 9시. 여럿인데 어느 쪽인지 모르면 None(다시 묻는다)."""
    clocks = list(re.finditer(CLOCK, text))
    if any(re.fullmatch(r"\s*[~\-]\s*", text[a.end():b.start()]) for a, b in pairwise(clocks)):
        return None  # "10시~11시로": 시작인지 끝인지 모른다
    to = [m for m in clocks if re.match(r"\s*(?:으로|로|까지)", text[m.end():])]
    # 옛 시각을 가리키는 말이 붙은 것을 뺀 나머지
    old = r"\s*(?:에서|부터|에\s*(?:있|잡|하)|였|이었|인\s|짜리|(?:예약|약속|일정|픽업|체크인)(?!\s*(?:으로|로)))"
    rest = [m for m in clocks if not re.match(old, text[m.end():])]
    return next((group[0] for group in (to, rest, clocks) if len(group) == 1), None)


def hour24(m: re.Match) -> tuple[int, int] | None:
    """(시, 분). '오후 13시'처럼 맞지 않는 말은 None. 12시간제: 오전 12시 = 00시, 오후 12시 = 12시.
    '내일 밤 12시'·'자정'·'밤 1시'는 그날 밤이 지난 때라 24 이상으로 돌려준다(on이 다음 날로 옮긴다)."""
    hour, minute = int(m[2]), 30 if m[3] == "반" else int(m[4] or 0)
    if m[1]:
        if hour > 12:
            return None
        if m[1] == "밤" and hour in (12, 0, 1, 2, 3, 4):
            hour = 24 + hour % 12
        else:
            hour = hour % 12 + (12 if m[1] in ("오후", "저녁", "밤") else 0)
    return (hour, minute) if (hour <= 24 or m[1]) and minute <= 59 else None


def on(day: datetime, said: tuple[int, int], named: bool = True) -> datetime:
    """그 날짜에 hour24로 읽은 시각. day의 시각은 말하는 때(또는 원래 일정의 시각)다.
    named: "내일 0시"처럼 앞날을 말했는지. 말하지 않은 "0시로 미뤄줘"는 지나간 0시가 아니라 다가올 0시다."""
    hour, minute = said
    if hour == 0 and not named:
        hour = 24
    if hour > 24 and day.hour < 5:
        hour -= 24  # 새벽에 말한 "밤 1시"는 지금 이 밤이다
    return day.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(hours=hour, minutes=minute)


def fits(m: re.Match, at: datetime) -> bool:
    """말한 시각이 at을 가리킬 수 있는지. 오전·오후 없는 "9시"는 09:00과 21:00 어느 쪽이든 되고,
    "21시"·"0시"·"09시"처럼 24시간으로 쓴 말은 표기와 관계없이 그 시각만 된다."""
    said = hour24(m)
    if said is None:
        return False
    minutes, clock = said[0] * 60 + said[1], at.hour * 60 + at.minute
    either = not m[1] and m[2][0] != "0" and int(m[2]) <= 12
    return minutes % 1440 == clock or either and minutes % 720 == clock % 720


def _other_half(m: re.Match, at: datetime) -> bool:
    """오전·오후를 말하지 않은 "09:30"이 21:30일 수 있는지. 동의를 볼 때(fits)는 쓰지 않는다: "09시 좋아"는 21시 제안에 대한 동의가 아니다."""
    said = hour24(m)
    return bool(said) and not m[1] and int(m[2]) <= 12 and (said[0] * 60 + said[1] - at.hour * 60 - at.minute) % 720 == 0


_MOVE = re.compile(r"(미루|미뤄|미뤘|미룰|미룬|미룸|늦추|늦춰|늦췄|늦출|늦춘|늦춤)|(?:당기|당겨|당겼|당길|당긴|당김|땡기|땡겨|땡겼|땡김)")
_TO_CLOCK = re.compile(CLOCK + r"\s*(?:으로|로|까지|쯤|에)*\s*(?:좀|더|만)?\s*$")


def against(text: str, at: datetime, old: datetime) -> bool:
    """"20:00으로 미뤄줘"인데 원래가 20:45처럼, 새 시각이 말한 방향과 반대이거나 그대로인지.
    채팅·이미 바꿨다는 말·동행 채널·로컬 모델이 모두 이 함수로 본다. 방향을 말하지 않았으면("바꿔줘") False."""
    text = plain(text)
    moves = list(_MOVE.finditer(text))
    if near := [(m, c) for m in moves if (c := _TO_CLOCK.search(text[:m.start()]))]:
        # 시각 바로 뒤의 말이 먼저다. 요청이 둘이면("약속 20시로 당기고 렌터카 21시로 미뤄줘") 이 시각에 붙은 말만 본다
        # "09:30"도 이미 지났으면 21:30으로 읽는다(chat.halves). 읽은 시각이 그대로 맞는 말이 없으면 12시간 다른 말까지 같은 시각으로 본다
        said = [m for m, c in near if fits(c, at)] or [m for m, c in near if _other_half(c, at)]
    else:  # "비행기 미뤄져서 약속 20시로", "회의 미뤄서"는 이유다
        said = [m for m in moves if not re.match(r"지|져|졌|진|서", text[m.end():])]
    said = [m for m in said if not re.match(r"지\s*(?:말|마|않)", text[m.end():])]  # "20시로 당기지 말고"
    return bool(said) and (at <= old if said[-1][1] else at >= old)


def in_clock(text: str, start: int, at: datetime | None, day: date | None = None) -> bool:
    """"21시 30분 미뤄줘"의 "30분"(start)이 옮길 양이 아니라 새 시각의 분인지. at: 그 일정의 지금 시각, day: 말한 날짜.
    원래 21:00인 일정이면 "21시 일정을 30분"이라는 말이다. 채팅과 동행 채널이 같이 쓴다."""
    head = re.search(r"(?:(오전|오후|저녁|밤|새벽|아침)\s*)?(\d{1,2})\s*시\s*(-)?$", text[:start])
    if not head:
        return False
    if head[3] or at is None or day is not None and day != at.date():
        return True
    said = re.fullmatch(CLOCK, f"{'오전' if head[1] == '아침' else head[1] or ''} {head[2]}시".strip())
    return at.minute != 0 or not fits(said, at)
