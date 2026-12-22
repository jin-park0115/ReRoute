"""챗봇 엔진(#33) 1단계: 말 해석 → 코드 실행. conftest의 가짜 모델만 쓴다(유료 호출 0회)."""

import csv
from datetime import datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from reroute import api
from reroute.agent import chat
from reroute.agent.cache import CacheMiss
from reroute.agent.chat import Intent
from reroute.tools.loader import load_scenario_inputs
from reroute.types import Event


@pytest.fixture(autouse=True)
def fresh_daily_count(monkeypatch):
    """키 있는 PC에선 서버가 replay(가짜 모델)로 돌아 reset마다 호출 수가 쌓인다: 테스트마다 0에서."""
    monkeypatch.setattr(api, "_USED", {"day": None, "calls": 0})


@pytest.fixture
def s1():
    """S1 첫 소식(EVT-101)까지 처리한 상태: 택시 제안 승인 대기."""
    api.reset("S1")
    return api._S


def _then(s, event_id):
    _, events = load_scenario_inputs("S1")
    return api._process(s, next(e for e in events if e.event_id == event_id))


def _ask(state, text):
    return chat.reply(text, state, mode=None)  # 모델 없이 규칙으로


# --- 규칙 해석 (녹화 없는 문장의 대체) ---

@pytest.mark.parametrize("text,kind", [
    ("렌터카는 어떻게 됐어?", "status"),
    ("택시로 해줘", "approve"),
    ("그 제안 싫어, 너무 비싸", "reject"),
    ("수하물 있어", "answer"),
    ("저녁 약속 30분 늦춰줘", "edit"),
    ("내일 10시 카페 추가해줘", "add"),
    ("예산 3만 원으로", "option"),
    ("내일 제주 날씨 어때?", "out_of_scope"),
    ("음", "unclear"),
])
def test_rules_cover_seven_kinds(s1, text, kind):
    assert chat.by_rules(text, s1["state"]).kind == kind


def test_rules_read_details(s1):
    state = s1["state"]
    assert chat.by_rules("택시 말고 리무진으로 해줘", state).alternative_id == "ALT-LIMO"
    assert chat.by_rules("그 제안 싫어, 너무 비싸", state).reason == "cost_over"
    assert chat.by_rules("예산 3만 원으로", state).value == 30000
    assert chat.by_rules("수하물 없어", state).value is False


# --- S1 단계별 "렌터카는 어떻게 됐어?" (완료 기준) ---

def test_status_by_stage(s1):
    q = "렌터카는 어떻게 됐어?"
    assert "제안 단계" in _ask(s1["state"], q)["reply"]
    _then(s1, "EVT-102")  # 승인
    assert "업체 확인 대기" in _ask(s1["state"], q)["reply"]
    _then(s1, "EVT-103")  # 업체 가능 회신
    assert "05/25 09:00 픽업" in _ask(s1["state"], q)["reply"]


def test_status_after_deadline(s1):
    _then(s1, "EVT-102")
    car = next(i for i in s1["state"].items if i.id == "CAR-1")
    api._process(s1, Event(event_id="TO", source="vendor_reply", source_record_id="TO", type="reply_timeout",
                           trip_id="TRIP-JEJU-01", item="CAR-1", proposal_id=car.vendor_proposal_id,
                           occurred_at=car.reply_deadline))
    assert "미확인" in _ask(s1["state"], "렌터카는 어떻게 됐어?")["reply"]


# --- 명령은 실행하지 않고 확인 카드만 (실행은 서버가 [바꾸기] 뒤에) ---

def test_change_commands_make_cards_only(s1):
    state = s1["state"]
    before = state.model_dump()
    approve = _ask(state, "택시로 해줘")["card"]["action"]
    assert approve == {"type": "user_approved", "proposal_ref": "PRP-EVT-101"}
    swap = _ask(state, "택시 말고 리무진으로 해줘")["card"]["action"]
    assert swap == {"type": "user_rejected", "proposal_ref": "PRP-EVT-101", "reason": "custom", "chosen_instead": "ALT-LIMO"}
    reject = _ask(state, "그 제안 싫어, 너무 비싸")["card"]["action"]
    assert reject["type"] == "user_rejected" and reject["reason"] == "cost_over"
    option = _ask(state, "예산 3만 원으로")["card"]["action"]
    assert option == {"type": "set_option", "name": "max_extra_cost", "value": 30000}
    assert state.model_dump() == before  # 카드만 만들고 상태는 그대로


def test_bad_or_unsupported_commands_reply_without_card(s1):
    state = s1["state"]
    for text in ("예산 -3만 원으로", "내일 제주 날씨 어때?", "음", "수하물 있어"):
        out = _ask(state, text)
        assert out["card"] is None and out["action"] is None and out["reply"]
    assert "관련된 것만" in _ask(state, "내일 제주 날씨 어때?")["reply"]
    assert "묻지 않았" in _ask(state, "수하물 있어")["reply"]  # 묻지 않은 질문에 답을 넣지 않는다


def test_answer_to_asked_question_runs_now(s1):
    state = s1["state"]
    state.notified.append({"question": "traveler.checked_bag"})
    out = _ask(state, "수하물 없어")
    assert out["card"] is None and out["action"] == {"type": "user_answer", "field": "traveler.checked_bag", "value": False}


# --- AI 해석과 대체 ---

class _Fake:
    """with_structured_output(Intent).invoke(...)가 정해진 값을 돌려주는 가짜 모델."""
    def __init__(self, result):
        self.result = result

    def with_structured_output(self, schema):
        return self

    def invoke(self, messages):
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


def test_ai_intent_is_used(s1, monkeypatch):
    monkeypatch.setattr(chat.agent, "make_model", lambda mode="replay", ambiguous=False, **_: _Fake(Intent(kind="approve")))
    out = chat.reply("그렇게 진행해", s1["state"], mode="replay")
    assert (out["by"], out["llm_calls"]) == ("ai", 1) and out["card"]["action"]["type"] == "user_approved"


@pytest.mark.parametrize("result", [CacheMiss("녹화 없음"), None])
def test_no_recording_falls_back_to_rules(s1, monkeypatch, result):
    monkeypatch.setattr(chat.agent, "make_model", lambda mode="replay", ambiguous=False, **_: _Fake(result))
    out = chat.reply("렌터카는 어떻게 됐어?", s1["state"], mode="cached")
    assert out["by"] == "rules" and "제안 단계" in out["reply"]


# --- 서버 /chat · /chat/confirm ---

@pytest.fixture
def client():
    c = TestClient(api.app)
    assert c.post("/reset").status_code == 200
    return c


def _waiting_demo(client):
    def confirm(text):
        card = client.post("/chat", json={"text": text}).json()["card"]
        result = client.post("/chat/confirm", json={"card_id": card["card_id"]})
        assert result.is_success, result.text[:200]
        return result.json()["trip"]

    edited = confirm("약속 30분 늦춰줘")
    assert edited["schedule_log"]
    trip = confirm("택시로 해줘")
    car = next(i for i in trip["items"] if i["type"] == "rental")
    assert car["vendor_status"] == "waiting"
    return car


@pytest.mark.parametrize("outcome", ["confirmed", "declined", "timeout"])
def test_demo_reply_after_chat_edit_once(client, outcome):
    car = _waiting_demo(client)
    body = {"request_id": car["demo_request_id"], "outcome": outcome}
    old = client.post("/chat", json={"text": "렌터카 픽업 내일 10시로 바꿔줘"}).json()["card"]
    result = client.post("/chat/demo-reply", json=body)
    assert result.is_success, result.text[:200]
    data = result.json()
    item = next(i for i in data["trip"]["items"] if i["id"] == car["id"])
    assert item["vendor_status"] == outcome and data["llm_calls"] == 0
    assert (item["pickup_at"] != car["pickup_at"]) == (outcome == "confirmed")
    assert ("차선책" in data["reply"] or "다른 이동편" in data["reply"]) == (outcome != "confirmed")
    assert client.post("/chat/confirm", json={"card_id": old["card_id"]}).status_code == 404
    assert client.post("/chat/demo-reply", json=body).status_code == 404
    assert client.get("/trip").json()["chat"] == data["trip"]["chat"]
    status = client.post("/chat", json={"text": "렌터카 어떻게 됐어?"}).json()["reply"]
    assert "시연 기록" in status


def test_demo_reply_cannot_cross_reset(client):
    old = _waiting_demo(client)
    assert client.post("/reset").is_success
    new = _waiting_demo(client)
    assert new["demo_request_id"] != old["demo_request_id"]
    body = {"request_id": old["demo_request_id"], "outcome": "confirmed"}
    assert client.post("/chat/demo-reply", json=body).status_code == 404
    assert client.post("/chat/demo-reply", json={**body, "sender_verified": True}).status_code == 422


