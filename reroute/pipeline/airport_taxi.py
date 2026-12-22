"""사용자가 확인한 공항 편도만 조회한다. 예제 교통편과 견적을 섞지 않는다."""

import os
from datetime import datetime, timedelta
from typing import Literal
from uuid import uuid4

from pydantic import AwareDatetime, BaseModel, Field

from reroute import external, gmail_api
from reroute.pipeline import routes
from reroute.tools import calc, schedule
from reroute.tools.alternatives import find_alternatives
from reroute.tools.timeutil import add_minutes, as_utc
from reroute.types import Item, TripState

# 내 일정 지도와 같은 공항 지점이다. 지역 중심이나 예약 예제의 location으로 대체하지 않는다.
# shortcut: 인천은 1터미널 앞이다(공항 중심점은 도로가 없어 조회 실패). 도착 터미널을 알게 되면 나눈다
AIRPORTS = {"CJU": (33.5104, 126.4914), "GMP": (37.5583, 126.7906), "ICN": (37.4478, 126.4515)}
VALID_FOR = timedelta(minutes=5)


def available(s: dict) -> bool:
    """실제 개인 여행만 허용한다. 예약 수집 경로와 메일 연결 상태는 무관하다."""
    return (s.get("scenario_id") == "custom" and s.get("clock") != "demo" and not s.get("finished_at")
            and (bool(s.get("instance_id")) or not external.public()))


def arrival_code(item: Item) -> str | None:
    """항공편의 도착 공항만 사용한다. 예제에서 복사될 수 있는 location은 제외한다."""
    if item.type != "flight":
        return None
    codes = {str(value).strip().upper() for key in ("arrival_airport", "destination")
             if (value := getattr(item, key, None))}
    if len(codes) == 1:
        code = codes.pop()
        if code in AIRPORTS:
            return code
    return None


def airports(s: dict) -> dict[str, str]:
    """빠른 질문과 채팅 선택지에 동일한 운항편을 사용한다."""
    cancelled = s.get("cancelled_arrivals", set())
    return {item.id: code for item in s["state"].items
            if item.status != "cancelled" and item.id not in cancelled and (code := arrival_code(item))
            and getattr(item, "flight", None) and getattr(item, "arrive", None)}


class Point(BaseModel, extra="forbid"):
    latitude: float = Field(strict=True, ge=33, le=39)
    longitude: float = Field(strict=True, ge=124, le=132)


class Route(BaseModel, extra="forbid"):
    trip_id: str
    flight_id: str
    destination_id: str
    airport: str
    destination: Point
    confirmed: Literal[True]


class Receipt(BaseModel, extra="forbid"):
    """여행에 남기는 승인 시점의 예상치. 주소·좌표·인증 정보·응답 본문은 보관하지 않는다."""

    source: Literal["kakao_mobility"] = "kakao_mobility"
    airport: Literal["CJU", "GMP", "ICN"]
    flight_id: str
    # 이전에 저장한 견적도 복원하되, 항공편을 대조할 수 없으면 재조회를 안내한다.
    flight_number: str | None = None
    flight_arrival: AwareDatetime | None = None
    traffic_basis: Literal["current", "forecast"] = "current"
    destination_id: str
    destination_revision: int
    checked_at: AwareDatetime
    depart: AwareDatetime
    arrive: AwareDatetime
    minutes: int
    taxi: int
    toll: int
    cost: int


class PlaceReceipt(BaseModel, extra="forbid"):
    """직접 입력한 장소와 검색 결과, 좌표는 여행 기록에 남기지 않는다."""
    origin_id: str | None
    destination_id: str | None
    origin_revision: int | None
    destination_revision: int | None
    checked_at: AwareDatetime
    depart: AwareDatetime
    arrive: AwareDatetime
    traffic_basis: Literal["current"] = "current"
    minutes: int
    taxi: int
    toll: int
    cost: int


class Unavailable(ValueError):
    pass


class TaxiArrival(BaseModel, extra="forbid"):
    """승인한 편의 운항 정보만 보존한다. 메일 원문과 알림 이력은 저장하지 않는다."""

    flight_id: str
    scheduled: AwareDatetime
    latest: AwareDatetime
    cancelled: bool
    observed_at: AwareDatetime | None = None


