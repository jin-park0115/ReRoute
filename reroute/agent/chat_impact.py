"""일정을 변경하지 않고 여행 중 시간 변동의 영향을 계산한다."""

import re
from dataclasses import dataclass
from datetime import datetime

from ..tools import calc, schedule
from ..tools.timeutil import add_minutes, as_utc, local_time, parse_aware
from ..types import Impact, Item, TripState


@dataclass(frozen=True)
class RentalStatus:
    text: str
    on_time: bool = False  # 모든 수하물 조건에서 예약 시각과 영업 마감을 모두 지킬 때만 참


def rental_status(state: TripState, car: Item, news: dict) -> RentalStatus | None:
    """도착 변경과 연결된 예약만, 현재 수하물 설정으로 카운터 도착과 인수 완료를 구분한다."""
    flight = next((i for i in state.items if i.type == "flight" and i.id == news.get("flight_id")
                   and i.status != "cancelled" and getattr(i, "flight", None) == news["flight"]), None)
    if (not flight or getattr(car, "vendor_status", "not_requested") != "not_requested"
            or not getattr(car, "pickup_at", None)):
        return None
    origins = [leg["from"] for leg in state.legs if leg["to"] == car.id]
    if origins and flight.id not in origins:
        return None
    pickup = schedule._local(car.pickup_at, state)
    name = f"{car.display_name}의 예약 시각은 {pickup:%H:%M}이에요."
    bag = state.traveler.get("checked_bag")
    # 수하물·셔틀 시간이 없어도 항공편 도착 자체가 예약보다 늦으면 지각은 확실하다.
    fallback = name
    if as_utc(parse_aware(news["after"])) > as_utc(pickup):
        fallback += " 공항 도착만으로도 예약 시각보다 늦어요."
    bags = (False, True) if bag is None else (bag,)
    if len(origins) != 1 or any(getattr(flight, "baggage_min_checked" if b else "baggage_min_none", None) is None
                                for b in bags) or getattr(car, "duration_min", None) is None:
        return RentalStatus(f"{fallback} 수하물과 이동 시간을 확인해야 픽업 가능 시각을 알 수 있어요.")
    impact = calc.impact_for_flight(state, flight, news["after"])
    suffix = f".{car.id}" if sum(i.type == "rental" for i in state.items) > 1 else ""
    # 수하물이 미정이면 계산 도구가 돌려준 두 경우를 예약과 마감 각각에 대조한다.
    prefixes = ("if_no_bag.", "if_bag.") if bag is None else ("",)
    times = impact.new_times
    if any(prefix + key + suffix not in times for prefix in prefixes for key in ("rental_counter", "pickup_done")):
        return RentalStatus(f"{fallback} 셔틀과 인수 소요 시간을 확인해야 픽업 가능 시각을 알 수 있어요.")
    counters = sorted((times[k + "rental_counter" + suffix] for k in prefixes), key=as_utc)
    done = sorted((times[k + "pickup_done" + suffix] for k in prefixes), key=as_utc)
    fmt = "%H:%M" if all(t.date() == pickup.date() for t in counters + done) else "%m/%d %H:%M"

    def span(values):
        return " ~ ".join(dict.fromkeys(t.strftime(fmt) for t in values))

    meets_booking = as_utc(counters[-1]) <= as_utc(pickup)
    if as_utc(counters[0]) > as_utc(pickup):
        timing = "예약 시각보다 늦어요."
    elif meets_booking:
        timing = "예약 시각에 맞출 수 있어요."
    else:
        timing = "예약 시각에 맞출 수 있을지는 위탁 수하물 여부를 확인해야 해요."
    result = f"{name} 카운터 도착 예상은 {span(counters)}예요. {timing} 인수 완료 예상은 {span(done)}예요."
    if getattr(car, "open_24h", False):
        return RentalStatus(result + " 24시간 영업하는 지점이에요.", on_time=meets_booking)
    if not getattr(car, "closes", None):
        return RentalStatus(result + " 영업 마감 시각은 업체에 확인해 주세요.")
    close = as_utc(local_time(pickup.date(), car.closes, state.tz))
    if as_utc(done[0]) > close:
        return RentalStatus(result + f" {car.closes} 마감을 넘겨 당일 인수가 어려워요.")
    if as_utc(done[-1]) > close:
        return RentalStatus(result + f" 영업 마감({car.closes})까지 인수할 수 있을지는 위탁 수하물 여부를 확인해야 해요.")
    return RentalStatus(result + f" 영업 마감({car.closes})까지 인수할 수 있을 것으로 보여요.", on_time=meets_booking)


