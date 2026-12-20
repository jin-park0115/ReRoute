"""대체 항공편 비교는 예제 원문과 파이썬 계산만 사용한다."""

import json

import pytest

from reroute.tools.alternatives import find_alternatives
from reroute.tools.calc import propagate_delay
from reroute.tools.loader import DATA, load_all_scenarios, load_scenario_inputs
from reroute.tools.policy import get_user_policy
from reroute.tools.timeutil import as_utc, parse_aware
from reroute.types import Decision


@pytest.fixture
def trip():
    state, events = load_scenario_inputs("S9")
    return state, events[0]


def compare(trip, **overrides):
    state, event = trip
    rules = {**get_user_policy(state), **overrides}
    return find_alternatives(state, propagate_delay(state, event), rules, event=event)


def flights(options):
    return {a.flight: a for a in options if a.kind == "flight"}


def test_sample_schedule():
    rows = json.loads((DATA / "flights.json").read_text(encoding="utf-8"))["flights"]
    assert 6 <= len(rows) <= 10
    assert len({r["flight"] for r in rows}) == len(rows)
    for row in rows:
        assert (row["from"], row["to"]) == ("GMP", "CJU")
        assert as_utc(row["depart"]) < as_utc(row["arrive"])
        assert row["airline"] and isinstance(row["same_airline"], bool)
        assert row["seats_left"] >= 0


def test_same_input_preserves_state_and_ground_only_results(trip):
    state, event = trip
    before = state.model_dump(), event.model_dump()
    options = compare(trip)
    assert compare(trip) == options
    assert (state.model_dump(), event.model_dump()) == before
    assert set(flights(options)) == {"KE9001", "RR201", "KE9002", "RR202", "RR203", "RR204"}
    assert options[0].id == "ALT-FLIGHT-KE9002"
    assert options[0].model_dump(mode="json", by_alias=True)["kind"] == "flight"
    ground = find_alternatives(state, propagate_delay(state, event), state.traveler)
    assert len(ground) == 4
    assert [(a.id, a.cost, a.arrive.strftime("%H:%M")) for a in ground if a.passed] == [
        ("ALT-TAXI", 42000, "21:40"), ("ALT-LIMO", 5500, "22:10"),
    ]


def test_pickup_deadline_and_must_keep(trip):
    choices = flights(compare(trip, must_keep=["CAR-1"]))
    on_time, late = choices["KE9002"], choices["RR202"]
    assert on_time.passed and on_time.cost == 10000 + 40000
    assert on_time.airport_arrive.strftime("%H:%M") == "19:05"
    assert on_time.arrive.strftime("%H:%M") == "20:15"
    assert "택시 직행 시 숙소 20:15 도착" in on_time.reason
    assert "20:00" in on_time.reason and "CAR-1" in on_time.kept
    assert "HTL-1" in on_time.kept and "APT-1" in on_time.unconfirmed
    assert not late.passed and late.cost == 12000 + 20000
    assert late.airport_arrive.strftime("%H:%M") == "19:06"
    assert late.arrive.strftime("%H:%M") == "20:16"
    assert "20:01" in late.reason and "필수 일정" in late.reason and "CAR-1" in late.at_risk
    assert flights(compare(trip))["RR202"].passed


def test_cost_seats_policy_and_order(trip):
    choices = flights(compare(trip))
    assert not choices["KE9001"].passed and "추가 비용 62,000원 > 예산 50,000원" in choices["KE9001"].reason
    assert not choices["RR201"].passed and "좌석 없음" in choices["RR201"].reason
    assert flights(compare(trip, max_extra_cost=None))["KE9001"].passed
    assert compare(trip, max_extra_cost=10000)[0].id == "ALT-LIMO"
    assert not any(a.passed for a in flights(compare(trip, max_extra_cost=10000)).values())
    assert compare(trip, priority="cheapest")[0].id == "ALT-LIMO"
    disabled = compare(trip, allow_flight_change=False)
    assert disabled[0].id == "ALT-TAXI"
    assert len(flights(disabled)) == 6
    assert all(not a.passed and "변경 비허용" in a.reason for a in flights(disabled).values())