def capture_arrival(session: dict) -> TaxiArrival | None:
    receipt = session.get("airport_taxi")
    if not receipt:
        return None
    state = session["state"]
    flight = next((i for i in state.items if i.type == "flight" and i.id == receipt.flight_id), None)
    if (not flight or not getattr(flight, "arrive", None) or not receipt.flight_number
            or receipt.flight_number != getattr(flight, "flight", None)
            or receipt.airport != arrival_code(flight)):
        return None
    cancelled = flight.id in session.get("cancelled_arrivals", set()) or flight.status == "cancelled"
    saved = session.get("taxi_arrival")
    notice = schedule._latest_arrival_notice(state, flight)
    observed = notice.get("occurred_at") if notice else None
    if saved and saved.flight_id == flight.id and as_utc(flight.arrive) == as_utc(saved.scheduled):
        # 재진입 때 과거 메일만 다시 읽혀도 저장한 최신 시각을 되돌리지 않는다.
        if not notice or (observed and saved.observed_at and as_utc(observed) < as_utc(saved.observed_at)):
            return saved.model_copy(update={"cancelled": cancelled})
    elif (not saved and not notice and not cancelled and receipt.flight_arrival
          and as_utc(receipt.flight_arrival) != as_utc(flight.arrive)):
        # 이전 형식에는 지연 근거가 없다. 원래 예약 시각만으로 새 정정이 왔다고 단정하지 않는다.
        return None
    return TaxiArrival(flight_id=flight.id, scheduled=flight.arrive, cancelled=cancelled,
                       latest=notice["key"]["after"] if notice else flight.arrive, observed_at=observed)


def saved_notice(session: dict, receipt: Receipt) -> str | None:
    """승인 기록은 보존하고 현재 항공편에 맞는지 외부 호출 없이 확인한다."""
    arrival = capture_arrival(session)
    if arrival and arrival.cancelled:
        return "결항 안내가 있어요. 새 항공편을 확인한 뒤 택시 견적을 다시 조회해 주세요."
    if not arrival or not receipt.flight_arrival:
        return "승인 당시의 항공편을 확인할 수 없어요. 항공편을 확인한 뒤 택시 견적을 다시 조회해 주세요."
    if as_utc(arrival.latest) != as_utc(receipt.flight_arrival):
        return "항공편 도착 시각이 바뀌었어요. 택시 견적을 다시 조회해 주세요."
    return None


def _context(state: TripState, route: Route, now: datetime, restored: TaxiArrival | None):
    active = {i.id: i for i in state.items if i.status != "cancelled"}
    flight = active.get(route.flight_id)
    target = active.get(route.destination_id)
    if state.trip_id != route.trip_id or not flight or arrival_code(flight) != route.airport:
        raise Unavailable("항공편의 도착 공항을 확인해 주세요.")
    if not target or target.type not in ("hotel", "appointment"):
        raise Unavailable("도착할 숙소나 약속 장소를 확인해 주세요.")
    if getattr(target, "place_coords", None) and target.place_coords != route.destination.model_dump():
        raise Unavailable("일정의 장소가 바뀌었어요. 목적지를 다시 확인해 주세요.")
    if target.type == "hotel" and not getattr(target, "checkin_until", None):
        raise Unavailable("숙소 체크인 마감을 확인해 주세요.")
    if target.type == "appointment" and not getattr(target, "at", None):
        raise Unavailable("약속 시각을 확인해 주세요.")
    if not getattr(flight, "arrive", None) or not getattr(flight, "flight", None):
        raise Unavailable("항공편과 도착 시각을 확인해 주세요.")
    if not isinstance(state.traveler.get("checked_bag"), bool):
        raise Unavailable("공항 출발 시각을 계산하려면 위탁 수하물 여부를 확인해 주세요.")
    field = "baggage_min_checked" if state.traveler["checked_bag"] else "baggage_min_none"
    if type(getattr(flight, field, None)) is not int or getattr(flight, field) < 0:
        raise Unavailable("공항 수하물 수취 시간을 확인해 주세요.")
    # 다른 숙소와 예제 택시로 계산한 도착 시각을 가져오지 않는다.
    segment = state.model_copy(update={
        "alternatives": [],
        "items": [i for i in active.values() if i.type in ("flight", "appointment") or i.id == target.id],
    })
    arrival = restored.latest if restored and restored.flight_id == flight.id else schedule._latest_after(state, flight)
    impact = calc.impact_for_flight(segment, flight, arrival)
    depart = impact.new_times.get("airport_exit")
    if not depart or as_utc(depart) < as_utc(now):
        raise Unavailable("공항 출발 예정 시각을 다시 확인해 주세요.")
    return flight, target, segment, impact


