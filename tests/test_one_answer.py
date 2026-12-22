"""같은 물음에는 어디서 물어도 답이 하나여야 한다.

리뷰에서 거듭 나온 오류는 대부분 한 자리만 고치고 같은 일을 하는 다른 자리를 두고 온 것이었다. 기능을 하나씩 보는
테스트로는 잡히지 않아, 여기서는 자리끼리 비교한다.
- 시각: 같은 말을 채팅 수정·채팅 추가·"바꿨어"·동행 채널에 넣어 같은 시각으로 읽는지. 새 표현은 WORDS에 한 줄 넣는다.
- 메일: 업체 변경 메일·예약 메일·항공 공지가 같은 시각을 읽는지. 새 표현은 MAIL_WORDS에 넣는다.
- 위험: 일정을 바꾸는 길마다 화면·채팅·알림·지각 신고가 새로 계산한 값과 같은지. 새 길은 PATHS에 넣는다.
"""

from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from test_booking_sync import mail
from test_chat import client  # noqa: F401
from test_slack_cards import change, confirm, notice, room  # noqa: F401
from test_trip_memory import (  # noqa: F401
    _add,
    _delayed,
    db,
    personal_inbox,
    trip,
)

from reroute import api, personal_gmail, trip_memory
from reroute.agent import booking_extract, chat, chat_sequence
from reroute.gates import channel_filter, local_slack, schedule_change
from reroute.pipeline import booking_sync, gmail
from reroute.tools import calc, clock
from reroute.tools.booking_trip import build_trip
from reroute.tools.loader import load_trip_state
from reroute.tools.timeutil import local_time
from reroute.types import Event, Item

SEOUL = ZoneInfo("Asia/Seoul")
NOW = datetime(2027, 5, 24, 12, tzinfo=SEOUL)
TOMORROW = NOW.date() + timedelta(days=1)
ASK = "묻기"  # 오전인지 오후인지 되묻는다
WORDS = {
    "오전 9시": "09:00", "오후 9시": "21:00", "21시": "21:00", "0시": "00:00", "오후9시": "21:00",
    "21:30": "21:30", "09:30": "09:30", "오후 9:30": "21:30", "오후 9시 반": "21:30", "오후 9시30분": "21:30",
    "아침 9시": "09:00", "아침 8시 반": "08:30", "낮 2시": "14:00", "낮 12시": "12:00", "점심 1시": "13:00",
    "저녁 8시": "20:00", "밤 11시": "23:00", "새벽 1시": "01:00", "오후 12시": "12:00", "오전 12시": "00:00",
    "정오": "12:00", "자정": "00:00 다음 날", "밤 12시": "00:00 다음 날", "24시": "00:00 다음 날", "밤 1시": "01:00 다음 날", "오후 아홉 시": "21:00", "오후 아홉시 반": "21:30", "저녁 일곱시": "19:00",
    "PM 9시": "21:00", "9:30 PM": "21:30", "9:30 pm": "21:30", "PM 9:30": "21:30", "9pm": "21:00", "am 9시": "09:00", "09시 30분": "09:30", "오후 9시 정각": "21:00",
    "오후 7시 10분 전": "18:50", "저녁 일곱시 십분 전": "18:50", "오후 1시 10분 전": "12:50", "오후 12시 10분 전": "11:50",
    "0시 10분 전": "23:50 전날", "00시 10분 전": "23:50 전날", "오전 12시 10분 전": "23:50 전날", "새벽 12시 10분 전": "23:50 전날",
    "밤 12시 10분 전": "23:50", "자정 10분 전": "23:50", "24시 10분 전": "23:50", "정오 10분 전": "11:50", "낮 12시 10분 전": "11:50",
    "새벽 1시 10분 전": "00:50", "밤 1시 10분 전": "00:50 다음 날", "밤 0시": "00:00 다음 날",
    "9시": ASK, "9:30": ASK, "아홉 시": ASK, "9시 반": ASK,
}

def _to(word: str) -> str:
    return word + ("으로" if word[-1] in "반분각정오전" and word != "정오" else "로")


def _hm(at: str, day: int = 25) -> str:
    """시각. 말한 날(내일 25일)의 다음 날이나 전날이면 그렇게 적는다."""
    return at[11:16] + {day: "", day + 1: " 다음 날", day - 1: " 전날"}[int(at[8:10])]


def _msg(text: str, n: int = 0, at: str | None = None) -> Event:
    return Event(event_id=f"EVT-{n}", source="slack", source_record_id=f"C/{n}", trip_id="TRIP-JEJU-01", type="channel_message",
                 occurred_at=at or (NOW + timedelta(minutes=n)).isoformat(), text=text, author=f"동행자{'AB'[n % 2]}")


def _state():
    state = load_trip_state()
    state.items = [i for i in state.items if i.type != "ticket"]
    return state


def _said_edit(word):
    out = chat.reply(f"약속 내일 {_to(word)} 바꿔줘", _state(), None, NOW)
    return ASK if chat.asks_half(out) else _hm(out["card"]["action"]["changes"]["at"])


def _said_add(word):
    out = chat.reply(f"내일 {word} 카페 추가해줘", _state(), None, NOW)
    if chat.asks_half(out):
        return ASK
    item = out["card"]["action"]["item"]
    assert item["name"] == "카페", item["name"]
    return _hm(item["at"])


def _said_first_of_two(word):
    text, state = f"내일 {word} 카페 추가하고 약속 30분 늦춰줘", _state()
    pair = chat_sequence.split_request(text, state, NOW)
    if ask := chat_sequence.unclear_half(text, pair, state, NOW):
        assert chat.asks_half(ask)
        return ASK
    return _hm(pair[0].at)