def hotel_slack(state: TripState, item_id: str, shift: int) -> str:
    item = next((i for i in state.items if i.id == item_id and i.type == "appointment"), None)
    if not item or item.status == "cancelled":
        return ""
    start, end = schedule._span(item, state)
    end = add_minutes(end, shift)
    hotels = schedule._next_hotels(state, item, start)
    if len(hotels) != 1:
        return " 다음 숙소의 체크인 마감을 확인해야 해요."
    hotel = hotels[0]
    deadline = schedule._local(hotel.checkin_until, state)
    travel = next((leg.get("travel_min") for leg in state.legs
                   if leg.get("from") == item.id and leg.get("to") == hotel.id), None)
    remaining = schedule._mins(deadline, add_minutes(end, travel or 0))
    timing = f" 약속 종료 {end:%H:%M}, 체크인 마감 {deadline:%H:%M} 기준으로 "
    basis = "이동 시간 제외" if travel is None else f"이동 {travel}분 포함"
    gap = f"{remaining}분 남아요." if remaining >= 0 else f"{-remaining}분 초과해요."
    caveat = " 이동 시간을 몰라 제때 도착할지는 확답하기 어려워요." if travel is None and remaining >= 0 else ""
    return timing + basis + " " + gap + caveat


def _rental_route(state: TripState):
    flights = schedule._plan_flights(state)
    cars = [i for i in state.items if i.type == "rental" and i.status != "cancelled"]
    if len(flights) != 1 or len(cars) != 1:
        return "어느 항공편과 렌터카 예약을 기준으로 계산할까요?"
    flight, car = flights[0], cars[0]
    if not getattr(car, "pickup_at", None) or getattr(car, "duration_min", None) is None:
        return "렌터카 예약 시각과 인수 소요 시간을 먼저 확인해 주세요."
    return flight, car


