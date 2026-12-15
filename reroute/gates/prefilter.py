"""들어오는 관문: 정규화(#16) → 중복 차단(#17) → 영향 없음 사전 차단(#18). 막힌 소식은 AI를 부르지 않는다."""

from typing import Any

from reroute.gates.recheck import pending_for_flight
from reroute.pipeline.dedupe import dedupe
from reroute.pipeline.normalize import normalize
from reroute.tools import calc
from reroute.types import Event, TripState

NO_IMPACT = "변경 감지 · 이후 일정 영향 없음 · 알림 0건"
# ponytail: 계산식 문구로 '값을 몰라 판단 불가'를 알아낸다. Impact에 확인 필요 항목 필드가 생기면 그걸로 교체
UNKNOWN = ("마감 시각 확인 필요", "소요 시간 확인 필요")


def gate_in(event: Event, state: TripState) -> dict[str, Any]:
    n = normalize(event, state)
    if n.status == "hold":
        return {"pass": False, "decision": "hold", "reason": n.reason}
    if n.status == "unrelated":
        return {"pass": False, "decision": "silent_no_impact", "reason": n.reason}
    if reason := dedupe(n, state):
        return {"pass": False, "decision": "silent_duplicate", "reason": reason}
    if reason := no_impact(n.kind, event, state):
        return {"pass": False, "decision": "silent_no_impact", "reason": reason}
    return {"pass": True, "decision": None, "reason": "새 소식"}


def no_impact(kind: str, event: Event, state: TripState) -> str | None:
    """이후 일정에 영향이 없고 정정할 기존 안내도 없으면 사유, 아니면 None(에이전트로 넘김)."""
    if kind == "flight_info":
        return f"게이트 변경, {NO_IMPACT}"
    if kind != "flight_change":
        return None
    if pending_for_flight(event, state):
        return None  # 위험이 사라졌다면 앞선 제안을 정정·철회해야 함(#9 correction)
    bag = state.traveler.get("checked_bag")
    cases = [bag] if bag is not None else [True, False]  # 수하물 미상이면 두 경우 모두 안전해야 함
    steps = []
    for b in cases:
        impact = calc.propagate_delay(state.model_copy(update={"traveler": {**state.traveler, "checked_bag": b}}), event)
        if impact.at_risk or impact.transfer_time_unknown or any(u in s for s in impact.calc_steps for u in UNKNOWN):
            return None
        steps += [s for s in impact.calc_steps if "인수 완료" in s]
    return f"{NO_IMPACT} ({' / '.join(steps)})"
