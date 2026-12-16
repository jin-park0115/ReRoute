import pytest

from reroute.gates.prefilter import gate_in
from reroute.pipeline.state import reject
from reroute.tools.alternatives import find_alternatives
from reroute.tools.calc import propagate_delay
from reroute.tools.loader import load_scenario_inputs
from reroute.tools.policy import (
    clear_memory,
    get_option,
    get_user_policy,
    log_rejection,
    recheck_after_options,
    record_rejection,
    set_user_option,
)
from reroute.types import Proposal


@pytest.fixture
def trip():
    state, events = load_scenario_inputs("S5")
    state.proposals = [Proposal(proposal_id=key, alternative_id="ALT-TAXI") for key in ("a", "b")]
    return state, propagate_delay(state, events[0]), events[1]


def test_repeat_then_forget(trip):
    state, impact, event = trip

    def best():
        return find_alternatives(state, impact, get_user_policy(state))[0]

    assert best().id == "ALT-TAXI"
    args = (event.reason, event.chosen_instead, event.occurred_at)
    added = record_rejection(state, "a", *args)["preferences_log_added"]
    assert (added["reason"], added["chosen"], added["count"]) == ("cost_over", "ALT-LIMO", 1)
    assert state.proposals[0].status == "rejected"
    assert record_rejection(state, "a", *args) is None
    assert best().id == "ALT-TAXI"
    assert record_rejection(state, "b", *args)["preferences_log_added"]["count"] == 2
    assert best().id == "ALT-LIMO"
    assert "2회" in best().reason
    assert state.traveler["max_extra_cost"] == 50000
    assert state.traveler["max_transfers"] == 1

    with pytest.raises(ValueError):
        clear_memory("OTHER", state=state)
    assert clear_memory(state.trip_id, state=state) == 2
    assert best().id == "ALT-TAXI"
    assert not state.preferences_log
    assert record_rejection(state, "b", *args) is None


def test_different_reasons_and_isolation(trip):
    state, impact, event = trip
    record_rejection(state, "a", "cost_over", "ALT-LIMO", event.occurred_at)
    record_rejection(state, "b", "time_mismatch", "ALT-LIMO", event.occurred_at)
    policy = get_user_policy(state)
    assert find_alternatives(state, impact, policy)[0].id == "ALT-TAXI"
    policy["preferences_log"].clear()
    assert len(state.preferences_log) == 2
    assert not load_scenario_inputs("S5")[0].preferences_log


def test_preference_cannot_override_transfer_limit(trip):
    state, impact, event = trip
    for proposal in state.proposals:
        record_rejection(state, proposal.proposal_id, "custom", "ALT-BUS", event.occurred_at)
    options = find_alternatives(state, impact, state.traveler)
    assert options[0].id == "ALT-TAXI"
    assert not next(a for a in options if a.id == "ALT-BUS").passed


def test_invalid_rejection_is_atomic(trip):
    state, _, event = trip
    with pytest.raises(ValueError):
        record_rejection(state, "a", "invalid", None, event.occurred_at)
    assert state.proposals[0].status == "pending_approval"
    state.proposals[0].status = "approved"
    with pytest.raises(ValueError):
        record_rejection(state, "a", "custom", None, event.occurred_at)
    assert not state.preferences_log


def test_log_after_pipeline_reject_once(trip):
    state, _, event = trip
    reject(state, "first_proposal")
    args = (event.reason, event.chosen_instead, event.occurred_at)
    added = log_rejection(state, "a", *args)["preferences_log_added"]
    assert added["proposal_id"] == "a" and added["count"] == 1
    assert log_rejection(state, "first_proposal", *args) is None
    assert record_rejection(state, "a", *args) is None
    assert state.preferences_log == [added]


def test_log_requires_rejected_proposal_and_event_time(trip):
    state, _, event = trip
    for ref in ("a", "unknown"):
        with pytest.raises(ValueError):
            log_rejection(state, ref, event.reason, at=event.occurred_at)
    assert state.proposals[0].status == "pending_approval"
    reject(state, "a")
    with pytest.raises(ValueError):
        log_rejection(state, "a", event.reason)
    assert not state.preferences_log


def test_wrapper_logs_previously_rejected_proposal(trip):
    state, _, event = trip
    reject(state, "a")
    added = record_rejection(state, "a", event.reason, None, event.occurred_at)
    assert added["preferences_log_added"]["count"] == 1
    assert state.proposals[0].status == "rejected"


# --- 사용자 옵션 (#109) ---


@pytest.fixture
def s1():
    state, events = load_scenario_inputs("S1")
    assert gate_in(events[0], state)["pass"]  # EVT-101 20:30 도착을 notified에 기록
    state.proposals = [Proposal(proposal_id=f"PRP-{events[0].event_id}", alternative_id="ALT-TAXI")]
    return state


