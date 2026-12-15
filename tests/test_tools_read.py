"""#6: 읽기 도구 3종이 S1 실제 데이터로 답하는지. 키 없이 가짜 모델로."""

from conftest import S1_SCRIPT, ScriptedModel, _call

from reroute.agent import agent, tools_read
from reroute.tools.loader import load_scenario, load_trip_state


def _tools():
    event = load_scenario("S1")[0]
    state = load_trip_state()
    agent.tools_read.register_event(event)
    return event, state, {t.name: t for t in agent.make_tools(event, state)}


def test_read_email_returns_s1_original():
    event, _, t = _tools()
    r = t["read_email"].invoke({"source_record_id": event.source_record_id})
    assert r == {"source_record_id": "msg-ke1207-a1", "sender": "noreply@airline.example",
                 "received_at": event.occurred_at.isoformat(), "body": event.body}
    assert "20:30" in r["body"]


def test_read_email_unknown_id():
    _, _, t = _tools()
    assert t["read_email"].invoke({"source_record_id": "nope"}) == {"error": "원문 없음"}


def test_get_trip_state_and_policy():
    _, state, t = _tools()
    s = t["get_trip_state"].invoke({})
    assert s["items"] and "revision" in s["items"][0]
    p = t["get_user_policy"].invoke({})
    assert p == {**state.traveler, "preferences_log": state.preferences_log}  # #14 get_user_policy 형식


def test_agent_run_calls_read_tools():
    event = load_scenario("S1")[0]
    script = [_call("read_email", {"source_record_id": "msg-ke1207-a1"}, "1"), _call("get_user_policy", i="2"),
              _call("get_trip_state", i="3"), *S1_SCRIPT]
    d = agent.run(event, load_trip_state(), model=ScriptedModel(messages=iter(script)))
    assert d.tool_calls[:3] == ["read_email", "get_user_policy", "get_trip_state"]


def test_trip_state_hides_current_event_from_notified():
    # 관문이 이번 이벤트를 먼저 notified에 적어도, 에이전트에게는 '이미 받은 소식'으로 보이면 안 된다(자기 중복 오판)
    from reroute.gates.prefilter import gate_in
    from reroute.tools.loader import load_scenario_inputs

    state, events = load_scenario_inputs("S1")
    assert gate_in(events[0], state)["pass"]
    assert any(n["event_id"] == "EVT-101" for n in state.notified)
    tools = {f.__name__: f for f in tools_read.make_read_tools(state, "EVT-101")}
    assert all(n["event_id"] != "EVT-101" for n in tools["get_trip_state"]()["notified"])
    assert any(n["event_id"] == "EVT-101" for n in state.notified)  # 원본은 그대로