def test_chat_confirm_applies_and_cancel_keeps_state(client):
    card = client.post("/chat", json={"text": "택시로 해줘"}).json()["card"]
    assert card["travel"]["cost"] >= 0 and card["travel"]["arrive"]
    before = client.get("/trip").json()
    r = client.post("/chat/confirm", json={"card_id": card["card_id"], "ok": False})
    assert r.status_code == 200
    after = r.json()["trip"]
    assert {k: v for k, v in after.items() if k != "chat"} == {k: v for k, v in before.items() if k != "chat"}
    card = client.post("/chat", json={"text": "택시로 해줘"}).json()["card"]
    r = client.post("/chat/confirm", json={"card_id": card["card_id"]})
    assert r.status_code == 200 and r.json()["trip"]["proposals"][0]["status"] == "approved"
    assert client.post("/chat/confirm", json={"card_id": card["card_id"]}).status_code == 404  # 같은 카드 두 번 안 됨
    assert "업체 확인 대기" in client.post("/chat", json={"text": "렌터카 어떻게 됐어?"}).json()["reply"]


def test_chat_option_card_sets_option(client):
    card = client.post("/chat", json={"text": "예산 3만 원으로"}).json()["card"]
    r = client.post("/chat/confirm", json={"card_id": card["card_id"]})
    assert r.status_code == 200 and "3만 원" in r.json()["reply"]
    assert api._S["state"].traveler["max_extra_cost"] == 30000


def test_chat_log_and_reset(client):
    client.post("/chat", json={"text": "렌터카 어떻게 됐어?"})
    log = client.get("/trip").json()["chat"]
    assert [m["role"] for m in log] == ["user", "assistant"] and log[0]["text"] == "렌터카 어떻게 됐어?"
    assert client.post("/reset").json()["chat"] == []


def test_old_card_id_rejected_after_reset(client):
    """P1: reset 전 카드 ID로 reset 뒤 새 카드가 실행되면 안 된다."""
    old = client.post("/chat", json={"text": "택시로 해줘"}).json()["card"]["card_id"]
    client.post("/reset")
    new = client.post("/chat", json={"text": "예산 3만 원으로"}).json()["card"]["card_id"]
    assert new != old
    assert client.post("/chat/confirm", json={"card_id": old}).status_code == 404
    assert api._S["state"].traveler["max_extra_cost"] == 50000  # 새 예산이 엉뚱하게 적용되지 않음
    assert client.post("/chat/confirm", json={"card_id": new}).status_code == 200


def test_card_kept_when_daily_limit_blocks(client, monkeypatch):
    """P2: 하루 상한에서 429로 막히면 카드를 지우지 않는다 → 녹화 재생(cached)으로 다시 확인 가능."""
    monkeypatch.delenv("REROUTE_PUBLIC", raising=False)
    monkeypatch.delenv("RENDER_EXTERNAL_URL", raising=False)
    monkeypatch.setenv("OPENAI_API_KEY", "test-only")
    monkeypatch.setenv("REROUTE_MODE", "replay")
    client.post("/reset")
    monkeypatch.setitem(api._USED, "calls", api.DAILY_LLM_CALLS)
    card = client.post("/chat", json={"text": "택시로 해줘"}).json()["card"]  # 상한이라 규칙으로 해석
    assert client.post("/chat/confirm", json={"card_id": card["card_id"]}).status_code == 429
    monkeypatch.setenv("REROUTE_MODE", "cached")
    r = client.post("/chat/confirm", json={"card_id": card["card_id"]})
    assert r.status_code == 200 and r.json()["trip"]["proposals"][0]["status"] == "approved"


# --- 일정 수정·추가·업체 변경 요청 ---

NOW = datetime.fromisoformat("2027-05-24T15:00:00+09:00")


@pytest.mark.parametrize("text,kind,item,minutes,at", [
    ("약속 30분 늦춰줘", "edit", "APT-1", 30, None),
    ("저녁 약속 10분 당겨줘", "edit", "APT-1", -10, None),
    ("약속 21시 30분으로 바꿔줘", "edit", "APT-1", None, "2027-05-24T21:30:00+09:00"),
    ("렌터카 픽업 내일 10시로 바꿔줘", "edit", "CAR-1", None, "2027-05-25T10:00:00+09:00"),
    ("약속 1시간 30분 늦춰줘", "edit", "APT-1", 90, None),  # 시간+분 합산(상재 리뷰 ③)
    ("약속 1시간 당겨줘", "edit", "APT-1", -60, None),
])
def test_rules_read_edits(s1, text, kind, item, minutes, at):
    i = chat.by_rules(text, s1["state"], NOW)
    assert (i.kind, i.item_id, i.minutes, i.at) == (kind, item, minutes, at)


def test_rules_read_add(s1):
    i = chat.by_rules("내일 오후 3시 카페 약속 추가해줘", s1["state"], NOW)
    assert (i.kind, i.title, i.at) == ("add", "카페", "2027-05-25T15:00:00+09:00")


@pytest.mark.parametrize("text,at", [
    ("내일 오전 12시 카페 추가해줘", "2027-05-25T00:00:00+09:00"),  # 12시간제(상재 리뷰 ③)
    ("내일 오후 12시 카페 추가해줘", "2027-05-25T12:00:00+09:00"),
    ("내일 오전 9시 카페 추가해줘", "2027-05-25T09:00:00+09:00"),
    ("내일 오후 13시 카페 추가해줘", None),
])
def test_rules_read_twelve_hour_clock(s1, text, at):
    assert chat.by_rules(text, s1["state"], NOW).at == at


@pytest.mark.parametrize("text,at", [  # 지금은 05/24 15:00
    ("4시 카페 추가해줘", "2027-05-24T16:00:00+09:00"),  # 오전 4시는 이미 지났다
    ("약속 9시로 바꿔줘", "2027-05-24T21:00:00+09:00"),
    ("내일 저녁 약속 7시에 추가해줘", "2027-05-25T19:00:00+09:00"),
    ("내일 점심 약속 1시에 추가해줘", "2027-05-25T13:00:00+09:00"),
    ("내일 새벽 1시 카페 추가해줘", "2027-05-25T01:00:00+09:00"),
    ("내일 아침 6시 카페 추가해줘", "2027-05-25T06:00:00+09:00"),
    ("내일 01시 카페 추가해줘", "2027-05-25T01:00:00+09:00"),
    ("내일 13시 카페 추가해줘", "2027-05-25T13:00:00+09:00"),
    ("내일 12시 카페 추가해줘", "2027-05-25T12:00:00+09:00"),
])
def test_clear_hours_are_not_asked_again(s1, text, at):
    out = chat.reply(text, s1["state"], None, NOW)
    action = out["card"]["action"]
    assert (action.get("item") or action["changes"])["at"] == at and not out.get("options")


@pytest.mark.parametrize("text,ask", [
    ("내일 5시 30분에 카페 추가해줘", "오전 5시 30분인가요, 오후 5시 30분인가요?"),
    ("내일 10시 카페 추가해줘", "오전 10시인가요, 오후 10시인가요?"),
    ("약속 내일 8시 반으로 바꿔줘", "오전 8시 30분인가요, 오후 8시 30분인가요?"),
])
@pytest.mark.parametrize("answer,half", [
    ("오전", 0), ("오후", 1), ("오후요", 1), ("오후로 해줘", 1), ("저녁이야", 1), ("오전 말고 오후", 1), ("네 오전이에요", 0), ("1번", 0), ("두 번째", 1),
])
def test_unclear_hour_is_asked_and_the_answer_makes_the_card(s1, text, ask, answer, half):
    asked = chat.reply(text, s1["state"], None, NOW)
    assert asked["card"] is None and asked["action"] is None and ask in asked["reply"] and "05/25" in asked["reply"]
    out = chat.reply(answer, s1["state"], None, NOW, options=asked["options"])
    action = out["card"]["action"]
    at = (action.get("item") or action["changes"])["at"]
    assert at[:10] == "2027-05-25" and (int(at[11:13]) >= 12) == bool(half)
    assert action["type"] == ("edit_item" if "약속" in text else "add_item")


def test_full_clock_answers_and_other_replies_after_the_question(s1):
    options = chat.reply("내일 5시 30분에 카페 추가해줘", s1["state"], None, NOW)["options"]
    for answer, at in (("오후 5시 30분", "17:30"), ("오후 5시 반이요", "17:30"), ("17시 30분", "17:30"), ("새벽 5시 30분", "05:30")):
        out = chat.reply(answer, s1["state"], None, NOW, options=options)
        assert out["card"]["action"]["item"]["at"][11:16] == at, answer
    for other in ("취소", "아니야", "오후 3시", "오전에 비 와?"):  # 답이 아닌 말은 답으로 읽지 않는다
        out = chat.reply(other, s1["state"], None, NOW, options=options)
        assert not (out["card"] and out["card"]["action"]["type"] == "add_item"), other


@pytest.mark.parametrize("text,at", [
    ("내일 20시 약속을 21시로 바꿔줘", "2027-05-25T21:00:00+09:00"),
    ("내일 저녁 8시 약속을 저녁 9시로 바꿔줘", "2027-05-25T21:00:00+09:00"),
    ("내일 15시에서 17시로 약속 바꿔줘", "2027-05-25T17:00:00+09:00"),
    ("약속 8시에서 9시로 바꿔줘", "2027-05-24T21:00:00+09:00"),
])
def test_edit_reads_the_time_after_ro(s1, text, at):
    assert chat.reply(text, s1["state"], None, NOW)["card"]["action"]["changes"]["at"] == at


