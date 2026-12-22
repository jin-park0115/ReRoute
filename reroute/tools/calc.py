"""항공 도착 변경이 당일 예약에 미치는 영향을 분 단위로 계산한다."""

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from reroute.tools.flight_match import resolve_flight
from reroute.tools.timeutil import add_minutes, as_utc, local_time, parse_aware
from reroute.types import Event, Impact, Item, TripState


def pickup_done(impact: Impact, item_id: str) -> datetime | None:
    """단일 예약의 기존 기록도 읽고, 여러 대면 해당 예약 시각만 읽는다."""
    return impact.new_times.get(f"pickup_done.{item_id}", impact.new_times.get("pickup_done"))


def confirmed_pickup(car: Item) -> bool:
    return car.type == "rental" and car.status == "rescheduled" and getattr(car, "vendor_status", None) == "confirmed"


BAGGAGE_UNKNOWN = "공항 수하물 소요 시간 확인 필요"
PICKUP_TRAVEL_UNKNOWN = "픽업 확정 · 이동 시간 확인 필요"


def _required_stops(state: TripState, car: Item):
    for item in state.items:
        if item.type == "rental" or item.status == "cancelled" or not getattr(item, "at", None):
            continue
        if item.id not in state.traveler.get("must_keep", []):
            continue
        travel = next((leg.get("travel_min") for leg in state.legs
                       if leg["from"] == car.id and leg["to"] == item.id), None)
        yield item, travel


def pickup_card(state: TripState, car: Item, risks: list[str]) -> str:
    """픽업이 확정돼도 필수 일정까지 걸리는 시간을 모르면 확인 안내를 남긴다."""
    unknown = False
    for item, travel in _required_stops(state, car):
        if item.id in risks:
            return "후속 일정 확인 필요"
        if travel is None:
            unknown = True
    return PICKUP_TRAVEL_UNKNOWN if unknown else "해결됨"


def after_pickup(state: TripState, car: Item, done: datetime) -> tuple[list[str], list[str]]:
    """회신 직후와 추가 지연 모두 인수 완료부터 같은 필수 일정까지 계산한다."""
    risks, steps = [], []
    for item, travel in _required_stops(state, car):
        at = parse_aware(item.at).astimezone(ZoneInfo(state.tz))
        # 이동 시간이 없어도 인수 완료만으로 이미 늦는 경우는 확실한 위험이다.
        if as_utc(done) > as_utc(at) or (travel is not None and as_utc(add_minutes(done, travel)) > as_utc(at)):
            risks.append(item.id)
        steps.append(f"{at:%H:%M} {item.name}" + (" (이동 시간 미확인)" if travel is None else ""))
    return risks, steps


def _confirmed(state: TripState, car: Item, ready: datetime, result: Impact, suffix: str):
    """업체가 확정한 시각은 인수 시작 약속이다. 영업 마감은 인수 완료와 비교한다."""
    zone = ZoneInfo(state.tz)
    pickup = parse_aware(car.pickup_at).astimezone(zone)
    always = getattr(car, "open_24h", False)
    start = max(ready, pickup, key=as_utc)
    if not always and getattr(car, "opens", None):
        start = max(start, local_time(pickup.date(), car.opens, state.tz), key=as_utc)
    done = add_minutes(start, car.duration_min)
    result.new_times[f"pickup_done{suffix}"] = done
    result.new_times[f"confirmed_pickup.{car.id}"] = pickup
    late = as_utc(start) > as_utc(pickup)
    step = (f"{car.id} 확정 픽업 {pickup:%m/%d %H:%M} · 카운터 도착 {ready:%m/%d %H:%M}"
            f" · 인수 완료 예상 {done:%m/%d %H:%M}")
    if not always:
        if not getattr(car, "closes", None):
            result.calc_steps.append(step + " · 마감 시각 확인 필요")
            return
        close = local_time(pickup.date(), car.closes, state.tz)
        late = late or as_utc(done) > as_utc(close)
        step += f" · 영업 마감 {close:%H:%M}"
    if late:
        result.at_risk.append(car.id)
        step += " → 픽업 위험 재발"
        tomorrow = pickup.date() + timedelta(days=1)
        opening = "00:00" if always else getattr(car, "opens", None) or "00:00"
        candidate = local_time(tomorrow, max(opening, "09:00"), state.tz)
        feasible = always or as_utc(add_minutes(candidate, car.duration_min)) <= as_utc(local_time(tomorrow, car.closes, state.tz))
        if feasible and as_utc(candidate) >= as_utc(ready):
            result.new_times[car.id] = candidate
    else:
        step += " → 확정 픽업 유지"
    result.calc_steps.append(step)
    risks, steps = after_pickup(state, car, done)
    result.at_risk.extend(key for key in risks if key not in result.at_risk)
    result.calc_steps.extend(steps)


