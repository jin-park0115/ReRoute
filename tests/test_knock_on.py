"""일정 하나를 바꿨을 때 뒤 일정까지 이어지는 문제(docs/schedule-change-llm-rules.md 차트 N·7절 예시)."""

from datetime import datetime

import pytest

from reroute.agent import chat
from reroute.gates.prefilter import gate_in
from reroute.pipeline import booking_sync as bs
from reroute.pipeline.booking_sync import Notice
from reroute.tools import alternatives, calc, knock_on, schedule
from reroute.tools.loader import load_scenario_inputs, load_trip_state
from reroute.types import Event, Item

NOW = datetime.fromisoformat("2027-05-24T12:00:00+09:00")


def t(hhmm, day=24):
    return datetime.fromisoformat(f"2027-05-{day}T{hhmm}:00+09:00")


def item(state, item_id):
    return next(i for i in state.items if i.id == item_id)


def leg(state, start, end, minutes):
    state.legs = [g for g in state.legs if (g["from"], g["to"]) != (start, end)] + [
        {"from": start, "to": end, "travel_min": minutes}]


def moved(state, item_id, field, at):
    copy = state.model_copy(deep=True)
    target = item(copy, item_id)
    setattr(target, field, at.isoformat())
    target.revision += 1
    return copy


def found(before, after, *edited):
    return {p.item_id: p.minutes for p in knock_on.find(before, after, edited)}


def notice(kind, item_type, title, at=None, item_id=None, **kw):
    return Notice(kind, item_type, title, t("11:00"), f"EVT-{kind}-{title}-{at}", at, item_id=item_id, **kw)


def accept(state, n):
    s = bs.plan(n, state, {}, NOW)
    assert s.needs_card, s.reason
    preview = bs.preview(state, {}, s, NOW)
    new, text = bs.apply(state, {}, s, NOW)
    assert text.endswith(preview)  # 카드에서 미리 본 내용과 승인한 뒤의 내용이 같다
    return new, text


# ---------- 계산 ----------

def _after_dinner(stay, gap):
    """20:45 저녁 약속(길이 stay) 뒤 gap분에 야시장. 앞 일정은 제시간이다."""
    state = load_trip_state()
    item(state, "APT-1").duration_min = stay
    market = Item(id="USR-9", type="appointment", name="야시장", at=t("20:45").replace(hour=20).isoformat(), duration_min=30)
    market.at = calc.add_minutes(t("20:45"), gap).isoformat()
    state.items.append(market)
    return {p.item_id: p for p in knock_on.find(state, state, ["APT-1"])}.get("USR-9")


def test_assumed_stay_is_worded_as_an_estimate():
    assert _after_dinner(None, 30).text.startswith("야시장(시작 21:15): 앞 일정에 60분 머문다고 보면 21:45(이동 시간 제외)이라 30분 늦을 것으로 예상")
    assert not _after_dinner(None, 30).sure
    known = _after_dinner(50, 30)
    assert known.sure and "마치면 빨라야 21:35" in known.text and "20분 늦어요" in known.text
    assert _after_dinner(None, 60) is None

def test_unchanged_trip_has_no_problem():
    state = load_trip_state()
    assert found(state, state, "FLT-1") == {} and knock_on.text(state, state, {"FLT-1"}) == ""


def test_late_flight_pushes_every_following_stop():
    state = load_trip_state()
    item(state, "CAR-1").closes = "23:30"
    leg(state, "CAR-1", "APT-1", 30)
    leg(state, "APT-1", "HTL-1", 20)
    # 21:00 도착 + 짐 20 + 셔틀 15 = 21:35 픽업, 21:55 인수, 22:25 약속, 23:25 종료, 23:45 숙소
    assert found(state, moved(state, "FLT-1", "arrive", t("21:00")), "FLT-1") == {
        "CAR-1": 155, "APT-1": 100, "HTL-1": 45}