@pytest.mark.parametrize("text,at", [
    ("내일 오전 8시 약속을 오후 9시까지 미뤄줘", "2027-05-25T21:00:00+09:00"),
    ("내일 오전 8시 약속을 오후 9시로 미뤄줘", "2027-05-25T21:00:00+09:00"),
    ("내일 오전 8시 약속 오후 9시 바꿔줘", "2027-05-25T21:00:00+09:00"),
    ("내일 오전 8시에서 오후 9시 30분까지 약속 늦춰줘", "2027-05-25T21:30:00+09:00"),
    ("약속 21시까지 미뤄줘", "2027-05-24T21:00:00+09:00"),
])
def test_edit_reads_the_new_time_not_the_old_one(s1, text, at):
    assert chat.reply(text, s1["state"], None, NOW)["card"]["action"]["changes"]["at"] == at


def test_edit_asks_when_the_new_time_is_not_clear(s1):
    out = chat.reply("약속 20시 21시 바꿔줘", s1["state"], None, NOW)
    assert out["card"] is None and "몇 시로 바꿀지" in out["reply"]


def test_old_time_does_not_settle_the_new_half_day(s1):
    asked = chat.reply("내일 오전 10시 약속을 5시로 바꿔줘", s1["state"], None, NOW)
    assert "오전 5시인가요, 오후 5시인가요?" in asked["reply"]
    out = chat.reply("오후", s1["state"], None, NOW, options=asked["options"])
    assert out["card"]["action"]["changes"]["at"] == "2027-05-25T17:00:00+09:00"


def test_rental_hours_settle_the_half_day(s1):
    car = next(i for i in s1["state"].items if i.id == "CAR-1")
    car.opens, car.closes = "08:00", "21:00"
    out = chat.reply("렌터카 픽업 내일 1시 30분으로 바꿔줘", s1["state"], None, NOW)
    assert "13:30" in out["reply"] + out["card"]["text"] and not out.get("options")
    car.opens = car.closes = None
    assert "오전 1시 30분인가요" in chat.reply("렌터카 픽업 내일 1시 30분으로 바꿔줘", s1["state"], None, NOW)["reply"]


@pytest.mark.parametrize("text,title", [
    ("내일 오전에 9시 카페 추가해줘", "카페"),
    ("저녁 약속 11시 50분에 추가해줘", "저녁"), ("카페 내일 3시에 추가해줘", "카페"), ("내일 3시부터 산책 추가해줘", "산책"),
    ("내일 3시쯤 산책 추가해줘", "산책"), ("내일 3시 에코랜드 추가해줘", "에코랜드"), ("내일 3시까지 카페 추가해줘", "카페"),
    ("내일 3시 부터미널 추가해줘", "부터미널"),
])
def test_rules_keep_particles_out_of_the_title(s1, text, title):
    assert chat.by_rules(text, s1["state"], NOW).title == title


def test_edit_and_add_make_cards(s1):
    state = s1["state"]
    edit = chat.reply("약속 30분 늦춰줘", state, None, NOW)
    # 미리 본 절대 시각과 그때의 버전을 카드에 담는다
    assert edit["card"]["action"] == {"type": "edit_item", "item_id": "APT-1",
                                      "changes": {"at": "2027-05-24T21:15:00+09:00"}, "revision": 1}
    assert "20:45 → 21:15" in edit["reply"]
    add = chat.reply("내일 오후 3시 카페 약속 추가해줘", state, None, NOW)
    assert add["card"]["action"] == {"type": "add_item", "item": {"name": "카페", "at": "2027-05-25T15:00:00+09:00"}}
    clash = chat.reply("내일 오후 2시 점심 약속 추가해줘", state, None, NOW)  # 입장권 14:00과 겹침
    assert clash["card"] is None and "겹" in clash["reply"]


def test_vendor_booking_gets_simulated_request_card(s1):
    out = chat.reply("렌터카 픽업 내일 10시로 바꿔줘", s1["state"], None, NOW)
    action = out["card"]["action"]
    assert action["type"] == "vendor_request" and action["item_id"] == "CAR-1" and "05/25 10:00" in action["text"]
    assert "실제로 보내지 않아요" in out["reply"]



def test_edit_card_warns_hotel_deadline(s1):
    """#164: 약속이 숙소 체크인 마감을 넘기면 카드 문장에 경고. 카드는 그대로 만든다."""
    out = chat.reply("약속 22시 30분으로 바꿔줘", s1["state"], None, NOW)
    assert out["card"]["action"]["changes"] == {"at": "2027-05-24T22:30:00+09:00"}
    assert "해솔 스테이 체크인 마감(23:00)보다 30분 늦게 끝나요" in out["card"]["text"]


def test_vendor_card_warns_rental_closes(s1):
    out = chat.reply("렌터카 픽업 20시 30분으로 바꿔줘", s1["state"], None, NOW)
    assert out["card"]["action"]["type"] == "vendor_request"
    assert "영업 종료(20:00) 이후 인수 완료 20:50" in out["card"]["text"]
    calm = chat.reply("렌터카 픽업 내일 10시로 바꿔줘", s1["state"], None, NOW)
    assert "영업" not in calm["card"]["text"]

def test_chat_edit_confirm_applies(client):
    card = client.post("/chat", json={"text": "약속 30분 늦춰줘"}).json()["card"]
    r = client.post("/chat/confirm", json={"card_id": card["card_id"]})
    assert r.status_code == 200
    apt = next(i for i in r.json()["trip"]["items"] if i["id"] == "APT-1")
    assert apt["at"] == "2027-05-24T21:15:00+09:00"


def test_second_open_card_does_not_apply_on_new_time(client):
    """두 카드를 열어 두고 첫 카드를 확인하면, 두 번째 카드는 보인 시각과 다르게 저장하지 않는다(상재 리뷰 ①)."""
    first = client.post("/chat", json={"text": "약속 30분 늦춰줘"}).json()["card"]
    second = client.post("/chat", json={"text": "약속 15분 늦춰줘"}).json()["card"]
    assert "20:45 → 21:00" in second["text"]
    assert client.post("/chat/confirm", json={"card_id": first["card_id"]}).status_code == 200
    r = client.post("/chat/confirm", json={"card_id": second["card_id"]})
    assert r.status_code == 409 and "그새 바뀌어서" in r.json()["reply"]
    trip = r.json()["trip"]
    assert next(i for i in trip["items"] if i["id"] == "APT-1")["at"] == "2027-05-24T21:15:00+09:00"
    assert len(trip["schedule_log"]) == 1


def test_chat_vendor_request_is_simulated(client):
    card = client.post("/chat", json={"text": "렌터카 픽업 내일 10시로 바꿔줘"}).json()["card"]
    r = client.post("/chat/confirm", json={"card_id": card["card_id"]})
    assert r.status_code == 200 and "실제로는 보내지 않았어요" in r.json()["reply"]
    (sent,) = r.json()["trip"]["vendor_requests"]
    assert sent["simulated"] is True and sent["item_id"] == "CAR-1"
    car = next(i for i in api._S["state"].items if i.id == "CAR-1")
    assert car.pickup_at == "2027-05-24T19:00:00+09:00"  # 예약 자체는 그대로


# --- 검색해서 답하기 (지식 목록 + 받은 메일 원문, 벡터 검색 없음) ---

@pytest.mark.parametrize("text,source", [
    ("렌터카 늦게 도착하면 어떻게 돼?", "FK-RENTAL-CLOSE"),
    ("렌터카 취소하면 위약금 있어?", "FK-RENTAL-CANCEL"),
    ("숙소에 늦게 도착하면 어떻게 돼?", "FK-HOTEL-LATE-ARRIVAL"),
    ("비행기 결항되면 어떻게 해?", "FK-AIR-DELAY-NOTICE"),
    ("다음 비행기 놓치면 어떡해?", "FK-AIR-CHECKIN"),
    ("셔틀 몇 시까지 운행해?", "FK-RENTAL-SHUTTLE"),
    ("차가 없다고 하면 어떻게 돼?", "FK-RENTAL-NOCAR"),
    ("도착 시각 바뀐 거 맞아?", "msg-ke1207-a1"),  # 받은 메일 원문
])
def test_rules_find_sources(s1, text, source):
    out = _ask(s1["state"], text)
    assert out["intent"]["kind"] == "ask" and source in [c["source_record_id"] for c in out["citations"]]