def test_party_size_controls_capacity_and_total_cost(trip):
    pair = flights(compare(trip, passengers=2, max_extra_cost=100000))
    assert pair["KE9002"].passed and pair["KE9002"].cost == 100000
    assert "잔여 1석 < 탑승 2명" in pair["RR203"].reason and not pair["RR203"].passed
    assert not flights(compare(trip, passengers=2, max_extra_cost=99999))["KE9002"].passed
    assert not flights(compare(trip, passengers=3, max_extra_cost=None))["KE9002"].passed


@pytest.mark.parametrize("count", [None, 0, -1, True, 1.5, "2"])
def test_unknown_party_never_uses_sample_booking(trip, count):
    choices = compare(trip, passengers=count)
    assert choices[0].kind == "ground" and choices[0].passed
    assert not any(a.passed for a in flights(choices).values())
    assert "인원 확인 필요" in flights(choices)["KE9002"].reason


def test_change_fee_budget_and_separate_ground_cost(trip):
    choices = flights(compare(trip, max_extra_cost=50000))
    assert choices["KE9002"].passed and choices["KE9002"].cost == 50000
    assert all("도착 후 이동비 별도" in a.reason for a in choices.values())
    assert not flights(compare(trip, max_extra_cost=49999))["KE9002"].passed


@pytest.mark.parametrize(("notice", "eligible"), [
    ("08:49", False),  # 김포 17:49 공지, 출발까지 1분
    ("07:51", False),
    ("07:50", True),   # 정확히 60분
])
def test_minimum_prep_time_in_utc(trip, notice, eligible):
    _, event = trip
    event.occurred_at = parse_aware(f"2027-05-24T{notice}:00+00:00")
    candidate = flights(compare(trip))["KE9002"]
    assert candidate.passed is eligible
    assert ("최소 60분 필요" in candidate.reason) is not eligible


def test_no_airport_time_fallback_when_hotel_eta_unknown(trip):
    state, _ = trip
    state.alternatives = [a for a in state.alternatives if a["id"] != "ALT-TAXI"]
    options = compare(trip)
    assert options and not flights(options)


def test_only_future_departures_in_utc(trip):
    _, event = trip
    event.occurred_at = parse_aware("2027-05-24T08:50:00+00:00")  # 현지 17:50
    assert set(flights(compare(trip))) == {"RR202", "RR203", "RR204"}
    event.occurred_at = parse_aware("2027-05-24T19:30:00+09:00")
    assert not flights(compare(trip))


def test_same_destination_for_ranking(trip):
    _, event = trip
    event.occurred_at = parse_aware("2027-05-24T18:30:00+09:00")
    options = compare(trip)
    # 20:45 공항 도착편은 숙소까지 21:55가 돼, 기존 편의 택시 21:40보다 느리다.
    last = flights(options)["RR204"]
    assert last.passed and last.arrive.strftime("%H:%M") == "21:55"
    assert options[0].id == "ALT-TAXI"


def test_baggage_and_required_ticket(trip):
    state, _ = trip
    state.traveler["checked_bag"] = None
    ground = lambda: [(a.id, a.arrive, a.passed) for a in compare(trip) if a.kind == "ground"]
    unknown = ground()
    state.traveler["checked_bag"] = True
    # 두 갈래 모두 위험이면 수하물 있음(더 늦은 출발)으로 찾는다. 예제 후보가 있는 여행의 계산이다(Gmail 여행은 예제 운임을 쓰지 않음)
    assert unknown and unknown == ground()
    state.traveler["checked_bag"] = False
    assert flights(compare(trip, must_keep=["CAR-1"]))["RR202"].passed
    ticket = next(i for i in state.items if i.id == "TKT-1")
    ticket.at = "2027-05-24T19:14:00+09:00"
    choice = flights(compare(trip))["KE9002"]
    assert not choice.passed and "TKT-1" in choice.at_risk


def test_other_trip_or_route_does_not_get_sample_flights(trip):
    state, event = trip
    event.before = parse_aware("2027-05-23T18:00:00+09:00")
    assert not flights(compare(trip))
    event.before = parse_aware("2027-05-24T18:00:00+09:00")
    state.items[0].location = "GMP"
    assert not flights(compare(trip))
    state.items[0].location = "CJU"
    event.trip_id = "OTHER"
    assert compare(trip) == []