def test_gap_between_stops_absorbs_the_delay():
    state = load_trip_state()
    leg(state, "CAR-1", "APT-1", 10)
    # 19:05 픽업, 19:25 인수, 19:35 도착: 20:45 약속부터는 그대로다
    assert found(state, moved(state, "FLT-1", "arrive", t("18:30")), "FLT-1") == {"CAR-1": 5}


def test_car_that_cannot_be_picked_up_does_not_delay_the_rest():
    state = load_trip_state()  # 렌터카 20:00 마감
    text = knock_on.text(state, moved(state, "FLT-1", "arrive", t("20:30")), {"FLT-1"})
    assert "영업 종료(20:00) 전에 받기 어려워요" in text
    assert "친구와 저녁 약속(시작 20:45): 공항에서 나오면 빨라야 20:50(이동 시간 제외)이라 5분 늦어요" in text


def test_known_travel_time_between_appointments_counts():
    state = load_trip_state()
    state.items.append(Item(id="APT-2", type="appointment", name="야시장", at=t("22:00").isoformat(), duration_min=20))
    leg(state, "APT-1", "APT-2", 40)
    assert schedule.edit_item(state, "APT-1", {"at": t("20:15").isoformat()}, NOW).knock_on == ""
    r = schedule.edit_item(state, "APT-1", {"at": t("20:50").isoformat()}, NOW)
    assert r.ok and "야시장(시작 22:00): 친구와 저녁 약속을 마치면 빨라야 22:30이라 30분 늦어요." in r.message


def test_return_flight_moved_earlier_misses_after_last_stop():
    state = load_trip_state()
    state.items.append(Item(id="FLT-2", type="flight", flight="KE1208", depart=t("18:00", 25).isoformat(),
                            arrive=t("19:10", 25).isoformat()))
    after = moved(state, "FLT-2", "depart", t("14:30", 25))  # 14:00 입장권(60분) 뒤에 타던 편
    assert found(state, after, "FLT-2") == {"FLT-2": 30}


def test_transfer_uses_landing_time_without_baggage():
    state = load_trip_state()
    state.items.append(Item(id="FLT-2", type="flight", flight="KE1300", depart=t("18:50").isoformat(),
                            arrive=t("18:55").isoformat()))
    leg(state, "FLT-1", "FLT-2", 40)
    assert found(state, moved(state, "FLT-1", "arrive", t("18:05")), "FLT-1") == {}
    assert found(state, moved(state, "FLT-1", "arrive", t("18:20")), "FLT-1") == {"FLT-2": 10}


def test_hotel_visited_before_a_later_outing_is_compared_at_that_point():
    state = load_trip_state()
    state.items.append(Item(id="APT-2", type="appointment", name="야시장", at=t("22:30").isoformat(), duration_min=60))
    state.plan = ["FLT-1", "CAR-1", "APT-1", "HTL-1", "APT-2"]
    assert found(state, moved(state, "APT-1", "at", t("20:50")), "APT-1") == {}


@pytest.mark.parametrize("at", ["22:40", "22:20", "22:55"])
def test_dinner_after_checkin_does_not_warn_about_that_checkin(at):
    """S34: 숙소에 22:18 도착해 체크인하고 저녁을 먹는다. 저녁 시각을 바꿔도 그 뒤에 체크인하는 것으로 보지 않는다."""
    state = moved(load_scenario_inputs("S34")[0], "FLT-1", "arrive", t("20:30"))
    assert state.plan.index("HTL-1") < state.plan.index("APT-1")
    first = moved(state, "APT-1", "at", t(at))
    assert "HTL-1" not in found(state, first, "APT-1")
    assert "HTL-1" not in found(first, moved(first, "APT-1", "at", t("22:30")), "APT-1")  # 다시 당겨도 같다


