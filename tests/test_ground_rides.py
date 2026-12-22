"""Gmail 여행의 지연 추천: 실제 조회한 택시·대중교통만 후보로 쓴다. 외부 지도는 가짜로 바꾼다."""
from contextlib import nullcontext
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from reroute import api, gmail_api
from reroute.agent import agent, travel_choices
from reroute.agent.cache import CacheMiss
from reroute.pipeline import ground_rides, routes
from reroute.types import Event, Item, TripState

POINT = {"latitude": 33.4996, "longitude": 126.5312}
AT = datetime.fromisoformat


@pytest.fixture
def rides(monkeypatch):
    """조회 결과와 호출 기록. None을 넣으면 조회 실패."""
    found = {"taxi": {"minutes": 17, "fare": 9500, "basis": "출발 시각 예측", "provider": "카카오내비"},
             "transit": {"minutes": 40, "fare": 1200, "basis": "출발 시각 예측", "provider": "Google Routes",
                         "steps": [{"line": "325", "depart": None}]}}
    calls = []

    def leg(origin, target, departure, now, mode, detail=False):
        calls.append((mode, target, departure))
        return found[mode]

    def unrecorded(*a, **k):
        raise CacheMiss("녹화에 없는 새 공지")

    monkeypatch.setattr(agent, "make_model", unrecorded)
    monkeypatch.setattr(routes, "leg_for_mode", leg)
    monkeypatch.setattr(routes, "clock", lambda: AT("2027-01-15T08:00:00+09:00"))
    return found, calls


def trip(**traveler):
    """로그인한 Gmail 여행처럼 수하물 시간과 예제 이동편이 없다."""
    return TripState(trip_id="T", tz="Asia/Seoul", traveler={
        "checked_bag": True, "max_extra_cost": 50000, "max_transfers": 1, "heavy_luggage": False, **traveler}, items=[
        Item(id="F", type="flight", flight="RR901", arrive="2027-01-15T18:00:00+09:00", arrival_airport="CJU"),
        Item(id="A", type="appointment", name="저녁 약속", at="2027-01-15T19:00:00+09:00"),
        Item(id="H", type="hotel", name="숙소", checkin_until="2027-01-15T23:00:00+09:00", coords=POINT)])


def delay(after="2027-01-15T20:30:00+09:00", flight="RR901", before="2027-01-15T18:00:00+09:00", rid="mail"):
    body = f"{flight} 도착 {AT(before):%H:%M}에서 {AT(after):%H:%M}으로 변경"
    return Event(event_id=f"EVT-{rid}", source="email", source_record_id=rid, sender_verified=True, trip_id="T",
                 type="flight_arrival_changed", flight=flight, tz="Asia/Seoul", body=body,
                 occurred_at=AT("2027-01-15T09:00:00+09:00"), before=AT(before), after=AT(after))


def session(state, shared=None):
    return {"scenario_id": "custom", "mode": "cached", "state": state, "steps": [], "seq": 0, "events": {}, "cards": {},
            "chat": [], "gmail": True, "clock": "gmail", "records": {}, "shared": shared or {}, "overrides": set(),
            "instance_id": "I", "onboarded": True}


def test_delay_recommends_a_looked_up_ride_and_explains_the_taste(rides):
    s = session(trip(preferred_transport="public"), {"preferred_transport": "public"})
    d = api._process(s, delay())
    assert (d.decision, d.proposal.alternative_id, d.llm_calls) == ("intervene", "ALT-BUS", 0)
    step = s["steps"][-1]
    assert step["shown"]["why"] == {"title": "대중교통이 좋다고 하셔서 대중교통을 추천해요.",
                                    "detail": "21:30 도착, 1,200원. 체크인 마감까지 1시간 30분 남아요."}
    assert [(a["id"], a["name"], a["cost"], a["travel_min"]) for a in step["shown"]["alternatives"]] == [
        ("ALT-BUS", "대중교통", 1200, 40), ("ALT-TAXI", "택시", 9500, 17)]
    steps = " ".join(d.impact.calc_steps)
    assert "수하물 20분(예상값)" in steps and "택시 17분(카카오내비 출발 시각 예측)" in steps
    assert "공항 수하물 소요 시간" in api.personal_gmail.missing_info(s["state"])  # 예상값을 확인된 값으로 바꾸지 않는다


