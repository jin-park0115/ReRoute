"""#10: 애매함 판정(코드)과 모델 선택. 실제 모델은 부르지 않는다."""

from datetime import datetime

from conftest import S1_SCRIPT, ScriptedModel

from reroute.agent import agent, config
from reroute.tools import alternatives, calc
from reroute.tools.loader import load_scenario, load_trip_state
from reroute.types import Impact


def _s1():
    state, event = load_trip_state(), load_scenario("S1")[0]
    impact = calc.propagate_delay(state, event)
    return state, impact, alternatives.find_alternatives(state, impact, state.traveler)


def test_s1_reasons_are_deterministic():
    state, impact, alts = _s1()
    first = config.ambiguity(state, impact, alts)
    assert first == config.ambiguity(state, impact, alts)
    # S1: 약속은 5분 늦음(확정이라 애매하지 않음), 통과 대안 2개(보통) -> 쉬움(이 샘플의 현재 계산값)
    assert first == []


def test_easy_when_no_reason():
    state, _, alts = _s1()
    one = [a for a in alts if a.passed][:1]
    assert config.ambiguity(state, Impact(at_risk=[], calc_steps=[]), one) == []


def test_missing_value_is_ambiguous():
    state, impact, alts = _s1()
    state.traveler["checked_bag"] = None
    assert "missing_value:traveler.checked_bag" in config.ambiguity(state, impact, alts)


def test_three_passed_alternatives_is_ambiguous():
    state, _, alts = _s1()
    passed = [a for a in alts if a.passed][:1]
    empty = Impact(at_risk=[], calc_steps=[])
    assert config.ambiguity(state, empty, passed * 2) == []  # 2개는 보통
    assert config.ambiguity(state, empty, passed * 3) == ["many_alternatives:3"]


def _exit(hhmm):
    return Impact(at_risk=[], calc_steps=[], new_times={"airport_exit": datetime.fromisoformat(f"2027-05-24T{hhmm}:00+09:00")})


def test_only_barely_in_time_is_ambiguous():
    # 약속 20:45: 20:35 출발(여유 10분) → 애매함, 20:50(5분 늦음 확정)·20:20(여유 25분) → 쉬움
    state, _, _ = _s1()
    assert config.ambiguity(state, _exit("20:35"), []) == ["near_deadline:APT-1:10min"]
    assert config.ambiguity(state, _exit("20:50"), []) == []
    assert config.ambiguity(state, _exit("20:20"), []) == []


def test_ambiguous_picks_large(monkeypatch):
    monkeypatch.setattr(config, "MODEL_SMALL", "small")
    monkeypatch.setattr(config, "MODEL_LARGE", "large")
    assert config.pick_model(True) == "large" and config.pick_model(False) == "small"


def test_run_passes_ambiguity_to_make_model(monkeypatch):
    seen = []
    monkeypatch.setattr(agent, "make_model", lambda mode="replay", ambiguous=False: seen.append(ambiguous) or ScriptedModel(messages=iter(list(S1_SCRIPT))))
    state = load_trip_state()
    state.traveler["checked_bag"] = None
    agent.run(load_scenario("S1")[0], state)
    monkeypatch.setattr(config, "ambiguity", lambda *a: [])
    agent.run(load_scenario("S1")[0], load_trip_state())
    assert seen == [True, False]


def test_gated_event_costs_no_llm_call(tmp_path):
    from reroute.pipeline.runner import replay
    log = {line["event_id"]: line for line in replay("S2", runs_dir=tmp_path)["log"]}
    assert log["EVT-202"]["llm_calls"] == 0 and log["EVT-202"]["reason"]