def test_dinner_before_checkin_still_warns():
    """S1: 저녁을 먹고 숙소로 간다. 숙소 앞 일정보다 이르게 옮긴 일정도 숙소 뒤로 보지 않는다."""
    state = load_trip_state()
    assert state.plan.index("APT-1") < state.plan.index("HTL-1")
    assert found(state, moved(state, "APT-1", "at", t("22:40")), "APT-1")["HTL-1"] == 40
    other = load_scenario_inputs("S34")[0]
    order = knock_on._ordered(moved(other, "APT-1", "at", t("18:30")), other, {"APT-1"})
    assert [i.id for i in order].index("APT-1") < [i.id for i in order].index("HTL-1")


def test_problem_upstream_is_repeated_only_when_it_gets_worse():
    state = moved(load_trip_state(), "FLT-1", "arrive", t("20:30"))  # 렌터카·약속은 이미 늦는다
    after = moved(state, "HTL-1", "checkin_until", t("21:30"))
    assert set(found(state, after, "HTL-1")) == {"HTL-1"}


def test_fixing_one_stop_reports_what_still_remains():
    state = load_trip_state()
    state.items.append(Item(id="APT-2", type="appointment", name="야시장", at=t("21:50").isoformat(), duration_min=60))
    state.plan = []
    late = moved(state, "FLT-1", "arrive", t("21:00"))
    assert set(found(state, late, "FLT-1")) == {"CAR-1", "APT-1", "APT-2", "HTL-1"}
    # 앞 약속부터 미루면 뒤 약속과 겹쳐 거절된다: 뒤 일정부터 바꾸라고 안내한다
    assert knock_on.text(state, late, {"FLT-1"}).endswith(knock_on.TAIL_LAST_FIRST)
    assert not schedule.edit_item(late, "APT-1", {"at": t("21:20").isoformat()}, NOW).ok
    fixed = moved(late, "APT-1", "at", t("21:20"))  # 첫 약속만 옮기면 뒤는 아직 남는다
    assert found(late, fixed, "APT-1") == {"APT-2": 30, "HTL-1": 20}
    done = moved(fixed, "APT-2", "at", t("12:00", 25))
    assert found(fixed, done, "APT-2") == {}


def delay(state, arrive):
    return Event(event_id="D1", source="kac", source_record_id="d1", sender_verified=True, type="flight_arrival_changed",
                 trip_id=state.trip_id, tz="Asia/Seoul", occurred_at=t("14:05"), flight="KE1207", before=t("18:00"),
                 after=t(arrive), body="KE1207편 도착 변경")


@pytest.mark.parametrize(("arrive", "risks"), [
    ("18:30", []),  # 인수 19:25, 약속 19:55: 여유가 흡수한다
    ("19:50", ["APT-1"]),  # 공항 출발 20:10은 20:45 전이지만 인수 20:45를 마치고 가면 21:15
    ("21:00", ["APT-1", "HTL-1"]),
])
def test_flight_delay_counts_the_time_spent_on_the_way(arrive, risks):
    state = load_trip_state()
    item(state, "CAR-1").closes = "23:30"
    leg(state, "CAR-1", "APT-1", 30)
    leg(state, "APT-1", "HTL-1", 20)
    assert calc.propagate_delay(state, delay(state, arrive)).at_risk == risks
    assert gate_in(delay(state, arrive), state)["pass"] == bool(risks)  # 늦는데 조용히 넘어가지 않는다


def test_unknown_baggage_keeps_only_risks_certain_either_way():
    state = load_trip_state()
    item(state, "CAR-1").closes = "23:30"
    state.traveler["checked_bag"] = None
    # 인수 완료는 짐이 있으면 20:55, 없으면 20:45: 20:45 약속은 짐이 있을 때만 늦는다
    assert calc.propagate_delay(state, delay(state, "20:00")).at_risk == []
    assert calc.propagate_delay(state, delay(state, "20:05")).at_risk == ["APT-1"]


