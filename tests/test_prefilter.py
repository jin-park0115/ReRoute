"""#18 완료 기준: 영향 없는 변경은 AI 없이 silent_no_impact, 애매하거나 정정할 게 있으면 넘긴다."""

import json
from pathlib import Path

import pytest

from reroute.gates.prefilter import gate_in
from reroute.pipeline import state as st
from reroute.pipeline.runner import replay
from reroute.tools.loader import load_scenario_inputs
from reroute.types import Event, Proposal

ROOT = Path(__file__).resolve().parent.parent
SCENARIOS = [s for f in ("sample-data/events.json", "eval/scenarios_eval.json")
             for s in json.loads((ROOT / f).read_text(encoding="utf-8"))["scenarios"]]


def first_gate(sid, event=None):
    state, events = load_scenario_inputs(sid)
    return gate_in(event or events[0], state)


def test_s2_gate_change_is_silent_without_ai(tmp_path):
    log = {line["event_id"]: line for line in replay("S2", runs_dir=tmp_path)["log"]}
    assert (log["EVT-203"]["decision"], log["EVT-203"]["llm_calls"]) == ("silent_no_impact", 0)


def test_1810_variant_is_silent():
    _, events = load_scenario_inputs("S2")
    variant = Event.model_validate({**events[0].model_dump(), "after": "2027-05-24T18:10:00+09:00"})
    g = first_gate("S2", variant)
    assert g["decision"] == "silent_no_impact" and "일정 영향 없음" in g["reason"]


@pytest.mark.parametrize("sid", ["E08", "E09", "E11"])  # 여유 있음 / 20:00 정각 / 24시간 영업
def test_safe_changes_are_silent(sid):
    assert first_gate(sid)["decision"] == "silent_no_impact"


@pytest.mark.parametrize("sid", ["S3", "E04", "E05"])  # 수하물 미상으로 갈림 / 마감 시각 미상
def test_ambiguous_changes_pass_to_agent(sid):
    assert first_gate(sid)["pass"] is True


def test_s4_correction_is_not_swallowed(tmp_path):
    out = replay("S4", runs_dir=tmp_path)
    assert [line["decision"] for line in out["log"]] == ["intervene", "correct"]
    assert [p.status for p in out["final_state"].proposals] == ["withdrawn"]


def test_gate_matches_answers_on_all_scenarios():
    """막힌 소식은 정답과 같고, 정답이 silent_*인 소식은 모두 관문에서 막힌다. 제안 상태는 정답대로 흉내."""
    blocked = 0
    for s in SCENARIOS:
        expected = s["expected"]["decision_per_event"]
        state, events = load_scenario_inputs(s["scenario_id"])
        for e in events:
            g, want = gate_in(e, state), expected[e.event_id]
            if not g["pass"]:
                blocked += 1
                assert g["decision"] == want, (s["scenario_id"], e.event_id, g)
            else:
                assert not want.startswith("silent_"), (s["scenario_id"], e.event_id)
            if want == "intervene":
                state.proposals.append(Proposal(proposal_id=f"PRP-{e.event_id}", alternative_id="ALT-TAXI"))
            elif want == "correct":
                for p in [p for p in state.proposals if p.status == "pending_approval"]:
                    st.withdraw(state, p.proposal_id)
    assert blocked == 10
