"""임시 구현(#3): LLM 없이 고정 판단. 실제 구현: #5 동현(Deep Agents)."""

from reroute.tools.alternatives import find_alternatives
from reroute.tools.calc import propagate_delay
from reroute.types import Decision, Event, Proposal, TripState


def run(event: Event, state: TripState) -> Decision:
    impact = propagate_delay(state, event)
    best = next(a for a in find_alternatives(state, impact, state.traveler) if a.passed)
    return Decision(
        decision="intervene",
        reason=impact.calc_steps[1],
        at_risk=impact.at_risk,
        proposal=Proposal(proposal_id=f"PRP-{event.event_id}", alternative_id=best.id),
        drafts=["변경점 일정표", "렌터카 내일 09:00 픽업 요청", "약속 지각 알림"],
        tool_calls=["propagate_delay", "find_alternatives"],
        llm_calls=0,
    )
