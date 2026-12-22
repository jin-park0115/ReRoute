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
    done = c.post("/chat/confirm", json={"card_id": out["card"]["card_id"]})
    assert done.is_success
    after = next(i for i in c.get("/trip").json()["items"] if i["id"] == "APT-1")
    assert after != apt
    # 사람과의 약속을 바꾸면 상대에게 보낼 문구 초안이 붙는다(앱은 보내지 않음)
    assert "상대에게 보낼 문구 초안" in done.json()["reply"] and "20:45에서 21:15로 미뤄도" in done.json()["reply"]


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


def test_two_cards_without_choice_propose_first_said(s):
    # 사용자 결정(12/21): 변경이 둘이면 말한 순서대로 첫 번째만 제안
    ctx = routie.TurnContext(s, "q", api._now(s))
    for i in range(2):
        ctx.add("propose_edit", {"reply": f"카드{i}", "card": {"text": f"카드{i}", "action": {}}}, "lookup")
    ctx.add("get_trip_status", {"reply": "상태"}, "lookup")
    out = routie.assemble(ctx, routie.RoutieReply(result_ids=["R2", "R1", "R3"]))
    assert out["card"]["text"] == "카드0" and "카드1" not in out["reply"] and "다른 변경은" in out["reply"]


def test_number_pick_stays_on_rules(monkeypatch):
    c = _server(monkeypatch, "replay", _call("RoutieReply", {"clarification": "무엇을 고를까요?"}))
    api._S["chat_options"] = [{"label": "A", "passed": False, "reason": "겹쳐요", "card": {}}] * 2
    out = c.post("/chat", json={"text": "2번으로"}).json()
    assert "agent" not in out  # 직전 일정 후보 목록에 묶인 번호 고르기는 규칙이 바로 처리
    api._S["chat_options"] = []
    out = c.post("/chat", json={"text": "2번으로"}).json()
    assert "agent" in out  # 고를 목록이 없으면 에이전트가 판단한다


@pytest.mark.parametrize("text, minutes", [("약속 한 시간 늦춰줘", 60), ("약속 세 시간 미뤄줘", 180)])
def test_korean_number_words_are_corrected_by_guard(s, text, minutes):
    model = _model(_call("propose_edit", {"item_id": "APT-1", "minutes": 90}),
                   _call("RoutieReply", {"proposal_result_id": "R1"}, "2"))
    assert _turn(s, text, model)["intent"]["minutes"] == minutes


# --- 근처·실내 추천과 순서 고르기 (실제 평가 12/21에서 틀린 문장) ---

@pytest.fixture
def places(monkeypatch):
    from eval import routie_agent_eval as ev
    from reroute.pipeline import indoor_search, routes
    monkeypatch.setattr(indoor_search, "search", lambda area, day, center=None, radius=3000.0: [dict(r) for r in ev.PLACES])
    monkeypatch.setattr(routes, "leg", lambda o, d, dep, now: {"mode": "택시", "minutes": 10, "fare": 3000,
                                                              "basis": "현재 교통", "provider": "카카오내비"})


def _s25(monkeypatch, *calls):
    c = _server(monkeypatch, "replay", *calls)
    assert c.post("/reset", json={"scenario_id": "S25"}).is_success
    return c


def test_nearby_recommendation_then_ordinal_pick(monkeypatch, places):
    c = _s25(monkeypatch, _call("recommend_places", {"kind": "nearby"}),
             _call("RoutieReply", {"result_ids": ["R1"]}, "2"))
    first = c.post("/chat", json={"text": "약속 전에 시간 좀 뜨는데 들를 만한 데 있어?"}).json()
    assert first["agent"]["tools"] == ["recommend_places"] and "해안 박물관" in first["reply"]
    assert "nearby_pending" in api._S  # 사본에서 만든 후속 선택 목록을 서버가 반영
    monkeypatch.setattr(routie, "make_model", lambda mode: _model(
        _call("pick_from_last_list", {"index": 2}), _call("RoutieReply", {"result_ids": ["R1"]}, "2")))
    second = c.post("/chat", json={"text": "두 번째 거 괜찮네 그걸로"}).json()
    assert second["agent"]["tools"] == ["pick_from_last_list"] and "작은 미술관" in second["reply"]


def test_ordinal_word_not_stolen_by_travel_rule(monkeypatch, places):
    c = _s25(monkeypatch, _call("pick_from_last_list", {"index": 1}), _call("RoutieReply", {"result_ids": ["R1"]}, "2"))
    c.post("/chat", json={"text": "근처에 가볼 만한 곳 추천해줘"})  # 규칙(근처 추천)이 목록을 만든다
    out = c.post("/chat", json={"text": "첫 번째 거로 할게"}).json()
    assert out.get("agent", {}).get("tools") == ["pick_from_last_list"] and "해안 박물관" in out["reply"]