def _said_claim(word):
    state, text = _state(), f"렌터카 {_to(word)} 바꿨어"
    car = next(i for i in state.items if i.type == "rental")
    car.opens = car.closes = None  # 영업시간으로 한쪽을 고르지 않게
    car.pickup_at = "2027-05-24T17:45:00+09:00"  # 말한 시각과 같으면 적을 것이 없다
    claims = {}
    booking_sync.user_claim(text, state, claims, NOW - timedelta(days=1))
    full, ask = chat.settle_half(text, claims[car.id]["claimed"]["value"], state, car, NOW - timedelta(days=1))
    if ask:
        return ASK
    booking_sync.user_claim(full, state, claims, NOW)
    return _hm(claims[car.id]["claimed"]["value"], 24)


def _said_channel(word):
    """동행 채널 규칙: 감지기를 통째로 지난다."""
    found = schedule_change.detect(_msg(f"내일 {word}에 카페에서 보자"), _state())
    return _hm(found.after.isoformat())


def _said_channel_phrase(word):
    """로컬 모델이 옮긴 구절을 코드가 읽는 자리."""
    dinner = next(i for i in _state().items if i.id == "APT-1")
    return _hm(local_slack.from_phrase(dinner, f"내일 {_to(word)}", NOW, SEOUL).isoformat())


@pytest.mark.parametrize("word", WORDS)
def test_every_reader_reads_the_same_clock(word):
    read = {f.__name__: f(word) for f in (_said_edit, _said_add, _said_claim)}
    if word not in ("아침 9시", "아침 8시 반", "점심 1시"):  # 두 요청 규칙은 이 말을 받지 않고 다시 묻는다
        read["_said_first_of_two"] = _said_first_of_two(word)
    if WORDS[word] != ASK:  # 동행 채널은 되묻지 않고 맥락으로 정한다
        read |= {f.__name__: f(word) for f in (_said_channel, _said_channel_phrase)}
    want = dict.fromkeys(read, WORDS[word])
    if word in ("0시", "오전 12시"):  # "바꿨어" 문장에는 "내일"이 없다: 지나간 0시가 아니라 다가올 0시
        want["_said_claim"] = "00:00 다음 날"
    if WORDS[word] == "23:50 전날":
        want["_said_claim"] = "23:50"
    if word == "새벽 1시 10분 전":
        want["_said_claim"] = "00:50 다음 날"
    assert read == want


@pytest.mark.parametrize("word", ["0시", "24시", "자정", "밤 12시", "오전 12시"])
def test_midnight_without_a_day_is_the_coming_one(word):
    edit = chat.reply(f"약속 {_to(word)} 미뤄줘", _state(), None, NOW)["card"]["action"]["changes"]["at"]
    found = schedule_change.detect(_msg(f"저녁 약속 {_to(word)} 미루자"), _state())
    assert edit[:16] == found.after.isoformat()[:16] == "2027-05-25T00:00"


@pytest.mark.parametrize("text,at", [("약속 09:30로 미뤄줘", "24T21:30"), ("약속 내일 09:30로 미뤄줘", "25T09:30"),
                                     ("저녁 약속 내일 09:30로 미뤄줘", "25T21:30")])
def test_leading_zero_is_morning_unless_past_or_evening(text, at):
    edit = chat.reply(text, _state(), None, NOW)["card"]["action"]["changes"]["at"]
    found = schedule_change.detect(_msg(text.replace("미뤄줘", "미루자")), _state())
    assert edit[8:16] == found.after.isoformat()[8:16] == at


def test_small_hours_said_in_the_small_hours_is_tonight():
    late = datetime(2027, 5, 25, 0, 30, tzinfo=SEOUL)
    added = chat.reply("밤 1시 야식 추가해줘", _state(), None, late)["card"]["action"]["item"]["at"]
    found = schedule_change.detect(_msg("밤 1시에 편의점에서 보자", at=late.isoformat()), _state())
    assert added[:16] == found.after.isoformat()[:16] == "2027-05-25T01:00"


@pytest.mark.parametrize("answer,agreed", [
    ("오전 9시 좋아", False), ("am 9시 좋아", False), ("09:00 좋아", False), ("새벽 9시 좋아", False),
    ("9시 좋아", True), ("오후 9시 좋아", True), ("pm 9시 좋아", True), ("21:00 좋아", True), ("밤 9시 좋아", True),
])
def test_agreement_must_name_the_proposed_half_of_the_day(answer, agreed):
    state = _state()
    assert channel_filter.handle(_msg("저녁 약속 9시로 미룰까?", 0), state).decision == "change_proposed"
    decision = channel_filter.handle(_msg(answer, 1), state).decision
    assert (decision == "change_confirmed") == agreed, decision


@pytest.mark.parametrize("day,date", [("내일", 25), ("모레", 26), ("5월 27일", 27)])
@pytest.mark.parametrize("word,back", [("0시 10분 전", 1), ("오전 12시 10분 전", 1), ("새벽 12시 10분 전", 1), ("밤 12시 10분 전", 0), ("밤 0시 10분 전", 0), ("자정 10분 전", 0)])
def test_minutes_before_midnight_moves_the_day_once(day, date, word, back):
    """상재 #364 리뷰: "내일 0시 10분 전"이 하루 뒤로 잡혔다. 두 번 당겨도 안 된다."""
    want = f"{date - back}T23:50"
    if day != "5월 27일":  # 채팅은 오늘·내일·모레만 읽는다
        assert chat.reply(f"{day} {word} 카페 추가해줘", _state(), None, NOW)["card"]["action"]["item"]["at"][8:16] == want
    assert schedule_change.detect(_msg(f"{day} {word}에 카페에서 보자"), _state()).after.isoformat()[8:16] == want
    dinner = next(i for i in _state().items if i.id == "APT-1")
    assert local_slack.from_phrase(dinner, f"{day} {word}으로", NOW, SEOUL).isoformat()[8:16] == want


