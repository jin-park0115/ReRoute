"""#195. 이미 알린 픽업 위험과 새로 생긴 위험을 항목별로 구분한다."""

from reroute.tools import calc
from reroute.types import Decision, Event, Impact, TripState


def _record(state: TripState, event: Event) -> dict | None:
    return next((r for r in reversed(state.notified) if r.get("key") and r["event_id"] == event.event_id), None)


def _pickup_risks(state: TripState, impact: Impact) -> dict:
    """같은 확정 예약과 같은 후속 조치일 때만 반복으로 본다."""
    risks = {}
    for car in state.items:
        if car.id not in impact.at_risk or not calc.confirmed_pickup(car):
            continue
        pickup = impact.new_times.get(f"confirmed_pickup.{car.id}")
        if pickup:
            candidate = impact.new_times.get(car.id)
            risks[car.id] = {
                "revision": car.revision, "pickup": pickup.isoformat(),
                "proposal": getattr(car, "vendor_proposal_id", None),
                "request": candidate.isoformat() if candidate else None,
            }
    return risks


def _previous_alerts(state: TripState, current: dict) -> dict:
    key = current["key"]
    previous = next((r for r in reversed(state.notified) if r is not current and r.get("key") and all(
        r["key"][field] == key[field] for field in ("trip_id", "flight", "flight_date")
    )), {})
    return previous.get("pickup_alerts", {})


def preserve_pickups(state: TripState):
    """판단이 보류된 통지는 위험이 해소됐다는 근거가 아니다."""
    current = state.notified[-1]
    if active := _previous_alerts(state, current):
        current["pickup_alerts"] = active.copy()
        current["repeated_pickups"] = sorted(active)


def review_pickups(state: TripState, impact: Impact, event: Event) -> set[str]:
    """업체 확정 이력은 유지하고, 현재 위험 표시와 반복 여부만 갱신한다."""
    for car in state.items:
        if not calc.confirmed_pickup(car) or f"confirmed_pickup.{car.id}" not in impact.new_times:
            continue
        if car.id in impact.at_risk:
            car.home_card = "픽업 재확인 필요"
        else:
            downstream = set(impact.at_risk).intersection(state.traveler.get("must_keep", []))
            car.home_card = "후속 일정 확인 필요" if downstream else "해결됨"

    current = _record(state, event)
    if not current:
        return set()
    # 질문 후 재개할 때는 임시로 이월했던 정보도 실제 계산 결과로 교체한다.
    current.pop("pickup_alerts", None)
    current.pop("repeated_pickups", None)
    risks = _pickup_risks(state, impact)
    if not risks:
        return set()
    active = _previous_alerts(state, current)
    same = {k: v for k, v in risks.items() if active.get(k) == v}
    if same:
        current["pickup_alerts"] = same
        current["repeated_pickups"] = sorted(same)
    return set(same)


def notice_impact(state: TripState, event: Event) -> Impact:
    """정정 판정은 전체 영향을 보고, 새 알림·초안은 반복되는 항목만 뺀다."""
    impact = calc.propagate_delay(state, event)
    repeated = (_record(state, event) or {}).get("repeated_pickups", [])
    if repeated:
        impact.at_risk = [key for key in impact.at_risk if key not in repeated]
        prefixes = tuple(f"{k} 확정 픽업 " for k in repeated)
        impact.calc_steps = [s for s in impact.calc_steps if not s.startswith(prefixes)]
        for key in repeated:
            impact.new_times.pop(key, None)
    return impact


def remember(state: TripState, event: Event, decision: Decision) -> Decision:
    """질문·보류·실패를 사용자가 본 경고로 잘못 기록하지 않는다."""
    if decision.decision != "intervene" or not decision.impact:
        return decision
    risks = _pickup_risks(state, decision.impact)
    record = _record(state, event)
    if risks and record:
        record.setdefault("pickup_alerts", {}).update(risks)
        prefixes = tuple(f"{k} 확정 픽업 " for k in risks)
        steps = [s for s in decision.impact.calc_steps if s.startswith(prefixes)]
        if steps and not all(s in decision.reason for s in steps):
            decision.reason = " · ".join([*steps, decision.reason])
    return decision
