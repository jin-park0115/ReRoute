"""도착 기한과 개인 기준을 먼저 적용하고 통과한 이동편을 순서대로 반환한다."""

from typing import Any

from reroute.tools.policy import preferred_choice
from reroute.tools.timeutil import add_minutes, as_utc, parse_aware
from reroute.types import Alternative, Impact, TripState

MODE_LABEL = {"taxi": "택시", "limousine": "리무진", "public": "대중교통"}


def find_alternatives(state: TripState, impact: Impact, policy: dict[str, Any]) -> list[Alternative]:
    """첫 통과 후보가 추천이다. 출발이 미정이면 수하물 등 선행 정보를 먼저 확인한다.

    priority는 fastest 또는 cheapest. 예산·환승 한도의 명시적인 None은 제한 해제다.
    대안에 mode(taxi·limousine·public)가 있을 때만 짐 무거움(대중교통 제외)과 선호 이동 수단(#109)을 적용한다.
    """
    depart = impact.new_times.get("airport_exit")
    if depart is None:
        return []
    hotel = next((i for i in state.items if i.type == "hotel" and i.status != "cancelled"), None)
    deadline = parse_aware(hotel.checkin_until) if hotel else None
    rules = {**state.traveler, **policy}
    budget = rules.get("max_extra_cost")
    transfers = rules.get("max_transfers")
    priority = rules.get("priority", "fastest" if rules.get("heavy_luggage") else "cheapest")
    want = rules.get("preferred_transport", "any")
    modes = {option["id"]: option.get("mode") for option in state.alternatives}
    if priority not in ("fastest", "cheapest"):
        raise ValueError(f"지원하지 않는 이동 기준: {priority}")

    candidates = []
    for option in state.alternatives:
        arrival = add_minutes(depart, option["travel_min"])
        cost = option["cost"]
        changes = option["transfers"]
        reasons = []
        if budget is not None and cost > budget:
            reasons.append(f"예산 초과({cost:,}원 > {budget:,}원)")
        if transfers is not None and changes > transfers:
            reasons.append(f"환승 한도 초과({changes}회 > {transfers}회)")
        if rules.get("heavy_luggage") and option.get("mode") == "public":
            reasons.append("짐이 무거워 대중교통 제외")
        if deadline and as_utc(arrival) > as_utc(deadline):
            reasons.append(f"체크인 마감 초과({arrival:%m/%d %H:%M} 도착, {deadline:%m/%d %H:%M} 마감)")
        candidates.append(Alternative(
            id=option["id"], cost=cost, transfers=changes, arrive=arrival, passed=not reasons,
            reason=", ".join(reasons) or f"조건 충족 · {cost:,}원 · 환승 {changes}회 · {arrival:%H:%M} 도착",
        ))

    preferred = preferred_choice(state.preferences_log)

    def rank(candidate: Alternative):
        arrival = as_utc(candidate.arrive)
        order = (arrival, candidate.cost) if priority == "fastest" else (candidate.cost, arrival)
        wanted = want == "any" or modes.get(candidate.id) == want
        return not candidate.passed, not wanted, candidate.id != preferred, order, candidate.transfers, candidate.id

    candidates.sort(key=rank)
    if candidates and candidates[0].passed:
        label = "가장 빠른 도착" if priority == "fastest" else "최저 비용"
        if want != "any" and modes.get(candidates[0].id) == want:
            label = f"선호 이동 수단({MODE_LABEL[want]})"
        elif candidates[0].id == preferred:
            label = "같은 거절 사유 2회 이상, 직접 선택한 대안 우선"
        candidates[0].reason += f" · 추천({label})"
    return candidates