@pytest.mark.parametrize("text,query,source", [
    # 규칙(말 그대로 검색)으로는 못 찾거나 엉뚱한 걸 찾는 표현: AI가 검색어로 바꿔 준다
    ("차 늦게 받으면 어떡해?", "렌터카 마감 차량 인수", "FK-RENTAL-CLOSE"),
    ("짐 찾는 데 얼마나 걸려?", "위탁 수하물 출구", "FK-AIR-BAGGAGE"),
    ("호텔 취소하면 환불돼?", "숙박 취소 환급", "FK-HOTEL-CANCEL"),
    ("따로 산 표 못 타면?", "분리 발권 연결편", "FK-AIR-SEPARATE-TICKET"),
])
def test_ai_query_finds_tricky_phrases(s1, monkeypatch, text, query, source):
    monkeypatch.setattr(chat.agent, "make_model", lambda mode="replay", ambiguous=False, **_: _Fake(Intent(kind="ask", query=query)))
    out = chat.reply(text, s1["state"], mode="replay")
    assert out["by"] == "ai" and out["citations"][0]["source_record_id"] == source


def test_quotes_are_verbatim_and_listed(s1):
    out = _ask(s1["state"], "도착 시각 바뀐 거 맞아?")
    mail = next(c for c in out["citations"] if c["source_record_id"] == "msg-ke1207-a1")
    assert mail["quote"] == "KE1207편 제주 도착 예정 시각이 18:00에서 20:30으로 변경되었습니다." and mail["quote"] in out["reply"]


def test_booking_answer_leads_with_schedule_and_keeps_other_topics_in_sources(s1):
    out = chat.respond(Intent(kind="ask", query="호텔 체크인 마감"), s1["state"], bookings=s1["bookings"])
    first = out["citations"][0]
    assert out["reply"].startswith(first["quote"])
    assert "## 예시 기준" in out["reply"] and "국내선" not in out["reply"]
    assert "checkin_until" not in str(out["citations"])
    assert first["label"] not in out["reply"]


def test_no_source_no_answer(s1, monkeypatch):
    monkeypatch.setattr(chat.agent, "make_model", lambda mode="replay", ambiguous=False, **_: _Fake(Intent(kind="ask", query="스노클링 장비")))
    out = chat.reply("스노클링 장비 빌릴 수 있어?", s1["state"], mode="replay")
    assert out["citations"] == [] and out["reply"] == chat.NOT_FOUND and out["card"] is None


def test_unverified_quote_dropped(s1, monkeypatch):
    """인용 검사(#19)를 통과하지 못한 문장은 답에 넣지 않는다."""
    monkeypatch.setattr(chat, "verify_citations", lambda draft, sources: {"ok": False, "missing": []})
    assert _ask(s1["state"], "렌터카 늦게 도착하면 어떻게 돼?")["intent"]["kind"] == "unclear"
    out = chat.respond(Intent(kind="ask", query="렌터카 마감"), s1["state"])
    assert out["citations"] == [] and out["reply"] == chat.NOT_FOUND


def test_out_of_scope_still_wins(s1):
    assert _ask(s1["state"], "제주 맛집 어디야?")["reply"] == chat.OUT_OF_SCOPE


def test_chat_log_keeps_citations(client):
    out = client.post("/chat", json={"text": "렌터카 늦게 도착하면 어떻게 돼?"}).json()
    assert out["card"] is None and out["trip"]["chat"][-1]["citations"] == out["citations"]


# --- 예약 준비 카드 (읽기 전용, #134 → 챗봇 해석으로) ---

@pytest.mark.parametrize("text", [
    "다른 비행기 알아봐 줘", "대체편 있어?", "다른 편으로 예약하고 싶어", "비행기 바꿀 수 있어?", "딴 비행기 없나",
    "이 비행기 말고 다른 거", "항공권 다시 예약해야 해?", "비행기 변경하고 싶어", "다음 비행기 있어?",
    "다른 항공편 찾아줘", "그 편 말고", "비행기표 새로 끊어야 돼?", "예약준비카드",  # 마지막은 #134 서버 테스트용
])
def test_booking_card_words_skip_ai(s1, monkeypatch, text):
    monkeypatch.setattr(chat.agent, "make_model", lambda mode="replay", ambiguous=False, **_: _Fake(AssertionError("AI 호출")))
    out = chat.reply(text, s1["state"], mode="replay")
    assert (out["intent"]["kind"], out["llm_calls"]) == ("booking_card", 0)


@pytest.mark.parametrize("cards,shown,words", [
    ([], None, "제안이 없어요"),
    ([{"flight": "KE9002"}], {"flight": "KE9002"}, "KE9002편"),
    ([{"flight": "KE9002"}, {"flight": "RR202"}], None, "여러 항공편"),  # 애매하면 고르지 않는다
])
def test_booking_card_reply(s1, cards, shown, words):
    out = chat.respond(Intent(kind="booking_card"), s1["state"], booking_cards=cards)
    assert out["booking_card"] == shown and words in out["reply"]


@pytest.mark.parametrize("text,kind", [
    # 비행기·바꾸다·다음 같은 말이 섞여도 다른 명령은 그대로
    ("비행기 결항되면 어떻게 해?", "ask"), ("다음 비행기 놓치면 어떡해?", "ask"), ("비행기 도착 시각 바뀐 거 맞아?", "ask"),
    ("다른 렌터카 업체는?", "ask"), ("택시로 바꿔줘", "approve"), ("리무진 말고 택시로 해줘", "approve"),
    ("약속 30분 늦춰줘", "edit"), ("렌터카는 어떻게 됐어?", "status"),
    # 상재 리뷰(#146) 1번: 대체편을 말해도 승인·거절·근거 질문·상태 조회는 그대로
    ("대체편 승인해줘", "approve"), ("대체편 거절할게", "reject"), ("항공편 변경 수수료 얼마야?", "ask"),
    ("비행기 변경됐어?", "status"), ("다른 편의점 있어?", "ask"),
    # 상재 재리뷰(#146) 1번: 기존 거절 표현도 그대로 거절
    ("대체편 비싸서 안 할래", "reject"), ("비행기 변경 안 할게", "reject"), ("대체편 별로야", "reject"),
])
def test_not_booking_card(s1, text, kind):
    assert chat.by_rules(text, s1["state"]).kind == kind


@pytest.mark.parametrize("text,kind,alt", [  # 상재 리뷰(#146) 2번: '말고' 앞은 고른 것이 아니다
    ("택시 말고 다른 비행기로 해줘", "booking_card", None),
    ("다른 비행기 말고 택시로 해줘", "approve", "ALT-TAXI"),
])
def test_malgo_front_is_not_chosen(s1, text, kind, alt):
    intent = chat.by_rules(text, s1["state"])
    assert (intent.kind, intent.alternative_id) == (kind, alt)


def _with_flight_proposal(state, taxi_too=True):
    """S1 상태에 대체 항공편 제안 하나를 더한 사본(S8 녹화 없이 항공편 제안을 만들려고)."""
    state = state.model_copy(deep=True)
    taxi = state.proposals[0]
    state.alternatives = [*state.alternatives, {"id": "ALT-FLT", "name": "KE9002 대체편", "kind": "flight"}]
    flight = taxi.model_copy(update={"proposal_id": "P-FLT", "alternative_id": "ALT-FLT"})
    state.proposals = [taxi, flight] if taxi_too else [flight]
    return state


@pytest.mark.parametrize("text,action", [("대체편 승인해줘", "user_approved"), ("대체편 거절할게", "user_rejected")])
def test_approve_reject_still_make_confirm_card(s1, text, action):
    out = chat.reply(text, _with_flight_proposal(s1["state"]), mode=None)
    assert out["card"]["action"]["type"] == action and out["card"]["buttons"] == ["바꾸기", "취소"]


@pytest.mark.parametrize("text", ["대체편 승인해줘", "대체편 거절할게", "비행기 변경 안 할게"])
def test_flight_approve_without_flight_proposal(s1, text):
    """상재 재리뷰(#146) 2번: S1엔 택시 제안뿐. 항공편을 말했으면 택시 카드를 만들지 않고 없다고 안내한다."""
    out = chat.reply(text, s1["state"], mode=None)
    assert out["card"] is None and "대체 항공편 제안이 없어요" in out["reply"]


def _phrases():
    with open(Path(__file__).with_name("chat_phrases.csv"), encoding="utf-8") as f:
        return [pytest.param(r, id=f"{r['state']}:{r['text']}") for r in csv.DictReader(f)]


@pytest.mark.parametrize("row", _phrases())
def test_chat_phrases(s1, row):
    """리뷰에서 나온 문장 모음(tests/chat_phrases.csv). 새 문장은 표에 한 줄 추가. card가 비었으면 확인 카드가 없어야 한다."""
    state = _with_flight_proposal(s1["state"], taxi_too=False) if row["state"] == "flight" else s1["state"]
    out = chat.reply(row["text"], state, mode=None)
    action = out["card"] and out["card"]["action"]
    card = action and f"{action['type']}:{action.get('proposal_ref') or action.get('item_id')}"
    assert (out["intent"]["kind"], card or "") == (row["kind"], row["card"]), out["reply"]


def test_price_reject_reason_is_cost(s1):
    assert chat.by_rules("대체편은 가격 차이가 커서 거절할게", s1["state"]).reason == "cost_over"