def test_unknown_fare_is_shown_but_not_recommended(rides):
    rides[0]["transit"]["fare"] = None
    s = session(trip(preferred_transport="public"), {"preferred_transport": "public"})
    assert api._process(s, delay()).proposal.alternative_id == "ALT-TAXI"
    shown = s["steps"][-1]["shown"]
    bus = next(a for a in shown["alternatives"] if a["id"] == "ALT-BUS")
    assert bus["cost"] is None and not bus["pass"] and "요금 미확인" in bus["reason"]
    assert shown["why"]["title"] == "대중교통이 좋다고 하셨지만, 대중교통은 요금을 확인할 수 없어서 택시를 추천해요."


@pytest.mark.parametrize(("after", "picked"), [("21:39", "ALT-BUS"), ("21:40", "ALT-TAXI")])
def test_late_departure_without_timetable_is_not_recommended(rides, after, picked):
    """수하물 20분 뒤 22:00 출발부터는 막차를 모르는 대중교통을 추천하지 않는다."""
    rides[0]["transit"].update(basis=routes.NO_TIMETABLE, provider="카카오맵")
    s = session(trip(preferred_transport="public"), {"preferred_transport": "public"})
    assert api._process(s, delay(after=f"2027-01-15T{after}:00+09:00")).proposal.alternative_id == picked
    shown = s["steps"][-1]["shown"]
    bus = next(a for a in shown["alternatives"] if a["id"] == "ALT-BUS")
    assert "카카오맵 막차·배차 확인 필요" in bus["reason"]
    assert ("막차와 배차는 확인이 필요해요." in shown["why"]["detail"]) == (picked == "ALT-BUS")
    if picked == "ALT-TAXI":
        assert not bus["pass"] and "막차 확인 필요" in bus["reason"]
        assert shown["why"]["title"] == "대중교통이 좋다고 하셨지만, 대중교통은 밤늦은 출발이라 막차를 확인해야 해서 택시를 추천해요."


def test_cheaper_subway_fits_a_small_budget(rides):
    rides[0]["taxi"]["fare"] = 53000
    rides[0]["transit"].update(fare=18000, kind="버스", cheaper={
        **rides[0]["transit"], "minutes": 84, "fare": 4750, "kind": "지하철", "steps": [{"depart": None}, {"depart": None}]})
    s = session(trip(preferred_transport="public", max_extra_cost=10000), {"preferred_transport": "public"})
    assert api._process(s, delay()).proposal.alternative_id == "ALT-BUS-CHEAP"
    shown = s["steps"][-1]["shown"]
    assert shown["why"]["title"] == "대중교통이 좋다고 하셔서 지하철을 추천해요."
    assert [(a["name"], a["cost"], a["transfers"], a["pass"]) for a in shown["alternatives"]] == [
        ("지하철", 4750, 1, True), ("버스", 18000, 0, False), ("택시", 53000, 0, False)]


def test_failed_lookup_recommends_nothing_but_still_tells_the_certain_delay(rides):
    rides[0].update(taxi=None, transit=None)
    s = session(trip())
    d = api._process(s, delay())
    # 이동편은 고르지 못해도, 20:30에 내려 19:00 약속에 늦는 것은 확실하다
    assert (d.decision, d.at_risk) == ("intervene", ["A"]) and not d.proposal and not s["state"].alternatives
    s = session(trip())
    s["state"].items = [i for i in s["state"].items if i.id != "A"]
    d = api._process(s, delay())
    assert d.decision == "hold" and not d.proposal and not s["state"].alternatives
    assert not hasattr(s["state"].items[0], "baggage_min_checked")


