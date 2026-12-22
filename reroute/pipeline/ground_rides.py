"""Gmail 여행의 공항→숙소 이동편을 실제로 조회해 추천 후보로 넣는다. 못 찾은 값은 만들지 않고, 예제 운임도 섞지 않는다."""

from datetime import timedelta
from math import ceil

from reroute.agent import questions
from reroute.pipeline import routes
from reroute.pipeline.airport_taxi import AIRPORTS, arrival_code
from reroute.tools import calc
from reroute.tools.flight_match import resolve_flight
from reroute.tools.timeutil import as_utc, parse_aware
from reroute.types import Event, Impact, TripState

EXIT_MIN = {"baggage_min_checked": 20, "baggage_min_none": 10}  # 예상값: 제주 예제와 같다(사용자 결정). 화면에 '예상값'으로 밝힌다
# 국제선은 ICAO가 입국 절차 전체의 처리 목표로 제시한 45분을 위 시간에 더한다. 합계 65분/55분은 보수적으로 잡은 예상값이고 실측이 아니다
ENTRY_MIN = 45


def _asked(state: TripState, event: Event) -> tuple[TripState, Event | None]:
    """수하물 질문의 답이면, 답을 넣은 상태와 원래 지연 소식으로 출발 시각을 구한다."""
    if event.type != "user_answer":
        return state, event
    row = next((r for r in reversed(state.notified) if r.get("question") == getattr(event, "field", None) and r.get("event")), None)
    if not row:
        return state, None
    return questions.apply_answer(state, event), Event.model_validate(row["event"])


def refresh(state: TripState, event: Event) -> None:
    """지연 소식의 출발 시각으로 후보를 새로 채운다. 숙소·출발 시각이 그대로면 다시 조회하지 않는다."""
    basis, event = _asked(state, event)
    if not event or event.type != "flight_arrival_changed" or not event.after:
        return
    booked = resolve_flight(state, event)
    if not booked:
        return
    probe = basis.model_copy(deep=True)
    flight = next(i for i in probe.items if i.id == booked.id)
    mine = [a for a in state.alternatives if a.get("flight_id") == flight.id]
    others = [a for a in state.alternatives if a.get("flight_id") != flight.id]
    entry = ENTRY_MIN if calc.from_abroad(flight) else 0
    missing = {k: v + entry for k, v in EXIT_MIN.items() if getattr(flight, k, None) is None}
    for key, value in missing.items():
        setattr(flight, key, value)
    probe.alternatives = []
    state.alternatives = others + _options(probe, event, flight, mine)
    if len(state.alternatives) > len(others) and missing:
        for key, value in missing.items():
            setattr(booked, key, value)
        booked.baggage_assumed = True


DEPARTED = "공항 출발 예상 시각이 지나 이동편을 추천하지 않아요. 지금 위치에서 이동 방법을 확인해 주세요."


def departed(impact: Impact) -> bool:
    """공항 출발 예상 시각이 실제 현재 시각보다 앞인지. 모르면 False."""
    leave = impact.new_times.get("airport_exit") or impact.new_times.get("if_bag.airport_exit")
    return bool(leave) and as_utc(leave) < routes.clock()


def _options(state: TripState, event: Event, flight, known: list[dict]) -> list[dict]:
    hotels = [i for i in state.items if i.type == "hotel" and i.status != "cancelled"]
    airport = AIRPORTS.get(arrival_code(flight) or "")
    if not airport or len(hotels) != 1 or not getattr(hotels[0], "checkin_until", None):
        return []
    # 돌아오는 편에 여행지 숙소를 붙이지 않는다: 예약한 도착 뒤 하루 안에 체크인하는 숙소만 본다
    gap = as_utc(hotels[0].checkin_until) - as_utc(flight.arrive)
    target = routes.point(hotels[0])
    if not target or not timedelta() < gap <= timedelta(days=1):
        return []
    times = calc.propagate_delay(state, event).new_times
    depart = times.get("airport_exit") or times.get("if_bag.airport_exit")
    if not depart:
        return []
    route = [*target.values(), depart.isoformat()]
    now = routes.clock()
    if as_utc(depart) < now:  # 조회해 둔 이동편도 출발 시각이 지나면 다시 권하지 않는다
        return []
    if known and known[0]["route"] == route:
        return known
    origin = {"latitude": airport[0], "longitude": airport[1]}
    common = {"flight_id": flight.id, "route": route}
    found = []
    if taxi := routes.leg_for_mode(origin, target, depart, now, "taxi"):
        found.append({"id": "ALT-TAXI", "name": "택시", "mode": "taxi", "cost": taxi["fare"], "transfers": 0,
                      "travel_min": taxi["minutes"], "basis": f"{taxi['provider']} {taxi['basis']}", **common})
    bus = routes.leg_for_mode(origin, target, depart, now, "transit", detail=True)
    for key, ride in (("ALT-BUS", bus), ("ALT-BUS-CHEAP", (bus or {}).get("cheaper"))):
        if ride and ride["steps"]:  # 탈 노선이 없으면 걸어가는 경로라 대중교통으로 권하지 않는다
            found.append({"id": key, "name": ride.get("kind") or "대중교통", "mode": "public", "cost": ride["fare"],
                          "transfers": len(ride["steps"]) - 1, "travel_min": ride["minutes"] + _wait(ride["steps"], depart),
                          "basis": f"{ride['provider']} {ride['basis']}",
                          "no_timetable": ride["basis"] == routes.NO_TIMETABLE, **common})
    if len(found) > 1 and found[-1]["name"] == found[-2]["name"]:
        found[-1]["name"] += "(저렴한 경로)"
    return found


def _wait(steps: list[dict], depart) -> int:
    """첫차까지 기다리는 시간. 정류장까지 걷는 시간이 겹칠 수 있어 도착을 늦게 잡는 쪽이다(마감을 놓치지 않게)."""
    first = steps[0].get("depart")
    asked, _ = routes._timetable_departure(depart)
    return max(0, ceil((as_utc(parse_aware(first)) - as_utc(asked)).total_seconds() / 60)) if first else 0