def test_required_appointment_and_hotel(trip):
    state, _ = trip
    state.traveler["must_keep"] = ["APT-1", "HTL-1"]
    on_time = flights(compare(trip))["RR203"]
    assert on_time.passed and "APT-1" in on_time.unconfirmed  # 20:45 공항 출발, 약속 장소 미정
    assert "필수 일정 확인 필요(친구와 저녁 약속)" in on_time.reason
    assert "조건 충족" not in on_time.reason and on_time.reason.count("친구와 저녁 약속") == 1
    late = flights(compare(trip))["RR204"]
    assert not late.passed and "APT-1" in late.at_risk
    hotel = next(i for i in state.items if i.type == "hotel")
    hotel.checkin_until = "2027-05-24T20:14:00+09:00"
    choice = flights(compare(trip))["KE9002"]
    assert not choice.passed and "HTL-1" in choice.at_risk


@pytest.mark.parametrize("sid", ["S8", "S9", "E18", "E19", "E20", "E21"])
def test_flight_track_from_loader(sid):
    state, events = load_scenario_inputs(sid)
    event = events[0]
    assert "expected" not in event.model_dump() and "expected" not in state.model_dump()
    options = compare((state, event))
    expected = next(s["expected"] for s in load_all_scenarios("dev" if sid.startswith("S") else "eval")
                    if s["scenario_id"] == sid)
    assert propagate_delay(state, event).at_risk == expected["at_risk"]
    assert options[0].passed and options[0].id == expected["recommended"]
    assert len(flights(options)) == 6
    if sid.startswith("E"):
        assert not any(a.passed for a in flights(options).values())


def test_flight_fields_survive_decision_snapshot(trip):
    options = compare(trip)
    decision = Decision(decision="intervene", reason="비교", alternatives=options)
    shown = decision.model_dump(mode="json", by_alias=True, include={"impact", "alternatives", "drafts"})
    assert shown["alternatives"] == [a.model_dump(mode="json", by_alias=True) for a in options]
    first = shown["alternatives"][0]
    assert first["kind"] == "flight" and first["flight"] == "KE9002"
    assert first["depart"] == "2027-05-24T17:50:00+09:00"
    assert first["airport_arrive"] == "2027-05-24T19:05:00+09:00"
    assert first["arrive"] == "2027-05-24T20:15:00+09:00"
    assert "hotel_arrival" not in first
    assert first["kept"] == ["CAR-1", "HTL-1"] and first["at_risk"] == []
    assert first["unconfirmed"] == ["APT-1", "TKT-1"]
    assert Decision.model_validate_json(decision.model_dump_json(by_alias=True)) == decision


@pytest.mark.parametrize("sid", ["S1", "S2", "S3", "S4", "S5", "S6", "S7", "S10", "S11"])
def test_unchanged_ground_format_and_order(sid):
    state, events = load_scenario_inputs(sid)
    event = events[0]
    options = compare((state, event))
    assert event.departure_airport is None and "departure_airport" not in event.model_dump(mode="json")
    assert options == find_alternatives(state, propagate_delay(state, event), state.traveler)
    for option in options:
        assert set(option.model_dump(by_alias=True)) == {"id", "cost", "transfers", "arrive", "pass", "reason"}


def test_route_and_sender_are_required(trip):
    state, event = trip
    assert event.departure_airport == event.model_dump(mode="json")["departure_airport"] == "GMP"
    assert not flights(compare((state, event.model_copy(update={"departure_airport": "ICN"}))))
    assert not flights(compare((state, event.model_copy(update={"sender_verified": False}))))


def test_transport_options_apply_with_flight_candidates(trip):
    state, _ = trip
    for alt in state.alternatives:
        alt["mode"] = {"ALT-TAXI": "taxi", "ALT-LIMO": "limousine", "ALT-BUS": "public",
                       "ALT-CALLTAXI": "taxi"}[alt["id"]]
    options = compare(trip, preferred_transport="limousine", max_transfers=3)
    assert options[0].id == "ALT-LIMO"
    assert "짐이 무거워" in next(a.reason for a in options if a.id == "ALT-BUS")
    assert flights(options)["KE9002"].passed