def test_first_bus_wait_counts_and_walk_only_route_is_not_transit(rides):
    rides[0]["transit"]["steps"] = [{"line": "325", "depart": "2027-01-15T21:30:00Z"}]  # 다음 날 06:30 첫차
    state = trip()
    ground_rides.refresh(state, delay())
    bus = next(a for a in state.alternatives if a["id"] == "ALT-BUS")
    assert bus["travel_min"] == 40 + 9 * 60 + 40  # 20:50 출발 → 첫차 대기 580분
    rides[0]["transit"]["steps"] = []
    state = trip()
    ground_rides.refresh(state, delay())
    assert [a["id"] for a in state.alternatives] == ["ALT-TAXI"]


@pytest.mark.parametrize("change", [
    lambda s: setattr(s.items[2], "coords", None),
    lambda s: setattr(s.items[2], "checkin_until", None),
    lambda s: setattr(s.items[2], "checkin_until", "2027-01-15T15:00:00+09:00"),  # 돌아오는 편처럼 체크인이 이미 지남
    lambda s: setattr(s.items[0], "arrival_airport", "PUS"),
])
def test_no_lookup_without_a_known_route(rides, change):
    state = trip()
    change(state)
    ground_rides.refresh(state, delay())
    assert not state.alternatives and not rides[1]


def test_settings_reuse_the_lookup_and_a_new_hotel_does_not(rides):
    s = session(trip())
    api._process(s, delay())
    assert s["state"].proposals[-1].alternative_id == "ALT-BUS"  # 기본은 비용이 낮은 쪽
    s["state"].traveler["preferred_transport"] = "taxi"
    s["overrides"].add("preferred_transport")
    api._recalculate(s)
    assert len(rides[1]) == 2  # 처음 조회한 택시·대중교통 두 번뿐
    step = s["steps"][-1]
    assert (step["decision"], s["state"].proposals[-1].alternative_id) == ("intervene", "ALT-TAXI")
    assert step["shown"]["why"]["title"] == "택시가 편하다고 하셔서 택시를 추천해요."
    s["state"].items[2].coords = {"latitude": 33.25, "longitude": 126.56}
    ground_rides.refresh(s["state"], delay())
    assert len(rides[1]) == 4


def test_ride_of_one_flight_is_not_used_for_another(rides):
    state = trip()
    state.items.append(Item(id="R", type="flight", flight="RR902", arrive="2027-01-17T18:00:00+09:00", arrival_airport="GMP"))
    state.plan = ["F", "R"]
    ground_rides.refresh(state, delay())
    back = delay(after="2027-01-17T23:30:00+09:00", flight="RR902", before="2027-01-17T18:00:00+09:00", rid="back")
    ground_rides.refresh(state, back)
    assert {a["flight_id"] for a in state.alternatives} == {"F"}
    for item in state.items:
        item.baggage_min_checked = 20
    impact = api.calc.propagate_delay(state, back)
    assert "taxi_hotel_arrival" not in impact.new_times
    assert api.find_alternatives(state, impact, state.traveler) == []


def test_baggage_answer_uses_the_new_departure(rides):
    state = trip(checked_bag=None)
    state.notified.append({"question": "traveler.checked_bag", "event": delay().model_dump(mode="json")})
    ground_rides.refresh(state, Event(
        event_id="API-1", source="user", source_record_id="api-1", type="user_answer", trip_id="T", tz="Asia/Seoul",
        occurred_at=AT("2027-01-15T09:00:00+09:00"), field="traveler.checked_bag", value=False))
    assert rides[1][0][2] == AT("2027-01-15T20:30:00+09:00") + timedelta(minutes=10)