@pytest.mark.parametrize("name, good, bad", [
    ("max_extra_cost", 10000, -1), ("max_extra_cost", 0, 1.5), ("max_extra_cost", 0, True),
    ("max_transfers", 3, 4), ("max_transfers", 0, -1),
    ("checked_bag", None, "몰라"), ("heavy_luggage", False, "아니오"), ("allow_flight_change", False, 0),
    ("must_keep", ["APT-1"], ["NOPE-1"]), ("must_keep", [], "APT-1"),
    ("preferred_transport", "limousine", "bike"), ("notify_by", "app", "email"),
    ("decide_style", "pick", "auto"), ("buffer_min", 30, 10), ("buffer_min", 0, False), ("can_drive", False, 0),
])
def test_option_values(s1, name, good, bad):
    new, error = set_user_option(s1, name, good)
    assert error is None and get_option(new, name) == good
    same, error = set_user_option(s1, name, bad)
    assert error and same is s1  # 잘못된 값은 상태를 바꾸지 않는다


def test_option_unknown_name_and_messages(s1):
    assert set_user_option(s1, "seat", "창가")[1] == "알 수 없는 옵션: seat"
    assert set_user_option(s1, "max_extra_cost", -1)[1] == "예산은 0원 이상 정수여야 해요"
    assert set_user_option(s1, "notify_by", "sms")[1] == "메일·문자 알림은 준비 중이에요"


def test_option_copy_and_log(s1):
    before = s1.model_dump()
    new, _ = set_user_option(s1, "max_extra_cost", 10000)
    assert s1.model_dump() == before  # 원래 상태는 그대로(사본에만 적용)
    assert new.options_log == [{"name": "max_extra_cost", "before": 50000, "after": 10000}]
    again, _ = set_user_option(new, "max_extra_cost", 10000)
    assert again is new  # 같은 값이면 이력도 남기지 않음
    assert get_option(s1, "preferred_transport") == "any"  # 기록에 없으면 기본값


def test_budget_down_invalidates_taxi_proposal(s1):
    (row,) = recheck_after_options(s1)
    assert row["valid"] is True and row["recommended"] == "ALT-TAXI"
    new, _ = set_user_option(s1, "max_extra_cost", 10000)
    (row,) = recheck_after_options(new)
    assert row["valid"] is False and row["recommended"] == "ALT-LIMO"
    assert "예산 초과(42,000원 > 10,000원)" in row["reason"]
    assert s1.proposals[0].status == "pending_approval"  # 제안은 바꾸지 않는다


def _modes(state, **modes):
    for alt in state.alternatives:
        alt["mode"] = modes.get(alt["id"])


def _alts(state):
    return find_alternatives(state, propagate_delay(state, load_scenario_inputs("S1")[1][0]), {})


def test_no_mode_keeps_existing_results(s1):
    s1.traveler["preferred_transport"] = "limousine"  # mode가 없으면 새 규칙 없음 → 기존 결과 그대로
    taxi, limo = _alts(s1)[:2]
    assert (taxi.id, taxi.reason) == ("ALT-TAXI", "조건 충족 · 42,000원 · 환승 0회 · 21:40 도착 · 추천(가장 빠른 도착)")
    assert (limo.id, limo.arrive.strftime("%H:%M")) == ("ALT-LIMO", "22:10")


def test_heavy_luggage_excludes_public(s1):
    _modes(s1, **{"ALT-BUS": "public", "ALT-LIMO": "limousine"})
    s1.traveler["max_transfers"] = 2
    bus = next(a for a in _alts(s1) if a.id == "ALT-BUS")
    assert not bus.passed and bus.reason == "짐이 무거워 대중교통 제외"
    s1.traveler["heavy_luggage"] = False
    assert next(a for a in _alts(s1) if a.id == "ALT-BUS").passed


def test_preferred_transport_first_among_passed(s1):
    _modes(s1, **{"ALT-TAXI": "taxi", "ALT-LIMO": "limousine", "ALT-BUS": "public"})
    s1.traveler["preferred_transport"] = "limousine"
    top = _alts(s1)[0]
    assert top.id == "ALT-LIMO" and top.reason.endswith("추천(선호 이동 수단(리무진))")
    s1.traveler["preferred_transport"] = "public"  # 선호 수단이 조건을 못 넘으면 원래 순서(택시)
    assert _alts(s1)[0].id == "ALT-TAXI"


@pytest.mark.parametrize("sid", ["S10", "S11", "E22", "E23"])
def test_option_scenarios_recommend_expected(sid):
    from reroute.tools.loader import load_all_scenarios
    row = next(s for kind in ("dev", "eval") for s in load_all_scenarios(kind) if s["scenario_id"] == sid)
    state, events = load_scenario_inputs(sid)
    top = find_alternatives(state, propagate_delay(state, events[0]), {})[0]
    assert top.passed and top.id == row["expected"]["recommended"]
    assert f"{top.arrive:%Y-%m-%dT%H:%M}" == row["expected"]["hotel_arrival"][:16]
