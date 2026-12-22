"""같은 물음에는 어디서 물어도 답이 하나여야 한다.

리뷰에서 거듭 나온 오류는 대부분 한 자리만 고치고 같은 일을 하는 다른 자리를 두고 온 것이었다. 기능을 하나씩 보는
테스트로는 잡히지 않아, 여기서는 자리끼리 비교한다.
- 시각: 같은 말을 채팅 수정·채팅 추가·"바꿨어"·동행 채널에 넣어 같은 시각으로 읽는지. 새 표현은 WORDS에 한 줄 넣는다.
- 위험: 일정을 바꾸는 길마다 화면·채팅·알림·지각 신고가 새로 계산한 값과 같은지. 새 길은 PATHS에 넣는다.
"""

from datetime import datetime, timedelta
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

from reroute import api, trip_memory
from reroute.agent import chat, chat_sequence
from reroute.gates import channel_filter, local_slack, schedule_change
from reroute.pipeline import booking_sync
from reroute.tools import calc, clock
from reroute.tools.loader import load_trip_state
from reroute.types import Event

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
    "9시": ASK, "9:30": ASK, "아홉 시": ASK, "9시 반": ASK,
}

def _to(word: str) -> str:
    return word + ("으로" if word[-1] in "반분각정오전" and word != "정오" else "로")


def _hm(at: str, day: int = 25) -> str:
    """시각. 말한 날(내일 25일)의 다음 날이면 그렇게 적는다."""
    assert int(at[8:10]) in (day, day + 1), at
    return at[11:16] + (" 다음 날" if int(at[8:10]) == day + 1 else "")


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