@pytest.mark.parametrize("known", [False, True])
def test_unverified_mail_neither_looks_up_nor_changes_rides(rides, known):
    s = session(trip())
    if known:
        api._process(s, delay())
    before = s["state"].model_dump(mode="json", include={"items", "alternatives"}), len(rides[1])
    mail = delay(after="2027-01-15T21:30:00+09:00", rid="fake").model_copy(update={"sender_verified": False})
    assert api._process(s, mail).decision == "hold"
    assert (s["state"].model_dump(mode="json", include={"items", "alternatives"}), len(rides[1])) == before


def test_late_old_mail_does_not_replace_the_current_rides(rides):
    s = session(trip())
    api._process(s, delay())
    before = list(s["state"].alternatives), len(rides[1])
    old = delay(after="2027-01-15T19:30:00+09:00", rid="old").model_copy(update={"occurred_at": AT("2027-01-15T08:00:00+09:00")})
    assert api._process(s, old).decision == "silent_duplicate"
    assert (s["state"].alternatives, len(rides[1])) == before


@pytest.mark.parametrize(("clock", "left"), [("20:50", True), ("20:51", False), ("21:55", False)])
def test_departed_ride_is_not_recommended_again(rides, monkeypatch, clock, left):
    s = session(trip())
    api._process(s, delay())
    monkeypatch.setattr(routes, "clock", lambda: AT(f"2027-01-15T{clock}:00+09:00"))
    s["state"].traveler["preferred_transport"] = "taxi"
    s["overrides"].add("preferred_transport")
    api._recalculate(s)
    step = s["steps"][-1]
    pending = [p for p in s["state"].proposals if p.status == "pending_approval"]
    assert bool(pending) == bool(s["state"].alternatives) == bool(step["shown"]["alternatives"]) == left
    assert ("출발 예상 시각이 지나" in step["reason"]) != left
    assert len(rides[1]) == 2


def asked_trip():
    """수하물이 있으면 20:50, 없으면 20:40 출발이라 20:45 약속 때문에 수하물을 묻는다."""
    state = trip(checked_bag=None)
    state.items[1].at = "2027-01-15T20:45:00+09:00"
    return state


def answer_bag(s):
    assert api._process(s, delay()).reason.startswith("질문:")
    return api._user_event(s, "user_answer", field="traveler.checked_bag", value=True)


@pytest.mark.parametrize("asked", [False, True])
@pytest.mark.parametrize("path", ["approve", "chat", "other"])
@pytest.mark.parametrize(("clock", "ok"), [("20:50", True), ("20:51", False), ("21:55", False)])
def test_departed_ride_cannot_be_approved(rides, monkeypatch, path, clock, ok, asked):
    s = session(asked_trip() if asked else trip())
    answer_bag(s) if asked else api._process(s, delay())
    proposal = s["state"].proposals[-1]
    ref = proposal.proposal_id
    s["alerts"] = [{"status": "open", "kind": "risk", "proposal_id": ref, "event_id": "EVT-mail"}]
    s["cards"]["C"] = {"text": "", "buttons": [], "action": {"type": "user_approved", "proposal_ref": ref}}
    monkeypatch.setattr(api, "_session", lambda *a, **k: nullcontext(s))
    monkeypatch.setattr(api, "_trip", lambda s: {})  # 저장된 여행의 화면 정보는 이 테스트와 무관하다
    monkeypatch.setattr(routes, "clock", lambda: AT(f"2027-01-15T{clock}:00+09:00"))
    monkeypatch.setenv("REROUTE_MODE", "cached")
    url, body = {"approve": ("/approve", {"proposal_id": ref}), "chat": ("/chat/confirm", {"card_id": "C", "ok": True}),
                 "other": ("/reject", {"proposal_id": ref, "reason": "custom", "chosen_instead": "ALT-TAXI"})}[path]
    client = TestClient(api.app)
    answer = client.post(url, json=body)
    assert answer.status_code == (200 if ok else 409)
    assert proposal.status == ("rejected" if path == "other" else "approved") if ok else proposal.status == "expired"
    assert ("출발 예상 시각이 지나" in answer.text) != ok
    assert s["alerts"][0]["status"] == "cleared"
    if not ok:
        assert not s["state"].preferences_log and len(rides[1]) == 2
        again = client.post("/approve", json={"proposal_id": ref})
        assert again.status_code == 409 and "출발 예상 시각이 지나" in again.text


