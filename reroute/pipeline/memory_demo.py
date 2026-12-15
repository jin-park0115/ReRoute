"""S5의 이동 조건을 고정하고 거절 이력만 바꾸는 오프라인 비교 시연."""

import json
from datetime import timedelta
from pathlib import Path

from reroute.agent import user_events
from reroute.pipeline.runner import snapshot
from reroute.tools import alternatives, calc, policy
from reroute.tools.loader import load_scenario_inputs
from reroute.types import Proposal


def run_demo(out: Path) -> None:
    """네 시점의 추천을 기록한다. 실제 알림·모델 호출·채점용 로그는 만들지 않는다."""
    state, (flight, rejection) = load_scenario_inputs("S5")
    impact = calc.propagate_delay(state, flight)
    names = {a["id"]: a.get("name", a["id"]) for a in state.alternatives}
    steps = []

    def compare(stage: str, label: str) -> str:
        options = alternatives.find_alternatives(state, impact, policy.get_user_policy(state))
        best = next((a for a in options if a.passed), None)
        if best is None:
            raise ValueError("S5 시연에 필요한 이동편이 없습니다.")
        steps.append({
            "stage": stage, "label": label, "recommendation_id": best.id,
            "shown": {"alternatives": [a.model_dump(mode="json", by_alias=True) for a in options]},
            **snapshot(state),
        })
        print(f"{label} → {names[best.id]} · {best.cost:,}원 · {best.arrive:%H:%M} 도착")
        return best.id

    print("S5 개인화 비교 · 예제 입력 · 모델 호출 없음")
    print(f"공항 출발 {impact.new_times['airport_exit']:%H:%M} · 예산 {state.traveler['max_extra_cost']:,}원"
          f" · 최대 환승 {state.traveler['max_transfers']}회")
    print("비용 때문에 택시를 거절하고 리무진을 고른 뒤, 같은 조건으로 다시 비교합니다.")
    choice = compare("initial", "거절 전")
    # 두 번째 제안은 사용자가 같은 조건으로 다시 비교를 요청한 예시다.
    # 같은 거절 이벤트를 재전송하거나, 거절 직후 자동으로 다시 권하지 않는다.
    for n, label in ((1, "비용 때문에 1회 거절 후"), (2, "비용 때문에 2회 거절 후")):
        ref = f"memory-demo-{n}"
        state.proposals.append(Proposal(proposal_id=ref, alternative_id=choice))
        event = rejection.model_copy(update={
            "event_id": f"{rejection.event_id}-{n}", "source_record_id": f"{rejection.source_record_id}-{n}",
            "proposal_ref": ref, "occurred_at": rejection.occurred_at + timedelta(minutes=5 * (n - 1)),
        })
        decision = user_events.handle(event, state)
        if not decision or decision.decision != "record_rejection":
            raise ValueError(f"S5의 {n}번째 거절을 기록하지 못했습니다.")
        choice = compare(f"rejected_{n}", label)

    policy.clear_memory(state.trip_id, state=state)
    compare("cleared", "이번 여행의 선호 기억 삭제 후")
    record = {
        "mode": "policy_demo", "source_scenario_id": "S5", "trip_id": state.trip_id,
        "budget": state.traveler["max_extra_cost"], "max_transfers": state.traveler["max_transfers"],
        "airport_exit": impact.new_times["airport_exit"].isoformat(),
        "alternative_names": names, "steps": steps,
    }
    out.mkdir(parents=True, exist_ok=True)
    path = out / "S5-memory-demo.json"
    path.write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"시연 기록 · {path}")