def test_flight_approve_picks_flight_proposal(s1):
    """승인 대기가 여럿이어도 항공편을 말했으면 항공편 제안을 고른다."""
    state = _with_flight_proposal(s1["state"])
    out = chat.reply("대체편 승인해줘", state, mode=None)
    assert out["card"]["action"] == {"type": "user_approved", "proposal_ref": "P-FLT"}
    out = chat.reply("택시로 해줘", state, mode=None)  # 항공편을 말하지 않으면 예전처럼 되묻는다
    assert out["card"] is None and "어느 제안" in out["reply"]


@pytest.mark.parametrize("text", ["저녁 걸로 갈 수 있어?", "비행기 못 타면 뭐 타고 가?", "이거 말고 다른 시간 거"])
def test_vague_words_go_to_ai(s1, monkeypatch, text):
    """규칙에 없는 애매한 말은 AI에 맡긴다(규칙이 먼저 가로채지 않음)."""
    calls = []
    monkeypatch.setattr(chat.agent, "make_model", lambda mode="replay", ambiguous=False, **_: calls.append(1) or _Fake(Intent(kind="booking_card")))
    out = chat.reply(text, s1["state"], mode="replay", booking_cards=[{"flight": "KE9002"}])
    assert calls and out["by"] == "ai" and out["booking_card"] == {"flight": "KE9002"}


# --- 예약 메일 원문 (희주 확인 조건: 확실·발신자 확인·이 여행만, 개인 정보 가림, 일정 정보 한 줄) ---

def test_mask_hides_private_info():
    text = "탑승객: 홍길동\n연락처 안내\n고객센터 064-000-0000\nhelp@rent.example 로 문의\n카드 1234-5678-9012-3456\n승인번호 12345678\n픽업: 5월 24일 19:00"
    out = chat.mask(text)
    for secret in ("홍길동", "064-000-0000", "help@rent.example", "1234-5678", "12345678"):
        assert secret not in out
    assert "픽업: 5월 24일 19:00" in out


@pytest.mark.parametrize("secret, text", [
    ("홍길동", "안녕하세요 홍길동님, 5월 24일 15:00 체크인 예약이 확정되었습니다"),
    ("홍길동", "홍길동 고객님 픽업: 19:00"),
    ("1234 5678", "문의 010 1234 5678"),
    ("064.000", "고객센터 064.000.0000"),
    ("10-1234", "+82 10-1234-5678"),
    ("010", "연락: 010-1234-5678"),
    ("Kim", "Guest: Kim Minsu"),
    ("Lee", "Name: Lee"),
])
def test_mask_real_mail_shapes(secret, text):  # 희주 리뷰 3번: 실제 메일에 흔한 모양
    assert secret not in chat.mask(text)


def test_mask_keeps_schedule_words():
    assert chat.mask("고객님의 렌터카 예약이 확정되었습니다.\n체크인: 5월 24일 15:00~23:00") == \
        "고객님의 렌터카 예약이 확정되었습니다.\n체크인: 5월 24일 15:00~23:00"


def _mail(rid, signed=True):
    from reroute.pipeline.gmail import Mail
    # 실제 항공사·숙소는 등록 발신자가 아니다(verified=False): 서명(DKIM·DMARC)만 본다
    return Mail(record_id=rid, sender="업체", verified=False, signed=signed, subject="예약", text="영업시간: 08:00~20:00",
                received_at=datetime.fromisoformat("2027-05-01T10:00:00+09:00"))


def test_only_sure_signed_mails_of_this_trip():
    cards = [{"id": "m1", "status": "sure", "title": "A"}, {"id": "m2", "status": "check", "title": "B"},
             {"id": "m3", "status": "sure", "title": "C"}]
    mails = [_mail("m1"), _mail("m2"), _mail("m3", signed=False)]
    assert list(chat.booking_sources(cards, mails, "TRIP-1", "TRIP-1")) == ["m1"]
    assert chat.booking_sources(cards, mails, "TRIP-2", "TRIP-1") == {}


def test_rental_hours_quoted_from_my_booking_mail(client):
    out = client.post("/chat", json={"text": "렌터카 몇 시까지 해?"}).json()
    mine = [c for c in out["citations"] if "예약 메일" in c["label"]]
    assert mine and mine[0] == out["citations"][0]  # 내 예약 메일이 먼저
    assert {c["source_record_id"] for c in mine} == {mine[0]["source_record_id"]}  # 메일 한 통에서 한 줄만
    assert mine[0]["quote"] == "영업시간: 08:00~20:00 (마감 이후 픽업 불가)"  # '몇 시까지' = 영업 마감, 픽업 시각이 아니다
    assert "예약 당시 기준" in mine[0]["label"] and "예약할 때 기준" in out["reply"]  # 바뀐 일정과 헷갈리지 않게


@pytest.mark.parametrize("query", ["탑승객 이름", "예약자 연락처", "고객센터 전화번호", "예약번호 확인"])
def test_private_lines_never_quoted(s1, query):
    out = chat.respond(Intent(kind="ask", query=query), s1["state"], bookings=s1["bookings"])
    quotes = " ".join(c["quote"] for c in out["citations"])
    assert "홍길동" not in quotes and "064-" not in quotes and "가림" not in quotes


def test_intent_schema_has_types_for_real_models():
    """실제 모델의 응답 형식 검사는 타입 없는 칸을 거부한다(가짜 모델 테스트로는 안 드러나던 400)."""
    props = Intent.model_json_schema()["properties"]
    untyped = [k for k, v in props.items() if not any(x in v for x in ("type", "anyOf", "$ref", "enum", "allOf"))]
    assert untyped == []


@pytest.mark.parametrize("value", [True, 30000, "taxi", ["APT-1"], None])
def test_intent_value_keeps_its_kind(value):
    assert Intent(kind="option", value=value).value == value and type(Intent(kind="option", value=value).value) is type(value)



def test_option_name_in_field_still_works(s1):
    """실제 모델이 옵션 이름을 field에 넣은 응답(12/16 실측)도 같은 확인 카드가 된다."""
    out = chat.respond(Intent(kind="option", field="max_extra_cost", value=30000), s1["state"])
    assert out["card"]["action"] == {"type": "set_option", "name": "max_extra_cost", "value": 30000}


# --- 로컬 모델(Gemma 등) 먼저, 못 하면 상위 모델 (#33) ---

class _FakeLocal(_Fake):
    def with_structured_output(self, schema, method=None):
        return self


def _local_on(monkeypatch, result):
    """로컬 모델은 result를, 유료 모델은 unclear를 돌려준다. 유료 모델을 부른 ambiguous 값을 기록."""
    big = []
    monkeypatch.setattr(chat.agent, "local_model", lambda: _FakeLocal(result))
    monkeypatch.setattr(chat.agent, "make_model", lambda mode="replay", ambiguous=False, **_: big.append(ambiguous) or _Fake(Intent(kind="unclear")))
    return big


def test_local_model_first_costs_nothing(s1, monkeypatch):
    """로컬이 고른 대안으로 확인 카드. 모델이 채운 상관없는 칸(item_id)은 버린다."""
    big = _local_on(monkeypatch, Intent(kind="approve", alternative_id="ALT-TAXI", item_id="FLT-1", name="preferred_transport"))
    out = chat.reply("택시 타고 갈래요", s1["state"], mode="replay")
    assert (out["by"], out["llm_calls"], big) == ("local", 0, [])
    assert out["intent"] == {"kind": "approve", "alternative_id": "ALT-TAXI"}
    assert out["card"]["action"] == {"type": "user_approved", "proposal_ref": "PRP-EVT-101"}


def test_local_number_text_becomes_int(s1, monkeypatch):
    _local_on(monkeypatch, Intent(kind="option", name="max_extra_cost", value="20000"))
    out = chat.reply("추가 비용은 2만 원까지만 쓸게", s1["state"], mode="replay")
    assert out["card"]["action"] == {"type": "set_option", "name": "max_extra_cost", "value": 20000}


@pytest.mark.parametrize("result", [None, TimeoutError("느림"),
                                    Intent(kind="edit", item_id="APT-1", minutes=30, at="2027-05-24T22:00:00+09:00"), Intent(kind="unclear"), Intent(kind="option", name="max_extra_cost"),
                                    Intent(kind="add", title="박물관")])
def test_local_failure_goes_to_large_model(s1, monkeypatch, result):
    """꺼짐·시간 초과·모르겠음·칸 부족이면 상위 모델(ambiguous=True)에 넘긴다."""
    big = _local_on(monkeypatch, result)
    out = chat.reply("뭔가 애매한 말", s1["state"], mode="replay")
    assert (out["by"], out["llm_calls"], big) == ("ai", 1, [True])


def test_local_off_keeps_small_model(s1, monkeypatch):
    big = []
    monkeypatch.setattr(chat.agent, "make_model", lambda mode="replay", ambiguous=False, **_: big.append(ambiguous) or _Fake(Intent(kind="status")))
    assert chat.reply("렌터카 어떻게 됐어?", s1["state"], mode="replay")["by"] == "ai" and big == [False]


