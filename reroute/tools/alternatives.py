"""도착 기한과 개인 기준을 먼저 적용하고 통과한 이동편을 순서대로 반환한다."""

import json
from typing import Any
from zoneinfo import ZoneInfo

from reroute.tools.calc import pickup_done, propagate_delay
from reroute.tools.loader import DATA
from reroute.tools.policy import preferred_choice
from reroute.tools.timeutil import add_minutes, as_utc, parse_aware
from reroute.types import TRAVELER_DEFAULTS, Alternative, Event, Impact, TripState

MIN_FLIGHT_PREP_MIN = 60  # 예제에서 공지 후 공항 이동과 수속에 확보하는 최소 시간
MODE_LABEL = {"taxi": "택시", "limousine": "리무진", "public": "대중교통"}


def _schedule(state: TripState, impact: Impact) -> tuple[list[str], list[str], list[str]]:
    """마감 충족, 확정된 위험, 정보 부족을 구분한다."""
    kept, risks, unknown = [], list(impact.at_risk), []
    times = impact.new_times
    for item in state.items:
        if item.type == "flight" or item.status == "cancelled" or item.id in risks:
            continue
        if item.type == "rental":
            known = pickup_done(impact, item.id) is not None and (getattr(item, "open_24h", False) or item.closes)
        elif item.type == "hotel":
            known = "taxi_hotel_arrival" in times
        else:
            # 약속 장소나 입장권까지의 이동 시간은 미정이어도 이미 늦는 경우는 확정할 수 있다.
            if getattr(item, "at", None) and as_utc(times["airport_exit"]) > as_utc(item.at):
                risks.append(item.id)
                continue
            known = False
        (kept if known else unknown).append(item.id)
    return kept, risks, unknown


def _flight_candidates(state: TripState, event: Event, rules: dict[str, Any]) -> list[Alternative]:
    """예약편과 같은 날·노선에서 공지 시각 이후 출발하는 예제 항공편만 비교한다."""
    # 출발 공항이 없는 기존 알림에서는 노선을 추정하지 않는다.
    origin = event.departure_airport
    if not origin or event.type != "flight_arrival_changed" or not event.sender_verified:
        return []
    booked = next((i for i in state.items if i.type == "flight" and i.status != "cancelled"
                   and i.flight == event.flight), None)
    if booked is None or state.trip_id != event.trip_id or event.after is None:
        return []
    zone = ZoneInfo(state.tz)
    day = parse_aware(booked.arrive).astimezone(zone).date()
    if event.before is not None and parse_aware(event.before).astimezone(zone).date() != day:
        return []
    flights = json.loads((DATA / "flights.json").read_text(encoding="utf-8"))["flights"]
    original = next((f for f in flights if f["flight"] == booked.flight
                     and (f["from"], f["to"]) == (origin, booked.location)
                     and parse_aware(f["arrive"]).astimezone(zone).date() == day), None)
    if original is None:
        return []

    budget = rules.get("max_extra_cost")
    required = set(rules.get("must_keep", []))
    names = {i.id: getattr(i, "name", i.id) for i in state.items}
    earliest = as_utc(add_minutes(event.occurred_at, MIN_FLIGHT_PREP_MIN))
    results = []
    for row in flights:
        number = row["flight"]
        if number == booked.flight or (row["from"], row["to"]) != (original["from"], original["to"]):
            continue
        depart = parse_aware(row["depart"]).astimezone(zone)
        arrive = parse_aware(row["arrive"]).astimezone(zone)
        if depart.date() != day or not as_utc(event.occurred_at) < as_utc(depart) < as_utc(arrive):
            continue

        # 예약 항목과 셔틀 연결은 유지하고 도착 시각만 가정해서 다시 계산한다.
        impact = propagate_delay(state, event.model_copy(update={"after": arrive}))
        hotel_at = impact.new_times.get("taxi_hotel_arrival")
        if hotel_at is None:
            # 숙소까지의 시간을 모르면 공항 도착만으로 지상 대안과 비교하지 않는다.
            continue
        kept, risks, unknown = _schedule(state, impact)
        cost = row["change_fee"] + row["fare_diff"]
        reasons = []
        if not rules.get("allow_flight_change", TRAVELER_DEFAULTS["allow_flight_change"]):
            reasons.append("항공편 변경 비허용")
        if as_utc(depart) < earliest:
            reasons.append(f"출발 준비 시간 부족(공지 후 최소 {MIN_FLIGHT_PREP_MIN}분 필요)")
        if row["seats_left"] <= 0:
            reasons.append("좌석 없음")
        over_budget = budget is not None and cost > budget
        if over_budget:
            reasons.append(f"추가 비용 {cost:,}원 > 예산 {budget:,}원")
        for key in risks:
            if key in required:
                reasons.append(f"필수 일정 불가({names[key]})")

        detail = [f"{number} {depart:%H:%M} 출발 → {arrive:%H:%M} 공항 도착"]
        if not over_budget:
            detail.append(f"추가 비용 {cost:,}원")
        detail.append("항공편 변경 비용만 반영, 도착 후 이동비 별도")
        pending = [key for key in unknown if key in required]
        if pending:
            detail.append("필수 일정 확인 필요(" + ", ".join(names[key] for key in pending) + ")")
        elif not reasons:
            detail.append("조건 충족")
        detail.extend(reasons)
        if "pickup_done" in impact.new_times:
            detail.append(f"차량 인수 완료 예상 {impact.new_times['pickup_done']:%H:%M}")
        for key, done in impact.new_times.items():
            if key.startswith("pickup_done."):
                detail.append(f"{key.split('.', 1)[1]} 차량 인수 완료 예상 {done:%H:%M}")
        detail.append(f"택시 직행 시 숙소 {hotel_at:%H:%M} 도착")
        other_risks = [key for key in risks if key not in required]
        other_unknown = [key for key in unknown if key not in required]
        for title, ids in (("유지 가능", kept), ("위험", other_risks), ("확인 필요", other_unknown)):
            if ids:
                detail.append(f"{title} " + ", ".join(names[key] for key in ids))
        results.append(Alternative(
            kind="flight", id=f"ALT-FLIGHT-{number}", flight=number, depart=depart, arrive=hotel_at, cost=cost,
            transfers=0, passed=not reasons, reason=" · ".join(detail),
            airport_arrive=arrive, kept=kept, at_risk=risks, unconfirmed=unknown,
        ))
    return results


def find_alternatives(
    state: TripState, impact: Impact, policy: dict[str, Any], *, event: Event | None = None,
) -> list[Alternative]:
    """첫 통과 후보가 추천이다. 출발이 미정이면 수하물 등 선행 정보를 먼저 확인한다.

    항공편은 출발 공항이 있는 변경 공지의 발생 시각을 기준으로 비교한다.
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

    if event is not None:
        candidates.extend(_flight_candidates(state, event, rules))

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