def _agreed(proposal, answer):
    state = _state()
    assert channel_filter.handle(_msg(f"약속 {proposal} 옮기자", 0), state).decision == "change_proposed"
    return channel_filter.handle(_msg(f"{answer} 좋아", 1), state).decision == "change_confirmed"


@pytest.mark.parametrize("hour", range(13, 24))
def test_24_hour_clock_agrees_only_with_that_hour(hour):
    """상재 #364 리뷰: "21시 좋아"가 오전 9시 제안의 동의로 잡혔다. 표기를 바꾸고 제안·대답을 바꿔도 같아야 한다."""
    ways = [f"{hour}시", f"{hour}:00", f"오후 {hour - 12}시"]
    for way in ways:
        assert _agreed(f"내일 {hour}시로", way) and _agreed(f"내일 오후 {hour - 12}시로", way), way
        assert not _agreed(f"내일 오전 {hour - 12}시로", way), way
    for way in (f"오전 {hour - 12}시", *([f"{hour - 12:02d}:00"] if hour < 22 else [])):  # "10:00"은 밤에도 쓴다
        assert _agreed(f"내일 오전 {hour - 12}시로", way) and not _agreed(f"내일 {hour}시로", way), way
    assert _agreed(f"내일 오전 {hour - 12}시로", f"{hour - 12}시") and _agreed(f"내일 {hour}시로", f"{hour - 12}시")


@pytest.mark.parametrize("proposal,answer,agreed", [
    ("내일 정오로", "정오", True), ("내일 정오로", "12시", True), ("내일 정오로", "자정", False), ("내일 오전 9시로", "정오", False),
    ("오늘 밤 12시로", "자정", True), ("오늘 밤 12시로", "오늘 밤 12시", True), ("오늘 밤 12시로", "정오", False),
    ("오늘 밤 12시로", "내일 0시", True), ("오늘 밤 12시로", "내일 밤 12시", False),
    ("내일 21시 30분으로", "21시 30분", True), ("내일 21시 30분으로", "21시", False), ("내일 오전 9시 30분으로", "21시 반", False),
    ("내일 오후 6시 50분으로", "7시 10분 전", True), ("내일 오후 7시 10분으로", "7시 10분 전", False),
    ("내일 오후 1시로", "점심 1시", True), ("내일 21시로", "아침 9시", False), ("내일 오후 3시로", "3시간 뒤", False),
])
def test_agreement_reads_the_same_clock(proposal, answer, agreed):
    assert _agreed(proposal, answer) == agreed


@pytest.mark.parametrize("at,text,chat_at,channel", [
    # 상재 #364 리뷰: 시각의 분을 옮길 양으로 읽었다
    ("24T20:45", "내일 21:30 미", "25T21:30", "25T21:30"), ("24T20:45", "내일 21:30으로 미", "25T21:30", "25T21:30"),
    ("24T20:45", "내일 21시 30분 미", "25T21:30", "25T21:30"), ("24T20:45", "21시 30분 미", "24T21:30", "24T21:30"),
    ("24T20:45", "오후 9시 30분 미", "24T21:30", "24T21:30"), ("24T20:45", "내일 0시 10분 전 미", "24T23:50", "24T23:50"),
    ("24T20:45", "30분 미", "24T21:15", "24T21:15"), ("24T20:45", "30분 당", "24T20:15", "24T20:15"),
    ("24T20:45", "1시간 30분 미", "24T22:15", "24T22:15"),
    # 원래가 21:00이면 "21시 약속을 30분"이라는 말이다
    ("24T21:00", "21시 30분 미", "24T21:30", "24T21:30"), ("24T21:00", "21시 30분 당", "24T20:30", "24T20:30"),
    ("24T21:00", "9시 30분 당", "24T20:30", "24T20:30"), ("24T21:00", "내일 21시 30분 미", "25T21:30", "25T21:30"),
    ("25T21:00", "내일 21시 30분 당", "25T20:30", "25T20:30"), ("25T21:00", "내일 오전 9시 30분 미", None, "25T09:30"),
    # 당기자면서 더 늦은 시각을 말했다: 채팅은 다시 묻고 채널은 확정하지 않는다
    ("24T20:45", "21시 30분 당", None, "24T21:30"), ("24T20:45", "9시 30분 당", None, "24T21:30"), ("24T21:00", "21:30 당", None, "24T21:30"),
])
def test_minutes_of_a_clock_are_not_an_amount_to_move(at, text, chat_at, channel):
    state = _state()
    next(i for i in state.items if i.id == "APT-1").at = f"2027-05-{at}:00+09:00"
    head, verb = text[:-1], text[-1]
    out = chat.reply(f"약속 {head}{'미뤄줘' if verb == '미' else '당겨줘'}", state, None, NOW)
    assert (out["card"] and out["card"]["action"]["changes"]["at"][8:16]) == chat_at, out["reply"]
    if chat_at is None:
        assert "시각을 다시 알려 주세요" in out["reply"]
    said = f"저녁 약속 {head}{'미루자' if verb == '미' else '당기자'}"
    found = schedule_change.detect(_msg(said), state)
    assert found.after.isoformat()[8:16] == channel
    if chat_at is None:
        assert found.status == "clue"
    dinner = next(i for i in state.items if i.id == "APT-1")
    for phrase, whole in ((said, ""), (said[said.index(head):], said)):
        assert local_slack.from_phrase(dinner, phrase, NOW, SEOUL, whole).isoformat()[8:16] == channel


