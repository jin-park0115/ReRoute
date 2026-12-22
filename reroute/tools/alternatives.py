"""도착 기한과 개인 기준을 먼저 적용하고 통과한 이동편을 순서대로 반환한다."""

from collections.abc import Iterator
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from reroute.tools.calc import pickup_done, propagate_delay
from reroute.tools.flight_booking import booking_conditions, flight_route
from reroute.tools.policy import preferred_choice
from reroute.tools.timeutil import add_minutes, as_utc, parse_aware
from reroute.types import TRAVELER_DEFAULTS, Alternative, Event, Impact, Item, TripState

MIN_FLIGHT_PREP_MIN = 60  # 예제에서 공지 후 공항 이동과 수속에 확보하는 최소 시간
MODE_LABEL = {"taxi": "택시", "limousine": "리무진", "public": "대중교통"}


def _schedule(state: TripState, impact: Impact) -> tuple[list[str], list[str], list[str]]:
    """마감 충족, 확정된 위험, 정보 부족을 구분한다."""
    kept, risks, unknown = [], list(impact.at_risk), []
    times = impact.new_times
    for item in state.items:
        if item.type == "flight" or item.status == "cancelled" or item.id in risks:
            continue
        if item.id in impact.unconfirmed:
            known = False  # 앞 일정에 머무는 시간에 따라 늦을 수 있다
        elif item.type == "rental":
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
    route = flight_route(state, event)
    if not route:
        return []
    flights, original, day = route
    zone = ZoneInfo(state.tz)
    passengers = booking_conditions(original, state.trip_id, rules)["passengers"]
    budget = rules.get("max_extra_cost")
    required = set(rules.get("must_keep", []))
    names = {i.id: i.display_name for i in state.items}
    earliest = as_utc(add_minutes(event.occurred_at, MIN_FLIGHT_PREP_MIN))
    results = []
    for row in flights:
        number = row["flight"]
        if number == original["flight"] or (row["from"], row["to"]) != (original["from"], original["to"]):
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
        # 인원이 불명확하면 1인 단가만 표시하고 추천에서 제외한다.
        cost = (row["change_fee"] + row["fare_diff"]) * (passengers or 1)
        reasons = []
        if not rules.get("allow_flight_change", TRAVELER_DEFAULTS["allow_flight_change"]):
            reasons.append("항공편 변경 비허용")
        if as_utc(depart) < earliest:
            reasons.append(f"출발 준비 시간 부족(공지 후 최소 {MIN_FLIGHT_PREP_MIN}분 필요)")
        if row["seats_left"] <= 0:
            reasons.append("좌석 없음")
        elif passengers is None:
            reasons.append("탑승 인원 확인 필요(1인 요금 표시)")
        elif row["seats_left"] < passengers:
            reasons.append(f"잔여 {row['seats_left']}석 < 탑승 {passengers}명")
        over_budget = budget is not None and cost > budget
        if over_budget:
            reasons.append(f"추가 비용 {cost:,}원 > 예산 {budget:,}원")
        for key in risks:
            if key in required:
                reasons.append(f"필수 일정 불가({names[key]})")

        detail = [f"{number} {depart:%H:%M} 출발 → {arrive:%H:%M} 공항 도착"]
        if passengers and passengers > 1:
            detail.append(f"{passengers}명 합계")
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


def _meetings(state: TripState, hotel: Item, depart: datetime) -> Iterator[tuple[Item, datetime, int | None]]:
    """숙소에서 이어지는 약속. 역방향 이동 시간이나 비슷한 지명으로 거리를 추정하지 않는다."""
    zone = ZoneInfo(state.tz)
    day = depart.astimezone(zone).date()
    hotel_index = state.plan.index(hotel.id) if hotel.id in state.plan else None
    preceding = set(state.plan[:hotel_index]) if hotel_index is not None else set()
    following = set(state.plan[hotel_index + 1:]) if hotel_index is not None else set()
    legs = {leg["to"]: leg.get("travel_min") for leg in state.legs if leg["from"] == hotel.id}
    for item in state.items:
        if item.type != "appointment" or item.status == "cancelled" or not getattr(item, "at", None):
            continue
        at = parse_aware(item.at).astimezone(zone)
        # 이전 약속의 지각 여부는 지연 계산에 맡기고, 숙소에서 이어질 약속만 비교한다.
        if item.id in preceding or as_utc(at) < as_utc(depart):
            continue
        location = getattr(item, "location", None)
        if not location and (item.id in legs or (item.id in following and at.date() == day)):
            # 약속 장소가 사라지면 이전에 등록한 구간도 현재 위치의 근거가 될 수 없다.
            minutes = None
        elif item.id in legs:
            # 명시한 0분은 같은 장소, None은 구간 미확인이다.
            minutes = legs[item.id]
        elif location and location in (hotel.id, getattr(hotel, "name", None)):
            minutes = 0
        else:
            # 기존 장소 미정 약속은 지연 계산에서만 안내한다. 다른 날 일정까지 막지 않는다.
            if not location or at.date() != day:
                continue
            minutes = None
        yield item, at, minutes