def _pickup(state: TripState, flight: Item, car: Item, depart: datetime, result: Impact, multiple: bool):
    leg = next((leg for leg in state.legs
                if leg["from"] == flight.id and leg["to"] == car.id), None)
    if not leg or leg.get("travel_min") is None:
        prefix = f"{car.id} 확정 픽업 · " if confirmed_pickup(car) else ""
        result.calc_steps.append(prefix + "렌터카 셔틀 소요 시간 확인 필요")
        return
    shuttle = leg["travel_min"]
    counter = add_minutes(depart, shuttle)
    suffix = f".{car.id}" if multiple else ""
    result.new_times[f"rental_counter{suffix}"] = counter
    if confirmed_pickup(car):
        if not getattr(car, "pickup_at", None) or getattr(car, "duration_min", None) is None:
            result.calc_steps.append(f"{car.id} 확정 픽업 시각·소요 시간 확인 필요")
            return
        _confirmed(state, car, counter, result, suffix)
        return
    day = parse_aware(car.pickup_at).astimezone(depart.tzinfo).date()
    always_open = getattr(car, "open_24h", False)
    start = counter
    if not always_open and car.opens:
        opening = local_time(day, car.opens, state.tz)
        start = max(counter, opening, key=as_utc)
    done = add_minutes(start, car.duration_min)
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


KOREA = {"ICN", "GMP", "CJU", "PUS", "TAE", "CJJ", "KWJ", "RSU", "USN", "KPO", "WJU", "MWX", "HIN", "KUV", "YNY"}


def from_abroad(flight: Item) -> bool:
    """입국심사가 있는 편인지. 출발 공항을 모르면 거의 국제선인 인천 도착만 그렇게 본다."""
    origin = getattr(flight, "departure_airport", None) or getattr(flight, "origin", None)
    if origin:
        return str(origin).strip().upper() not in KOREA
    return "ICN" in (getattr(flight, "arrival_airport", None), getattr(flight, "destination", None))


def exit_unknown(impact: Impact) -> bool:
    """공항에서 나오는 시간을 몰라 확실히 늦는 일정만 찾은 계산인지. 이동편을 고를 수 없다."""
    return BAGGAGE_UNKNOWN in impact.calc_steps[:1]


def assumed_late(impact: Impact) -> list[str]:
    """머무는 시간을 모르는 앞 일정에 60분 머문다고 봐야만 늦는 일정. 확정된 위험(at_risk)이 아니다.
    항공 지연에서는 그 앞 일정이 먼저 확실히 늦으므로 at_risk 없이 이것만 있을 수 없다.
    항공 지연은 unconfirmed에(공항에서 나오는 시간을 모르면 맨 앞은 그 항공편), 사람의 지각은 new_times의 assumed.*에 있다."""
    if "delay_arrival" in impact.new_times:
        return [key.removeprefix("assumed.") for key in impact.new_times if key.startswith("assumed.")]
    return impact.unconfirmed[1:] if exit_unknown(impact) else list(impact.unconfirmed)


