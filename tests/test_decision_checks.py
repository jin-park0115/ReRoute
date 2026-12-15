"""#27 비교에서 나온 약점: 마감 시각 미상 질문(E04), 계산과 다른 위험 항목, 답변 인용(E05), 결정 인용 검증."""

from conftest import S1_SCRIPT, ScriptedModel, _call

from reroute.agent import agent, tools_read
from reroute.tools import calc
from reroute.tools.loader import load_scenario_inputs


def _s1(closes="20:00", after=None):
    state, events = load_scenario_inputs("S1")
    next(i for i in state.items if i.id == "CAR-1").closes = closes
    event = events[0] if after is None else events[0].model_copy(update={"after": events[0].after.replace(hour=after[0], minute=after[1])})
    return state, event


def test_e04_missing_closing_time_asks_instead_of_ai():
    state, event = _s1(closes=None, after=(19, 30))
    d = agent.run(event, state)
    assert (d.decision, d.llm_calls) == ("hold", 0)
    assert d.reason == "질문: 렌터카 지점은 몇 시까지 차량을 인수할 수 있나요?"
    assert not agent.run(event, state).reason.startswith("질문")  # 같은 질문은 한 번만


def test_at_risk_comes_from_calc_not_model():
    state, event = _s1()
    script = [*S1_SCRIPT[:2], _call("AgentOutput", {
        "decision": "intervene", "reason": "x", "at_risk": ["CAR-1", "HTL-9"], "alternative_id": "ALT-TAXI"}, i="3")]
    d = agent.run(event, state, model=ScriptedModel(messages=iter(script)))  # 모델이 없는 HTL-9를 지어냄
    assert d.decision == "intervene"
    assert d.at_risk == calc.propagate_delay(state, event).at_risk


def test_intervene_without_calc_risk_is_held():
    state, event = _s1(after=(18, 10))  # 18:10 도착이면 마감 전 인수 → 계산상 위험 없음
    assert calc.propagate_delay(state, event).at_risk == []
    d = agent.run(event, state)
    assert d.decision == "hold" and "위험 없음" in d.reason and d.proposal is None


def test_resume_registers_user_answer_as_source():
    state, events = load_scenario_inputs("S3")
    first, answer = events[0], events[1].model_copy(update={"value": True, "body": "네, 위탁 수하물이 있어요."})
    tools_read._RECORDS.clear()
    agent.run(first, state)
    agent.run(answer, state)
    assert answer.source_record_id in tools_read.sources()


def test_decision_keeps_only_quotes_found_in_source():
    state, event = _s1()
    script = [*S1_SCRIPT[:2], _call("AgentOutput", {
        "decision": "intervene", "reason": "x", "alternative_id": "ALT-TAXI",
        "citations": [
            {"source_record_id": event.source_record_id, "quote": "18:00에서 20:30으로 변경"},
            {"source_record_id": event.source_record_id, "quote": '"after":"2027-05-24T20:30:00+09:00"'},
            {"source_record_id": "없는-원문", "quote": "20:30"},
        ],
    }, i="3")]
    d = agent.run(event, state, model=ScriptedModel(messages=iter(script)))
    assert [c.quote for c in d.citations] == ["18:00에서 20:30으로 변경"]