BACKWARD = [  # 상재 #364 리뷰: 정각이거나 "으로"가 붙으면 방향 확인이 빠졌다. 원래 20:45
    (f"{clock_}{to} {verb}", at, wrong)
    for clock_, at in (("20:30", "24T20:30"), ("20:00", "24T20:00"), ("20시", "24T20:00"), ("오후 8시", "24T20:00"), ("8시", "24T20:00"),
                       ("21:30", "24T21:30"), ("21:00", "24T21:00"), ("9시", "24T21:00"), ("9시 반", "24T21:30"),
                       # 앞에 0이 붙어도 이미 지난 아침이면 저녁으로 읽는다(상재 #364 리뷰: 방향 확인만 아침으로 봐서 빠졌다)
                       ("09:30", "24T21:30"), ("08:30", "24T20:30"), ("09시", "24T21:00"), ("08시 30분", "24T20:30"),
                       ("내일 20:00", "25T20:00"), ("내일 21시 30분", "25T21:30"), ("자정", "25T00:00"))
    for to in ("", "으로", "까지") for verb in ("미", "당")
    for wrong in [(at < "24T20:45") == (verb == "미")]]


@pytest.mark.parametrize("words,at,wrong", BACKWARD)
def test_a_time_against_the_said_direction_is_asked_again(words, at, wrong):
    head, verb = words[:-1], words[-1]
    out = chat.reply(f"약속 {head}{'미뤄줘' if verb == '미' else '당겨줘'}", _state(), None, NOW)
    if wrong:
        assert out["card"] is None and "시각을 다시 알려 주세요" in out["reply"]
    else:
        assert out["card"]["action"]["changes"]["at"][8:16] == at
    # 이미 바꿨다는 말(동행 채널): 방향이 반대면 확정하지 않는다
    if "까지" not in head:
        found = schedule_change.detect(_msg(f"저녁 약속 {head}{'미뤘어' if verb == '미' else '당겼어'}"), _state())
        assert found.after.isoformat()[8:16] == at and found.status == ("clue" if wrong else "confirmed")


def test_no_way_of_writing_a_time_skips_the_direction_check():
    """시각을 어떻게 쓰든, 채팅 카드와 적어 두는 예약 시각은 말한 방향과 반대로 가지 않는다."""
    old, wrong = datetime.fromisoformat("2027-05-24T20:45:00+09:00"), []
    words = [w for h in range(1, 13) for z in {str(h), f"{h:02d}"} for w in (f"{z}시", f"{z}:30", f"{z}시 반", f"{z}시 10분 전")]
    for word in [*words, *WORDS]:
        for to in ("으로", "까지", ""):
            for verb, late in (("미뤄줘", True), ("당겨줘", False)):
                out = chat.reply(f"약속 {word}{to} {verb}", _state(), None, NOW)
                shown = [out["card"]["action"]["changes"].get("at")] if out["card"] else []
                state, kept = _state(), {}
                car = next(i for i in state.items if i.id == "CAR-1")
                car.pickup_at = old.isoformat()
                booking_sync.user_claim(f"렌터카 {word}{to} {'미뤘어' if late else '당겼어'}", state, kept, NOW)
                shown += [kept["CAR-1"]["claimed"]["value"]] if kept and not chat.halves(word, kept["CAR-1"]["claimed"]["value"], state, car, NOW) else []
                wrong += [(word, to, verb, at) for at in shown if at and (datetime.fromisoformat(at) > old) != late]
    assert not wrong


@pytest.mark.parametrize("said,wrong", [("09시로 당겼어", True), ("08시로 미뤘어", True), ("09시로 미뤘어", False), ("8시로 미뤘어", True), ("9시로 미뤘어", False), ("9시로 당겼어", True), ("8시로 당겼어", False)])
def test_gemma_does_not_confirm_against_the_said_direction(monkeypatch, said, wrong):
    text, state = f"저녁 약속 {said}", _state()
    label = local_slack.Label(decision="confirmed", item="APT-1", when=said.split("로")[0], after=None, quote=said, done=said)
    monkeypatch.setattr(local_slack, "enabled", lambda: True)
    monkeypatch.setattr(local_slack, "ask", lambda *_: label)
    for rule in (schedule_change.detect(_msg(text), state), None):  # 규칙이 읽었을 때와 못 읽었을 때
        found = local_slack.review(_msg(text), state, rule)
        assert (found.status == "clue") == wrong


@pytest.mark.parametrize("said,claimed", [
    ("20:00으로 미뤘어", "24T20:00"), ("18:00으로 미뤘어", None), ("18시로 당겼어", "24T18:00"), ("21시로 당겼어", None),
    ("내일 18시로 미뤘어", "25T18:00"), ("내일 18시로 당겼어", None), ("18시로 바꿨어", "24T18:00")])
def test_a_claimed_booking_time_against_the_said_direction_is_not_written(said, claimed):
    kept: dict = {}
    reply = booking_sync.user_claim(f"렌터카 {said}", _state(), kept, NOW)  # 원래 19:00
    assert (kept["CAR-1"]["claimed"]["value"][8:16] if kept else None) == claimed
    assert claimed or "다시 알려 주세요" in reply


