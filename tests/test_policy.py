import pytest

from reroute.pipeline.state import reject
from reroute.tools.alternatives import find_alternatives
from reroute.tools.calc import propagate_delay
from reroute.tools.loader import load_scenario_inputs
from reroute.tools.policy import (
    clear_memory,
    get_user_policy,
    log_rejection,
    record_rejection,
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