def _meeting_check(meetings: list[tuple[Item, datetime, int | None]], arrival: datetime, buffer: int, *, direct=False):
    """숙소 도착과 약속 도착을 구분해 후보별 근거와 항목 ID를 남긴다."""
    kept, risks, unknown, details = [], [], [], []
    for item, at, minutes in meetings:
        label = f"{getattr(item, 'name', None) or '약속'} {at:%m/%d %H:%M}"
        if type(minutes) is not int or minutes < 0:
            unknown.append(item.id)
            details.append(f"{label} · 약속 장소와 숙소에서의 이동 시간 확인 필요")
            continue
        reach = add_minutes(arrival, minutes).astimezone(at.tzinfo)
        gap = as_utc(at) - as_utc(reach)
        if gap < timedelta():
            late = -gap // timedelta(minutes=1)
            note = f"{late}분 지각" if late else "1분 미만 지각"
        else:
            note = f"{gap // timedelta(minutes=1)}분 여유" if gap else "정각"
            if gap < timedelta(minutes=buffer):
                note += f" (설정한 여유 {buffer}분 미달)"
        # 일정 편집과 같이 여유가 빠듯하면 경고하고 실제 지각만 제외한다.
        (risks if gap < timedelta() else kept).append(item.id)
        route = f"숙소에서 {minutes}분 이동 → {reach:%m/%d %H:%M} 도착" if minutes else "숙소와 같은 장소"
        if direct:
            route = f"공항에서 직행 → {reach:%m/%d %H:%M} 도착"
        details.append(f"{label} · {route}, {note}")
    return kept, risks, unknown, details


def approved_meeting_note(state: TripState, item_id: str, depart: datetime, source: str) -> tuple[str, list[str]]:
    """추천 때와 같은 구간으로 승인한 이동편의 약속 도착만 검사한다. 제안은 바꾸지 않는다."""
    approved = {p.alternative_id for p in state.proposals
                if p.status == "approved" and p.source_event_id == source}
    rides = [a for a in state.alternatives if a["id"] in approved]
    hotels = [i for i in state.items if i.type == "hotel" and i.status != "cancelled"]
    if len(rides) != 1 or len(hotels) != 1:
        return "", []
    meeting = next((m for m in _meetings(state, hotels[0], depart) if m[0].id == item_id), None)
    if not meeting:
        return "", []
    ride = rides[0]
    arrival = add_minutes(depart, ride["travel_min"])
    _, risks, _, details = _meeting_check([meeting], arrival, state.traveler.get("buffer_min") or 0)
    return f" 승인한 {ride.get('name') or '이동편'} 기준 숙소 도착은 {arrival:%H:%M}입니다. {details[0]}.", risks


def no_last_ride(option: dict[str, Any], depart: datetime, tz: str) -> bool:
    """시간표를 모르는 대중교통이 밤에 출발하는지. 22~6시는 실제 막차 시각이 아니라 안전하게 잡은 기준이다."""
    hour = depart.astimezone(ZoneInfo(tz)).hour
    return bool(option.get("no_timetable")) and (hour >= 22 or hour < 6)


def no_meeting_route(options: list[Alternative]) -> bool:
    """약속까지 검사한 지상 후보가 모두 탈락하면 이동편 없이 독립적인 문의만 준비한다."""
    return any(a.kept is not None for a in options) and not any(a.passed or a.kind == "flight" for a in options)