@pytest.mark.parametrize("text,at,wrong", [
    ("약속 20시로 당기고 렌터카 21시로 미뤄줘", "24T20:00", False), ("약속 20시로 미루고 렌터카 21시로 당겨줘", "24T20:00", True),
    ("약속 20시로 바꿔주고 렌터카 21시로 미뤄줘", "24T20:00", False), ("비행기 미뤄져서 약속 20시로 바꿔줘", "24T20:00", False),
    ("20시로 당기지 말고 21시로 바꿔줘", "24T21:00", False), ("20:45로 미뤄줘", "24T20:45", True), ("약속 20시로 바꿔줘", "24T20:00", False)])
def test_direction_belongs_to_its_own_time(text, at, wrong):
    old = datetime.fromisoformat("2027-05-24T20:45:00+09:00")
    assert clock.against(text, datetime.fromisoformat(f"2027-05-{at}:00+09:00"), old) == wrong


def test_what_if_reads_the_clock_too():
    def ask(text):
        return chat.reply(text, _state(), None, NOW)["reply"]

    assert "→ 21:30" in ask("약속 21시 30분 미루면 어때?") and "→ 21:30" in ask("약속 21:30 미루면 어때?")
    assert "→ 21:15" in ask("약속 30분 미루면 어때?")
    assert "오전·오후와 함께" in ask("약속 내일 9시 30분 미루면 어때?")


@pytest.mark.parametrize("word", WORDS)
def test_plain_is_stable(word):
    assert clock.plain(clock.plain(word)) == clock.plain(word)


@pytest.mark.parametrize("text", ["2시간 늦춰줘", "KE1207 어때?", "낮잠 자고 싶어", "오늘 정오표 보여줘", "1:1 상담 예약", "한시름 놨어"])
def test_plain_leaves_other_words(text):
    assert clock.plain(text) == text


@pytest.mark.parametrize("text,title,at", [
    ("내일 점심 1시 카페 추가해줘", "카페", "13:00"),
    ("내일 점심 1시 추가해줘", "점심", "13:00"),
    ("내일 오후 1시 점심 추가해줘", "점심", "13:00"),
    ("내일 아침 9시에 산책 추가해줘", "산책", "09:00"),
])
def test_meal_word_is_the_title_only_when_nothing_else_is(text, title, at):
    item = chat.reply(text, _state(), None, NOW)["card"]["action"]["item"]
    assert (item["name"], item["at"][11:16]) == (title, at)


@pytest.mark.parametrize("text,at", [
    ("렌터카 저녁 일곱시였는데 아침 9시로 바꿨어", "09:00"),
    ("렌터카 저녁 일곱시였는데 점심 1시로 옮겼어", "13:00"),
    ("렌터카 저녁에 9시로 바꿨어", "21:00"),
    ("렌터카 7시에서 정오로 바꿨어", "12:00"),
])
def test_claim_reads_only_the_new_clock(client, text, at):  # noqa: F811
    assert f"{at}로 바꾸셨다고" in client.post("/chat", json={"text": text}).json()["reply"]


def test_a_range_is_not_a_new_time():
    assert "몇 시로 바꿀지" in chat.reply("약속 10:30~11:30로 바꿔줘", _state(), None, NOW)["reply"]
    assert chat.reply("내일 오후 1시~2시 카페 추가해줘", _state(), None, NOW)["card"]["action"]["item"]["name"] == "카페"


def test_claim_with_two_clocks_and_no_hint_asks_again():
    claims = {}
    assert "몇 시로 바꾸셨는지" in booking_sync.user_claim("렌터카 8시 9시 바꿨어", _state(), claims, NOW)
    assert claims == {}


# ---- 위험 ----
def _at(hhmm: str) -> datetime:
    return datetime.fromisoformat(f"2027-01-15T{hhmm}:00+09:00")


def _session(c) -> dict:
    trip_id = trip(c)["instance_id"]
    return next(s for s in trip_memory._active.values() if s["instance_id"] == trip_id)


def _ok(c, card_id: str) -> None:
    r = c.post("/chat/confirm", json={"card_id": card_id, "ok": True})
    assert r.status_code == 200, r.text


def _chat_ok(c, text: str) -> None:
    _ok(c, c.post("/chat", json={"text": text}).json()["card"]["card_id"])


def _booking(c, kind: str, at: datetime | None = None) -> None:
    s = _session(c)
    car = next(i for i in s["state"].items if i.type == "rental")
    api._booking_sync(s, [mail(kind, "rental", car.display_name, at, eid=f"EVT-{kind}", item_id=car.id)])
    _ok(c, list(s["booking_suggestions"])[-1])


def _screen_add(c):
    assert c.post("/items", json={"name": "모임", "at": _at("12:20").isoformat()}).status_code == 200


def _screen_delete(c):
    lunch = next(i for i in _session(c)["state"].items if getattr(i, "name", None) == "점심")
    assert c.delete(f"/items/{lunch.id}").status_code == 200


def _undo(c):
    _chat_ok(c, "점심 15시로 바꿔줘")
    _chat_ok(c, "방금 바꾼 일정 원래대로 돌려줘")


def _restart(c):
    trip_memory._active.clear()
    trip(c)  # 첫 조회 뒤에 메일을 다시 읽는다


PATHS = {
    "화면 추가": _screen_add,
    "화면 삭제": _screen_delete,
    "채팅 추가": lambda c: _chat_ok(c, "오늘 12시 20분 모임 추가해줘"),
    "채팅 수정": lambda c: _chat_ok(c, "점심 15시로 바꿔줘"),
    "되돌리기": _undo,
    "예약 시각 변경": lambda c: _booking(c, "time_change", _at("18:00")),
    "예약 취소": lambda c: _booking(c, "cancelled"),
    "설정 변경": lambda c: c.post("/options", json={"checked_bag": True}).raise_for_status(),
    "다시 열기": _restart,
}


