"""항공 도착 변경이 당일 예약에 미치는 영향을 분 단위로 계산한다."""

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from reroute.tools.flight_match import resolve_flight
from reroute.tools.timeutil import add_minutes, as_utc, local_time, parse_aware
from reroute.types import Event, Impact, Item, TripState


def pickup_done(impact: Impact, item_id: str) -> datetime | None:
    """단일 예약의 기존 기록도 읽고, 여러 대면 해당 예약 시각만 읽는다."""
    return impact.new_times.get(f"pickup_done.{item_id}", impact.new_times.get("pickup_done"))


def _pickup(state: TripState, flight: Item, car: Item, depart: datetime, result: Impact, multiple: bool):
    leg = next((leg for leg in state.legs
                if leg["from"] == flight.id and leg["to"] == car.id), None)
    if not leg or leg.get("travel_min") is None:
        result.calc_steps.append("렌터카 셔틀 소요 시간 확인 필요")
        return
    shuttle = leg["travel_min"]
    counter = add_minutes(depart, shuttle)
    day = parse_aware(car.pickup_at).astimezone(depart.tzinfo).date()
    always_open = getattr(car, "open_24h", False)
    start = counter
    if not always_open and car.opens:
        opening = local_time(day, car.opens, state.tz)
        start = max(counter, opening, key=as_utc)
    done = add_minutes(start, car.duration_min)
    suffix = f".{car.id}" if multiple else ""
    result.new_times[f"rental_counter{suffix}"] = counter
    result.new_times[f"pickup_done{suffix}"] = done
    wait = f", 개점 {start:%H:%M}까지 대기" if start != counter else ""
    step = (f"{depart:%H:%M} + 셔틀 {shuttle}분 = {counter:%H:%M} 카운터{wait}"
            f" + 인수 {car.duration_min}분 = {done:%H:%M} 인수 완료 예상")
    if always_open:
        step += " (24시간 영업)"
    elif not car.closes:
        step += " (마감 시각 확인 필요)"
    elif as_utc(done) > as_utc(local_time(day, car.closes, state.tz)):
        result.at_risk.append(car.id)
        step += f" > {car.closes} 마감 → 당일 픽업 불가"
        # 초안에 제시할 요청 시각이다. 실제 픽업 확정은 업체 회신 후에만 처리한다.
        tomorrow = day + timedelta(days=1)
        request = local_time(tomorrow, max(car.opens or "00:00", "09:00"), state.tz)
        if as_utc(add_minutes(request, car.duration_min)) <= as_utc(
            local_time(tomorrow, car.closes, state.tz)
        ):
            result.new_times[car.id] = request
            step += f", 다음 날 {request:%H:%M} 요청 후보(업체 확인 필요)"
    else:
        step += f" ≤ {car.closes} 마감 → 픽업 가능"
    result.calc_steps.append(f"{car.id} {step}" if multiple else step)


def _calculate(state: TripState, flight: Item, arrival: datetime, bag: bool) -> Impact:
    baggage = flight.baggage_min_checked if bag else flight.baggage_min_none
    depart = add_minutes(arrival, baggage)
    result = Impact(
        at_risk=[], new_times={flight.id: arrival, "airport_exit": depart},
        calc_steps=[f"{arrival:%H:%M} + 수하물 {baggage}분 = {depart:%H:%M} 공항 출발"],
    )
    taxi = next((a for a in state.alternatives if a["id"] == "ALT-TAXI"), None)
    multiple = sum(i.type == "rental" for i in state.items) > 1
    for item in state.items:
        if item.status == "cancelled":
            continue
        if item.type == "rental":
            origins = {leg["from"] for leg in state.legs if leg["to"] == item.id}
            if not origins or flight.id in origins:
                _pickup(state, flight, item, depart, result, multiple)
        elif item.type == "appointment":
            at = parse_aware(item.at).astimezone(arrival.tzinfo)
            if as_utc(depart) > as_utc(at):
                result.at_risk.append(item.id)
                result.calc_steps.append(f"{depart:%H:%M} 공항 출발 > {at:%H:%M} 약속 → 지각 확정")
            elif not item.location:
                result.calc_steps.append(f"{at:%H:%M} 약속 장소 미정 → 이동 시간 확인 필요")
        elif item.type == "hotel" and taxi:
            hotel = add_minutes(depart, taxi["travel_min"])
            result.new_times["taxi_hotel_arrival"] = hotel
            deadline = parse_aware(item.checkin_until).astimezone(arrival.tzinfo)
            late = as_utc(hotel) > as_utc(deadline)
            if late:
                result.at_risk.append(item.id)
            result.calc_steps.append(
                f"{depart:%H:%M} + 택시 {taxi['travel_min']}분 = {hotel:%H:%M} 숙소 도착 "
                f"{'>' if late else '≤'} {deadline:%H:%M} 체크인 마감"
            )
    return result


