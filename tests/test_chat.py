"""챗봇 엔진(#33) 1단계: 말 해석 → 코드 실행. conftest의 가짜 모델만 쓴다(유료 호출 0회)."""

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
    for text in ("예산 -3만 원으로", "저녁 약속 30분 늦춰줘", "내일 제주 날씨 어때?", "음", "수하물 있어"):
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
    monkeypatch.setattr(chat.agent, "make_model", lambda mode="replay", ambiguous=False: _Fake(Intent(kind="approve")))
    out = chat.reply("그렇게 진행해", s1["state"], mode="replay")
    assert (out["by"], out["llm_calls"]) == ("ai", 1) and out["card"]["action"]["type"] == "user_approved"


@pytest.mark.parametrize("result", [CacheMiss("녹화 없음"), None])
def test_no_recording_falls_back_to_rules(s1, monkeypatch, result):
    monkeypatch.setattr(chat.agent, "make_model", lambda mode="replay", ambiguous=False: _Fake(result))
    out = chat.reply("렌터카는 어떻게 됐어?", s1["state"], mode="cached")
    assert out["by"] == "rules" and "제안 단계" in out["reply"]


# --- 서버 /chat · /chat/confirm ---

@pytest.fixture
def client():
    c = TestClient(api.app)
    assert c.post("/reset").status_code == 200
    return c


def test_chat_confirm_applies_and_cancel_keeps_state(client):
    card = client.post("/chat", json={"text": "택시로 해줘"}).json()["card"]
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
