"""#5: agent.run이 모델 출력을 검증해 Decision으로 바꾸는지. 키 없이 가짜 모델로."""

from conftest import S1_SCRIPT, ScriptedModel, _call

from reroute.agent import agent
from reroute.tools.loader import load_scenario, load_trip_state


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
    tools = {t.name: t.tags for t in agent.make_tools(load_scenario("S1")[0], load_trip_state())}
    assert tools["propagate_delay"] == []  # #12 실제 구현
    assert tools["find_alternatives"] == ["stub"]  # #3 임시 구현
    assert tools["search_failure_knowledge"] == []  # #24 실제 구현