def test_edited_appointment_explains_the_stop_that_makes_it_late():
    state = load_trip_state()
    item(state, "CAR-1").closes = "23:30"
    item(state, "FLT-1").arrive = t("19:30").isoformat()  # 19:50 공항 출발, 20:25 인수 완료
    state.schedule_log = [{"item_id": "FLT-1", "before": t("18:00").isoformat(), "after": t("19:30").isoformat()}]
    r = schedule.edit_item(state, "APT-1", {"at": t("20:15").isoformat()}, NOW)
    assert "보다 이르러" not in r.message
    assert "바른렌터카 제주공항점을 마치면 빨라야 20:25(이동 시간 제외)이라 10분 늦어요" in r.knock_on


@pytest.mark.parametrize("plan", [None, []])  # 예약으로 만든 개인 여행은 plan이 비어 있을 수 있다
def test_second_edit_after_a_rebooked_flight_still_counts_from_the_landing(plan):
    state = load_trip_state()
    state.plan = state.plan if plan is None else plan
    state.items.append(Item(id="APT-2", type="appointment", name="야시장", at=t("22:20").isoformat(), duration_min=20))
    rebooked, _ = accept(state, notice("rebooked", "flight", "KE1207", t("21:30"), flight="KE1207", new_flight="KE1219"))
    # 21:50 공항 출발 → 약속 60분 → 22:50. 렌터카·약속보다 늦게 도착하는 편이어도 그 앞에 있다
    r = schedule.edit_item(rebooked, "APT-2", {"at": t("22:30").isoformat()}, NOW)
    assert "야시장(시작 22:30): 친구와 저녁 약속을 마치면 빨라야 22:50(이동 시간 제외)이라 20분 늦어요" in r.knock_on
    assert schedule.edit_item(rebooked, "APT-2", {"at": t("22:55").isoformat()}, NOW).knock_on == ""


def test_dinner_before_a_delayed_return_flight_is_not_after_it():
    state = load_trip_state()
    state.items.append(Item(id="FLT-2", type="flight", flight="KE1208", depart=t("21:00", 25).isoformat(),
                            arrive=t("22:10", 25).isoformat()))
    state.schedule_log = [{"item_id": "FLT-2", "before": t("19:10", 25).isoformat(), "after": t("22:10", 25).isoformat()}]
    r = schedule.add_item(state, {"name": "저녁", "at": t("19:30", 25).isoformat()}, NOW)
    assert r.ok and r.knock_on == ""


def test_person_delay_counts_items_that_came_from_booking_mail():
    """예약 메일로 만든 여행은 plan이 비어 있다. 그래도 늦는 일정을 두고 '괜찮아요'라고 하지 않는다."""
    state = load_trip_state()
    state.plan, state.legs = [], []
    state.items = [
        Item(id="BOOK-1", type="rental", name="하늘렌터카", pickup_at=t("19:00").isoformat()),  # 인수 시간·마감 모름
        Item(id="MAIL-1", type="ticket", name="야간 공연", at=t("19:20").isoformat()),
        Item(id="BOOK-2", type="hotel", name="해솔 스테이", checkin_until=t("23:00").isoformat()),
        Item(id="BOOK-3", type="ticket", name="박물관", at=t("10:00", 25).isoformat()),
    ]
    impact = calc.person_delay(state, t("18:30"), 30)
    assert impact.at_risk == ["BOOK-1", "MAIL-1"]
    assert "업체 확인 필요" in impact.calc_steps[1] and not any("박물관" in s for s in impact.calc_steps)
    reply = chat.delay_followup(state, t("18:30"), 30, {"card": None, "reply": ""})["reply"]
    assert "괜찮아요" not in reply and "하늘렌터카, 야간 공연에 문제가 생겨요" in reply


