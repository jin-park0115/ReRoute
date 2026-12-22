"""들어오는 관문: 정규화(#16) → 중복 차단(#17) → 영향 없음 사전 차단(#18). 막힌 소식은 AI를 부르지 않는다."""

from typing import Any

from reroute.gates.recheck import expire_cancelled_questions, pending_for_flight
from reroute.gates.recurrence import preserve_pickups, review_pickups
from reroute.pipeline.dedupe import RECHECK, dedupe
from reroute.pipeline.normalize import normalize
from reroute.tools import calc
from reroute.types import Event, Impact, TripState

NO_IMPACT = "변경 감지 · 이후 일정 영향 없음 · 알림 0건"
# ponytail: 계산식 문구로 '값을 몰라 판단 불가'를 알아낸다. Impact에 확인 필요 항목 필드가 생기면 그걸로 교체
UNKNOWN = ("마감 시각 확인 필요", "소요 시간 확인 필요")


def gate_in(event: Event, state: TripState) -> dict[str, Any]:
    n = normalize(event, state)
    if n.status == "hold":
        if event.type == "flight_cancelled":
            expire_cancelled_questions(event, state)
        return {"pass": False, "decision": "hold", "reason": n.reason}
    if n.status == "unrelated":
        return {"pass": False, "decision": "silent_no_impact", "reason": n.reason}
    if reason := dedupe(n, state):
        # 같은 시각에 크게 다른 두 소식(#209): 조용히 넘기지 않고 보류해 공식 정보로 다시 확인한다
        return {"pass": False, "decision": "hold" if reason.startswith(RECHECK) else "silent_duplicate", "reason": reason}
    impacts = _impacts(event, state) if n.key else []
    for impact in impacts:
        if calc.exit_unknown(impact):
            # impact를 함께 넘긴다: 이동편은 못 정해도(AI 호출 없음) 확실히 늦는 일정은 알리고(api._certain_risk),
            # 지금은 없어도 나중에 일정을 추가하면 다시 계산한다
            return {"pass": False, "decision": "hold", "reason": impact.calc_steps[0], "impact": impact}
    if blocked := _pickup_gate(event, state, impacts):
        return blocked
    if reason := no_impact(n.kind, event, state, impacts):
        return {"pass": False, "decision": "silent_no_impact", "reason": reason}
    return {"pass": True, "decision": None, "reason": "새 소식"}


def is_new(event: Event, state: TripState) -> bool:
    """발신자·예약이 확인된 새 소식인지. gate_in보다 먼저 외부를 조회할 때 쓰고, 상태는 바꾸지 않는다."""
    n = normalize(event, state)
    return n.status == "accept" and not dedupe(n, state.model_copy(deep=True))


def _impacts(event: Event, state: TripState) -> list[Impact]:
    if state.traveler.get("checked_bag") is not None:
        return [calc.propagate_delay(state, event)]
    return [calc.propagate_delay(state.model_copy(update={"traveler": {**state.traveler, "checked_bag": b}}), event)
            for b in (True, False)]


def _pickup_gate(event: Event, state: TripState, impacts: list[Impact]) -> dict | None:
    if not impacts or not any(calc.confirmed_pickup(i) for i in state.items):
        return None
    # 수하물 유무에 따라 위험이 달라질 때 대기 제안을 잘못 철회하지 않는다.
    pending = pending_for_flight(event, state)
    impact = impacts[0]
    missing = next((s for s in impact.calc_steps if "확정 픽업" in s and any(u in s for u in UNKNOWN)), None)
    if missing:
        preserve_pickups(state)
        if pending or "소요 시간" in missing:
            return {"pass": False, "decision": "hold", "reason": missing}
        return None  # 마감 시각은 기존 질문으로 확인
    if len(impacts) == 2 and set(impact.at_risk) != set(impacts[1].at_risk):
        preserve_pickups(state)
        if pending:
            return {"pass": False, "decision": "hold", "reason": "정정 전 위탁 수하물 확인 필요"}
        return None
    repeated = review_pickups(state, impact, event)
    if repeated and set(impact.at_risk) == repeated:
        return {"pass": False, "decision": "silent_no_impact",
                "reason": f"{', '.join(sorted(repeated))} 픽업 위험 지속 · 동일 조치 재알림 0건"}
    return None


def no_impact(kind: str, event: Event, state: TripState, impacts: list[Impact] | None = None) -> str | None:
    """이후 일정에 영향이 없고 정정할 기존 안내도 없으면 사유, 아니면 None(에이전트로 넘김)."""
    if kind == "flight_info":
        return f"게이트 변경, {NO_IMPACT}"
    if kind != "flight_change":
        return None
    if pending_for_flight(event, state):
        return None  # 위험이 사라졌다면 앞선 제안을 정정·철회해야 함(#9 correction)
    steps = []
    for impact in impacts or _impacts(event, state):  # 수하물 미상이면 두 경우 모두 안전해야 함
        if impact.at_risk or impact.transfer_time_unknown or any(u in s for s in impact.calc_steps for u in UNKNOWN):
            return None
        steps += [s for s in impact.calc_steps if "인수 완료" in s]
    return f"{NO_IMPACT} ({' / '.join(steps)})"
