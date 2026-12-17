"""#5: agent.run이 모델 출력을 검증해 Decision으로 바꾸는지. 키 없이 가짜 모델로."""

from types import ModuleType

import pytest
from conftest import S1_SCRIPT, ScriptedModel, _call

from reroute.agent import agent
from reroute.tools.loader import load_scenario, load_trip_state
from reroute.types import Event


def _run(script):
    event = load_scenario("S1")[0]
    return agent.run(event, load_trip_state(), model=ScriptedModel(messages=iter(script)))


def test_s1_records_tools_and_calls():
    d = _run(list(S1_SCRIPT))
    assert d.decision == "intervene"
    assert d.proposal.alternative_id == "ALT-TAXI"
    assert d.tool_calls == ["propagate_delay", "find_alternatives"]
    assert d.llm_calls == 3
    assert d.drafts[1].needs_vendor_confirmation
    # 초안은 코드(build_drafts)가 원문 인용과 함께 만든다(#7)
    assert [x.kind for x in d.drafts][:3] == ["schedule_diff", "vendor_request", "late_notice"]
    assert all(x.citations for x in d.drafts)


def test_excluded_alternative_is_not_proposed():
    # 비용 초과로 제외된 콜택시를 모델이 골라도 제안하지 않고 보류
    script = [_call("AgentOutput", {"decision": "intervene", "reason": "x", "alternative_id": "ALT-CALLTAXI"})]
    d = _run(script)
    assert d.decision == "hold" and d.proposal is None


def test_stub_tools_are_tagged():
    # 규칙 자체를 검사: 모듈 docstring에 '임시 구현'이 있을 때만 stub(#12 등이 실제 구현으로 바뀌어도 안 깨짐)
    def noop() -> None:
        """테스트용 도구."""
    assert agent._tool(noop, ModuleType("stub", "임시 구현(#3)")).tags == ["stub"]
    assert agent._tool(noop, ModuleType("real", "실제 구현")).tags == []


# --- 근거 인용 재시도(#152): 하위 모델이 알림 원문을 못 인용하면 상위 모델로 이벤트당 1회 ---
WRONG = [{"source_record_id": "msg-ke1207-a1", "quote": "지어낸 문장"}]
RIGHT = [{"source_record_id": "msg-ke1207-a1", "quote": "18:00에서 20:30으로 변경"}]


def _script(cites):
    return [*S1_SCRIPT[:2], _call("AgentOutput", {**S1_SCRIPT[2].tool_calls[0]["args"], "citations": cites}, i="3")]


def _run_retry(small, large=None, **kwargs):
    event = load_scenario("S1")[0]
    return agent.run(event, load_trip_state(), model=ScriptedModel(messages=iter(_script(small))),
                     large_model=ScriptedModel(messages=iter(_script(large))) if large else None, **kwargs)


def test_wrong_quote_retries_once_on_large_model():
    d = _run_retry(WRONG, RIGHT)
    assert d.decision == "intervene" and d.proposal.alternative_id == "ALT-TAXI"
    assert "근거 인용 재시도 1회(msg-ke1207-a1(quote_not_found))" in d.reason
    assert d.llm_calls == 6  # 하위 3회 + 상위 3회
    assert d.citations[0].quote == RIGHT[0]["quote"]


def test_large_model_failing_again_is_held():
    d = _run_retry(WRONG, WRONG)
    assert d.decision == "hold" and d.proposal is None and "hold/quote_not_found" in d.reason


@pytest.mark.parametrize("decision", ["hold", "silent_no_impact"])
def test_retry_without_intervention_has_no_approvable_proposal(decision):
    notice = load_scenario("S1")[0]
    state = load_trip_state()
    answer = _call("AgentOutput", {
        "decision": decision,
        "reason": "근거 불충분",
        "alternative_id": "ALT-TAXI",
        "citations": [],
    })
    result = agent.run(
        notice, state, model=ScriptedModel(messages=iter(_script(WRONG))),
        large_model=ScriptedModel(messages=iter([answer])),
    )
    assert result.decision == decision and result.llm_calls == 4
    assert result.proposal is None and not result.drafts

    approval = Event.model_validate({
        "event_id": "EVT-APPROVE",
        "source": "user",
        "source_record_id": "approval",
        "trip_id": notice.trip_id,
        "type": "user_approved",
        "proposal_ref": f"PRP-{notice.event_id}",
        "occurred_at": "2027-05-24T15:00:00+09:00",
    })
    approved = agent.run(approval, state)
    assert approved.decision == "hold" and approved.reason == "승인할 제안 없음"
    assert not state.proposals