def fare_between(origin: Point, destination: Point, forecast: datetime | None = None) -> tuple[int, int, int]:
    if not os.getenv("REROUTE_KAKAO_REST_KEY", "").strip():
        raise Unavailable("경로 조회가 설정되지 않아 택시 시간과 요금 확인이 필요해요.")
    if external.limited():
        raise Unavailable("오늘의 경로 조회 한도에 도달했어요. 요금을 다시 확인해 주세요.")
    summary = routes.taxi_summary(origin.model_dump(), destination.model_dump(), forecast=forecast)
    try:
        seconds, taxi, toll = summary["duration"], summary["fare"]["taxi"], summary["fare"]["toll"]
    except (KeyError, TypeError):
        raise Unavailable("경로 조회에 실패했어요. 이동 시간과 요금을 다시 확인해 주세요.") from None
    if (any(type(v) is not int for v in (seconds, taxi, toll))
            or not 0 < seconds <= 86400 or taxi <= 0 or toll < 0):
        raise Unavailable("편도 시간·택시비·통행료를 모두 확인해야 해요.")
    return (seconds + 59) // 60, taxi, toll


def _terms(state: TripState, route: Route):
    """일정이나 개인 조건이 바뀌면 도착 시각이 같더라도 다시 확인한다."""
    return (
        state.trip_id, state.tz, list(state.plan),
        {k: state.traveler.get(k) for k in ("checked_bag", "max_extra_cost", "max_transfers", "buffer_min",
                                          "priority", "preferred_transport", "heavy_luggage")},
        [(leg["from"], leg["to"], leg.get("travel_min")) for leg in state.legs],
        [i.model_dump(include={"id", "revision", "status", "at", "duration_min", "checkin_until",
                               "arrive", "arrival_airport", "flight"}) for i in state.items],
        route,
    )


def _onward(state: TripState, meeting: Item) -> tuple[bool, str]:
    """약속 직행 뒤 숙소로 가는 명시된 구간만 체크인과 비교한다."""
    hotels = [i for i in state.items if i.type == "hotel" and i.status != "cancelled"]
    if not hotels:
        return True, "약속 장소까지의 편도예요."
    for hotel in hotels:
        leg = next((leg for leg in state.legs if leg["from"] == meeting.id and leg["to"] == hotel.id), None)
        follows = (meeting.id in state.plan and hotel.id in state.plan
                   and state.plan.index(meeting.id) < state.plan.index(hotel.id))
        if not leg and not follows:
            continue
        duration, travel = getattr(meeting, "duration_min", None), (leg or {}).get("travel_min")
        if not getattr(hotel, "checkin_until", None) or any(type(v) is not int or v < 0 for v in (duration, travel)):
            return False, "약속 이후 숙소까지의 이동 시간과 체크인 마감 확인이 필요해요."
        reach = add_minutes(as_utc(meeting.at), duration + travel)
        if reach > as_utc(hotel.checkin_until):
            return False, "약속 후 숙소 체크인 마감을 넘겨요."
    return True, "약속 장소까지의 편도예요. 이후 숙소 이동 비용은 별도 확인이 필요해요."


