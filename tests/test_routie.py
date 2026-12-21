"""루티 Deep Agent(#317): 각본 모델로 도구 선택·조립·검증·되돌리기를 확인한다(유료 호출 없음)."""


import pytest
from fastapi.testclient import TestClient
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage

from reroute import api
from reroute.agent import routie

FILE_TOOLS = {"ls", "read_file", "write_file", "edit_file", "delete", "glob", "grep", "task"}


class Script(GenericFakeChatModel):
    """각본대로 도구를 부르고, 모델에 실제로 보인 도구 이름을 기록한다."""
    seen: list

    def bind_tools(self, tools, **kwargs):
        self.seen.append({t.name if hasattr(t, "name") else t["function"]["name"] if "function" in t else t["name"]
                          for t in tools})
        return self


def _call(name, args=None, i="1"):
    return AIMessage(content="", tool_calls=[{"name": name, "args": args or {}, "id": i}])


def _model(*calls):
    return Script(messages=iter(list(calls)), seen=[])


@pytest.fixture
def s():
    TestClient(api.app).post("/reset")
    return api._S


def _turn(s, text, model):
    return routie.turn(s, text, api._now(s), "replay", None,
                       model=model)


def test_only_routie_tools_are_shown(s):
    model = _model(_call("get_trip_status", {"item_id": "CAR-1"}), _call("RoutieReply", {"result_ids": ["R1"]}, "2"))
    out = _turn(s, "렌터카 어떻게 됐어?", model)
    assert out["agent"]["fallback"] is None, out
    assert out["by"] == "agent" and out["agent"]["tools"] == ["get_trip_status"]
    shown = set().union(*model.seen)
    assert not shown & FILE_TOOLS
    assert "propose_edit" in shown and "write_todos" in shown


def test_edit_card_uses_code_text_and_drops_numbers_in_intro(s):
    model = _model(_call("propose_edit", {"item_id": "APT-1", "minutes": 30}),
                   _call("RoutieReply", {"result_ids": ["R1"], "proposal_result_id": "R1",
                                         "intro": "약속을 30분 늦춰 볼게요"}, "2"))
    before = s["state"].model_dump_json()
    out = _turn(s, "약속 30분 늦춰줘", model)
    assert out["card"] and out["card"]["action"]["type"] == "edit_item"
    assert out["reply"] == out["card"]["text"]  # 숫자 섞인 첫 문장은 버리고 코드 문구만
    assert s["state"].model_dump_json() == before  # 도구는 세션을 바꾸지 않는다(실행은 /chat/confirm)


def test_invented_minutes_are_corrected_by_guard(s):
    # 모델이 45분을 지어내도 기존 _guard가 사용자가 말한 30분으로 고친다
    model = _model(_call("propose_edit", {"item_id": "APT-1", "minutes": 45}),
                   _call("RoutieReply", {"proposal_result_id": "R1"}, "2"))
    out = _turn(s, "약속 30분 늦춰줘", model)
    assert out["intent"]["minutes"] == 30 and "21:15" in out["card"]["text"]


def test_numbers_check_blocks_unsaid_value():
    r = routie.Result("R1", "propose_option", {"intent": {"name": "max_extra_cost", "value": 50000}}, "proposal")
    assert not routie._said_numbers_ok(r, "예산 3만 원으로")
    assert routie._said_numbers_ok(r, "예산 5만 원으로")


def test_two_changes_keep_one_card(s):
    model = _model(_call("propose_edit", {"item_id": "APT-1", "minutes": 30}),
                   _call("propose_option", {"name": "max_extra_cost", "value": 30000}, "2"),
                   _call("RoutieReply", {"result_ids": ["R1", "R2"], "proposal_result_id": "R1"}, "3"))
    out = _turn(s, "약속 30분 늦추고 예산 3만 원으로 해줘", model)
    assert out["card"]["action"]["type"] == "edit_item"
    assert out["reply"].count("바꿀까요") == 1 and "다른 변경은" in out["reply"]


def test_clarification_without_tools(s):
    out = _turn(s, "그거 바꿔줘", _model(_call("RoutieReply", {"clarification": "어떤 일정을 바꿀까요?"})))
    assert out["reply"] == "어떤 일정을 바꿀까요?" and out["card"] is None


def test_done_claim_in_clarification_is_rejected(s):
    out = _turn(s, "그거 바꿔줘", _model(_call("RoutieReply", {"clarification": "약속을 바꿨어요"})))
    assert out["agent"]["fallback"] == "validation"