def test_answered_bag_question_keeps_the_original_notice(rides):
    """답을 들은 제안도 원래 지연 소식에 이어져 채팅에서 고르고, 취향·예산을 바꾸면 다시 계산한다."""
    s = session(asked_trip())
    d = answer_bag(s)
    assert (d.proposal.source_event_id, d.proposal.alternative_id) == ("EVT-mail", "ALT-BUS")
    assert [c["id"] for c in travel_choices._options(s)[1]] == ["ALT-BUS", "ALT-TAXI"]
    s["state"].traveler["preferred_transport"] = "taxi"
    api._recalculate(s)
    question, answer = s["steps"]
    assert question["reason"].startswith("질문:") and answer["shown"]["alternatives"][0]["id"] == "ALT-TAXI"
    assert [(p.alternative_id, p.source_event_id) for p in s["state"].proposals] == [("ALT-TAXI", "EVT-mail")]
    s["state"].traveler["max_extra_cost"] = 100
    api._recalculate(s)
    assert not s["state"].proposals
    s["state"].traveler["max_extra_cost"] = 50000
    api._recalculate(s)
    assert [p.alternative_id for p in s["state"].proposals] == ["ALT-TAXI"]


def test_schedule_edit_after_bag_answer_replaces_the_alert(rides):
    s = session(asked_trip())
    first = answer_bag(s).proposal.proposal_id
    before = s["state"].model_copy(deep=True)
    s["state"].items[1].at = "2027-01-15T20:30:00+09:00"
    s["state"].schedule_log = [{"item_id": "A"}]
    api._recalculate_after_chat_edit(s, before)
    old, new = s["state"].proposals
    assert (old.proposal_id, old.status, new.status) == (first, "withdrawn", "pending_approval")
    assert [a["proposal_id"] for a in s["alerts"] if a["status"] == "open"] == [new.proposal_id]


@pytest.mark.parametrize("asked", [False, True])
def test_changed_settings_move_the_alert_to_the_new_proposal(rides, asked):
    """설정 변경은 이전 제안을 지우고 새로 만든다. 서버 알림도 새 제안을 가리킨다."""
    s = session(asked_trip() if asked else trip())
    answer_bag(s) if asked else api._process(s, delay())

    def opened():
        return [a["proposal_id"] for a in api.alerts.opened(s["alerts"])]

    old = opened()
    s["state"].traveler["preferred_transport"] = "taxi"
    api._recalculate(s)
    assert opened() == [s["state"].proposals[-1].proposal_id] != old
    s["state"].traveler["max_extra_cost"] = 100  # 추천이 없어지면 없는 제안의 알림을 남기지 않는다
    api._recalculate(s)
    assert not s["state"].proposals and not opened()
    s["state"].traveler["max_extra_cost"] = 50000
    api._recalculate(s)
    assert opened() == [s["state"].proposals[-1].proposal_id]


def test_departed_recommendation_can_still_be_rejected(rides, monkeypatch):
    s = session(trip())
    api._process(s, delay())
    monkeypatch.setattr(routes, "clock", lambda: AT("2027-01-15T21:55:00+09:00"))
    d = api._user_event(s, "user_rejected", proposal_ref=s["state"].proposals[-1].proposal_id, reason="custom", chosen_instead=None)
    assert d.decision == "record_rejection"


