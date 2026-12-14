"""임시 구현(#3): 관문 → 에이전트 → 기록 한 줄. 실제 구현: #21 진."""

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from reroute.agent import agent
from reroute.gates.prefilter import gate_in
from reroute.tools.loader import load_scenario, load_trip_state
from reroute.types import Decision, Mode, RunLogLine

RUNS = Path(__file__).resolve().parents[2] / "runs"


def replay(scenario_id: str, mode: Mode = "replay", runs_dir: Path = RUNS) -> dict[str, Any]:
    state = load_trip_state()
    lines: list[RunLogLine] = []
    for event in load_scenario(scenario_id):
        gate = gate_in(event, state)
        if gate["pass"]:
            d = agent.run(event, state, mode)
        else:
            d = Decision(decision=gate["decision"], reason=gate["reason"])
        if d.proposal:
            state.proposals.append(d.proposal)
        lines.append(RunLogLine(
            scenario_id=scenario_id, event_id=event.event_id, mode=mode,
            decision=d.decision, reason=d.reason, at_risk=d.at_risk,
            proposal_status=d.proposal.status if d.proposal else None,
            tool_calls=d.tool_calls, llm_calls=d.llm_calls, citations=d.citations,
            ts=datetime.now(UTC),
        ))

    runs_dir.mkdir(parents=True, exist_ok=True)
    out = runs_dir / f"{scenario_id}-{datetime.now():%Y%m%d-%H%M%S}.jsonl"
    out.write_text("".join(l.model_dump_json() + "\n" for l in lines), encoding="utf-8")
    return {"log": [l.model_dump(mode="json") for l in lines], "final_state": state}
