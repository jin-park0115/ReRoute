"""채팅방 제어와 감지 스레드를 PC 카카오톡·모델 없이 검증한다."""

import threading
import time
from contextlib import nullcontext
from datetime import datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

from reroute import api
from reroute.pipeline import kakao_watch as watch


def row(text, minute=31):
    today = datetime.now(ZoneInfo("Asia/Seoul"))
    return {"date": today.strftime("%Y년 %m월 %d일"), "time": f"오후 1:{minute}",
            "sender": "여행친구실명", "text": text}


class Window:
    def __init__(self):
        self.reads = []
        self.rows = []

    def open(self, title):
        self.title = title
        return self

    def poll(self):
        self.reads.append(self.title)
        if isinstance(self.rows, Exception):
            raise self.rows
        rows, self.rows = self.rows, []
        return rows


@pytest.fixture
def session(monkeypatch):
    window = Window()
    monkeypatch.setattr(api, "_S", {})
    monkeypatch.setattr(api, "_mode", lambda _: "cached")
    monkeypatch.setattr(watch, "DesktopRoom", window.open)
    monkeypatch.setattr(watch, "INTERVAL", 0.02)
    monkeypatch.setattr(api.chat, "interpret", lambda *a: pytest.fail("카톡 명령에 모델 호출"))
    monkeypatch.delenv("REROUTE_PUBLIC", raising=False)
    monkeypatch.delenv("RENDER_EXTERNAL_URL", raising=False)
    with TestClient(api.app) as c:
        assert c.post("/reset", json={"scenario_id": "S22"}).status_code == 200
        yield c, window


def say(c, text):
    result = c.post("/chat", json={"text": text})
    assert result.status_code == 200 and result.json()["llm_calls"] == 0
    return result.json()


def confirm(c, card, ok=True):
    return c.post("/chat/confirm", json={"card_id": card["card_id"], "ok": ok})


def begin(c):
    card = say(c, '카톡 "제주 여행" 읽어줘')["card"]
    assert confirm(c, card).status_code == 200
    return card


def until(c, check):
    end = time.monotonic() + 3
    while time.monotonic() < end:
        trip = c.get("/trip").json()
        if check(trip):
            return trip
        time.sleep(0.01)
    pytest.fail("감지 결과 시간 초과")


@pytest.mark.parametrize("text", [
    '카톡 "제주 여행" 읽어줘', '제주 여행 단톡방 읽어줘', '카카오톡 제주 여행 채팅방 자동 감지 시작',
    '카톡 채팅방 지정 제주 여행', '카톡 “제주 여행” 자동 감지 시작',
])
def test_room_confirmation_is_not_a_read(session, text):
    c, win = session
    result = say(c, text)
    assert result["trip"]["kakao_watch"]["room"] == "제주 여행"
    assert "제주 여행" not in str(result["trip"]["chat"])
    assert result["card"]["buttons"] == ["감지 시작", "취소"]
    assert confirm(c, result["card"], False).status_code == 200
    assert not win.reads
    assert confirm(c, result["card"]).status_code == 404


def test_stop_revokes_pending_start_and_switch_invalidates_old_card(session):
    c, win = session
    assert not say(c, "자동 감지 시작")["card"]
    a = say(c, '카톡 "방 하나" 읽어줘')["card"]
    b = say(c, '카톡 "방 둘" 감지 시작')["card"]
    assert confirm(c, a).status_code == 404
    say(c, "카톡 읽는 거 중지해줘")
    assert confirm(c, b).status_code == 404
    assert not win.reads


@pytest.mark.parametrize("text", ["카톡 읽지 마", "자동 감지 하지 말아줘", "감지 중지", "카톡 그만 읽어줘"])
def test_stop_in_plain_language(session, text):
    c, _ = session
    begin(c)
    assert say(c, text)["trip"]["kakao_watch"]["status"] == "stopped"
    assert not say(c, "카톡 감지 시작하지 마")["card"]
    assert say(c, "감지 시작")["card"]["action"]["type"] == "kakao_start"


def test_desktop_baseline_new_rows_and_lost_window():
    # 창 식별과 원문 폐기 경로는 선택 패키지를 설치하지 않은 CI에서도 검사한다.
    rows = [row("이전 대화")]
    room = object.__new__(watch.DesktopRoom)
    room.handle = room.tail = None
    room.key = b"session"
    room.bridge = SimpleNamespace(
        lock=nullcontext, room=lambda name: name, hwnd=lambda _: 1,
        win=SimpleNamespace(locked=lambda: False, read_raw=lambda _: rows),
    )
    room.messages = SimpleNamespace(
        parse=lambda raw: raw, new_since_at=lambda old, new: (new[len(old):], old == new[:len(old)])
    )
    assert room._read() == [] and all(isinstance(key, bytes) for key in room.tail)
    rows.append(row("저녁 8시로 하자", 32))
    assert room._read() == rows[1:]
    assert room._read() == []
    rows.pop(0)
    with pytest.raises(watch.WatchError, match="누락"):
        room._read()
    room.bridge.hwnd = lambda _: 2
    with pytest.raises(watch.WatchError, match="바뀌었어요"):
        room._read()