def test_recommend_tool_does_not_touch_session(monkeypatch, places):
    _s25(monkeypatch)
    s = api._S
    before = (s["state"].model_dump_json(), s.get("nearby_pending"))
    ctx = routie.TurnContext(s, "q", api._now(s))
    tools = {t.name: t for t in routie.make_tools(ctx)}
    tools["recommend_places"].invoke({"kind": "nearby"})
    assert (s["state"].model_dump_json(), s.get("nearby_pending")) == before
    assert ctx.results["R1"].out["_session_set"]["nearby_pending"]


# --- 복합 요청: 계획 → 도구 이어 쓰기 → 결과 종합 (Codex 회의·사용자 결정 12/21) ---

def _calls(*calls, i="c"):
    return AIMessage(content="", tool_calls=[{"name": n, "args": a, "id": f"{i}{k}"} for k, (n, a) in enumerate(calls)])


@pytest.mark.parametrize(("name", "args"), [
    ("task", {"description": "x", "subagent_type": "general-purpose"}), ("write_file", {"file_path": "/a", "content": "x"}), ("ls", {"path": "/"})])
def test_hidden_tools_are_blocked_when_called(name, args):
    """목록에서 숨긴 도구를 모델이 지어내 불러도 실행하지 않는다."""
    model = _model(_call(name, args), _call("RoutieReply", {"result_ids": []}, "2"))
    graph = routie.build_chat_agent([], model, routie._Budget(None, False, routie._Count()))
    out = graph.invoke({"messages": [{"role": "user", "content": "x"}]})
    blocked = next(m for m in out["messages"] if m.type == "tool" and m.tool_call_id == "1")
    assert blocked.status == "error" and "쓸 수 없는 도구" in blocked.content
    assert out["structured_response"] and not out.get("files")


def test_compound_plans_then_chains_and_records_steps(monkeypatch):
    plan = {"todos": [{"content": "항공 지연 확인", "status": "in_progress"},
                      {"content": "약속에 늦으면 변경안 준비", "status": "pending"}]}
    c = _server(monkeypatch, "replay",
                _calls(("write_todos", plan), ("get_trip_status", {"item_id": "APT-1"}), i="a"),
                _call("propose_edit", {"item_id": "APT-1", "minutes": 30}, "b"),
                _call("RoutieReply", {"result_ids": ["R1", "R2"], "proposal_result_id": "R2"}, "d"))
    out = c.post("/chat", json={"text": "비행기 늦어서 약속에 늦을 것 같으면 약속 30분 미뤄줘"}).json()
    steps = out["agent"]["steps"]
    assert [(x["round"], x["tool"]) for x in steps] == [(1, "write_todos"), (1, "get_trip_status"), (2, "propose_edit")]
    assert out["agent"]["plan"] == ["항공 지연 확인", "약속에 늦으면 변경안 준비"]
    assert out["agent"]["did"] == "루티가 한 일: 일정 상태 확인 → 변경안 준비"
    assert out["card"]["action"]["type"] == "edit_item"
    assert api._S["chat"][-1]["did"] == out["agent"]["did"]  # 화면 한 줄용으로 대화 기록에 남김


def test_single_question_has_no_did_line(s):
    out = _turn(s, "렌터카 어떻게 됐어?", _model(_call("get_trip_status", {"item_id": "CAR-1"}),
                                           _call("RoutieReply", {"result_ids": ["R1"]}, "2")))
    assert out["agent"]["did"] is None and out["agent"]["steps"] == [{"round": 1, "tool": "get_trip_status", "result": "ok"}]


def test_invented_change_keeps_lookup_and_asks(s):
    # 병렬 도구의 결과 번호는 완료 순서로 정해진다. 변경 카드가 하나라 두 결과에서 찾게 한다.
    model = _model(_calls(("get_trip_status", {"item_id": "APT-1"}), ("propose_edit", {"item_id": "APT-1", "minutes": 30})),
                   _call("RoutieReply", {"result_ids": ["R1", "R2"]}, "2"))
    out = _turn(s, "약속 괜찮은지 보고 좀 미뤄줘", model)
    assert out["card"] is None and out["agent"]["fallback"] is None
    assert "친구와 저녁 약속" in out["reply"]
    assert out["reply"].endswith("변경할 시간을 정확히 말씀해 주시면 다시 준비할게요.")


def test_lookup_with_clarification_together(s):
    out = _turn(s, "근처 갈 데 보고 산책 시간 적당히 미뤄줘", _model(
        _call("get_trip_status", {}), _call("RoutieReply", {"result_ids": ["R1"], "clarification": "몇 분 미룰까요?"}, "2")))
    assert out["reply"].endswith("몇 분 미룰까요?") and out["card"] is None