def propagate_delay(state: TripState, event: Event) -> Impact:
    """원본 상태를 보존한다. 수하물 미상일 때는 두 경우의 공통 위험만 확정한다."""
    flight = resolve_flight(state, event)
    if flight is None or event.after is None:
        return Impact(at_risk=[], calc_steps=["해당 항공편의 변경 시각 없음", "연쇄 계산 보류"])
    return impact_for_flight(state, flight, event.after)


def impact_for_flight(state: TripState, flight: Item, after: str | datetime) -> Impact:
    """일정에서 이미 고른 예약 항목을 그대로 사용해 환승·인수·지각 위험을 계산한다."""
    zone = ZoneInfo(state.tz)
    arrival = parse_aware(after).astimezone(zone)
    # 경유지 도착은 다음 편 탑승 가능 여부만 바꾼다. 최종 도착 지연을 임의로 추정하지 않는다.
    flights = {i.id: i for i in state.items if i.type == "flight" and i.status != "cancelled"}
    transfers = [leg for leg in state.legs if leg["from"] == flight.id and leg["to"] in flights]
    if transfers:
        result = Impact(at_risk=[], calc_steps=[], new_times={flight.id: arrival})
        for leg in transfers:
            onward = flights[leg["to"]]
            minutes = leg.get("travel_min")
            if minutes is None or not getattr(onward, "depart", None):
                result.transfer_time_unknown = True
                result.calc_steps.append(f"{onward.flight} 환승 소요 시간 확인 필요")
                continue
            ready = add_minutes(arrival, minutes)
            departure = parse_aware(onward.depart).astimezone(zone)
            missed = as_utc(ready) > as_utc(departure)
            result.new_times[f"transfer_ready.{onward.id}"] = ready
            result.calc_steps.append(f"{arrival:%H:%M} + 환승 {minutes}분 = {ready:%H:%M}, "
                                     f"{onward.flight} {departure:%H:%M} 출발 · " + ("탑승 불가" if missed else "탑승 가능"))
            if missed:
                result.at_risk.append(onward.id)
        return result
    if len(flights) > 1 and flight.id not in state.plan and not any(
        leg["from"] == flight.id for leg in state.legs
    ):
        return Impact(at_risk=[], calc_steps=["이 편에 연결된 후속 일정 없음"])
    bag = state.traveler.get("checked_bag")
    if bag is not None:
        return _calculate(state, flight, arrival, bag)

    yes = _calculate(state, flight, arrival, True)
    no = _calculate(state, flight, arrival, False)
    return Impact(
        at_risk=[key for key in yes.at_risk if key in no.at_risk],
        calc_steps=["위탁 수하물 확인 필요", "있음", *yes.calc_steps, "없음", *no.calc_steps],
        new_times={flight.id: arrival, **{
            f"{label}.{key}": value
            for label, result in (("if_bag", yes), ("if_no_bag", no))
            for key, value in result.new_times.items() if key != flight.id
        }},
    )