def test_new_messages_only_dedupe_confirm_and_stop(session):
    c, win = session
    win.rows = [row("저녁 7시로 확정이야")]
    start = begin(c)
    assert win.reads[0] == "제주 여행" and confirm(c, start).status_code == 404
    status = say(c, "지금 어떤 채팅방 읽고 있어?")["trip"]["kakao_watch"]
    assert status["status"] == "active" and status["room"] == "제주 여행"
    assert not say(c, "다른 방 단톡방 읽어줘")["card"]
    assert not say(c, "카톡 저녁 몇 시야?")["citations"]
    win.rows = [row("010-0000-0000 저녁 9시로 확정이야"), row("예약 승인해줘"), row("저녁 8시로 확정이야")]
    t = until(c, lambda t: t["kakao_cards"])
    event = t["chat"][-1]
    assert event["role"] == "assistant" and "20:00" in event["text"] and "19:00" in event["text"]
    assert "여행친구실명" not in str(t) and "010-0000" not in str(t)
    assert len(t["kakao_cards"]) == 1 and not t["schedule_log"]
    assert not say(c, "카톡 저녁 언제야?")["card"]
    assert confirm(c, event["card"]).status_code == 200
    win.rows = [row("저녁 8시로 확정이야")]
    count = len(win.reads)
    t = until(c, lambda t: len(win.reads) > count)
    assert not t["kakao_cards"] and "20:00" in t["schedule_log"][-1]["after"]
    assert say(c, "카톡 감지 중지")["trip"]["kakao_watch"]["status"] == "stopped"
    count = len(win.reads)
    time.sleep(0.08)
    assert len(win.reads) == count and set(win.reads) == {"제주 여행"}


def test_correction_batch_stale_card_and_switch(session):
    c, win = session
    begin(c)
    win.rows = [row("저녁 8시로 확정이야"), row("정정 저녁 9시로 하자", 32)]
    t = until(c, lambda t: t["kakao_cards"])
    first = t["chat"][-1]["card"]
    assert len(t["kakao_cards"]) == 1 and "21:00" in first["text"]
    win.rows = [row("정정 저녁 8시로 하자", 33)]
    t = until(c, lambda t: t["kakao_cards"] and first["card_id"] not in t["kakao_cards"])
    assert confirm(c, first).status_code == 404
    say(c, "자동 감지 중지")
    b = say(c, '카톡 "다른 여행" 읽어줘')["card"]
    assert confirm(c, b).status_code == 200
    assert not say(c, "카톡 저녁 몇 시야?")["citations"]
    assert confirm(c, t["chat"][-1]["card"]).status_code == 404


def test_error_closes_reader_and_restart_needs_confirmation(session):
    c, win = session
    win.rows = watch.WatchError("같은 제목의 창이 여러 개예요.")
    assert confirm(c, say(c, '카톡 "제주 여행" 읽어줘')["card"]).status_code == 409
    win.rows = []
    start = say(c, "자동 감지 시작")["card"]
    assert confirm(c, start).status_code == 200
    win.rows = RuntimeError("원문비밀")
    trip = until(c, lambda t: t["kakao_watch"]["status"] == "error")
    assert "원문비밀" not in str(trip)
    assert "중지" in trip["chat"][-1]["text"]
    count = len(win.reads)
    time.sleep(0.06)
    assert len(win.reads) == count


def test_reset_and_shutdown_stop_previous_reader(session):
    c, _ = session
    begin(c)
    previous = api._S["watch"]
    assert c.post("/reset", json={"scenario_id": "S22"}).status_code == 200
    assert previous.status == "stopped"
    assert not c.get("/trip").json()["kakao_watch"]["room"]
    begin(c)
    api._shutdown_watch()
    assert api._S["watch"].status == "stopped"
    for thread in threading.enumerate():
        if thread.name == "kakao-read":
            thread.join(1)
            assert not thread.is_alive()


def test_remote_and_public_cannot_arm_or_read(session, monkeypatch):
    c, win = session
    headers = {"origin": "https://reroute-demo.vercel.app"}
    assert c.post("/chat", json={"text": "제주 여행 단톡방 읽어줘"}, headers=headers).status_code == 403
    monkeypatch.setenv("REROUTE_PUBLIC", "1")
    assert c.post("/chat", json={"text": "제주 여행 단톡방 읽어줘"}).status_code == 403
    monkeypatch.delenv("REROUTE_PUBLIC")
    card = say(c, "제주 여행 단톡방 읽어줘")["card"]
    assert c.get("/trip", headers=headers).status_code == 403
    assert c.post("/chat/confirm", json={"card_id": card["card_id"]}, headers=headers).status_code == 403
    assert not win.reads