@pytest.mark.parametrize("text, intent, ok", [
    ("약속 30분 당겨줘", {"minutes": 30}, False), ("약속 30분 미뤄줘", {"minutes": -30}, False),
    ("약속 좀 미뤄줘", {"minutes": 30}, False), ("약속 한 시간 미뤄줘", {"minutes": 60}, True),
    ("약속 7시로 바꿔줘", {"at": "2027-05-24T19:20:00+09:00"}, False),
    ("약속 7시 반으로 바꿔줘", {"at": "2027-05-24T19:30:00+09:00"}, True)])
def test_numbers_check_direction_words_and_minutes(text, intent, ok):
    assert routie._said_numbers_ok(routie.Result("R1", "propose_edit", {"intent": intent}, "proposal"), text) is ok


def test_budget_skips_call_that_would_run_over(monkeypatch):
    count = routie._Count()
    budget = routie._Budget(None, paid=False, count=count)
    count.longest = routie.TURN_BUDGET_S  # 지난 호출만큼 더 걸리면 예산을 넘긴다
    budget.start -= 1
    assert budget.middleware().before_model({"messages": []}, None) == {"jump_to": "end"} and budget.stopped == "time"


def test_condition_without_lookup_stays_blocked_and_recorded(s):
    # 앞선 조회 없이 조건만 붙은 변경은 _guard가 그대로 막고, 단계 기록도 성공이 아니다
    out = _turn(s, "시간 되면 약속 30분 미뤄줘", _model(_call("propose_edit", {"item_id": "APT-1", "minutes": 30}),
                                                 _call("RoutieReply", {"result_ids": ["R1"]}, "2")))
    assert out["card"] is None and out["agent"]["steps"][0]["result"] == "unclear" and out["agent"]["did"] is None


def test_time_stop_assembles_collected_results_without_rules(s, monkeypatch):
    # 정리 호출 전에 시간이 다 되면 규칙 경로로 넘기지 않고, 이미 부른 도구 결과를 코드가 조합한다
    monkeypatch.setattr(routie._Count, "on_llm_end", lambda self, *a, **k: setattr(self, "longest", 100.0))
    out = _turn(s, "렌터카 어떻게 됐어?", _model(_call("get_trip_status", {"item_id": "CAR-1"}),
                                           _call("RoutieReply", {"result_ids": ["R1"]}, "2")))
    assert out["agent"]["fallback"] is None and out["agent"]["partial"] and out["by"] == "agent"
    assert "바른렌터카" in out["reply"] and out["llm_calls"] == 1


def test_status_of_several_items_in_one_call(s):
    model = _model(_call("get_trip_status", {"item_ids": ["FLT-1", "CAR-1"]}),
                   _call("RoutieReply", {"result_ids": ["R1", "R2"]}, "2"))
    out = _turn(s, "비행기랑 렌터카 상태 알려줘", model)
    assert out["agent"]["fallback"] is None and out["agent"]["tools"] == ["get_trip_status", "get_trip_status"]
    assert "KE1207" in out["reply"] and "바른렌터카" in out["reply"] and out["llm_calls"] == 2


def test_no_appointment_notice_for_vendor_items(s):
    before = s["state"]
    after = before.model_copy(deep=True)
    car = next(i for i in after.items if i.id == "CAR-1")
    car.pickup_at = "2027-05-24T19:30:00+09:00"
    assert api._appointment_notice(before, after, "CAR-1") is None  # 업체 예약은 업체 요청 카드가 따로 있다


def test_appointment_change_draft_replaces_late_notice(monkeypatch):
    # 연락 초안 화면(마지막 개입 단계)에 바뀐 시간 문의 초안이 들어가고, 옛 시간 기준 지각 안내는 빠진다
    monkeypatch.setenv("REROUTE_MODE", "cached")
    c = TestClient(api.app)
    c.post("/reset", json={"scenario_id": "S1"})
    kinds = lambda: [d["kind"] for d in api._S["steps"][-1]["shown"]["drafts"]]
    assert "late_notice" in kinds()
    card = c.post("/chat", json={"text": "약속 30분 늦춰줘"}).json()["card"]
    c.post("/chat/confirm", json={"card_id": card["card_id"], "ok": True})
    drafts = c.get("/trip").json()["steps"][-1]["shown"]["drafts"]
    assert "late_notice" not in kinds() and kinds().count("appointment_change") == 1
    assert next(d for d in drafts if d["kind"] == "appointment_change")["text"].endswith("20:45에서 21:15로 미뤄도 괜찮을까요?")