def booked_trip(closes=None):
    """실제 예약 메일로 만든 여행: 짐 찾는 시간·이동 시간·인수 시간·동선(plan)이 없다."""
    state = load_trip_state()
    state.plan, state.legs, state.alternatives = [], [], []
    state.items = [
        Item(id="BOOK-1", type="flight", flight="KE1207", arrive=t("18:00").isoformat()),
        Item(id="BOOK-2", type="rental", name="하늘렌터카", pickup_at=t("19:00").isoformat(), closes=closes),
        Item(id="BOOK-3", type="ticket", name="야간 공연", at=t("20:30").isoformat()),
        Item(id="BOOK-4", type="hotel", name="해솔 스테이", checkin_until=t("23:00").isoformat()),
        Item(id="BOOK-5", type="flight", flight="KE1208", arrive=t("20:00", 25).isoformat()),
    ]
    return state


def exit_known(stay=None, added_by=None, deadline="21:40"):
    """공항에서 20분이면 나오고, 공연에 머무는 시간은 stay(없으면 모름)."""
    state = booked_trip("23:50")
    flight, car, show, hotel, _ = state.items
    flight.baggage_min_checked = flight.baggage_min_none = 20
    show.duration_min, show.added_by, hotel.checkin_until = stay, added_by, t(deadline).isoformat()
    state.items = [flight, car, show, hotel]
    return state


@pytest.mark.parametrize("bag", [True, False, None])
@pytest.mark.parametrize(("stay", "added_by", "risks", "maybe"), [
    (None, None, ["BOOK-3"], ["BOOK-4"]),  # 60분 머문다고 봐야만 숙소에 늦는다
    (60, "chat", ["BOOK-3"], ["BOOK-4"]),  # 추가할 때 자동으로 들어간 60분
    (60, None, ["BOOK-3", "BOOK-4"], []),  # 예약이 정한 60분
])
def test_only_certain_lateness_is_a_risk(bag, stay, added_by, risks, maybe):
    state = exit_known(stay, added_by)
    state.traveler["checked_bag"] = bag
    event = delay(state, "20:25")  # 20:45에 나와 20:30 공연은 확실히 늦고, 60분 보면 숙소는 21:45
    impact = calc.propagate_delay(state, event)
    assert (impact.at_risk, calc.assumed_late(impact), calc.exit_unknown(impact)) == (risks, maybe, False)
    # 공항에서 나오는 시간은 아니까 보류하지 않고 이동편을 고른다
    assert gate_in(event, state)["pass"]
    kept, late, unknown = alternatives._schedule(state, impact)
    assert "BOOK-4" not in kept and ("BOOK-4" in unknown) is bool(maybe) and ("BOOK-4" in late) is not bool(maybe)
    state.notified = [{"event_id": "E", "key": {"trip_id": state.trip_id, "flight": "KE1207", "flight_date": "2027-05-24", "after": t("20:25").isoformat()}}]
    assert schedule._impact(state).at_risk == ["BOOK-3", "BOOK-4"]  # 시각을 추천할 때는 늦을 수 있는 것도 피한다


@pytest.mark.parametrize(("stay", "added_by", "risks", "maybe"), [
    (60, "chat", ["APT-1"], ["HTL-1"]), (None, None, ["APT-1"], ["HTL-1"]), (60, None, ["APT-1", "HTL-1"], []),
])
def test_person_delay_uses_the_same_stay_rule(stay, added_by, risks, maybe):
    state = load_trip_state()
    state.items = [i for i in state.items if i.id in ("APT-1", "HTL-1")]
    item(state, "APT-1").duration_min, item(state, "APT-1").added_by = stay, added_by
    item(state, "HTL-1").checkin_until = t("22:00").isoformat()
    leg(state, "APT-1", "HTL-1", 10)
    impact = calc.person_delay(state, t("20:00"), 30)  # 약속 21:15 도착, 60분 머물면 숙소 22:25
    assert (impact.at_risk, calc.assumed_late(impact)) == (risks, maybe)
    assert any("머문다고 볼 때만 늦음" in s for s in impact.calc_steps) is bool(maybe)
    state.items[0].at = t("21:15").isoformat()
    said = chat.delay_followup(state, t("20:00"), 0, {"reply": "", "card": None, "action": None}, arrival=t("21:15"))["reply"]
    assert ("머문다고 볼 때 해솔 스테이에 늦을 수 있어요" in said) is bool(maybe) and "괜찮아요" not in said