@pytest.mark.parametrize("late", ["항공 지연", "내가 늦음"])
@pytest.mark.parametrize("path", PATHS)
def test_every_copy_of_the_risk_follows_every_change(db, personal_inbox, monkeypatch, path, late):  # noqa: F811
    c, _ = _delayed(db, rental=True)
    monkeypatch.setattr(api, "_now", lambda s: _at("10:00"))
    if "추가" not in path:
        _add(c, "점심", "12:10")
    if late == "내가 늦음":
        _session(c)["active_delay"] = {"reported_at": _at("11:00"), "minutes": 60, "arrival": _at("12:40")}
    _add(c, "저녁", "19:00")
    PATHS[path](c)

    shown, s = trip(c), _session(c)
    if late == "내가 늦음":
        want = calc.person_delay(s["state"], _at("11:00"), 60, arrival=_at("12:40"))
        assert shown["delay_impact"] == {"at_risk": want.at_risk, "unconfirmed": want.unconfirmed}
    step = [x for x in shown["steps"] if x["event"]["type"] == "flight_arrival_changed"][-1]
    want = set(calc.propagate_delay(s["state"], Event.model_validate({**step["event"], "sender_verified": True})).at_risk)
    told = {"화면": (step["shown"]["impact"] or {}).get("at_risk") or [], "채팅": shown["gmail_monitor"]["notice"]["at_risk"],
            "알림": [i for a in shown["alerts"] if a["status"] == "open" for i in a["item_ids"]]}
    assert {name: set(ids) for name, ids in told.items()} == dict.fromkeys(told, want)


def test_screen_add_tells_a_reported_delay_reaches_the_new_item(db, personal_inbox, monkeypatch):  # noqa: F811
    c, _ = _delayed(db, rental=True)
    monkeypatch.setattr(api, "_now", lambda s: _at("10:00"))
    _session(c)["active_delay"] = {"reported_at": _at("11:00"), "minutes": 60, "arrival": _at("12:40")}
    said = c.post("/items", json={"name": "모임", "at": _at("12:20").isoformat()}).json()["message"]
    assert "60분 늦는다고 하신 것을 넣으면 모임에도 늦을 수 있어요." in said


def _report(db, monkeypatch, *items, now="14:00", text="나 30분 늦어"):  # noqa: F811
    c, _ = _delayed(db, rental=True)
    clock_now = [_at(now)]
    monkeypatch.setattr(api, "_now", lambda s: clock_now[0])
    for name, at in items:
        _add(c, name, at)
    return c, c.post("/chat", json={"text": text}).json(), clock_now


def _add_on_screen(c, name: str, at: str) -> dict:
    r = c.post("/items", json={"name": name, "at": _at(at).isoformat()})
    assert r.status_code == 200, r.text
    return r.json()


def _late_ids(c) -> list[str]:
    names = {i.id: i.display_name for i in _session(c)["state"].items}
    return [names[i] for i in trip(c)["delay_impact"]["at_risk"]]


def test_reported_delay_is_remembered_before_the_card_is_approved(db, personal_inbox, monkeypatch):  # noqa: F811
    c, said, _ = _report(db, monkeypatch, ("회의", "15:00"))
    assert said["card"] and _late_ids(c) == ["회의"]
    _restart(c)
    assert _late_ids(c) == ["회의"]
    r = _add_on_screen(c, "모임", "16:05")  # 회의 15:30 도착, 60분 머물면 16:30: 확정은 아니다
    assert "30분 늦는다고 하신 것을 넣으면 모임에도 늦을 수 있어요." in r["message"]
    shown = trip(c)["delay_impact"]
    assert len(shown["at_risk"]) == 1 and len(shown["maybe"]) == 1


def test_delay_card_survives_a_change_that_does_not_touch_it(db, personal_inbox, monkeypatch):  # noqa: F811
    c, said, _ = _report(db, monkeypatch, ("회의", "15:00"))
    assert "늦는다고 하신" not in _add_on_screen(c, "모임", "20:00")["message"]
    _ok(c, said["card"]["card_id"])


def test_a_delay_that_hurt_nothing_still_counts_later(db, personal_inbox, monkeypatch):  # noqa: F811
    c, said, _ = _report(db, monkeypatch, ("모임", "19:00"), text="나 90분 늦어")
    _ok(c, said["card"]["card_id"])  # 모임을 20:30으로 옮겨 늦는 일정이 없어졌다
    assert _late_ids(c) == []
    r = c.post("/chat", json={"text": "모임 19시 30분으로 바꿔줘"}).json()
    assert "모임에 문제가 생겨요" in c.post("/chat/confirm", json={"card_id": r["card"]["card_id"], "ok": True}).json()["reply"]
    assert _late_ids(c) == ["모임"]


def test_items_before_the_reported_one_are_not_late(db, personal_inbox, monkeypatch):  # noqa: F811
    c, _, _ = _report(db, monkeypatch, ("저녁", "19:00"))  # 저녁에 30분 늦는다 = 19:30 도착
    assert "늦는다고 하신" not in _add_on_screen(c, "산책", "15:00")["message"]
    assert _late_ids(c) == ["저녁"]


def test_passed_items_do_not_stay_late(db, personal_inbox, monkeypatch):  # noqa: F811
    c, _, now = _report(db, monkeypatch, ("회의", "15:00"))
    now[0] = _at("15:31")
    assert _late_ids(c) == []
    now[0] = _at("15:00")
    r = c.post("/chat", json={"text": "이제 안 늦어"}).json()
    assert "거둘게요" in r["reply"] and "delay_impact" not in r["trip"]