@pytest.mark.parametrize("text,result", [
    ("시간 되면 해줘", Intent(kind="edit", item_id="APT-1", minutes=-30)),
    ("문제 없으면 택시로 해줘", Intent(kind="approve", alternative_id="ALT-TAXI")),
    ("괜찮으면 예산 3만 원으로", Intent(kind="option", name="max_extra_cost", value=30000)),
])
def test_conditional_change_asks_back(s1, monkeypatch, text, result):
    """조건 붙은 바꾸는 말은 모델이 뭐라 하든 되묻는다(확인 카드 없음)."""
    _local_on(monkeypatch, result)
    out = chat.reply(text, s1["state"], mode="replay")
    assert out["intent"]["kind"] == "unclear" and out["card"] is None


def test_local_schema_only_known_ids(s1):
    """작은 모델이 없는 id를 지어내지 못하게 응답 형식에서 고를 수 있는 값을 좁힌다."""
    props = chat._local_schema(s1["state"]).model_json_schema()["properties"]
    alt_enum = next(x["enum"] for x in props["alternative_id"]["anyOf"] if "enum" in x)
    assert "ALT-TAXI" in alt_enum and "ALT-MADEUP" not in alt_enum


@pytest.mark.parametrize("text,result,want", [
    ("됐어 안 바꿀래", Intent(kind="approve"), {"kind": "unclear"}),
    ("버스는 안 탈래, 택시로", Intent(kind="approve", alternative_id="ALT-BUS"), {"kind": "approve", "alternative_id": "ALT-TAXI"}),
    ("다른 비행기 말고 택시로 해줘", Intent(kind="booking_card"), {"kind": "approve", "alternative_id": "ALT-TAXI"}),
    ("렌터카 1시간 늦춰줘", Intent(kind="edit", item_id="CAR-1", minutes=30), {"kind": "edit", "item_id": "CAR-1", "minutes": 60}),
    ("비싸지 않으면 승인", Intent(kind="reject", reason="cost_over"), {"kind": "unclear"}),
    ("제안대로 진행해", Intent(kind="approve"), {"kind": "approve"}),
    ("리무진이 낫지 택시는 별로", Intent(kind="approve", alternative_id="ALT-LIMO"), {"kind": "approve", "alternative_id": "ALT-LIMO"}),
])
def test_code_checks_model_answer(s1, monkeypatch, text, result, want):
    """12/16 Gemma 실측 오류: 부정 뒤 대안만 인정, 조건 붙은 말은 되묻기, 숫자는 규칙이 읽은 값."""
    _local_on(monkeypatch, result)
    assert chat.reply(text, s1["state"], mode="replay")["intent"] == want


# --- 진 리뷰(#179): 금지 명령·정정한 값 ---

@pytest.mark.parametrize("text", ["택시로 하지 마", "택시로 바꾸지 마", "택시는 하지 말아 줘"])
def test_prohibit_is_never_approval(s1, text):
    """모델이 approve로 읽어도 '하지 마'면 승인 카드를 만들지 않는다. 규칙만 쓸 때도 같다."""
    assert chat._guard(Intent(kind="approve", alternative_id="ALT-TAXI"), text, s1["state"]).kind != "approve"
    assert chat.by_rules(text, s1["state"]).kind != "approve"


@pytest.mark.parametrize("text,value", [("예산 3만 원 말고 5만 원으로 바꿔줘", 50000), ("예산 5만 원으로 바꿔줘", 50000)])
def test_corrected_budget_uses_value_after_malgo(s1, text, value):
    assert chat._guard(Intent(kind="option", name="max_extra_cost", value=50000), text, s1["state"]).value == value
    assert chat.by_rules(text, s1["state"]).value == value


def test_corrected_transfers_uses_value_after_malgo(s1):
    assert chat.by_rules("환승 2번 말고 1번으로", s1["state"]).value == 1


def test_amount_before_budget_word_is_not_option(s1):
    assert chat.by_rules("택시 4만 원이면 예산 넘어?", s1["state"]).kind != "option"


# --- 늦잠·지각 신고(#167): 사람이 늦는 경우를 코드가 계산 ---
def _at(h, m):
    from zoneinfo import ZoneInfo
    return datetime(2027, 5, 24, h, m, tzinfo=ZoneInfo("Asia/Seoul"))


def _trip():
    from reroute.tools.loader import load_trip_state
    return load_trip_state()


@pytest.mark.parametrize(("minutes", "risk", "done"), [(30, [], "19:50"), (60, ["CAR-1"], "20:20"), (150, ["CAR-1", "APT-1"], "21:50")])
def test_person_delay_numbers(minutes, risk, done):
    """이슈 기준: 18:30에 30분 → 19:30 + 인수 20분 = 19:50 ≤ 20:00, 1시간 → 20:20 > 20:00."""
    from reroute.tools import calc
    impact = calc.person_delay(_trip(), _at(18, 30), minutes)
    assert impact.at_risk == risk
    assert f"{impact.new_times['pickup_done.CAR-1']:%H:%M}" == done


def test_person_delay_flight_next_is_not_calculated():
    from reroute.tools import calc
    impact = calc.person_delay(_trip(), _at(17, 0), 30)  # 다음 일정이 18:00 도착 항공편
    assert impact.at_risk == [] and impact.calc_steps == [calc.FLIGHT_NEXT]


@pytest.mark.parametrize(("text", "minutes"), [("늦잠 자서 1시간 늦어", 60), ("30분 지각할 것 같아", 30), ("한 시간 반 늦을 것 같아", 90),
                                               ("1시간 30분 늦겠어", 90), ("늦을 것 같아", None)])
def test_self_delay_rules(text, minutes):
    assert chat.by_rules(text, _trip()) == Intent(kind="self_delay", minutes=minutes)


def test_self_delay_is_not_an_edit():
    assert chat.by_rules("약속 30분 늦춰줘", _trip()).kind == "edit"


def test_self_delay_cards():
    state = _trip()
    ok = chat.reply("늦잠 자서 30분 늦어", state, mode=None, now=_at(18, 30))
    # 렌터카는 괜찮지만 약속까지 이동 시간을 몰라 '괜찮다'고 하지 않는다(희주 #178 리뷰)
    assert ok["card"] is None and "19:50 ≤ 20:00" in ok["reply"] and ok["llm_calls"] == 0
    assert "괜찮아요" not in ok["reply"] and "친구와 저녁 약속, 해솔 스테이에 맞는지는 확인이 필요" in ok["reply"]
    late = chat.reply("늦잠 자서 1시간 늦어", state, mode=None, now=_at(18, 30))
    assert late["card"]["action"]["type"] == "vendor_request" and late["card"]["action"]["item_id"] == "CAR-1"
    assert "20:20 > 20:00" in late["card"]["text"]
    ask = chat.reply("늦을 것 같아", state, mode=None, now=_at(18, 30))
    assert ask["card"] is None and "몇 분" in ask["reply"]
    assert state == _trip()  # 신고만으로 일정이 바뀌지 않는다(카드 확인 전)


def test_self_delay_late_appointment_gets_edit_card():
    state = _trip()
    state.items = [i for i in state.items if i.id != "CAR-1"]  # 렌터카가 없으면 약속이 첫 위험
    state.plan = [i for i in state.plan if i != "CAR-1"]
    out = chat.reply("20분 늦어", state, mode=None, now=_at(20, 0))
    assert out["card"]["action"]["type"] == "edit_item" and out["card"]["action"]["item_id"] == "APT-1"


def test_self_delay_known_travel_says_ok():
    """이동 시간이 모두 알려져 있고 늦지 않을 때만 '괜찮아요'."""
    state = _trip()
    for leg in state.legs:
        leg["travel_min"] = leg["travel_min"] or 10
    out = chat.reply("늦잠 자서 30분 늦어", state, mode=None, now=_at(18, 30))
    assert out["card"] is None and "괜찮아요" in out["reply"]


def test_self_delay_many_risks_one_card():
    late = chat.reply("2시간 반 늦을 것 같아", _trip(), mode=None, now=_at(18, 30))
    assert late["card"]["action"]["item_id"] == "CAR-1" and "다시 계산해 드릴게요" in late["card"]["text"]