def _calculate(state: TripState, flight: Item, arrival: datetime, bag: bool) -> Impact:
    baggage = flight.baggage_min_checked if bag else flight.baggage_min_none
    depart = add_minutes(arrival, baggage)
    guess = getattr(flight, "baggage_assumed", False)
    assumed = "(예상값)" if guess else ""
    label = "입국심사·수하물" if guess and from_abroad(flight) else "수하물"
    result = Impact(
        at_risk=[], new_times={flight.id: arrival, "airport_exit": depart},
        calc_steps=[f"{arrival:%H:%M} + {label} {baggage}분{assumed} = {depart:%H:%M} 공항 출발"],
    )
    taxi = next((a for a in state.alternatives if a["id"] == "ALT-TAXI" and a.get("flight_id") in (None, flight.id)), None)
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
            if as_utc(depart) > as_utc(at) and item.id not in result.at_risk:
                result.at_risk.append(item.id)
                result.calc_steps.append(f"{depart:%H:%M} 공항 출발 > {at:%H:%M} 약속 → 지각 확정")
            elif not getattr(item, "location", None):
                result.calc_steps.append(f"{at:%H:%M} 약속 장소 미정 → 이동 시간 확인 필요")
        elif item.type == "hotel" and taxi:
            hotel = add_minutes(depart, taxi["travel_min"])
            result.new_times["taxi_hotel_arrival"] = hotel
            deadline = parse_aware(item.checkin_until).astimezone(arrival.tzinfo)
            basis = f"({taxi['basis']})" if taxi.get("basis") else ""
            late = as_utc(hotel) > as_utc(deadline)
            if late:
                result.at_risk.append(item.id)
            result.calc_steps.append(
                f"{depart:%H:%M} + 택시 {taxi['travel_min']}분{basis} = {hotel:%H:%M} 숙소 도착 "
                f"{'>' if late else '≤'} {deadline:%H:%M} 체크인 마감"
            )
    # 위 계산은 일정마다 공항 출발 시각과만 비교한다. 렌터카 인수나 앞 약속을 거치며 쌓이는 지연은 이어서 본다.
    from reroute.tools import knock_on  # 순환 참조 방지: knock_on → schedule → calc

    items = {i.id: i for i in state.items}
    for problem in knock_on.after_arrival(state, flight, arrival, bag):
        # 렌터카는 위에서 셔틀·영업 마감·업체 확정 시각으로 이미 봤다
        if problem.item_id not in result.at_risk and items[problem.item_id].type != "rental":
            # 앞 일정에 60분 머문다고 봐야 늦는 일정 때문에 이동편을 권하지 않는다
            (result.at_risk if problem.sure else result.unconfirmed).append(problem.item_id)
            result.calc_steps.append(problem.text)
    return result


def baggage_unknown(state: TripState, flight: Item) -> bool:
    """공항에서 짐을 찾고 나오는 시간을 모르는 편인지. 모르면 이동편을 고를 수 없다."""
    checked = state.traveler.get("checked_bag")
    return ((checked is not False and getattr(flight, "baggage_min_checked", None) is None)
            or (checked is not True and getattr(flight, "baggage_min_none", None) is None))


def _without_baggage_time(state: TripState, flight: Item, arrival: datetime) -> Impact:
    """개인 예약 메일에는 공항에서 짐을 찾고 나오는 시간이 없다. 0분으로 봐도 늦는 일정만 위험으로 정하고, 나머지는 '확인 필요'로 둔다."""
    from reroute.tools import knock_on  # 순환 참조 방지: knock_on → schedule → calc

    result = Impact(at_risk=[], unconfirmed=[flight.id], new_times={flight.id: arrival}, calc_steps=[BAGGAGE_UNKNOWN])
    items = {i.id: i for i in state.items}
    bare = flight.model_copy(update={"baggage_min_checked": 0, "baggage_min_none": 0})
    trial = state.model_copy(update={"items": [bare if i.id == flight.id else i for i in state.items]})
    for problem in knock_on.after_arrival(trial, bare, arrival, False):
        car = items[problem.item_id]
        # 영업 중이면 늦게 가도 받을 수 있다. 마감을 모르거나 업체가 시각을 확정했으면 문의해야 한다
        if (car.type == "rental" and not confirmed_pickup(car) and not problem.shut
                and (getattr(car, "open_24h", False) or getattr(car, "closes", None))):
            continue
        # 앞 일정에 60분 머문다고 봐야 늦는 일정은 확정된 위험이 아니다. 계산 줄에만 남기고 '확인 필요'로 둔다
        (result.at_risk if problem.sure else result.unconfirmed).append(problem.item_id)
        result.calc_steps.append(problem.text)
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
    # 개인 예약에는 공항에서 짐을 찾거나 나오는 시간이 없을 수 있다.
    if baggage_unknown(state, flight):
        return _without_baggage_time(state, flight, arrival)
    if len(flights) > 1 and flight.id not in state.plan and not any(
        leg["from"] == flight.id for leg in state.legs
    ):
        return Impact(at_risk=[], calc_steps=["이 편에 연결된 후속 일정 없음"])
    bag = state.traveler.get("checked_bag")
    if bag is not None:
        return _calculate(state, flight, arrival, bag)

    yes = _calculate(state, flight, arrival, True)
    no = _calculate(state, flight, arrival, False)
    common = [key for key in yes.at_risk if key in no.at_risk]
    return Impact(
        at_risk=common,
        unconfirmed=[key for key in yes.at_risk + yes.unconfirmed if key in no.at_risk + no.unconfirmed and key not in common],
        calc_steps=["위탁 수하물 확인 필요", "있음", *yes.calc_steps, "없음", *no.calc_steps],
        new_times={flight.id: arrival, **{
            f"{label}.{key}": value
            for label, result in (("if_bag", yes), ("if_no_bag", no))
            for key, value in result.new_times.items() if key != flight.id
        }},
    )