@pytest.mark.parametrize(("airport", "origin", "minutes", "label"), [
    ("ICN", None, 65, "입국심사·수하물 65분(예상값)"), ("ICN", "NRT", 65, "입국심사·수하물 65분(예상값)"),
    ("ICN", "PUS", 20, "+ 수하물 20분(예상값)"), ("CJU", "NRT", 65, "입국심사·수하물 65분(예상값)"),
    ("CJU", None, 20, "+ 수하물 20분(예상값)")])
def test_entry_time_is_added_for_flights_from_abroad(rides, airport, origin, minutes, label):
    state = trip()
    state.items[0].arrival_airport, state.items[0].departure_airport = airport, origin
    ground_rides.refresh(state, delay())
    assert rides[1][0][2] == AT("2027-01-15T20:30:00+09:00") + timedelta(minutes=minutes)
    assert label in api.calc.propagate_delay(state, delay()).calc_steps[0]


def test_other_trips_never_look_up(rides, monkeypatch):
    monkeypatch.setenv("REROUTE_MODE", "cached")
    monkeypatch.setattr(gmail_api, "trip_enabled", lambda: False)
    assert TestClient(api.app).post("/reset", json={"scenario_id": "S1"}).status_code == 200
    assert not rides[1]


def test_second_delay_replaces_the_first_and_routie_compares_real_rides(rides):
    """같은 편의 새 지연은 이전 추천·알림을 내리고, 루티는 조회한 값과 제외한 이유로 비교한다."""
    found, _ = rides
    bus = {"minutes": 71, "fare": 5650, "basis": routes.NO_TIMETABLE, "provider": "카카오맵", "kind": "버스",
           "steps": [{"line": "1", "depart": None}]}
    found.update(taxi={**found["taxi"], "minutes": 50, "fare": 39200},
                 transit={**bus, "cheaper": {**bus, "minutes": 86, "fare": 1150}})
    state = trip(checked_bag=False)
    state.items[2].checkin_until = "2027-01-15T22:00:00+09:00"
    s = session(state)
    api._process(s, delay("2027-01-15T20:20:00+09:00", rid="one"))
    later = {"occurred_at": AT("2027-01-15T09:30:00+09:00")}
    api._process(s, delay("2027-01-15T20:40:00+09:00", before="2027-01-15T20:20:00+09:00", rid="two").model_copy(update=later))
    old, new = s["state"].proposals
    assert (old.status, new.status) == ("withdrawn", "pending_approval")
    assert [a["proposal_id"] for a in api.alerts.opened(s["alerts"])] == [new.proposal_id]
    old.status = "pending_approval"  # 고치기 전에 저장된 여행에는 이전 제안이 남아 있다
    text = travel_choices.lodging_transport(s, include_margin=True)["reply"]
    assert "택시 약 50분 · 예상 비용 39,200원 · 숙소 도착 예상 01/15 21:40" in text
    assert "체크인 마감(22:00)까지 20분 여유가 있어요." in text
    assert "버스 · 5,650원 · 제외: 체크인 마감 초과(01/15 22:01 도착" in text
    assert "확인할 수 없어요" not in text  # 예제 여행의 콜택시·리무진을 묻지 않는다
    only_bus = travel_choices.lodging_transport(s, modes=["시내버스"])["reply"]
    assert "택시" not in only_bus and only_bus.count("제외:") == 2
    assert travel_choices.reply(s, "시내버스가 20분 더 늦으면 숙소에 몇 시 도착해?")["reply"].count("제외 (추가 지연 전 계산):") == 2


def test_assumed_bus_delay_counts_for_a_looked_up_bus(rides):
    rides[0]["transit"]["kind"] = "버스"
    s = session(trip())
    api._process(s, delay())
    text = travel_choices.reply(s, "시내버스가 20분 더 늦으면 숙소에 몇 시 도착해?")["reply"]
    assert "20분 더 늦어지고" in text and "숙소 도착 예상 01/15 21:50" in text  # 21:30 + 20분