@pytest.mark.parametrize(("travel", "deadline", "expected", "confirm_hotel"), [
    (10, "23:00", "다음 일정은 괜찮아요", None),
    (None, "23:00", "해솔 스테이에 맞는지는 확인이 필요", None),
    (None, "22:30", "해솔 스테이까지 이동 시간이나 도착 예정 시각을 확인해 주세요", None),
    (90, "23:00", "해솔 스테이에 문제가 생겨요", False),
    (90, "23:00", "해솔 스테이에 문제가 생겨요", True),
])
def test_chat_edit_resumes_delay_without_adding_it_twice(client, monkeypatch, travel, deadline, expected, confirm_hotel):
    state = api._S["state"]
    state.items = [i for i in state.items if i.id != "CAR-1"]
    state.plan.remove("CAR-1")
    next(i for i in state.items if i.id == "HTL-1").checkin_until = f"2027-05-24T{deadline}:00+09:00"
    next(leg for leg in state.legs if leg["from"] == "APT-1")["travel_min"] = travel
    monkeypatch.setattr(api, "_now", lambda _: _at(20, 0))
    monkeypatch.setattr(chat, "interpret", lambda text, state, mode, now, reserve=None: (chat.by_rules(text, state, now), "rules", 0))

    first = client.post("/chat", json={"text": "늦잠 자서 1시간 늦어"}).json()
    assert "_delay" not in first and "_delay_impact" not in first
    assert "options" not in first and "APT-1" in first["trip"]["delay_impact"]["at_risk"]  # 승인하지 않아도 늦는 것은 그대로다
    assert first["card"]["action"]["changes"]["at"] == "2027-05-24T21:45:00+09:00"
    r = client.post("/chat/confirm", json={"card_id": first["card"]["card_id"], "ok": True})
    assert r.status_code == 200
    trip = r.json()["trip"]
    assert next(i for i in trip["items"] if i["id"] == "APT-1")["at"] == "2027-05-24T21:45:00+09:00"
    assert len(trip["schedule_log"]) == 1 and not trip["vendor_requests"]
    assert expected in r.json()["reply"] and "친구와 저녁 약속에 문제가" not in r.json()["reply"]
    assert trip["delay_impact"] == {
        "at_risk": ["HTL-1"] if confirm_hotel is not None or deadline == "22:30" else [],
        "unconfirmed": ["HTL-1"] if travel is None else [],
    }
    next_card = trip["chat"][-1].get("card")
    if confirm_hotel is None:
        assert next_card is None
    else:
        assert next_card["action"]["type"] == "vendor_request" and next_card["card_id"] != first["card"]["card_id"]
        assert next_card["hotel_checkin"] == {
            "deadline": "2027-05-24T23:00:00+09:00",
            "estimated_arrival": "2027-05-25T00:15:00+09:00",
            "inquiry": next_card["action"]["text"],
        }
        assert "05/25 00:15쯤 도착할 예정입니다" in next_card["hotel_checkin"]["inquiry"]
    assert client.get("/trip").json()["chat"][-1] == trip["chat"][-1]
    assert client.post("/chat/confirm", json={"card_id": first["card"]["card_id"], "ok": True}).status_code == 404
    if next_card:
        response = client.post("/chat/confirm", json={"card_id": next_card["card_id"], "ok": confirm_hotel})
        assert response.status_code == 200
        resolved = response.json()["trip"]
        assert resolved["delay_impact"] == trip["delay_impact"]
        assert resolved["items"] == trip["items"]
        requests = resolved["vendor_requests"]
        if confirm_hotel:
            assert len(requests) == 1 and requests[0]["simulated"] is True
            assert requests[0]["text"] == next_card["hotel_checkin"]["inquiry"]
        else:
            assert not requests
    new_report = client.post("/chat", json={"text": "10분 늦어"}).json()
    assert "APT-1" in new_report["trip"]["delay_impact"]["at_risk"]  # 옛 신고(1시간)는 새 신고로 바뀐다
    assert api._S["active_delay"]["minutes"] == 10
    assert new_report["trip"]["schedule_log"] == trip["schedule_log"]


def test_chat_edit_withdraws_changed_ambient_proposal(client):
    old = client.post("/chat", json={"text": "택시로 해줘"}).json()["card"]
    old_id = old["action"]["proposal_ref"]
    edit = client.post("/chat", json={"text": "약속 1시간 당겨줘"}).json()["card"]

    r = client.post("/chat/confirm", json={"card_id": edit["card_id"], "ok": True})
    assert r.status_code == 200
    proposals = r.json()["trip"]["proposals"]
    assert [(p["status"], p["proposal_id"] == old_id) for p in proposals] == [
        ("withdrawn", True), ("pending_approval", False),
    ]
    assert client.post("/chat/confirm", json={"card_id": old["card_id"], "ok": True}).status_code == 404
    assert client.post("/approve", json={"proposal_id": old_id}).status_code == 409


def test_chat_edit_clears_resolved_flight_risk(client):
    state = api._S["state"]
    state.items = [i for i in state.items if i.id != "CAR-1"]
    state.plan.remove("CAR-1")
    edit = client.post("/chat", json={"text": "약속 30분 늦춰줘"}).json()["card"]
    r = client.post("/chat/confirm", json={"card_id": edit["card_id"], "ok": True})
    assert r.status_code == 200 and "남은 위험이 없어요" in r.json()["reply"]
    trip = r.json()["trip"]
    step = next(step for step in trip["steps"] if step["after_event"] == "EVT-101")
    assert step["decision"] == "silent_no_impact" and step["shown"]["impact"]["at_risk"] == []
    assert [p["status"] for p in trip["proposals"]] == ["withdrawn"]


def test_chat_edit_cancel_keeps_old_proposal_and_schedule(client):
    old = client.post("/chat", json={"text": "택시로 해줘"}).json()["card"]
    edit = client.post("/chat", json={"text": "약속 1시간 당겨줘"}).json()["card"]
    r = client.post("/chat/confirm", json={"card_id": edit["card_id"], "ok": False})
    assert r.status_code == 200 and not r.json()["trip"]["schedule_log"]
    assert client.post("/chat/confirm", json={"card_id": old["card_id"], "ok": True}).status_code == 200


def test_chat_add_unrelated_appointment_keeps_pending_proposal(client, monkeypatch):
    old = client.post("/chat", json={"text": "택시로 해줘"}).json()["card"]
    monkeypatch.setattr(chat, "interpret", lambda text, state, mode, now, reserve=None: (chat.by_rules(text, state, now), "rules", 0))
    new = client.post("/chat", json={"text": "내일 오전 10시 카페 약속 추가해줘"}).json()["card"]
    r = client.post("/chat/confirm", json={"card_id": new["card_id"], "ok": True})
    assert r.status_code == 200
    trip = r.json()["trip"]
    assert [row["item_id"] for row in trip["schedule_log"]] == ["USR-1"]
    assert [(p["proposal_id"], p["status"]) for p in trip["proposals"]] == [
        (old["action"]["proposal_ref"], "pending_approval"),
    ]


def test_new_delay_invalidates_the_old_vendor_request_card(client, monkeypatch):
    monkeypatch.setattr(api, "_now", lambda _: _at(18, 30))
    monkeypatch.setattr(chat, "interpret", lambda text, state, mode, now, reserve=None: (chat.by_rules(text, state, now), "rules", 0))
    old = client.post("/chat", json={"text": "늦잠 자서 1시간 늦어"}).json()["card"]
    assert old["action"]["type"] == "vendor_request"

    reported = client.post("/chat", json={"text": "30분 늦어"}).json()
    assert reported["card"] is None
    assert client.post("/chat/confirm", json={"card_id": old["card_id"], "ok": True}).status_code == 404
    assert not client.get("/trip").json()["vendor_requests"]


def test_local_edit_answer_becomes_self_delay(s1, monkeypatch):
    """로컬 모델이 늦잠 신고를 일정 늦추기로 읽어도 코드가 늦잠 신고로 바로잡는다(#178·#179 합침)."""
    _local_on(monkeypatch, Intent(kind="edit", item_id="APT-1", minutes=60))
    assert chat.reply("늦잠 자서 1시간 늦어", s1["state"], mode="replay")["intent"] == {"kind": "self_delay", "minutes": 60}


@pytest.mark.parametrize("text,result", [  # 진 #179 재리뷰: 금지 명령은 수정·추가·옵션도 카드를 만들지 않는다
    ("약속 30분 당기지 마", Intent(kind="edit", item_id="APT-1", minutes=-30)),
    ("내일 오후 3시 카페 추가하지 마", Intent(kind="add", title="카페", at="2027-05-25T15:00:00+09:00")),
    ("예산 3만 원으로 바꾸지 마", Intent(kind="option", name="max_extra_cost", value=30000)),
    ("그 제안 거절하지 마", Intent(kind="reject", reason="custom")),
])
def test_prohibit_never_makes_change_card(s1, monkeypatch, text, result):
    _local_on(monkeypatch, result)
    out = chat.reply(text, s1["state"], mode="replay")
    assert out["intent"]["kind"] == "unclear" and out["card"] is None
    rules = chat.reply(text, s1["state"], mode=None)
    assert rules["card"] is None and rules["action"] is None


def test_ji_malgo_is_choice_not_prohibit(s1):
    """'타지 말고'는 금지가 아니라 다른 걸 고르는 말."""
    out = chat.reply("택시 타지 말고 리무진으로 해줘", s1["state"], mode=None)
    assert out["intent"] == {"kind": "approve", "alternative_id": "ALT-LIMO"}


def test_chat_travel_uses_selected_option_and_bound_hotel(client):
    state = api._S["state"]
    hotel = next(i for i in state.items if i.type == "hotel")
    hotel.location = "  서울역  "
    card = client.post("/chat", json={"text": "택시 말고 리무진으로 해줘"}).json()["card"]
    assert card["travel"]["destination"] == "서울역"
    assert card["travel"]["cost"] == next(a["cost"] for a in state.alternatives if a["id"] == "ALT-LIMO")
    hotel.location = "미정"
    assert client.post("/chat", json={"text": "택시로 해줘"}).json()["card"]["travel"]["destination"] is None
    assert "travel" not in client.post("/chat", json={"text": "거절해줘"}).json()["card"]