FLIGHT_NEXT = "다음 일정이 항공편이에요. 항공편은 탑승 시각 기준이라 항공사에 확인해 주세요."
UNKNOWN_TRAVEL = "이동 시간을 몰라 확인 필요"  # 이 구간 뒤로는 '괜찮다'고 하지 않는다(#164와 같은 규칙)


def _start(item: Item) -> str | None:
    """일정의 기준 시각. 항공편은 출발(없으면 도착), 숙소는 체크인 마감."""
    if item.type == "flight":
        return getattr(item, "depart", None) or getattr(item, "arrive", None)
    return getattr(item, "pickup_at", None) or getattr(item, "at", None) or getattr(item, "checkin_until", None)


def person_delay(state: TripState, now: datetime, minutes: int, *, arrival: datetime | None = None,
                 first_id: str | None = None) -> Impact:
    """사람이 늦는 경우(#167): 지금 이후 첫 일정부터 minutes만큼 늦게 도착한다고 보고 이어지는 일정을 계산한다.

    다음 일정 도착 = 앞 일정이 끝난 시각(+알려진 이동 시간). 일정 사이 여유가 있으면 지연이 거기서 흡수된다.
    이동 시간을 모르는 구간 뒤로는 이동 시간 0분으로도 늦을 때만 위험이고, 아니면 '확인 필요'로 남긴다(0분은 가장 낙관적인 가정).
    머무는 시간을 모르는 일정은 60분으로 보되, 바로 떠나면 안 늦는 일정은 위험이 아니라 '확인 필요'다(knock_on과 같은 규칙).
    arrival·first_id: 다시 계산할 때 신고 당시의 도착 시각과 첫 일정. 그 첫 일정보다 앞에 새로 넣은 일정은 신고가 말한 지각이 아니다.
    """
    from reroute.tools import schedule  # 순환 참조 방지: schedule → calc

    zone = ZoneInfo(state.tz)
    items = {i.id: i for i in state.items if i.status != "cancelled"}
    plan = [items[i] for i in state.plan if i in items]
    # 예약 메일로 만든 여행과 메일로 더한 일정은 plan에 없다. 빼면 놓친 일정을 두고 '괜찮다'고 하게 된다
    plan.extend(i for i in items.values() if i.id not in state.plan
                and (getattr(i, "added_by", None) == "chat" or i.id.startswith(("BOOK-", "MAIL-"))))
    upcoming = sorted(
        (i for i in plan if (start := _start(i)) and as_utc(parse_aware(start)) >= as_utc(now)),
        key=lambda i: as_utc(parse_aware(_start(i))),
    )
    if arrival is not None and first_id:
        said = as_utc(add_minutes(arrival, -minutes))
        upcoming = [i for i in upcoming if i.id == first_id or as_utc(parse_aware(_start(i))) >= said]
    result = Impact(at_risk=[], calc_steps=[])
    if not upcoming:
        result.calc_steps.append("지금 이후 남은 일정 없음")
        return result
    if upcoming[0].type == "flight":
        result.calc_steps.append(FLIGHT_NEXT)
        return result
    first = upcoming[0]
    # 숙소는 정해진 도착 시각이 없어 '지금 + 지연'으로 본다
    base = now.astimezone(zone) if first.type == "hotel" else parse_aware(_start(first)).astimezone(zone)
    ready = arrival.astimezone(zone) if arrival is not None else add_minutes(base, minutes)
    result.new_times["delay_arrival"] = ready
    if arrival is None:
        result.calc_steps.append(f"{first.display_name} {base:%H:%M} + 지연 {minutes}분 = {ready:%H:%M} 도착")
    else:
        result.calc_steps.append(f"신고한 도착 예정 시각 {ready:%H:%M} 기준으로 다시 계산했어요.")
    prev, unknown = None, False
    low = ready  # 머무는 시간을 모르는 일정에서 바로 떠났을 때

    def judge(item: Item, late: bool, surely: bool) -> str:
        if late and surely:
            result.at_risk.append(item.id)
        elif late:
            result.new_times[f"assumed.{item.id}"] = ready
            if item.id not in result.unconfirmed:
                result.unconfirmed.append(item.id)
            return f" → 앞 일정에 {schedule.DEFAULT_MIN}분 머문다고 볼 때만 늦음"
        return ""

    for item in upcoming:
        if item.type == "flight":  # 그 뒤 항공편은 탑승 시각이 따로라 여기서 멈춘다
            result.calc_steps.append(FLIGHT_NEXT)
            break
        start_at = parse_aware(_start(item)).astimezone(zone)
        if prev is not None and start_at.date() > ready.date() and prev.type == "hotel":
            break  # 그날 숙소에 들어가면 다음 날 일정에는 이어지지 않는다
        if prev is not None:
            leg = next((g for g in state.legs if g["from"] == prev.id and g["to"] == item.id), None)
            travel = (leg or {}).get("travel_min")
            if travel is not None:
                ready, low = add_minutes(ready, travel), add_minutes(low, travel)
            else:
                unknown = True
        if unknown:
            result.unconfirmed.append(item.id)
        maybe = f" → {UNKNOWN_TRAVEL}" if unknown else ""
        name = item.display_name
        result.new_times[f"arrive.{item.id}"] = ready  # 그 일정에 도착하는 시각(해결 후보가 이보다 이르면 안 된다, #178)
        if item.type == "rental":
            pickup = parse_aware(item.pickup_at).astimezone(zone)
            start, start_low = (max(at, pickup, key=as_utc) for at in (ready, low))
            # 개인 예약 메일에는 인수 소요 시간과 영업 마감이 없을 수 있다
            minutes_in, closes = getattr(item, "duration_min", None), getattr(item, "closes", None)
            done, done_low = (add_minutes(at, minutes_in or 0) for at in (start, start_low))
            step = f"{name} {start:%H:%M} + 인수 {minutes_in}분 = {done:%H:%M}" if minutes_in else f"{name} {start:%H:%M} 인수 시작"
            missed = as_utc(ready) > as_utc(pickup)
            if closes and as_utc(done) > as_utc(shut := local_time(start.date(), closes, state.tz)):
                guess = judge(item, True, as_utc(done_low) > as_utc(shut) or bool(confirmed_pickup(item) and as_utc(low) > as_utc(pickup)))
                step += f" > {closes} 마감" + (guess or " → 당일 픽업 위험") + maybe
            elif closes and not (missed and confirmed_pickup(item)):
                step += f" ≤ {closes} 마감" + (maybe or " → 픽업 가능")
            elif missed:  # 마감을 모르거나 업체가 확정한 시각을 넘기면 괜찮다고 하지 않는다
                guess = judge(item, True, as_utc(low) > as_utc(pickup))
                step += f" > {pickup:%H:%M} 픽업 예약" + (guess or " → 업체 확인 필요") + maybe
            result.new_times[f"pickup_done.{item.id}"] = done
            result.calc_steps.append(step)
            ready, low = done, done_low
        elif item.type in ("appointment", "ticket"):
            if not unknown:
                result.new_times[f"arrival.{item.id}"] = ready
            at = parse_aware(item.at).astimezone(zone)
            late = as_utc(ready) > as_utc(at)
            guess = judge(item, late, as_utc(low) > as_utc(at))
            result.calc_steps.append(f"{name} {ready:%H:%M} 도착 {'>' if late else '≤'} {at:%H:%M} {'입장' if item.type == 'ticket' else '약속'}" + (guess or (" → 지각" if late else "")) + maybe)
            stay = getattr(item, "duration_min", None) or schedule.DEFAULT_MIN
            ready = add_minutes(max(ready, at, key=as_utc), stay)
            low = add_minutes(max(low, at, key=as_utc), 0 if schedule.assumed_stay(item) else stay)
        elif item.type == "hotel":
            if not unknown:
                result.new_times[f"arrival.{item.id}"] = ready
            deadline = parse_aware(item.checkin_until).astimezone(zone)
            late = as_utc(ready) > as_utc(deadline)
            guess = judge(item, late, as_utc(low) > as_utc(deadline))
            result.calc_steps.append(f"{name} {ready:%H:%M} 도착 {'>' if late else '≤'} {deadline:%H:%M} 체크인 마감" + guess + maybe)
        prev = item
    return result