def quote(state: TripState, route: Route, now: datetime, restored: TaxiArrival | None = None) -> dict:
    flight, target, segment, impact = _context(state, route, now, restored)
    depart = impact.new_times["airport_exit"]
    forecast = depart if routes.future(depart) else None
    lat, lon = AIRPORTS[route.airport]
    minutes, taxi, toll = fare_between(Point(latitude=lat, longitude=lon), route.destination, forecast)
    segment.alternatives = [{"id": "ALT-TAXI", "mode": "taxi", "travel_min": minutes,
                             "cost": taxi + toll, "transfers": 0}]
    direct = target.type == "appointment"
    # 편도 견적 하나만 조회했으므로 '최저 비용'이나 '가장 빠른 이동'으로 표시하지 않는다.
    choice, = find_alternatives(segment, impact, {}, direct_meeting=target if direct else None, recommend=False)
    receipt = Receipt(
        airport=route.airport, flight_id=route.flight_id, destination_id=target.id,
        flight_number=flight.flight, flight_arrival=impact.new_times[flight.id],
        traffic_basis="forecast" if forecast else "current",
        destination_revision=target.revision, checked_at=now,
        depart=depart, arrive=choice.arrive, minutes=minutes,
        taxi=taxi, toll=toll, cost=choice.cost,
    )
    onward, note = _onward(state, target) if direct else (True, "")
    return {"estimate": receipt.model_dump(mode="json"), "passed": choice.passed and onward,
            "reason": choice.reason if onward or not choice.passed else "약속 이후 체크인 조건 미충족", "note": note}


def _location(state: TripState, route: Route):
    """같은 일정 ID로 장소를 바꿔도 이전에 직접 입력한 좌표를 다시 보내지 않는다."""
    item = next((i for i in state.items if i.id == route.destination_id), None)
    if item:
        return item.model_dump(include={"name", "location", "place_coords"})


def review(s: dict, now: datetime, *, route: Route | None = None, ref: str | None = None) -> dict:
    """승인 버튼은 서버가 기억한 최신 견적 하나에만 유효하다."""
    state = s["state"]
    previous = s.get("pending_taxi")
    if ref is not None:
        if not previous or ref != previous["id"]:
            return {"status": "hold", "message": "이미 처리했거나 만료된 견적이에요. 다시 조회해 주세요."}
        route = previous["route"]
    s.pop("pending_taxi", None)
    if not route or route.flight_id in s.get("cancelled_arrivals", set()):
        return {"status": "hold", "message": "결항 안내가 있어 항공편을 다시 확인해 주세요."}
    location = _location(state, route)
    if ref is not None and previous["location"] != location:
        return {"status": "hold", "message": "일정의 장소가 바뀌었어요. 목적지를 다시 확인해 주세요."}
    try:
        current = quote(state, route, now, capture_arrival(s))
    except Unavailable as error:
        return {"status": "hold", "message": str(error)}
    if s.get("gmail_booking") and (change := gmail_api.pending_airport_change(s, route.flight_id)):
        if change.type == "flight_cancelled":
            return {"status": "hold", "message": "조회 중 결항 안내가 도착했어요. 새 항공편을 확인해 주세요."}
        return {"status": "hold", "message": "조회 중 항공편 운항정보가 바뀌었어요. 택시 견적을 다시 조회해 주세요."}
    if not current["passed"]:
        return {"status": "excluded", "message": "현재 조건에서는 이 이동 계획을 저장할 수 없어요.", **current}
    terms = _terms(state, route)
    if ref is not None:
        old = previous["estimate"]
        age = as_utc(now) - as_utc(old["checked_at"])
        if (timedelta() <= age < VALID_FOR and previous["terms"] == terms
                and {**old, "checked_at": current["estimate"]["checked_at"]} == current["estimate"]):
            s["airport_taxi"] = Receipt.model_validate(current["estimate"])
            s["taxi_arrival"] = capture_arrival(s)
            return {"status": "approved", **current}
        current["message"] = "시간이 지났거나 조건이 달라졌어요. 새 견적을 확인해 주세요."
    key = uuid4().hex
    s["pending_taxi"] = {"id": key, "route": route, "terms": terms, "estimate": current["estimate"],
                         "location": location}
    return {"status": "pending", "quote_id": key, **current}