@pytest.mark.parametrize("text,item,at", [
    ("호텔 체크인 오늘 밤 11시 30분으로 바꿔줘", "HTL-1", "2027-05-24T23:30:00+09:00"),
    ("해솔 스테이 도착을 내일 새벽 1시로 옮겨줘", "HTL-1", "2027-05-25T01:00:00+09:00"),
    ("저녁 약속 오늘 밤 9시 반으로 옮겨줘", "APT-1", "2027-05-24T21:30:00+09:00"),
])
def test_model_edit_cannot_override_target_or_mix_times(s1, monkeypatch, text, item, at):
    wrong = Intent(kind="edit", item_id="APT-1", minutes=30, at=at)
    monkeypatch.setattr(chat, "by_local", lambda *args: wrong)
    intent, _, _ = chat.interpret(text, s1["state"], "live", NOW)
    assert (intent.item_id, intent.at, intent.minutes) == (item, at, None)


def test_comparison_does_not_choose_an_alternative(s1, monkeypatch):
    monkeypatch.setattr(chat, "by_local", lambda *args: Intent(kind="approve", alternative_id="ALT-BUS"))
    out = chat.reply("택시랑 버스 중에 어느 걸 고를까?", s1["state"], "live", NOW)
    assert not out.get("card") and not out.get("action")


def test_direct_add_and_motion_sickness(s1):
    state = s1["state"]
    intent = chat._direct_intent("모레 오후 3시 전시회를 일정에 넣어 주세요", state, NOW)
    assert (intent.kind, intent.title, intent.at) == ("add", "전시회", "2027-05-26T15:00:00+09:00")
    assert chat._direct_intent("내일 9시 회의를 일정에 넣지 마", state, NOW) is None
    assert chat._direct_intent("내일 9시 회의 말고 산책을 일정에 넣어줘", state, NOW) is None
    assert chat._direct_intent("버스 타면 멀미가 나서 싫어", state, NOW).kind == "unclear"
    rejection = chat._direct_intent("택시 타면 멀미가 나서 싫어", state, NOW)
    assert (rejection.kind, rejection.reason) == ("reject", "custom")


@pytest.mark.parametrize("text,expected", [
    ("친구랑 저녁 약속 30분 미루면 호텔 체크인 괜찮아?", "21:15"),
    ("저녁 약속 15분 당기면 렌터카 찾고 갈 수 있을까?", "20:30"),
    ("렌터카 그냥 포기하고 버스 타는 게 나을까?", "비용"),
])
def test_travel_what_if_is_read_only(s1, text, expected):
    state = s1["state"]
    before = state.model_dump()
    out = chat.reply(text, state, "live", NOW)
    assert expected in out["reply"]
    assert not out["card"] and not out["action"] and not out["llm_calls"]
    assert state.model_dump() == before



@pytest.mark.parametrize("tail, hint", [
    ("아니, 그냥 그대로 둘게", "변경하지 않았어요"),
    ("아니, 취소할게", "약속 자체"),
    ("아니 10분 아니면 20분 미뤄줘", "다시"),
    ("아니 렌터카를 10분만 미뤄줘", "다시"),
])
def test_same_message_withdraw_or_clarify(client, tail, hint):
    before = client.post("/reset", json={"scenario_id": "S1"}).json()
    out = client.post("/chat", json={"text": "약속 30분 미뤄줘. " + tail}).json()
    assert out["card"] is out["action"] is None
    assert hint in out["reply"]
    for key in ("items", "schedule_log", "vendor_requests"):
        assert out["trip"][key] == before[key]


def test_same_message_correct_shift(client):
    text = "약속 30분 미뤄줘 아니 10분만 미뤄줘"
    state = api._S["state"]
    for minutes in (10, 30):
        model = chat.Intent(kind="edit", item_id="APT-1", minutes=minutes)
        assert chat._guard(model, text, state, NOW).minutes == 10
    assert chat.by_rules(text, state, NOW).minutes == 10
    out = client.post("/chat", json={"text": text}).json()
    card = out["card"]
    expected = "2027-05-24T20:55:00+09:00"
    assert card["action"]["changes"]["at"] == expected
    assert "20:45 → 20:55" in card["text"]
    assert not out["trip"]["schedule_log"]
    result = client.post("/chat/confirm", json={"card_id": card["card_id"]})
    assert result.status_code == 200
    trip = result.json()["trip"]
    assert next(i for i in trip["items"] if i["id"] == "APT-1")["at"] == expected
    assert len(trip["schedule_log"]) == 1



@pytest.mark.parametrize("text,asks", [
    ("요즘 좀 지쳐서 그런데 이번엔 전체적으로 좀 느긋하게 다니고 싶은 마음이에요", False),  # #228 재현 문장
    ("그래서 좀 쉬고 싶어", False),
    ("내일 뭐 할까", False),
    ("이번 여행은 천천히 할게", False),
    ("오늘은 컨디션이 괜찮아", False),
    ("짐이 많아서 걱정이야", False),
    ("음 글쎄 그걸로 할까", True),
    ("시간 되면 택시로 바꿔줘", True),
    ("리무진 말고 해줘", True),
    ("그래", True),
    ("오늘은 컨디션이 좋아졌어", False),
    ("요즘 걷는 게 좋아", False),
    ("좋아요", True),
    ("괜찮아요", True),
    ("괜찮으면 진행해줘", True),
    ("그쪽은 사람이 많을까?", False),
    ("그쪽", True),
    ("그쪽으로 할까?", True),
])
def test_unclear_with_pending_asks_only_when_about_proposal(s1, text, asks):
    state = s1["state"]
    assert any(p.status == "pending_approval" for p in state.proposals)
    before = state.model_dump()
    out = chat.respond(Intent(kind="unclear"), state, text=text)
    assert ("승인할지 거절할지" in out["reply"]) is asks
    if not asks:
        assert out["reply"].startswith(chat.HELP) and "승인을 기다리는 제안" in out["reply"]
    assert out["card"] is None and out["action"] is None and state.model_dump() == before


def test_unclear_reply_path_passes_text(s1, monkeypatch):
    monkeypatch.setattr(chat, "interpret", lambda *a, **k: (Intent(kind="unclear"), "ai", 1))
    out = chat.reply("요즘 좀 지쳐서 느긋하게 다니고 싶어요", s1["state"], None)
    assert "승인할지 거절할지" not in out["reply"] and "승인을 기다리는 제안" in out["reply"]
    # 글을 넘기지 않는 기존 호출, 대기 제안이 없을 때는 그대로
    assert "승인할지 거절할지" in chat.respond(Intent(kind="unclear"), s1["state"])["reply"]
    for p in s1["state"].proposals:
        p.status = "rejected"
    assert chat.respond(Intent(kind="unclear"), s1["state"], text="그래")["reply"] == chat.HELP


@pytest.mark.parametrize("text", ["음 글쎄 그걸로 할까", "괜찮으면 진행해줘"])
def test_hesitant_approval_asks_on_rules_path(s1, text):
    """규칙 경로(/chat)에서 되묻기만 하고 새 카드·상태 변경이 없어야 한다(상재 #242 리뷰)."""
    state = s1["state"]
    before = state.model_dump()
    out = chat.reply(text, state, None)
    assert out["intent"]["kind"] == "unclear" and "승인할지 거절할지" in out["reply"]
    assert out["card"] is None and out["action"] is None and state.model_dump() == before


def test_unclear_with_pending_on_model_paths(s1, monkeypatch):
    """interpret는 그대로 두고 모델 답만 가짜로: AI·로컬 경로에서도 #228 동작이 같다."""
    monkeypatch.setattr(chat.agent, "make_model", lambda *a, **k: _Fake(Intent(kind="unclear")))
    out = chat.reply("요즘 좀 지쳐서 느긋하게 다니고 싶어요", s1["state"], mode="replay")
    assert out["by"] == "ai" and "승인을 기다리는 제안" in out["reply"] and "승인할지 거절할지" not in out["reply"]
    big = _local_on(monkeypatch, Intent(kind="unclear"))  # 로컬이 못 알아들으면 상위 모델로
    out = chat.reply("요즘 좀 지쳐서 느긋하게 다니고 싶어요", s1["state"], mode="replay")
    assert out["by"] == "ai" and big and "승인을 기다리는 제안" in out["reply"]
    _local_on(monkeypatch, Intent(kind="approve", alternative_id="ALT-TAXI"))  # 모델이 승인이라 해도 '할까'는 되묻기
    out = chat.reply("택시로 할까?", s1["state"], mode="replay")
    assert out["intent"]["kind"] == "unclear" and out["card"] is None and "승인할지 거절할지" in out["reply"]


def test_hesitant_vs_firm_taxi_on_rules_path(s1):
    """'할까'는 되묻고 '할게'는 확인 카드(승인 실행은 카드에서 한 번 더)."""
    assert chat.reply("택시로 할까?", s1["state"], None)["card"] is None
    out = chat.reply("택시로 할게", s1["state"], None)
    assert out["intent"]["kind"] == "approve" and out["card"]["action"]["type"] == "user_approved"