def test_appointment_draft_without_event_step_stays_in_chat():
    s = {"steps": [{"decision": "monitor", "shown": {"drafts": []}}]}
    assert api._attach_appointment_draft(s, "APT-1", "문구") is False and s["steps"][0]["shown"]["drafts"] == []


def test_agent_asks_am_or_pm_and_the_answer_skips_the_model(monkeypatch):
    c = _server(monkeypatch, "replay", _call("propose_add", {"title": "카페", "at": "2027-05-25T10:00:00+09:00"}),
                _call("RoutieReply", {"result_ids": ["R1"], "proposal_result_id": "R1"}, "2"))
    asked = c.post("/chat", json={"text": "내일 10시 카페 추가해줘"}).json()
    assert asked["by"] == "agent" and asked["card"] is None
    assert "오전 10시인가요, 오후 10시인가요?" in asked["reply"]
    used = api._used_today()
    out = c.post("/chat", json={"text": "오후"}).json()
    assert out["card"]["action"]["item"]["at"] == "2027-05-25T22:00:00+09:00"
    assert api._used_today() == used  # 답은 모델 없이 처리한다


def test_two_requests_with_an_unclear_hour_are_asked_with_the_agent_on(monkeypatch):
    c = _server(monkeypatch, "replay")  # 모델은 부르지 않는다
    asked = c.post("/chat", json={"text": "저녁 약속 30분 늦추고 내일 8시 카페 추가해줘"}).json()
    assert asked["card"] is None and "오전 8시인가요, 오후 8시인가요?" in asked["reply"]
    assert c.post("/chat", json={"text": "오전이요"}).json()["card"]["action"]["type"] == "edit_item"


@pytest.mark.parametrize("second", ["2027-05-25T17:00:00+09:00", "2027-05-25T05:00:00+09:00"])
def test_agent_with_two_additions_asks_one_half_and_keeps_the_answer(monkeypatch, second):
    """모델이 두 일정을 한꺼번에 만들어도 먼저 말한 시각부터 묻고, 답은 그 일정에 쓴다."""
    c = _server(monkeypatch, "replay",
                _call("propose_add", {"title": "카페", "at": "2027-05-25T10:00:00+09:00"}),
                _call("propose_add", {"title": "산책", "at": second}, "2"),
                _call("RoutieReply", {"result_ids": ["R1", "R2"], "proposal_result_id": "R2"}, "3"))
    asked = c.post("/chat", json={"text": "내일 10시에는 카페, 5시에는 산책 넣어줘"}).json()
    assert asked["card"] is None and "카페, 05/25 오전 10시인가요, 오후 10시인가요?" in asked["reply"]
    assert "산책" not in asked["reply"] and "다른 변경은" in asked["reply"]
    card = c.post("/chat", json={"text": "오전"}).json()["card"]
    assert card["action"]["item"] == {"name": "카페", "at": "2027-05-25T10:00:00+09:00"}


@pytest.mark.parametrize("said, choice, status", [
    ("18:00에서 20:30", 1, "chosen"),
    ("항공사 변경 근거: 18:00에서 20:30. " + "어느 하나를 먼저 고를 근거가 부족해 보류합니다. " * 3, 0, "hold"),  # 실측한 실패 모양
    ("18:00에서 21:30", 1, "unverified"),  # 메일과 다른 근거는 받지 않는다
])
def test_gmail_priority_accepts_the_quote_with_extra_words(monkeypatch, said, choice, status):
    from reroute.agent import gmail_priority

    reads = AIMessage(content="", tool_calls=[{"name": n, "args": {}, "id": n}
                                              for n in ("read_email", "get_trip_state", "check_options")])
    monkeypatch.setattr(gmail_priority.agent, "make_model", lambda *a, **k: _model(
        reads, _call("FlightPriority", {"choice": choice, "evidence": said})))
    context = {"notice": {"type": "flight_arrival_changed", "evidence": "18:00에서 20:30"}, "schedule": [],
               "options": [1], "checked_bag": None, "buffer_min": None}
    plan = gmail_priority.run(context, 5)
    assert (plan["status"], plan["calls"]) == (status, 2) and "error" not in plan


def test_gmail_priority_records_only_the_error_type(monkeypatch):
    """실패하면 규칙 안내로 넘기되, 원인을 찾을 수 있게 오류 종류만 남긴다(메시지는 남기지 않는다)."""
    from reroute.agent import gmail_priority

    def broken(*a, **k):
        raise TimeoutError("메일 내용")

    monkeypatch.setattr(gmail_priority.agent, "make_model", broken)
    context = {"notice": {"type": "flight_arrival_changed", "evidence": "18:00에서 20:30"}, "schedule": [], "options": [1]}
    plan = gmail_priority.run(context, 5)
    assert (plan["status"], plan["error"]) == ("failed", "TimeoutError") and "메일 내용" not in str(plan)