def test_unrelated_change_does_not_repeat_the_delay(db, personal_inbox, monkeypatch):  # noqa: F811
    c, said, now = _report(db, monkeypatch, ("회의", "15:00"))
    _ok(c, said["card"]["card_id"])
    now[0] = _at("17:00")
    r = c.post("/chat", json={"text": "오늘 20시 모임 추가해줘"}).json()
    assert "늦" not in c.post("/chat/confirm", json={"card_id": r["card"]["card_id"], "ok": True}).json()["reply"]


@pytest.mark.parametrize(("text", "withdrawn"), [
    ("나 안 늦어", True), ("이제 안 늦어요", True), ("안 늦을 것 같아", True), ("늦지 않을 것 같아", True), ("지각 안 해", True),
    ("30분 늦는다고 한 거 취소해줘", True), ("나 늦는 거 취소", True), ("제시간에 도착할 것 같아", True),
    ("나 30분 늦어", False), ("안 늦을까?", False), ("안 늦으면 좋겠다", False), ("안 늦게 30분 미뤄줘", False),
    ("안 늦으려면 몇 시에 나가?", False), ("늦었어", False), ("약속 취소해줘", False),
])
def test_only_a_plain_withdrawal_drops_the_delay(text, withdrawn):
    assert chat.delay_withdrawn(text) is withdrawn


def test_channel_agreement_updates_a_reported_delay(room):  # noqa: F811
    c, watch = room
    s, told = api._S, datetime.fromisoformat("2027-05-24T18:40:00+09:00")
    s["active_delay"] = {"reported_at": told, "minutes": 140, "arrival": told + timedelta(minutes=140)}
    before = set(api._trip(s)["delay_impact"]["at_risk"])
    change(watch, after="2027-05-24T22:00:00+09:00")
    assert confirm(c, notice(c)["card"]["card_id"]).status_code == 200
    want = calc.person_delay(s["state"], told, 140, arrival=told + timedelta(minutes=140)).at_risk
    assert api._trip(s)["delay_impact"]["at_risk"] == want
    assert "APT-1" in before and "APT-1" not in want


# ---- 메일: 업체 변경 메일, 규칙이 읽은 예약 메일, 모델이 옮긴 예약 값, 항공 공지가 같은 시각을 읽는다 ----
MAIL_WORDS = {
    "14:30": "15 14:30", "오후 2:30": "15 14:30", "오후 2시 30분": "15 14:30", "2:30 PM": "15 14:30", "14시 30분": "15 14:30",
    "저녁 8:30": "15 20:30", "저녁 8시 반": "15 20:30", "밤 10시": "15 22:00", "오전 11시": "15 11:00", "아침 11시": "15 11:00",
    "낮 12시 30분": "15 12:30", "오후 12:10": "15 12:10", "정오": "15 12:00", "점심 1시": "15 13:00",
    "밤 12시": "16 00:00", "자정": "16 00:00", "24:00": "16 00:00",
}
YEAR = (date(2027, 1, 1), date(2027, 1, 30))


def _mail(subject, body):
    return gmail.Mail(record_id="m", sender="업체", verified=True, signed=True, item=None, subject=subject, text=body,
                      received_at=datetime(2026, 12, 21, 9, tzinfo=SEOUL))


def _booked(kind="appointment", at="19:00"):
    state = load_trip_state()
    field = {"rental": "pickup_at", "hotel": "checkin_until"}.get(kind, "at")
    state.items = [Item(id="X", type=kind, name="바다상점", **{field: f"2027-01-15T{at}:00+09:00"}),
                   Item(id="F", type="flight", flight="RR901", arrive="2027-01-15T10:40:00+09:00")]
    return state


def _notice(said, kind="appointment", at="19:00"):
    return booking_sync.update_notice(f"바다상점 안내\n{said}", _booked(kind, at), {}, datetime(2026, 12, 21, 9, tzinfo=SEOUL), "EVT-1")


def _day_hm(at):
    return f"{at:%d %H:%M}"


def _mail_change(word):
    return _day_hm(_notice(f"예약 시간을 {word}로 변경했습니다.").at)


def _mail_rule(word):
    mail = _mail("숙소 예약 확정", f"숙소: 바다상점\n체크인: 2027년 1월 15일 {word}\n체크인 마감: 23:50")
    return _day_hm(datetime.fromisoformat(booking_extract.classify(mail, personal_gmail.read_booking(mail), _booked(), YEAR).at))


def _mail_deadline(word):
    mail = _mail("숙소 예약 확정", f"숙소: 바다상점\n체크인: 2027년 1월 15일 10:00\n체크인 마감: {word}")
    return _day_hm(datetime.fromisoformat(booking_extract.classify(mail, personal_gmail.read_booking(mail), _booked(), YEAR).deadline))


def _mail_model(word):
    v = booking_extract.Value
    reading = booking_extract.Reading(kind="event", title=v(value="예약", quote="예약"), date=v(value="1월 15일", quote="1월 15일"),
                                      time=v(value=word, quote=word))
    return _day_hm(datetime.fromisoformat(booking_extract.classify(_mail("예약", f"1월 15일 {word}"), reading, _booked(), YEAR).at))


def _mail_flight(word):
    event, _ = gmail.to_event(_mail("운항 안내", f"1월 15일 RR901편 도착 시각 10:40에서 {word}로 변경"), _booked())
    return _day_hm(event.after)


@pytest.mark.parametrize("word", MAIL_WORDS)
def test_every_mail_reader_reads_the_same_clock(word):
    read = {f.__name__: f(word) for f in (_mail_change, _mail_rule, _mail_deadline, _mail_model, _mail_flight)}
    assert read == dict.fromkeys(read, MAIL_WORDS[word])


