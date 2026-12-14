"""#10: 애매함 판정(코드)과 모델 선택. 실제 모델은 부르지 않는다."""

from datetime import datetime

from conftest import S1_SCRIPT, ScriptedModel

from reroute.agent import agent, config
from reroute.tools import alternatives, calc
from reroute.tools.loader import load_scenario, load_trip_state


def _s1():
    """S1 상태 + 마감 정보 없는 impact + 통과 대안 1개. 실제 계산(#12·#13)이 바뀌어도 기준만 검사."""
    state, event = load_trip_state(), load_scenario("S1")[0]
    impact = calc.propagate_delay(state, event).model_copy(update={"new_times": {}})
    alts = alternatives.find_alternatives(state, impact, state.traveler)
    alts = [a.model_copy(update={"passed": i == 0}) for i, a in enumerate(alts)]
    return state, impact, alts


def _at(hhmm):
    return datetime.fromisoformat(f"2027-05-24T{hhmm}:00+09:00")


def test_s1_default_is_easy_and_deterministic():
    state, impact, alts = _s1()
    assert config.ambiguity(state, impact, alts) == config.ambiguity(state, impact, alts) == []


def test_tight_margin_is_ambiguous():
    # 렌터카 마감 20:00: 19:50 인수 완료는 10분 차이 → 애매함, 19:30은 30분 → 쉬움
    state, impact, alts = _s1()
    tight = impact.model_copy(update={"new_times": {"pickup_done": _at("19:50")}})
    loose = impact.model_copy(update={"new_times": {"pickup_done": _at("19:30")}})
    assert config.ambiguity(state, tight, alts) == ["tight_margin:CAR-1:+10m"]
    assert config.ambiguity(state, loose, alts) == []


def test_late_by_few_minutes_is_ambiguous():
    # 약속 20:45: 공항 출발 20:50이면 5분 늦음 → 경계라 애매함
    state, impact, alts = _s1()
    late = impact.model_copy(update={"new_times": {"airport_exit": _at("20:50")}})
    assert config.ambiguity(state, late, alts) == ["tight_margin:APT-1:-5m"]


def test_missing_value_is_ambiguous():
    state, impact, alts = _s1()
    state.traveler["checked_bag"] = None
    assert config.ambiguity(state, impact, alts) == ["missing_value:traveler.checked_bag"]


def test_two_passed_alternatives_is_ambiguous():
    state, impact, alts = _s1()
    alts = [a.model_copy(update={"passed": True}) for a in alts]
    assert config.ambiguity(state, impact, alts) == [f"many_alternatives:{len(alts)}"]


def test_ambiguous_picks_large(monkeypatch):
    monkeypatch.setattr(config, "MODEL_SMALL", "small")
    monkeypatch.setattr(config, "MODEL_LARGE", "large")
    assert config.pick_model(True) == "large" and config.pick_model(False) == "small"


def test_run_passes_ambiguity_to_make_model(monkeypatch):
    seen = []
    monkeypatch.setattr(agent, "make_model", lambda mode="replay", ambiguous=False: seen.append(ambiguous) or ScriptedModel(messages=iter(list(S1_SCRIPT))))
    verdicts = iter([["missing_value:traveler.checked_bag"], []])
    monkeypatch.setattr(config, "ambiguity", lambda *a: next(verdicts))
    agent.run(load_scenario("S1")[0], load_trip_state())
    agent.run(load_scenario("S1")[0], load_trip_state())
    assert seen == [True, False]


def test_gated_event_costs_no_llm_call(tmp_path):
    from reroute.pipeline.runner import replay
    log = {line["event_id"]: line for line in replay("S2", runs_dir=tmp_path)["log"]}
    assert log["EVT-202"]["llm_calls"] == 0 and log["EVT-202"]["reason"]