def test_no_large_model_holds_without_retry():
    d = _run_retry(WRONG)
    assert d.decision == "hold" and "상위 모델 없음" in d.reason and d.llm_calls == 3


def test_no_calls_left_holds_without_retry(monkeypatch):
    monkeypatch.setattr(agent.config, "MAX_LLM_CALLS_PER_EVENT", 3)
    d = _run_retry(WRONG, RIGHT)
    assert d.decision == "hold" and "호출·토큰 한도 소진" in d.reason and d.llm_calls == 3


def test_large_model_first_is_not_retried(monkeypatch):
    # 애매한 판단이라 처음부터 상위 모델이면 다시 불러도 같은 등급이라 보류
    monkeypatch.setattr(agent.config, "ambiguity", lambda *a: ["many_alternatives"])
    monkeypatch.setattr(agent, "make_model", lambda *a, **k: ScriptedModel(messages=iter(_script(WRONG))))
    d = agent.run(load_scenario("S1")[0], load_trip_state())
    assert d.decision == "hold" and "hold/quote_not_found" in d.reason and d.llm_calls == 3


def test_right_quote_needs_no_retry():
    d = _run_retry(RIGHT, WRONG)
    assert d.decision == "intervene" and "재시도" not in d.reason and d.llm_calls == 3


def test_other_trip_citation_is_not_restored(monkeypatch):
    other = {"source_record_id": "other-trip", "quote": "다른 여행 알림"}
    sources = agent.tools_read.sources
    monkeypatch.setattr(agent.tools_read, "sources", lambda: {**sources(), "other-trip": other["quote"]})
    d = _run_retry(WRONG, RIGHT + [other])
    assert d.citations[0].quote == RIGHT[0]["quote"]
    assert all(c.source_record_id != "other-trip" and other["quote"] not in c.quote for c in d.citations)


def _usage(message, count):
    usage = {"input_tokens": count, "output_tokens": 0, "total_tokens": count}
    return message.model_copy(update={"usage_metadata": usage})


def _budget_run(used, replies):
    small = _script(WRONG)
    small[-1] = _usage(small[-1], used)
    return agent.run(load_scenario("S1")[0], load_trip_state(), model=ScriptedModel(messages=iter(small)),
                     large_model=ScriptedModel(messages=iter(replies)))


def test_retry_timeout():
    def timeout():
        yield S1_SCRIPT[0]
        raise TimeoutError("private detail")

    d = _budget_run(0, timeout())
    assert d.decision == "hold" and not d.proposal and not d.drafts
    assert d.llm_calls == 5 and d.reason == "재시도 모델 호출 실패"


def test_retry_preflight():
    d = _budget_run(59_999, [])
    assert d.decision == "hold" and not d.proposal and not d.drafts
    assert d.llm_calls == 3 and "한도 부족" in d.reason


def test_retry_next_request():
    d = _budget_run(0, [_usage(S1_SCRIPT[0], 59_999)])
    assert d.decision == "hold" and d.llm_calls == 4 and "한도 부족" in d.reason


def test_retry_actual_usage():
    d = _budget_run(1, [_usage(_script(RIGHT)[-1], 60_000)])
    assert d.decision == "hold" and not d.proposal and not d.drafts
    assert d.llm_calls == 4 and "한도 초과" in d.reason


def test_personalized_retry():
    state = load_trip_state()
    state.preferences_log.append({"count": 2, "chosen": "ALT-LIMO", "reason": "cost_over"})
    event = load_scenario("S1")[0]
    d = agent.run(event, state, model=ScriptedModel(messages=iter(_script(WRONG))),
                  large_model=ScriptedModel(messages=iter(_script(RIGHT))))
    assert d.proposal.alternative_id == "ALT-LIMO"
    assert "이동 대안" in d.reason and "근거 인용 재시도" in d.reason
    for result in (agent.run(event, state, personalize_ground=True), agent.personalized_ground(event, state)):
        assert result.llm_calls == 0 and result.drafts and result.citations