@pytest.mark.parametrize("bag", [True, False, None])
@pytest.mark.parametrize(("closes", "arrive", "risks"), [
    (None, "18:50", []),
    (None, "19:30", ["BOOK-2"]),  # 마감을 모르면 늦는 픽업은 업체에 물어야 한다
    ("23:00", "19:30", []),  # 영업 중이면 받을 수 있다
    ("20:00", "20:10", ["BOOK-2"]),
    (None, "21:00", ["BOOK-2", "BOOK-3"]),
    # 숙소는 공연에 60분 머문다고 봐야 늦으므로 확정이 아니다
    (None, "22:30", ["BOOK-2", "BOOK-3"]),  # 22:30 도착 자체는 체크인 전이지만 공연(60분)을 보고 가면 23:30
])
def test_unknown_baggage_time_still_reports_what_is_surely_late(closes, arrive, risks, bag):
    state = booked_trip(closes)
    state.traveler["checked_bag"] = bag
    impact = calc.propagate_delay(state, delay(state, arrive))
    maybe = ["BOOK-4"] if arrive == "22:30" else []
    assert impact.at_risk == risks and impact.unconfirmed == ["BOOK-1", *maybe]  # 나머지는 '괜찮다'가 아니라 확인 필요
    gate = gate_in(delay(state, arrive), state)
    assert not gate["pass"] and gate["decision"] == "hold" and gate["impact"].at_risk == risks


def test_edit_explains_lateness_when_baggage_time_is_unknown():
    state = moved(booked_trip(), "BOOK-1", "arrive", t("21:00"))
    state.items.append(Item(id="USR-1", type="appointment", name="저녁", at=t("21:40").isoformat(), added_by="chat"))
    state.schedule_log = [{"item_id": "BOOK-1", "before": t("18:00").isoformat(), "after": t("21:00").isoformat()}]
    state.items = [i for i in state.items if i.id != "BOOK-3"]
    late = schedule.edit_item(state, "USR-1", {"at": t("20:50").isoformat()}, NOW)
    assert "저녁(시작 20:50): 하늘렌터카를 마치면 빨라야 21:00(이동 시간 제외)라 10분 늦어요" in late.message
    assert "사라져요" not in late.message
    fine = schedule.edit_item(late.state, "USR-1", {"at": t("21:30").isoformat()}, NOW)
    assert fine.ok and fine.knock_on == ""


@pytest.mark.parametrize("minutes,ok", [(30, False), (10, True)])
def test_late_for_a_confirmed_pickup_needs_the_vendor_even_before_closing(minutes, ok):
    """업체가 19:00으로 확정했으면 21:00 마감 전이라도 늦으면 업체에 확인해야 한다."""
    state = booked_trip("21:00")
    car = item(state, "BOOK-2")
    car.status, car.vendor_status, car.pickup_at = "rescheduled", "confirmed", t("19:00").isoformat()
    state.items, state.plan = [car], []
    now, arrive = t("18:45"), calc.add_minutes(t("18:45"), minutes)
    out = chat.delay_followup(state, now, minutes, {"reply": "", "card": None, "action": None}, arrival=arrive, now=now)
    assert ("괜찮아요" in out["reply"]) == ok and ("업체 확인 필요" in out["reply"]) == (not ok), out["reply"]


# ---------- 바꾸는 길마다 ----------