@pytest.mark.parametrize("said,kind,at,want,asks", [
    ("2시로 변경했습니다.", "rental", "11:40", "15 14:00", True), ("8시로 변경했습니다.", "appointment", "19:00", "15 20:00", True),
    ("체크인 마감을 11시로 변경했습니다.", "hotel", "22:00", "15 23:00", True),
    ("14:30에서 10시로 변경했습니다.", "rental", "14:30", "15 10:00", False),  # 같은 줄이 24시간제다
    ("10:30으로 변경했습니다.", "rental", "11:40", "15 10:30", False), ("08:30으로 변경했습니다.", "rental", "11:40", "15 08:30", False),
    ("체크인 마감을 새벽 1시로 연장했습니다.", "hotel", "22:00", "16 01:00", False),
    ("체크인 마감을 밤 12시 30분으로 변경했습니다.", "hotel", "22:00", "16 00:30", False),
    ("체크인 마감을 00:30으로 변경했습니다.", "hotel", "22:00", "16 00:30", False),
    ("체크인 마감을 23:00으로 변경했습니다.", "hotel", "00:30", "14 23:00", False),
    ("1월 16일 오후 2시로 변경했습니다.", "rental", "11:40", "16 14:00", False),
    ("16일 14:00으로 변경했습니다.", "rental", "11:40", "16 14:00", False),
    ("19:00은 어렵습니다. 오후 8시 30분은 가능합니다.", "appointment", "19:00", "15 20:30", False),
])
def test_vendor_mail_time_lands_on_the_right_half_and_day(said, kind, at, want, asks):
    notice = _notice(said, kind, at)
    assert _day_hm(notice.at) == want
    assert bool(notice.note) == asks  # 오전·오후를 몰라 고른 것이면 카드에 적는다
    if asks:
        card = booking_sync.plan(notice, _booked(kind, at), {}, datetime(2026, 12, 21, 9, tzinfo=SEOUL))
        assert "맞을 때만 승인" in card.text


@pytest.mark.parametrize("said", [
    "14:30으로 변경 가능합니다.", "14:30으로 변경했는지 확인 중입니다.", "14:30으로 변경 완료 전입니다.", "14:30으로 변경 완료하려면 회신해 주세요.",
    "14:30으로 변경됐다는 안내는 잘못 나간 것입니다.", "14:30으로 변경해 드릴 수 있습니다.", "14:30으로 변경을 원하시면 회신해 주세요.",
    "14:30으로 변경해 드릴까요?", "14:30으로 변경 요청이 접수되었습니다.", "14:30으로 변경했습니다만 확정은 아닙니다.",
    "14:30으로 변경하시려면 전화 주세요.", "14:30으로 변경했으면 합니다.", "14:30으로 변경되면 알려 드리겠습니다.", "1월 16일 14:30으로 변경 가능합니다.",
])
def test_unfinished_change_is_not_a_change(said):
    assert _notice(said, "rental", "11:40") is None


@pytest.mark.parametrize("said", [
    "14:30으로 변경했습니다.", "14:30으로 변경하였습니다.", "14:30으로 변경되었습니다.", "14:30으로 변경 처리되었습니다.", "14:30으로 변경 완료되었습니다.",
    "14:30으로 변경해 드렸습니다.", "14:30으로 변경됩니다.", "14:30으로 변경되었으니 시간에 맞춰 와 주세요.", "14:30으로 변경했으며 취소 가능합니다.",
    "14:30으로 변경되었음을 알려 드립니다.", "14:30으로 변경합니다.", "요청하신 14:30으로 변경했습니다. 문의는 전화 주세요.", "14:30으로 확정되었습니다.",
    "11:40에서 14:30으로 변경되어 안내드립니다.", "14:30으로 변경 안내드립니다.",
])
def test_finished_change_is_still_read(said):
    notice = _notice(said, "rental", "11:40")
    assert (notice.kind, _day_hm(notice.at)) == ("time_change", "15 14:30")


@pytest.mark.parametrize("deadline,closes", [("오후 9시", "21:00"), ("9:00 PM", "21:00"), ("자정", "24:00"), ("24:00", "24:00"), ("새벽 1시", "24:00")])
def test_rental_closing_time_after_midnight_is_not_already_closed(deadline, closes):
    mail = _mail("렌터카 예약 확정", f"업체: 바다렌터카\n픽업: 2027년 1월 15일 오후 2:30\n인수 마감: {deadline}")
    card = booking_extract.classify(mail, personal_gmail.read_booking(mail), _booked(), YEAR)
    state = build_trip(_booked(), [card], {card.id: {}}, personal=True)
    car, = state.items
    assert (car.pickup_at[8:16], car.closes) == ("15T14:30", closes)
    assert local_time(date(2027, 1, 15), car.closes, "Asia/Seoul") > datetime.fromisoformat(car.pickup_at)


def test_a_late_item_outside_the_mail_window_is_still_said():
    """항공사 메일 경고는 새 도착 무렵까지만 본다. 다음 날 일정이 계산에서 늦으면 답에서 빠지지 않는다."""
    state = _state()
    flight = next(i for i in state.items if i.type == "flight")
    next(i for i in state.items if i.id == "APT-1").at = "2027-05-25T10:00:00+09:00"
    news = {"flight": flight.flight, "flight_id": flight.id, "before": "2027-05-24T18:00:00+09:00", "after": "2027-05-24T20:30:00+09:00",
            "at_risk": ["CAR-1", "APT-1"], "warnings": {"CAR-1": "픽업 시각 초과"}, "revisions": {}}
    head = chat.status_text(state, None, news).split("\n")[0]
    assert "(픽업 시각 초과), 친구와 저녁 약속이에요" in head
