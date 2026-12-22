"""S34의 같은 지연에서 예산과 거절 이력만 바꾸며 추천을 비교한다(#233 핵심 4). 규칙 계산이라 모델을 부르지 않는다."""

import json
from datetime import timedelta
from pathlib import Path

from reroute.agent import user_events
from reroute.tools import alternatives, calc, policy
from reroute.tools.loader import load_scenario_inputs
from reroute.types import Proposal, TripState


def run_demo(out: Path) -> list[dict]:
    state, events = load_scenario_inputs("S34")
    _, (_, rejection) = load_scenario_inputs("S38")
    delay, rows = events[0], []
    names = {a["id"]: a["name"] for a in state.alternatives}

    def compare(label: str, now: TripState) -> str:
        options = alternatives.find_alternatives(now, calc.propagate_delay(now, delay), policy.get_user_policy(now))
        best = next(a for a in options if a.passed)
        rows.append({"label": label, "budget": now.traveler["max_extra_cost"], "rejections": len(now.preferences_log),
                     "recommended": best.id, "name": names[best.id], "cost": best.cost, "arrive": best.arrive.isoformat()})
        print(f"{label} → {names[best.id]} · {best.cost:,}원 · {best.arrive:%H:%M} 도착")
        return best.id

    compare("예산 1만 원", state)
    state, error = policy.set_user_option(state, "max_extra_cost", 50000)
    if error:
        raise ValueError(error)
    choice = compare("예산만 5만 원으로 변경", state)
    # 두 번째 제안은 사용자가 같은 조건으로 다시 비교를 요청한 예시다(memory-demo와 같은 방식)
    for n in (1, 2):
        ref = f"preference-demo-{n}"
        state.proposals.append(Proposal(proposal_id=ref, alternative_id=choice))
        event = rejection.model_copy(update={
            "event_id": f"EVT-PREF-{n}", "source_record_id": ref, "proposal_ref": ref, "reason": "cost_over",
            "chosen_instead": "ALT-LIMO", "body": "택시는 비싸요. 리무진으로 갈게요.",
            "occurred_at": rejection.occurred_at + timedelta(minutes=5 * n),
        })
        decision = user_events.handle(event, state)
        if not decision or decision.decision != "record_rejection":
            raise ValueError(f"{n}번째 거절을 기록하지 못했습니다")
        choice = compare(f"예산 5만 원 · 택시를 비용 때문에 {n}회 거절", state)
    policy.clear_memory(state.trip_id, state=state)
    compare("예산 5만 원 · 선호 기억 삭제", state)

    out.mkdir(parents=True, exist_ok=True)
    path = out / "S34-preference-demo.json"
    path.write_text(json.dumps({"source_scenario_id": "S34", "model_calls": 0, "steps": rows},
                               ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"비교 기록 · {path}")
    return rows