def test_booking_mail_pickup_after_the_appointment():
    state = load_trip_state()
    item(state, "CAR-1").closes = "23:00"
    _, text = accept(state, notice("time_change", "rental", "바른렌터카 제주공항점", t("21:00"), "CAR-1"))
    assert "바른렌터카 제주공항점(픽업 21:00): 친구와 저녁 약속을 마치면 빨라야 21:45(이동 시간 제외)이라 45분 늦어요" in text
    assert "친구와 저녁 약속(시작 20:45): 렌터카를 받기 전이에요" in text


def test_rebooked_and_cancelled_flight_name_the_following_stops():
    state = load_trip_state()
    new, text = accept(state, notice("rebooked", "flight", "KE1207", t("21:30"), flight="KE1207", new_flight="KE1219"))
    assert item(new, "FLT-1").flight == "KE1219" and "바른렌터카 제주공항점(픽업 19:00)" in text and "1시간 5분 늦어요" in text
    _, text = accept(state, notice("cancelled", "flight", "KE1207", flight="KE1207"))
    assert "취소한 항공편 다음 일정이 그대로 남아 있어요: 바른렌터카 제주공항점, 친구와 저녁 약속, 해솔 스테이" in text


def test_cancelled_car_names_only_that_days_stops():
    _, text = accept(load_trip_state(), notice("cancelled", "rental", "바른렌터카 제주공항점", item_id="CAR-1"))
    assert "친구와 저녁 약속(시작 20:45): 렌터카가 없어요" in text and "입장권" not in text


def test_new_place_forgets_old_travel_times():
    state = load_trip_state()
    new, text = accept(state, notice("place_change", "rental", "바른렌터카 제주공항점", item_id="CAR-1", location="중문점"))
    assert all(g["travel_min"] is None for g in new.legs if "CAR-1" in (g["from"], g["to"]))
    assert "장소가 바뀌어 앞뒤 이동 시간을 다시 확인해야 해요" in text


def test_appointment_moved_to_the_next_day_is_not_compared_with_last_nights_checkin():
    state = load_trip_state()
    r = schedule.edit_item(state, "APT-1", {"at": t("12:00", 25).isoformat()}, NOW)
    assert r.ok and "체크인" not in r.message
    late = schedule.edit_item(state, "APT-1", {"at": t("23:10").isoformat()}, NOW)
    assert "체크인 마감(23:00)보다 70분 늦게 끝나요" in late.message and late.knock_on == ""  # 같은 말을 두 번 하지 않는다


