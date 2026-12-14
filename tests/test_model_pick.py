"""#10: 애매함 판정(코드)과 모델 선택. 실제 모델은 부르지 않는다."""

from conftest import S1_SCRIPT, ScriptedModel

from reroute.agent import agent, config
from reroute.tools import alternatives, calc
from reroute.tools.loader import load_scenario, load_trip_state


def _s1():
    state, event = load_trip_state(), load_scenario("S1")[0]
    impact = calc.propagate_delay(state, event)
    return state, impact, alternatives.find_alternatives(state, impact, state.traveler)


def test_s1_default_is_easy_and_deterministic():
    state, impact, alts = _s1()
    assert config.ambiguity(state, impact, alts) == config.ambiguity(state, impact, alts) == []


def test_missing_value_is_ambiguous():
    state, impact, alts = _s1()
    state.traveler["checked_bag"] = None
    assert config.ambiguity(state, impact, alts) == ["missing_value:traveler.checked_bag"]


def test_two_passed_alternatives_is_ambiguous():
    state, impact, alts = _s1()
    alts = [a.model_copy(update={"passed": True}) for a in alts]
    assert config.ambiguity(state, impact, alts) == ["many_alternatives:2"]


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
    agent.run(load_scenario("S1")[0], load_trip_state())
    assert seen == [True, False]


def test_gated_event_costs_no_llm_call(tmp_path):
    from reroute.pipeline.runner import replay
    log = {line["event_id"]: line for line in replay("S2", runs_dir=tmp_path)["log"]}
    assert log["EVT-202"]["llm_calls"] == 0 and log["EVT-202"]["reason"]