def find_alternatives(
    state: TripState, impact: Impact, policy: dict[str, Any], *, event: Event | None = None,
    direct_meeting: Item | None = None, recommend: bool = True,
) -> list[Alternative]:
    """첫 통과 후보가 추천이다. 출발이 미정이면 수하물 등 선행 정보를 먼저 확인한다.

    항공편은 출발 공항이 있는 변경 공지의 발생 시각을 기준으로 비교한다.
    priority는 fastest 또는 cheapest. 예산·환승 한도의 명시적인 None은 제한 해제다.
    대안에 mode(taxi·limousine·public)가 있을 때만 짐 무거움(대중교통 제외)과 선호 이동 수단(#109)을 적용한다.
    """
    # 위탁 수하물을 모르면 계산이 두 갈래로 나뉜다. 두 갈래 모두 위험이면(질문 없이 개입이 확실할 때)
    # 더 늦게 나오는 쪽(수하물 있음)으로 찾는다: 그 시각에 통과한 대안은 수하물이 없어도 통과한다.
    # 갈래마다 위험이 다르면 질문이 먼저라 비워 둔다(S3)
    depart = impact.new_times.get("airport_exit") or (impact.new_times.get("if_bag.airport_exit") if impact.at_risk else None)
    if depart is None:
        return []
    hotel = next((i for i in state.items if i.type == "hotel" and i.status != "cancelled"), None)
    deadline = parse_aware(hotel.checkin_until) if getattr(hotel, "checkin_until", None) else None
    rules = {**state.traveler, **policy}
    budget = rules.get("max_extra_cost")
    transfers = rules.get("max_transfers")
    priority = rules.get("priority", "fastest" if rules.get("heavy_luggage") else "cheapest")
    want = rules.get("preferred_transport", "any")
    modes = {option["id"]: option.get("mode") for option in state.alternatives}
    if priority not in ("fastest", "cheapest"):
        raise ValueError(f"지원하지 않는 이동 기준: {priority}")

    meetings = list(_meetings(state, hotel, depart)) if hotel else []
    if direct_meeting is not None:
        # 약속 직행 견적의 도착은 숙소 도착이 아니다. 이후 구간은 별도로 판단한다.
        deadline = None
        meetings = [(direct_meeting, parse_aware(direct_meeting.at).astimezone(ZoneInfo(state.tz)), 0)]
    candidates = []
    for option in state.alternatives:
        if option.get("flight_id") and option["flight_id"] not in impact.new_times:
            continue  # 다른 항공편으로 조회한 이동편
        arrival = add_minutes(depart, option["travel_min"])
        cost = option["cost"]
        changes = option["transfers"]
        reasons = []
        if cost is None:
            reasons.append("요금 미확인")
        elif budget is not None and cost > budget:
            reasons.append(f"예산 초과({cost:,}원 > {budget:,}원)")
        if transfers is not None and changes > transfers:
            reasons.append(f"환승 한도 초과({changes}회 > {transfers}회)")
        if rules.get("heavy_luggage") and option.get("mode") == "public":
            reasons.append("짐이 무거워 대중교통 제외")
        if no_last_ride(option, depart, state.tz):
            reasons.append("밤 10시~새벽 6시 출발이라 막차 확인 필요")
        missed_checkin = deadline is not None and as_utc(arrival) > as_utc(deadline)
        if missed_checkin:
            reasons.append(f"체크인 마감 초과({arrival:%m/%d %H:%M} 도착, {deadline:%m/%d %H:%M} 마감)")
        kept, risks, unknown, details = _meeting_check(
            meetings, arrival, rules.get("buffer_min") or 0, direct=direct_meeting is not None,
        )
        passed = not (reasons or risks or unknown)
        if passed:
            reasons.append(f"조건 충족 · {cost:,}원 · 환승 {changes}회 · {arrival:%H:%M} 도착")
        elif meetings and not missed_checkin:
            target = "약속 장소" if direct_meeting else "숙소"
            reasons.append(f"{target} {arrival:%m/%d %H:%M} 도착")
        if option.get("basis"):
            details.append(option["basis"])
        candidates.append(Alternative(
            id=option["id"], cost=cost, transfers=changes, arrive=arrival, passed=passed,
            reason=", ".join(reasons + details),
            kept=kept if meetings else None, at_risk=risks if meetings else None,
            unconfirmed=unknown if meetings else None,
        ))

    if event is not None:
        candidates.extend(_flight_candidates(state, event, rules))

    preferred = preferred_choice(state.preferences_log)

    def rank(candidate: Alternative):
        arrival = as_utc(candidate.arrive)
        cost = float("inf") if candidate.cost is None else candidate.cost
        order = (arrival, cost) if priority == "fastest" else (cost, arrival)
        wanted = want == "any" or modes.get(candidate.id) == want
        return not candidate.passed, not wanted, candidate.id != preferred, order, candidate.transfers, candidate.id

    candidates.sort(key=rank)
    if recommend and candidates and candidates[0].passed:
        label = "가장 빠른 도착" if priority == "fastest" else "최저 비용"
        if want != "any" and modes.get(candidates[0].id) == want:
            label = f"선호 이동 수단({MODE_LABEL[want]})"
        elif candidates[0].id == preferred:
            label = "같은 거절 사유 2회 이상, 직접 선택한 대안 우선"
        candidates[0].reason += f" · 추천({label})"
    return candidates