def test_call_limit_ends_without_reply(s):
    loop = [_call("get_trip_status", {}, str(i)) for i in range(6)]
    out = _turn(s, "상태 알려줘", _model(*loop))
    assert out["agent"]["fallback"] is not None and "reply" not in out
    assert out["agent"]["llm_calls"] <= routie.MAX_MODEL_CALLS


# --- 서버 /chat 연결 ---

def _server(monkeypatch, mode, *calls):
    monkeypatch.setenv("REROUTE_MODE", mode)
    monkeypatch.setenv("OPENAI_API_KEY", "test")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    monkeypatch.setattr(routie, "make_model", lambda mode: _model(*calls))
    c = TestClient(api.app)
    assert c.post("/reset").is_success
    return c


def test_chat_uses_agent_and_confirm_runs_card(monkeypatch):
    c = _server(monkeypatch, "replay", _call("propose_edit", {"item_id": "APT-1", "minutes": 30}),
                _call("RoutieReply", {"proposal_result_id": "R1"}, "2"))
    before = api._used_today()
    out = c.post("/chat", json={"text": "약속 30분 늦춰줘"}).json()
    assert out["by"] == "agent" and out["agent"]["tools"] == ["propose_edit"]
    assert api._used_today() - before == 2  # 유료 호출마다 한도 1회씩
    apt = next(i for i in out["trip"]["items"] if i["id"] == "APT-1")
    assert c.post("/chat/confirm", json={"card_id": out["card"]["card_id"]}).is_success
    after = next(i for i in c.get("/trip").json()["items"] if i["id"] == "APT-1")
    assert after != apt


def test_chat_agent_failure_falls_back_to_rules(monkeypatch):
    c = _server(monkeypatch, "replay", _call("RoutieReply", {"clarification": "바꿨어요"}))
    out = c.post("/chat", json={"text": "약속 30분 늦춰줘"}).json()
    assert out["agent"]["fallback"] == "validation"
    assert out["card"] and out["card"]["action"]["type"] == "edit_item"  # 규칙 해석으로 같은 카드


def test_cached_mode_keeps_recorded_path(monkeypatch):
    c = _server(monkeypatch, "cached", _call("RoutieReply", {"clarification": "x"}))
    out = c.post("/chat", json={"text": "렌터카 어떻게 됐어?"}).json()
    assert "agent" not in out


@pytest.mark.parametrize("text, minutes, ok", [("1시간 늦춰줘", 60, True), ("1시간 반 늦춰줘", 90, True),
                                               ("1시간 30분 늦춰줘", 90, True), ("30분 늦춰줘", 60, False)])
def test_numbers_check_understands_hours(text, minutes, ok):
    r = routie.Result("R1", "propose_edit", {"intent": {"minutes": minutes}}, "proposal")
    assert routie._said_numbers_ok(r, text) is ok


def test_hidden_context_and_all_citations_are_kept(s):
    ctx = routie.TurnContext(s, "q", api._now(s))
    ctx.add("a", {"reply": "숙소 길", "_travel_info": ("x",), "citations": [{"quote": "A"}]}, "lookup")
    ctx.add("b", {"reply": "상태", "citations": [{"quote": "B"}]}, "lookup")
    out = routie.assemble(ctx, routie.RoutieReply(result_ids=["R1", "R2"]))
    assert out["_travel_info"] == ("x",) and [c["quote"] for c in out["citations"]] == ["A", "B"]


def test_no_confirm_notice_without_card(s):
    ctx = routie.TurnContext(s, "q", api._now(s))
    for i in range(2):
        ctx.add("propose_edit", {"reply": f"카드{i}", "card": {"text": f"카드{i}", "action": {}}}, "lookup")
    ctx.add("get_trip_status", {"reply": "상태"}, "lookup")
    out = routie.assemble(ctx, routie.RoutieReply(result_ids=["R1", "R2", "R3"]))
    assert out["reply"] == "상태" and out["card"] is None


def test_number_pick_stays_on_rules(monkeypatch):
    c = _server(monkeypatch, "replay", _call("RoutieReply", {"clarification": "무엇을 고를까요?"}))
    out = c.post("/chat", json={"text": "2번으로"}).json()
    assert "agent" not in out  # 직전 후보 목록에 묶인 후속은 규칙이 바로 처리


@pytest.mark.parametrize("text, minutes", [("약속 한 시간 늦춰줘", 60), ("약속 세 시간 미뤄줘", 180)])
def test_korean_number_words_are_corrected_by_guard(s, text, minutes):
    model = _model(_call("propose_edit", {"item_id": "APT-1", "minutes": 90}),
                   _call("RoutieReply", {"proposal_result_id": "R1"}, "2"))
    assert _turn(s, text, model)["intent"]["minutes"] == minutes