@pytest.fixture
def session(monkeypatch):
    from fastapi.testclient import TestClient

    from reroute import api

    for name in ("SUPABASE_URL", "SUPABASE_PUBLISHABLE_KEY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("REROUTE_MODE", "cached")
    monkeypatch.setattr(api, "_S", {})
    with TestClient(api.app) as client:
        assert client.post("/reset", json={"scenario_id": "S5"}).is_success
        yield client, api


def pending(api):
    return [p for p in api._S["state"].proposals if p.status == "pending_approval"]


@pytest.mark.parametrize("n", [
    notice("rebooked", "flight", "KE1207", t("21:30"), flight="KE1207", new_flight="KE1219"),
    notice("cancelled", "flight", "KE1207", flight="KE1207"),
])
def test_changed_flight_never_says_no_risk_left(session, n):
    client, api = session
    assert pending(api)
    api._booking_sync(api._S, [n])
    ((card_id, _),) = api._S["booking_suggestions"].items()
    assert knock_on.HEAD in api._S["cards"][card_id]["text"]  # 승인하기 전에 보여 준다
    reply = client.post("/chat/confirm", json={"card_id": card_id, "ok": True}).json()["reply"]
    assert "남은 위험이 없어요" not in reply and "이전 이동 제안을 거뒀어요" in reply and knock_on.HEAD in reply
    assert not pending(api)


def test_consecutive_delays_leave_only_the_newest_proposal_approvable(session):
    _, api = session
    s = api._S
    (old,) = pending(api)
    s["gmail"] = True
    api._process(s, Event(event_id="D2", source="kac", source_record_id="d2", sender_verified=True,
                          type="flight_arrival_changed", trip_id=s["state"].trip_id, tz="Asia/Seoul",
                          occurred_at=t("15:05"), flight="KE1207", before=t("20:30"), after=t("21:30"),
                          body="KE1207편 도착 20:30에서 21:30로 변경"))
    new = pending(api)[-1]
    assert new.source_event_id == "D2"
    assert api._user_event(s, "user_approved", proposal_ref=old.proposal_id).decision == "hold"
    assert api._user_event(s, "user_approved", proposal_ref=new.proposal_id).decision == "apply_approved"


def test_booked_trip_delay_opens_an_alert_and_clears_it_after_the_fix(session):
    """이동편은 못 골라도 늦는 일정은 알림·챗봇에 나오고, 일정을 고치면 남은 위험만 남는다."""
    _, api = session
    s = api._S
    s["state"], s["steps"], s["alerts"], s["unavailable"] = booked_trip(), [], [], set()
    s["gmail"] = True
    d = api._process(s, delay(s["state"], "21:00"), personal=True)
    assert d.decision == "intervene" and d.at_risk == ["BOOK-2", "BOOK-3"] and not d.proposal and d.llm_calls == 0
    (alert,) = [a for a in s["alerts"] if a["status"] == "open"]
    assert alert["title"] == "일정 2건을 직접 조정해야 해요" and alert["item_names"] == "하늘렌터카, 야간 공연"
    news = s["steps"][-1]["news"]
    assert news["at_risk"] == ["BOOK-2", "BOOK-3"] and news["unknown"]
    text = chat.status_text(s["state"], "BOOK-4", news)
    assert "영향 있는 일정: 하늘렌터카, 야간 공연. 나머지 일정은 아직 확인하지 못했어요." in text

    for item_id, title, at, left in (("BOOK-3", "야간 공연", t("21:45"), ["BOOK-2"]), ("BOOK-2", "하늘렌터카", t("21:10"), [])):
        before = s["state"]
        n = notice("time_change", item(before, item_id).type, title, at, item_id)
        s["state"], _ = bs.apply(before, {}, bs.plan(n, before, {}, NOW), NOW)
        lines = api._recalculate_after_chat_edit(s, before)
        assert lines and "이동 제안" not in lines[0]  # 거둘 제안이 없었다
        assert "위험이 없어요" not in lines[0]  # 나오는 시간을 모르니 괜찮다고 하지 않는다
        assert [a["item_ids"] for a in s["alerts"] if a["status"] == "open"] == ([left] if left else [])


def test_preference_change_keeps_what_is_surely_late(session):
    """취향을 바꿔도 이동편은 여전히 고를 수 없다. 늦는 까닭을 '취향에 맞는 이동 방법 없음'으로 덮지 않는다."""
    _, api = session
    s = api._S
    s["state"], s["steps"], s["alerts"], s["unavailable"] = booked_trip(), [], [], set()
    s["gmail"] = True
    d = api._process(s, delay(s["state"], "21:00"), personal=True)
    s["state"].traveler["preferred_transport"] = "taxi"
    api._recalculate(s)
    step = s["steps"][-1]
    assert step["reason"] == d.reason and "2시간 늦어요" in step["reason"] and step["decision"] == "intervene"
    assert step["shown"]["impact"]["at_risk"] == ["BOOK-2", "BOOK-3"] and not step["shown"]["drafts"]


def test_item_added_on_screen_rechecks_the_pending_ride(session):
    client, api = session
    (old,) = pending(api)
    api._S["state"].legs.append({"from": "HTL-1", "to": "USR-1", "travel_min": 30})
    r = client.post("/items", json={"name": "야식", "at": "2027-05-24T22:00:00"})
    assert r.status_code == 200 and "이동 제안 재계산" in r.json()["message"]
    assert old.proposal_id not in [p.proposal_id for p in pending(api)]