def baggage_pickup(text: str, state: TripState, now: datetime | None = None) -> str | int | None:
    """전체·추가가 불명확하면 되물을 분 수를 반환한다."""
    t = re.sub(r"\s+", "", text)
    shuttle = re.fullmatch(r"(?:렌[터트]카)?셔틀이?(\d{1,3})분더걸리면(?:렌[터트]카)?(?:인수|픽업)?(?:가능해|괜찮아)?[?？]?", t)
    if shuttle and re.search(r"렌[터트]카", t):
        return shuttle_pickup(state, int(shuttle[1]))
    if not (re.search(r"짐|수하물|캐리어", t) and re.search(r"렌[터트]카|렌탈카", t)
            and re.search(r"걸리면|늦게나오면|기다리면|더늦으면|지연되면", t)):
        return None
    if re.search(r"취소|하지마|하지말|안걸리|지않", t):
        return "예약은 변경하지 않았어요. 인수 가능 여부만 확인하려면 짐을 찾는 데 걸릴 총 시간을 알려 주세요."
    t = re.sub(r"\d+분(?:말고|이아니라|아니라)(?=총\d+분)", "", t)
    elapsed = re.search(r"(\d{1,4})분(?:째)?(?:을|이나)?(?:기다렸|기다리는데|기다리는중|기다리고있|지났)", t)
    times = list(re.finditer(r"(\d+)분", t))
    if (len(times) != (2 if elapsed else 1) or (elapsed and elapsed.start() != times[0].start())
            or re.search(r"\d시간|말고|아니라|[0-9]시|[-.]\d+분", t)):
        return "짐을 찾는 데 총 몇 분이 걸릴까요? 추가로 기다리는 시간이라면 ‘20분 더’처럼 알려 주세요."
    wait = times[-1]
    if len(wait[1]) > 4 or int(wait[1]) > 1440:
        return "수하물 대기 시간을 분 단위로 다시 확인해 주세요."
    minutes = int(wait[1])
    extra = t[wait.end():].startswith(("더", "추가", "늦게")) or t[:wait.start()].endswith(("추가로", "더"))
    remaining = bool(re.search(r"지금부터|앞으로|이제부터", t))
    total = "총" in t or "전체" in t
    if (total and (extra or remaining or elapsed)) or (elapsed and not (extra or remaining)):
        return "이미 기다린 시간을 포함해서 짐을 찾는 데 총 몇 분이 걸릴까요?"
    if not (extra or remaining or total):
        return minutes
    route = _rental_route(state)
    if isinstance(route, str):
        return route
    flight, car = route
    arrival = schedule._local(schedule._latest_after(state, flight), state)
    if remaining or elapsed:
        current = schedule._local(now, state) if now else None
        if current and 0 <= schedule._mins(current, arrival) < 1440:
            detail = f"현재 {current:%H:%M}부터 추가 {minutes}분"
            depart = add_minutes(current, minutes)
        elif elapsed and int(elapsed[1]) + minutes <= 1440:
            detail = f"도착 직후부터 {elapsed[1]}분 대기한 것으로 가정하고 추가 {minutes}분"
            depart = add_minutes(arrival, int(elapsed[1]) + minutes)
        else:
            return "현재 시각과 항공편 도착 시각이 맞지 않아요. 실제 공항 도착 시각을 확인해 주세요."
    elif extra:
        if state.traveler.get("checked_bag") is not True or getattr(flight, "baggage_min_checked", None) is None:
            return "위탁 수하물의 기존 대기 시간을 확인할 수 없어요. 짐을 찾는 데 걸릴 총 시간을 알려 주세요."
        base = flight.baggage_min_checked
        detail = f"기존 {base}분 + 추가 {minutes}분"
        depart = add_minutes(arrival, base + minutes)
    else:
        detail = f"총 {minutes}분"
        depart = add_minutes(arrival, minutes)
    impact = Impact(at_risk=[], calc_steps=[], new_times={})
    calc._pickup(state, flight, car, depart, impact, multiple=False)
    return (f"공항 도착 {arrival:%H:%M}, 수하물 {detail} 기준 공항 출발 예상 {depart:%m/%d %H:%M}이에요. "
            + " ".join(impact.calc_steps))


def shuttle_pickup(state: TripState, extra: int) -> str:
    """셔틀 지연은 원래 수하물 예상으로 되돌리고 이동 구간만 변경한다."""
    route = _rental_route(state)
    if isinstance(route, str):
        return route
    flight, car = route
    legs = [leg for leg in state.legs if leg["from"] == flight.id and leg["to"] == car.id]
    if len(legs) != 1 or legs[0].get("travel_min") is None:
        return "기존 셔틀 소요 시간을 먼저 확인해 주세요."
    if state.traveler.get("checked_bag") is None:
        return "공항 출발 예상 시각을 계산하려면 위탁 수하물 여부를 확인해 주세요."
    baseline = calc.impact_for_flight(state, flight, schedule._latest_after(state, flight))
    depart = baseline.new_times.get("airport_exit")
    if not depart:
        return "공항 출발 예상 시각을 확인할 수 없어요."
    leg = legs[0]
    adjusted = state.model_copy(deep=True)
    adjusted.legs[state.legs.index(leg)]["travel_min"] += extra
    result = Impact(at_risk=[], calc_steps=[], new_times={})
    calc._pickup(adjusted, flight, car, depart, result, multiple=False)
    return f"기존 셔틀 {leg['travel_min']}분에 {extra}분을 더하면 " + " ".join(result.calc_steps)
