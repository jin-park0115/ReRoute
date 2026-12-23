"""시연 Gmail로 만든 여행: 예약 메일 → 카드 → 여행, 이후 소식 메일 → 같은 여행의 관문. Gmail·모델은 부르지 않는다."""
from datetime import UTC, date, datetime, timedelta
from email.message import EmailMessage

import pytest
from fastapi.testclient import TestClient

from reroute import api, gmail_api
from reroute.agent import booking_extract as bx
from reroute.gates.prefilter import gate_in
from reroute.pipeline import gmail
from reroute.tools.booking_trip import build_trip
from reroute.tools.loader import load_trip_state
from reroute.types import Event, Proposal

HEAD = "[ReRoute 연동 테스트]\n예약이 확정되었습니다.\n"
FLIGHT = "편명: RR901 김포(GMP) → 제주(CJU)"
ARRIVE = "도착: 2027년 1월 15일 10:40"
PICKUP = "인수: 2027년 1월 15일 11:40"


def mail(rid, subject, text, hours=0):
    return gmail.Mail(record_id=rid, sender="테스트", verified=True, signed=True, subject="[ReRoute 테스트] " + subject,
                      text=text, received_at=datetime(2026, 12, 17, tzinfo=UTC) + timedelta(hours=hours))


def v(value, quote):
    return bx.Value(value=value, quote=quote)


BOOKINGS = [
    mail("mail-flight", "항공권 예약 확정", f"{HEAD}{FLIGHT}\n출발: 2027년 1월 15일 09:30\n{ARRIVE}\n예약번호: T-1"),
    mail("mail-car", "제주공항점 렌터카 예약 확정", f"{HEAD}지점: 제주공항점\n{PICKUP}\n예약번호: T-2"),
]
READINGS = {
    "mail-flight": bx.Reading(kind="flight", title=v("RR901", FLIGHT), date=v("2027년 1월 15일", ARRIVE),
                              time=v("10:40", ARRIVE), location=v("제주(CJU)", FLIGHT), flight=v("RR901", FLIGHT)),
    "mail-car": bx.Reading(kind="rental", title=v("제주공항점", "지점: 제주공항점"), date=v("2027년 1월 15일", PICKUP),
                           time=v("11:40", PICKUP)),
}
DELAY = mail("mail-delay", "RR901편 제주 도착 예정 시각 변경 안내",
             "[ReRoute 연동 테스트]\n2027년 1월 15일 RR901편 제주 도착 예정 시각이 10:40에서 12:40으로 변경되었습니다.", 2)
OTHER = mail("mail-other", "KE1209편 제주 도착 예정 시각 변경 안내",
             "[ReRoute 연동 테스트]\n2027년 1월 15일 KE1209편 제주 도착 예정 시각이 10:40에서 12:40으로 변경되었습니다.", 3)


def cards():
    template = load_trip_state()
    found = bx.cards_for(BOOKINGS, READINGS, template)
    return bx.cards_for(BOOKINGS, READINGS, template, bx.flight_period(found))


def test_trip_period_comes_from_the_mailed_flight():
    got = {c.kind: c for c in cards()}
    assert {c.status for c in got.values()} == {"sure"}  # 예제 여행(5월) 날짜와 무관
    assert got["flight"].at == "2027-01-15T10:40:00+09:00"


def test_mailed_bookings_borrow_only_the_airport_data():
    trip = build_trip(load_trip_state(), cards(), {c.id: {} for c in cards()})
    flight, car = (next(i for i in trip.items if i.type == t) for t in ("flight", "rental"))
    assert (flight.flight, flight.arrive) == ("RR901", "2027-01-15T10:40:00+09:00")
    assert car.pickup_at == "2027-01-15T11:40:00+09:00"
    assert car.opens is None and car.closes == "21:00"  # 예제 지점 영업시간은 빌리지 않고, 마감이 없으면 21:00
    assert trip.legs == [leg for leg in load_trip_state().legs if (leg["from"], leg["to"]) == ("FLT-1", "CAR-1")]


def event(**kw):
    return Event.model_validate({
        "event_id": "E", "source": "email", "source_record_id": "r", "type": "flight_arrival_changed",
        "flight": "RR901", "trip_id": "T", "occurred_at": datetime(2026, 12, 17, tzinfo=UTC),
        "body": "도착 10:40에서 12:40", "before": datetime(2027, 1, 15, 1, 40, tzinfo=UTC),
        "after": datetime(2027, 1, 15, 3, 40, tzinfo=UTC), **kw})


def test_only_this_trips_news_passes():
    state = build_trip(load_trip_state(), cards(), {c.id: {} for c in cards()})
    assert gmail_api.accept(event(), state)
    assert not gmail_api.accept(event(flight="KE1209"), state)
    assert not gmail_api.accept(event(after=datetime(2027, 1, 16, 3, 40, tzinfo=UTC)), state)  # 하루 넘게
    assert not gmail_api.accept(event(after=datetime(2027, 1, 15, 0, 40, tzinfo=UTC)), state)  # 앞당겨진 첫 안내
    reply = event(type="vendor_reply", source="vendor_reply", item="CAR-1", flight=None)
    assert not gmail_api.accept(reply, state)  # 문의를 보내지 않은 업체의 회신
    next(i for i in state.items if i.id == "CAR-1").vendor_status = "waiting"
    assert gmail_api.accept(reply, state)


@pytest.fixture
def gmail_trip(monkeypatch):
    monkeypatch.setenv("REROUTE_MODE", "cached")
    monkeypatch.setattr(gmail_api, "trip_enabled", lambda: True)
    monkeypatch.setattr(gmail_api, "_readings", dict(READINGS))
    inbox = list(BOOKINGS)
    monkeypatch.setattr(gmail_api, "received", lambda: inbox)
    monkeypatch.setattr(api, "_S", {})
    return TestClient(api.app, client=("127.0.0.1", 5000)), inbox


def test_mail_news_enters_the_same_trip_once(gmail_trip):
    client, inbox = gmail_trip
    data = client.get("/bookings").json()
    assert data["source"] == "gmail" and len(data["cards"]) == 2
    assert client.post("/trip", json={"selected": {c["id"]: {} for c in data["cards"]}}).status_code == 200
    assert api._S["gmail"] and "scenario_time" not in api._S  # 실제 시각으로 돈다
    booked = next(i for i in api._S["state"].items if i.type == "flight")
    assert booked.depart == "2027-01-15T09:30:00+09:00"
    assert not api._S["state"].alternatives  # 실제 메일에 예제 택시·리무진 운임을 빌리지 않는다.
    assert client.get("/trip").json()["taxi_airports"] == {booked.id: "CJU"}
    api._S["state"].traveler["checked_bag"] = None
    inbox += [DELAY, OTHER]
    steps = client.get("/trip").json()["steps"]
    assert [s["after_event"] for s in steps] == ["EVT-MAIL-DELAY"]  # 다른 편명 소식은 넣지 않는다
    assert (steps[0]["decision"], steps[0]["llm_calls"]) == ("silent_no_impact", 0)  # 21:00 마감 전에 인수할 수 있다
    assert steps[0]["event"]["type"] == "flight_arrival_changed" and "body" not in steps[0]["event"]  # 화면용 요약, 원문 제외
    assert len(client.get("/trip").json()["steps"]) == 1  # 같은 메일은 한 번만
    # 루티 상태 답도 도착 변경을 알린다(예약 상태는 그대로라 예전엔 "예약대로"만 답했다)
    reply = client.post("/chat", json={"text": "렌터카 어떻게 됐어?"}).json()["reply"]
    assert reply.startswith("RR901 도착이 10:40에서 12:40(으)로 바뀌었어요.")
    assert "예약대로" not in reply and "11:40" in reply
    assert reply.count("예약 시각보다 늦어요") == 1 and "마감(21:00)까지" in reply
    assert "수하물 여부" not in reply and "놓치거나 취소되는 일정은 없어요" in reply


@pytest.mark.parametrize("arrival,counter,done,expected", [
    ("11:05", "11:40", "12:00", "예약 시각에 맞출 수"),
    ("11:06", "11:41", "12:01", "예약 시각보다 늦"),
    ("11:35", "12:10", "12:30", "예약 시각보다 늦"),
    ("20:05", "20:40", "21:00", "예약 시각보다 늦"),
    ("20:06", "20:41", "21:01", "마감을 넘겨"),
])
def test_counter_time_and_rental_deadline_are_separate(gmail_trip, arrival, counter, done, expected):
    client, inbox = gmail_trip
    data = client.get("/bookings").json()
    assert client.post("/trip", json={"selected": {c["id"]: {} for c in data["cards"]}}).is_success
    state = api._S["state"]
    state.traveler["checked_bag"] = True
    car = next(i for i in state.items if i.type == "rental")
    before = car.model_dump()
    inbox.append(mail("mail-delay", "RR901편 제주 도착 예정 시각 변경 안내",
                      f"[ReRoute 연동 테스트]\n2027년 1월 15일 RR901편 제주 도착 예정 시각이 10:40에서 {arrival}으로 변경되었습니다.", 2))
    client.get("/trip")
    for question in ("렌터카 어떻게 됐어?", "오늘 일정에 변동 있어?", "바뀐 거 있어?", "변경 사항 없어?"):
        reply = client.post("/chat", json={"text": question}).json()["reply"]
        assert f"카운터 도착 예상은 {counter}" in reply and "11:40" in reply
        assert expected in reply and f"인수 완료 예상은 {done}" in reply
        assert ("마감(21:00)까지" in reply) is (done <= "21:00")
        assert ("렌터카를 포함해 놓치거나 취소되는 일정은 없어요" in reply) is (counter <= "11:40")
        assert ("렌터카 외에 놓치거나 취소되는 일정은 없어요" in reply) is (counter > "11:40" and done <= "21:00")
        assert "예약대로" not in reply
    assert car.model_dump() == before


@pytest.mark.parametrize("after,timing,closing", [
    ("11:05", "예약 시각에 맞출 수", "마감(21:00)까지"),
    ("11:06", "예약 시각에 맞출 수 있을지는 위탁 수하물", "마감(21:00)까지"),
    ("11:16", "예약 시각보다 늦어요", "마감(21:00)까지"),
    ("20:05", "예약 시각보다 늦어요", "마감(21:00)까지"),
    ("20:06", "예약 시각보다 늦어요", "마감(21:00)까지 인수할 수 있을지는 위탁 수하물"),
    ("20:16", "예약 시각보다 늦어요", "마감을 넘겨"),
])
def test_unknown_bag_separates_booking_and_closing(after, timing, closing):
    from reroute.agent.chat import status_text

    state = build_trip(load_trip_state(), cards(), {c.id: {} for c in cards()})
    state.traveler["checked_bag"] = None
    car = next(i for i in state.items if i.type == "rental")
    news = {"flight_id": "FLT-1", "flight": "RR901", "before": "2027-01-15T10:40:00+09:00",
            "after": f"2027-01-15T{after}:00+09:00", "at_risk": [car.id] if after == "20:16" else []}
    reply = status_text(state, car.id, news)
    assert ("렌터카를 포함해" in reply) is (after == "11:05")
    assert timing in reply and closing in reply
    assert ("수하물 여부" in reply) == (after in ("11:06", "20:06"))
    assert state.traveler["checked_bag"] is None


@pytest.mark.parametrize("arrival", ["11:05", "11:35"])
@pytest.mark.parametrize("missing", ["bag", "shuttle", "deadline", "no_leg"])
def test_counter_time_unknown_is_not_a_promise(missing, arrival):
    from reroute.agent import chat

    state = build_trip(load_trip_state(), cards(), {c.id: {} for c in cards()})
    state.traveler["checked_bag"] = None if missing == "bag" else True
    if missing == "bag":
        next(i for i in state.items if i.type == "flight").baggage_min_none = None
    car = next(i for i in state.items if i.type == "rental")
    if missing == "no_leg":
        state.legs.clear()
    if missing == "shuttle":
        state.legs[0]["travel_min"] = None
    if missing == "deadline":
        car.closes = None
    news = {"flight_id": "FLT-1", "flight": "RR901", "before": "2027-01-15T10:40:00+09:00",
            "after": f"2027-01-15T{arrival}:00+09:00", "at_risk": []}
    reply = chat.status_text(state, car.id, news)
    assert "렌터카를 포함해" not in reply
    assert "확인" in reply and "예약대로" not in reply and "인수할 수" not in reply
    if missing == "no_leg":
        news["after"] = "2027-01-15T12:40:00+09:00"
        late = chat.status_text(state, car.id, news)
        assert "예약 시각보다 늦어요" in late and "인수할 수" not in late
    car.vendor_status = "waiting"
    car.reply_deadline = "2027-01-15T12:00:00+09:00"
    assert "업체 확인 대기" in chat.status_text(state, car.id, news)


@pytest.mark.parametrize("open_24h,closes,on_time", [(True, None, True), (False, "12:00", True), (False, "11:59", False)])
def test_on_time_summary_requires_pickup_before_closing(open_24h, closes, on_time):
    from reroute.agent import chat

    state = build_trip(load_trip_state(), cards(), {c.id: {} for c in cards()})
    state.traveler["checked_bag"] = None
    car = next(i for i in state.items if i.type == "rental")
    car.open_24h, car.closes = open_24h, closes
    news = {"flight_id": "FLT-1", "flight": "RR901", "before": "2027-01-15T10:40:00+09:00",
            "after": "2027-01-15T11:05:00+09:00", "at_risk": []}
    reply = chat.status_text(state, car.id, news)
    assert "예약 시각에 맞출 수 있어요" in reply
    assert ("렌터카를 포함해" in reply) is on_time


def test_cancellation_after_delay_replaces_delay_news(gmail_trip):
    # 지연 뒤에 결항 메일이 오면 상태 답이 "도착이 바뀌었어요"가 아니라 결항으로 시작한다
    client, inbox = gmail_trip
    data = client.get("/bookings").json()
    assert client.post("/trip", json={"selected": {c["id"]: {} for c in data["cards"]}}).status_code == 200
    inbox += [DELAY, mail("mail-cancel", "RR901편 결항 안내", "[ReRoute 연동 테스트]\n2027년 1월 15일 RR901편이 결항되었습니다.", 3)]
    steps = client.get("/trip").json()["steps"]
    assert [s["after_event"] for s in steps] == ["EVT-MAIL-DELAY", "EVT-MAIL-CANCEL"]
    reply = client.post("/chat", json={"text": "렌터카 어떻게 됐어?"}).json()["reply"]
    assert reply.startswith("RR901편 결항 소식을 받았어요.") and "바뀌었어요" not in reply
    # 결항된 항공편을 직접 물으면 '예약대로'를 덧붙이지 않는다
    flight = client.post("/chat", json={"text": "항공편 어떻게 됐어?"}).json()["reply"]
    assert flight == "RR901편 결항 소식을 받았어요. 대체 항공편과 이후 일정을 확인해 주세요."


def test_later_delay_without_judgement_is_not_reassured_by_older_news(gmail_trip, monkeypatch):
    # 10:40→12:40 뒤 12:40→20:40이 영향 판단 없이 보류되면, 이전 12:40의 '놓치는 일정 없어요'로 답하지 않는다
    from reroute.types import Decision

    client, inbox = gmail_trip
    data = client.get("/bookings").json()
    assert client.post("/trip", json={"selected": {c["id"]: {} for c in data["cards"]}}).status_code == 200
    inbox.append(DELAY)
    client.get("/trip")
    monkeypatch.setattr(api, "decide", lambda *a, **k: Decision(decision="hold", reason="근거 확인 필요"))
    inbox.append(mail("mail-later", "RR901편 제주 도착 예정 시각 변경 안내",
                      "[ReRoute 연동 테스트]\n2027년 1월 15일 RR901편 제주 도착 예정 시각이 12:40에서 20:40으로 변경되었습니다.", 3))
    assert client.get("/trip").json()["steps"][-1]["decision"] == "hold"
    reply = client.post("/chat", json={"text": "렌터카 어떻게 됐어?"}).json()["reply"]
    assert reply.startswith("RR901 도착이 12:40에서 20:40(으)로 바뀌었어요. 일부 일정은 영향을 아직 확인하지 못했어요.")
    assert "놓치거나" not in reply and "인수할 수 있어요" not in reply
    # '오늘 일정에 변동 있어?'도 자료 검색이 아니라 같은 상태 답
    assert client.post("/chat", json={"text": "오늘 일정에 변동 있어?"}).json()["reply"].startswith("RR901 도착이 12:40에서 20:40")


def test_two_delay_mails_in_one_poll_read_as_consecutive(gmail_trip):
    # 두 지연 메일이 한 번에 들어와도 앞 메일을 처리한 뒤 다음 메일을 읽는다(12:40→20:40을 '출발 변경일 수 있음'으로 보류하지 않게)
    client, inbox = gmail_trip
    data = client.get("/bookings").json()
    assert client.post("/trip", json={"selected": {c["id"]: {} for c in data["cards"]}}).status_code == 200
    inbox += [DELAY, mail("mail-later", "RR901편 제주 도착 예정 시각 변경 안내",
                          "[ReRoute 연동 테스트]\n2027년 1월 15일 RR901편 제주 도착 예정 시각이 12:40에서 20:40으로 변경되었습니다.", 3)]
    steps = client.get("/trip").json()["steps"]
    assert [s["event"]["type"] for s in steps] == ["flight_arrival_changed", "flight_arrival_changed"]
    assert steps[-1]["event"]["after"] == "2027-01-15T20:40:00+09:00"


def test_unclear_change_is_not_reassured_by_older_news():
    from reroute.agent import chat

    state = build_trip(load_trip_state(), cards(), {c.id: {} for c in cards()})
    reply = chat.status_text(state, None, {"flight": "RR901", "unclear": True})
    assert reply.startswith("RR901 변경 안내를 받았지만 바뀐 시각을 확인하지 못했어요. 일정 영향은 아직 확인 중이에요.")


def test_status_reply_names_risk_from_latest_delay():
    from reroute.agent import chat

    state = build_trip(load_trip_state(), cards(), {c.id: {} for c in cards()})
    news = {"flight": "RR901", "before": "2027-01-15T10:40:00+09:00", "after": "2027-01-15T20:40:00+09:00", "at_risk": ["CAR-1"]}
    assert chat.status_text(state, None).endswith("예약대로, 11:40 픽업이에요.")  # 소식이 없으면 예전 답 그대로
    reply = chat.status_text(state, None, news)
    assert reply.startswith("RR901 도착이 10:40에서 20:40(으)로 바뀌었어요. 영향 있는 일정: ")
    assert "추천할 이동편은 아직 정하지 못했어요" in reply and "예약은 그대로지만 바뀐 도착 시각으로는 지키기 어려워요" in reply
    next(i for i in state.items if i.id == "CAR-1").status = "rescheduled"  # 이미 바꾼 일정은 위험으로 다시 말하지 않는다
    assert "영향 있는 일정" not in chat.status_text(state, None, news)
    unknown = {**news, "at_risk": [], "unknown": True}  # 계산이 덜 끝났으면 "다 지킬 수 있어요"라고 하지 않는다
    assert "아직 확인하지 못했어요" in chat.status_text(state, None, unknown)
    overnight = {**news, "after": "2027-01-16T01:10:00+09:00"}
    assert chat.status_text(state, None, overnight).startswith("RR901 도착이 01/15 10:40에서 01/16 01:10(으)로")


def test_changed_flight_is_not_called_as_booked():
    """'20:40으로 바뀌었어요' 바로 아래에 'RR901: 예약대로'가 붙지 않는다."""
    from reroute.agent import chat

    state = build_trip(load_trip_state(), cards(), {c.id: {} for c in cards()})
    flight = next(i for i in state.items if i.type == "flight" and i.flight == "RR901")
    news = {"flight": "RR901", "before": "2027-01-15T10:40:00+09:00", "after": "2027-01-15T20:40:00+09:00", "at_risk": []}
    for told in (news, {**news, "flight_id": flight.id}):
        reply = chat.status_text(state, flight.id, told)
        assert "바뀌었어요" in reply and "예약대로" not in reply and reply.endswith("RR901 예약은 취소되지 않았어요.")
    assert chat.status_text(state, flight.id) == "RR901: 예약대로"  # 소식이 없으면 그대로


def test_rejected_news_is_not_told_as_a_change(monkeypatch):
    # 관문에서 막힌 소식(확인 안 된 발신자)은 영향 계산이 없다: 챗봇에 "바뀌었어요"로 남기지 않는다
    monkeypatch.setenv("REROUTE_MODE", "cached")
    state = build_trip(load_trip_state(), cards(), {c.id: {} for c in cards()})
    s = {"gmail": True, "state": state, "steps": [], "events": {}, "mode": "cached"}
    api._process(s, event(trip_id=state.trip_id, sender_verified=False))
    assert s["steps"] and "news" not in s["steps"][-1]
    api._process(s, event(trip_id=state.trip_id, event_id="C", type="flight_cancelled", after=None, sender_verified=False))
    assert "news" not in s["steps"][-1]  # 확인 안 된 결항 소식도 남기지 않는다


@pytest.mark.parametrize("recorded", [True, False])
def test_unknown_bag_delay_keeps_risk_without_example_fares(gmail_trip, monkeypatch, recorded):
    # 온보딩을 건너뛴 Gmail 여행(수하물 미정)에 큰 지연: 위험은 남기고, 예제 택시·리무진 운임은 후보로 쓰지 않는다.
    # 실제 이동 비용은 내 일정의 공항 택시 견적(#253)에서 받는다. 녹화 응답이 없어도(CacheMiss) 영향은 남는다
    from reroute.agent.cache import CacheMiss
    from reroute.pipeline import gmail_flow

    if not recorded:
        monkeypatch.setattr(gmail_flow.agent, "run", lambda *a, **k: (_ for _ in ()).throw(CacheMiss("녹화 없음")))
    client, inbox = gmail_trip
    data = client.get("/bookings").json()
    assert client.post("/trip", json={"selected": {c["id"]: {} for c in data["cards"]}}).status_code == 200
    api._S["state"].traveler["checked_bag"] = None
    inbox.append(mail("mail-late", "RR901편 제주 도착 예정 시각 변경 안내",
                      "[ReRoute 연동 테스트]\n2027년 1월 15일 RR901편 제주 도착 예정 시각이 10:40에서 20:40으로 변경되었습니다.", 2))
    trip = client.get("/trip").json()
    step = trip["steps"][-1]
    impact = step["shown"]["impact"]
    assert step["decision"] == "hold" and not trip["proposals"]
    assert impact["at_risk"] == ["CAR-1"] and impact["new_times"]["if_bag.airport_exit"] == "2027-01-15T21:00:00+09:00"
    # 예제 택시·리무진 운임을 후보로 쓰지 않는다(모델이 예제 ID를 골라도 검증에서 막혀 보류)
    assert step["shown"]["alternatives"] == [] and not api._S["state"].alternatives
    assert trip["taxi_airports"] == {"FLT-1": "CJU"}  # 홈이 공항 택시 견적으로 안내할 근거


def pending_trip(overnight_offset=None):
    state = build_trip(load_trip_state(), cards(), {c.id: {} for c in cards()})
    flight = next(i for i in state.items if i.type == "flight")
    flight.depart = "2027-01-15T09:30:00+09:00"
    state.items.extend([
        flight.model_copy(update={"id": "NEXT", "depart": "2027-01-16T09:30:00+09:00",
                                  "arrive": "2027-01-16T10:40:00+09:00"}),
        flight.model_copy(update={"id": "OTHER", "flight": "KE1209"}),
    ])
    flights = [item for item in state.items if item.type == "flight"]
    if overnight_offset:
        for day, item in enumerate(flights[:2], start=14):
            item.depart = f"2027-01-{day}T23:00:00{overnight_offset}"
            item.arrive = f"2027-01-{day + 1}T01:00:00{overnight_offset}"
    for i, item in enumerate(flights):
        before = datetime.fromisoformat(item.arrive)
        delay = event(trip_id=state.trip_id, event_id=f"E{i}", source_record_id=f"r{i}", sender_verified=True,
                      flight=item.flight, before=before, after=before + timedelta(hours=2))
        gate_in(delay, state)
        state.proposals.append(Proposal(proposal_id=f"P{i}", alternative_id="ALT-TAXI", source_event_id=delay.event_id))
    state.proposals.append(Proposal(proposal_id="missing", alternative_id="ALT-TAXI", source_event_id="unknown"))
    state.proposals.append(Proposal(proposal_id="done", alternative_id="ALT-TAXI", source_event_id="E0", status="approved"))
    return {"state": state, "gmail": True, "steps": [], "events": {}}


@pytest.mark.parametrize(("text", "expected"), [
    ("2027년 1월 15일 RR901편이 결항되었습니다.", "P0"),
    ("운항일: 2027-01-16\nRR901편이 결항되었습니다.", "P1"),
    ("2027년 1월 17일 RR901편이 결항되었습니다.", "unrelated"),
    ("RR901편이 결항되었습니다.", None),
    ("RR901편이 결항되었습니다.\n2027년 1월 15일 기준 정보", None),
    ("RR901편이 결항되었습니다. 환불 기한은 2027년 1월 15일입니다.", None),
    ("2027년 1월 15일 RR901편과 KE1209편이 결항되었습니다.", None),
    ("Flight RR901 on January 15, 2027 was cancelled.", "P0"),
    ("2027년 1월 15일 및 1월 16일 RR901편이 결항되었습니다.", None),
    ("2027년 2월 30일 RR901편이 결항되었습니다.", None),
    # #265: 회신에 인용된 예전 지연·예약 문구는 새 결항을 가리지 않고, 인용에만 있는 결항은 결항이 아니다
    (f"2027년 1월 15일 RR901편이 결항되었습니다.\n> {DELAY.text.splitlines()[1]}", "P0"),
    ("2027년 1월 15일 RR901편이 결항되었습니다.\n> 예약이 확정되었습니다.", "P0"),
    ("2027년 1월 15일 RR901편이 결항되었습니다.\n1월 14일 (목) 오후 2:15, 고객님 작성:\n> " + DELAY.text.splitlines()[1], "P0"),
    # '…작성:'/'wrote:' 아래에 기호 없이 예전 메일이 이어지는 형식(재리뷰 P1): 예전 지연이 새 결항을 가리지 않고,
    # 예전 결항이 지금 제안을 철회하지 않는다
    ("2027년 1월 15일 RR901편이 결항되었습니다.\n1월 14일 (목) 오후 2:15, 고객님 작성:\n" + DELAY.text.splitlines()[1], "P0"),
    ("2027년 1월 15일 RR901편이 결항되었습니다.\nOn Thu, Jan 14, 2027 at 2:15 PM Customer wrote:\n" + DELAY.text.splitlines()[1],
     "P0"),
    ("문의 감사합니다.\n1월 14일 (목) 오후 2:15, 고객님 작성:\n2027년 1월 15일 RR901편이 결항되었습니다.", "unrelated"),
    ("Thanks.\nOn Thu, Jan 14, 2027 at 2:15 PM Customer wrote:\n2027년 1월 15일 RR901편이 결항되었습니다.", "unrelated"),
    (f"> {DELAY.text.splitlines()[1]}\n2027년 1월 15일 RR901편이 결항되었습니다.", "P0"),  # 인용 뒤에 새로 쓴 결항
    ("2027년 1월 15일 RR901편이 결항되었습니다.\n-----Original Message-----\n" + DELAY.text.splitlines()[1], "P0"),
    # 전달 메일: 전달한 새 결항은 읽고 그 안에 인용된 예전 지연은 뺀다(리뷰 P2)
    ("---------- Forwarded message ---------\n보낸사람: 항공사\n2027년 1월 15일 RR901편이 결항되었습니다.\n> "
     + DELAY.text.splitlines()[1], "P0"),
    ("문의 감사합니다.\n> 2027년 1월 15일 RR901편이 결항되었습니다.", "unrelated"),
    ("2027년 1월 15일 RR901편 결항 시 전액 환불됩니다.", "unrelated"),
])
def test_cancellation_only_withdraws_the_matching_days_proposal(monkeypatch, text, expected):
    s = pending_trip()
    monkeypatch.setenv("REROUTE_MODE", "cached")
    monkeypatch.setattr(gmail_api, "received", lambda: [mail("cancel", "결항", text, 4)])
    api._gmail_news(s, None)
    api._gmail_news(s, None)
    for p in s["state"].proposals:
        if p.proposal_id == "done":
            assert p.status == "approved"
        else:
            assert p.status == ("withdrawn" if p.proposal_id == expected else "pending_approval")
    # 결항이 확정된 도착편은 택시 승인도 막힌다(#265)
    assert bool(s.get("cancelled_arrivals")) == (expected in ("P0", "P1"))
    if expected == "unrelated":
        assert not s["steps"]  # 다른 운항일
    else:
        assert [(step["decision"], step["llm_calls"]) for step in s["steps"]] == [("hold", 0)]


def test_reply_subject_and_forward_are_read_as_new_mail():
    state = build_trip(load_trip_state(), cards(), {c.id: {} for c in cards()})
    reply = mail("re", "", "2027년 1월 15일 RR901편이 결항되었습니다.\n> 예약이 확정되었습니다.").model_copy(
        update={"subject": "Re: [ReRoute 테스트] 항공권 예약 확정"})
    assert gmail.to_event(reply, state)[0].type == "flight_cancelled"  # 회신 제목의 "예약 확정"은 예전 메일 제목
    forward = mail("fwd", "Fwd: 지연", "이거 봐\n---------- Forwarded message ---------\n> " + DELAY.text.splitlines()[1])
    assert gmail.to_event(forward, state)[0].type == "flight_arrival_changed"  # 전달 메일은 전달한 내용이 소식


@pytest.mark.parametrize(("html", "kind"), [
    # HTML 인용(blockquote)에만 있는 결항은 결항이 아니다(리뷰 P1)
    ("<p>문의 감사합니다.</p><blockquote>2027년 1월 15일 RR901편이 결항되었습니다.</blockquote>", None),
    (f"<div>2027년 1월 15일 RR901편이 결항되었습니다.</div><blockquote><p>{DELAY.text.splitlines()[1]}</p></blockquote>",
     "flight_cancelled"),
    ("<blockquote><blockquote>2027년 1월 15일 RR901편이 결항되었습니다.</blockquote></blockquote><p>감사합니다</p>", None),
])
def test_html_quote_is_not_new_news(html, kind):
    m = EmailMessage()
    m["From"], m["Subject"] = "air@example.com", "Re: 항공권 예약 확정"
    m["Date"], m["Message-ID"] = "Mon, 14 Dec 2026 15:30:00 +0900", "<html-quote@example.com>"
    m["Authentication-Results"] = "mx.example; dkim=pass header.d=example.com"
    m.set_content(html, subtype="html")
    notice = gmail.parse_mail(bytes(m), {"air@example.com": {"label": "항공사"}})
    state = build_trip(load_trip_state(), cards(), {c.id: {} for c in cards()})
    event, _ = gmail.to_event(notice, state)
    assert (event.type if event else None) == kind


def test_cancellation_with_ambiguous_booking_keeps_proposals(monkeypatch):
    s = pending_trip()
    flight = next(i for i in s["state"].items if i.type == "flight")
    s["state"].items.append(flight.model_copy(update={"id": "DUPLICATE"}))
    notice = mail("cancel", "결항", "2027년 1월 15일 RR901편이 결항되었습니다.", 4)
    monkeypatch.setattr(gmail_api, "received", lambda: [notice])
    monkeypatch.setenv("REROUTE_MODE", "cached")
    api._gmail_news(s, None)
    assert s["steps"][0]["decision"] == "hold"
    assert all(p.status != "withdrawn" for p in s["state"].proposals)
    assert not s.get("cancelled_arrivals")


@pytest.mark.parametrize(("verified", "expected"), [(True, ["P0"]), (False, [])])
def test_airport_cancellation_checks_source_and_local_flight_day(monkeypatch, verified, expected):
    s = pending_trip()
    cancellation = event(source="kac", type="flight_cancelled", trip_id=s["state"].trip_id,
                         before=datetime(2027, 1, 14, 16, tzinfo=UTC), after=None, sender_verified=verified)
    monkeypatch.setattr(gmail_api, "news", lambda _: [cancellation])
    monkeypatch.setenv("REROUTE_MODE", "cached")
    api._gmail_news(s, None)
    assert [p.proposal_id for p in s["state"].proposals if p.status == "withdrawn"] == expected
    flight = next(i for i in s["state"].items if i.type == "flight")
    assert s.get("cancelled_arrivals", set()) == ({flight.id} if verified else set())


@pytest.mark.parametrize("offset", ["+09:00", "-08:00"])
def test_cancellation_matches_local_departure_then_withdraws_arrival_proposal(monkeypatch, offset):
    s = pending_trip(offset)
    state = s["state"]
    # 두 예약의 지연 제안은 각각 15일과 16일 도착을 기준으로 기록되어 있다.
    notice = mail("cancel", "결항", "2027년 1월 15일 RR901편이 결항되었습니다.", 4)
    monkeypatch.setattr(gmail_api, "received", lambda: [notice])
    monkeypatch.setenv("REROUTE_MODE", "cached")
    api._gmail_news(s, None)
    assert [p.proposal_id for p in state.proposals if p.status == "withdrawn"] == ["P1"]
    assert s["cancelled_arrivals"] == {"NEXT"}


def test_cancellation_without_booked_departure_is_held(monkeypatch):
    s = pending_trip()
    for item in s["state"].items:
        if item.type == "flight":
            del item.depart
    notice = mail("cancel", "결항", "2027년 1월 15일 RR901편이 결항되었습니다.", 4)
    monkeypatch.setattr(gmail_api, "received", lambda: [notice])
    monkeypatch.setenv("REROUTE_MODE", "cached")
    api._gmail_news(s, None)
    assert s["steps"][0]["decision"] == "hold"
    assert all(p.status != "withdrawn" for p in s["state"].proposals)


def test_overnight_booking_uses_the_selected_arrival_and_keeps_departure():
    from reroute.trip_history import Itinerary

    state = build_trip(load_trip_state(), cards(), {c.id: {} for c in cards()})
    item = next(i for i in state.items if i.type == "flight")
    item.arrive = "2027-01-16T01:00:00+09:00"
    overnight = mail("late", "항공권 예약 확정",
                     f"{HEAD}{FLIGHT}\n출발: 2027년 1월 15일 23:00\n도착: 2027년 1월 16일 01:00")
    booked = gmail_api.trip_booking([BOOKINGS[0], overnight], state)
    assert booked["depart"] == item.depart == "2027-01-15T23:00:00+09:00"
    saved = Itinerary.capture({"state": state, "created_at": overnight.received_at})
    restored = load_trip_state()
    Itinerary.model_validate_json(saved.model_dump_json()).restore(restored)
    assert next(i for i in restored.items if i.type == "flight").depart == item.depart
    assert gmail_api.trip_booking([BOOKINGS[0]], restored) is None


def test_broken_model_json_holds_the_mail_instead_of_failing_the_trip(gmail_trip, monkeypatch):
    # 실제 배포에서 모델이 JSON 뒤에 글자를 더 붙여(Extra data) GET /trip이 매번 500이 됐다.
    # 그 메일은 보류로 남고 여행은 열리며, 다음 요청에서 같은 메일로 모델을 다시 부르지 않는다.
    from langchain.agents.structured_output import StructuredOutputValidationError
    from langchain_core.messages import AIMessage

    from reroute.agent import agent

    calls = []

    class Broken:
        def invoke(self, *a, **k):
            calls.append(1)
            raise StructuredOutputValidationError("AgentOutput", ValueError("Extra data"), AIMessage(content="{}{}"))

    client, inbox = gmail_trip
    data = client.get("/bookings").json()
    assert client.post("/trip", json={"selected": {c["id"]: {} for c in data["cards"]}}).is_success
    api._S["state"].traveler["checked_bag"] = True  # 수하물 질문 없이 모델까지 가게
    monkeypatch.setattr(agent, "build_agent", lambda *a, **k: Broken())
    # 마감(21:00)을 넘기는 지연이라 관문을 지나 모델까지 간다
    inbox.append(mail("mail-late", "RR901편 제주 도착 예정 시각 변경 안내",
                      "[ReRoute 연동 테스트]\n2027년 1월 15일 RR901편 제주 도착 예정 시각이 10:40에서 20:40으로 변경되었습니다.", 2))
    trip = client.get("/trip")
    assert trip.status_code == 200 and calls == [1]
    assert trip.json()["steps"][-1]["decision"] == "hold"
    assert client.get("/trip").status_code == 200 and calls == [1]


# 실제 서비스 메일함: 사용자가 정한 기간으로 고르고, 지역 이름표·테스트 표식 없이 서명된 메일만 받는다
OSAKA_FLIGHT = "편명: 7C1301 인천(ICN) → 오사카 간사이(KIX)"
OSAKA_ARRIVE = "도착: 2027년 3월 2일 11:20"
OSAKA = [gmail.Mail(record_id="mail-kix", sender="미확인 발신자", verified=False, signed=True, subject="항공권 예약 확정",
                    text=f"{OSAKA_FLIGHT}\n{OSAKA_ARRIVE}", received_at=datetime(2026, 11, 1, tzinfo=UTC)),
         gmail.Mail(record_id="mail-usj", sender="미확인 발신자", verified=False, signed=True, subject="입장권 예매 완료",
                    text="유니버설 스튜디오 재팬\n입장: 2027년 3월 3일 09:00", received_at=datetime(2026, 11, 2, tzinfo=UTC))]
OSAKA_READINGS = {
    "mail-kix": bx.Reading(kind="flight", title=v("7C1301", OSAKA_FLIGHT), date=v("2027년 3월 2일", OSAKA_ARRIVE),
                           time=v("11:20", OSAKA_ARRIVE), location=v("오사카 간사이(KIX)", OSAKA_FLIGHT), flight=v("7C1301", OSAKA_FLIGHT)),
    "mail-usj": bx.Reading(kind="ticket", title=v("유니버설 스튜디오 재팬", "유니버설 스튜디오 재팬"),
                           date=v("2027년 3월 3일", "입장: 2027년 3월 3일 09:00"), time=v("09:00", "입장: 2027년 3월 3일 09:00")),
}


def test_user_period_picks_bookings_anywhere():
    template = load_trip_state()
    inside = {c.id: c.status for c in bx.cards_for(OSAKA, OSAKA_READINGS, template, (date(2027, 3, 1), date(2027, 3, 4)))}
    assert inside == {"mail-kix": "sure", "mail-usj": "sure"}  # 제주가 아니어도 기간 안이면 확실
    early = {c.id: c.status for c in bx.cards_for(OSAKA, OSAKA_READINGS, template, (date(2027, 3, 1), date(2027, 3, 2)))}
    assert early == {"mail-kix": "sure", "mail-usj": "excluded"}


def test_other_airport_trip_borrows_no_example_data():
    cards = bx.cards_for(OSAKA, OSAKA_READINGS, load_trip_state(), (date(2027, 3, 1), date(2027, 3, 4)))
    trip = build_trip(load_trip_state(), cards, {c.id: {} for c in cards})
    assert not {i.id for i in trip.items} & {i.id for i in load_trip_state().items}  # 제주 예제 운영 정보 없음
    assert not trip.legs and {i.type for i in trip.items} == {"appointment", "ticket"}


def test_signed_mail_is_kept_without_test_marker(monkeypatch):
    monkeypatch.setattr(gmail_api, "_received", {})
    spoofed = OSAKA[0].model_copy(update={"record_id": "mail-spoof", "signed": False})
    vendor = OSAKA[1].model_copy(update={"record_id": "mail-vendor", "item": "CAR-1"})  # 서명은 있지만 등록 발신자가 아님
    gmail_api._keep([*OSAKA, spoofed, vendor])
    assert set(gmail_api._received) == {"mail-kix", "mail-usj", "mail-vendor"}
    assert gmail_api._received["mail-vendor"].item is None  # 업체 회신으로 믿지 않는다


def test_bookings_period_is_validated(gmail_trip):
    client, _ = gmail_trip
    assert client.get("/bookings", params={"start": "2027-01-16", "end": "2027-01-14"}).status_code == 422
    assert client.get("/bookings", params={"start": "2027-01-14"}).status_code == 422
    cards = client.get("/bookings", params={"start": "2027-01-14", "end": "2027-01-15"}).json()["cards"]
    assert {c["status"] for c in cards} == {"sure"}
    cards = client.get("/bookings", params={"start": "2027-02-01", "end": "2027-02-03"}).json()["cards"]
    assert {c["status"] for c in cards} == {"excluded"}


def test_trip_name_is_destination_and_first_day_not_mail_subject():
    from datetime import UTC, datetime

    from reroute.trip_history import Itinerary

    state = build_trip(load_trip_state(), cards(), {c.id: {} for c in cards()})
    saved = Itinerary.capture({"state": state, "created_at": datetime(2026, 12, 21, tzinfo=UTC)})
    first = min(v for i in state.items for k in ("at", "depart", "arrive") if isinstance(v := getattr(i, k, None), str))
    assert saved.label == f"제주 여행 · {first[:10].replace('-', '.')}"  # 받은 날(12/21)·편명·메일 제목이 아님
    for item in state.items:
        if item.type == "flight":
            item.status = "cancelled"
    created = {"state": state, "created_at": datetime(2026, 12, 21, tzinfo=UTC)}
    assert Itinerary.capture(created).label.startswith("내 여행 · ")
    # 렌터카·숙소만 남아도 그 날짜를 쓰고, 남은 일정이 없으면 만든 날 대신 날짜 미정
    car = next(i for i in state.items if i.type == "rental")
    for field in ("pickup_at", "checkin_at", "checkin_until"):
        state.items = [car.model_copy(update={"pickup_at": None, field: "2027-01-15T19:00:00+09:00"})]
        assert Itinerary.capture(created).label == "내 여행 · 2027.01.15"
    state.items = []
    assert Itinerary.capture(created).label == "내 여행 · 날짜 미정"


def test_trip_name_survives_odd_times_round_trips_and_reopening():
    from datetime import UTC, datetime

    from reroute.trip_history import Itinerary

    created = datetime(2026, 12, 21, tzinfo=UTC)
    state = build_trip(load_trip_state(), cards(), {c.id: {} for c in cards()})
    outbound = next(i for i in state.items if i.type == "flight")
    back = outbound.model_copy(update={"id": "FLT-BACK", "location": "GMP", "arrival_airport": "GMP",
                                       "depart": "2027-01-16T18:00:00+09:00", "arrive": "2027-01-16T19:10:00+09:00"})
    state.items.insert(0, back)  # 돌아오는 편이 목록 앞에 있어도
    next(i for i in state.items if i.type != "flight").at = ""  # 빈 시각이 있어도 저장된다
    saved = Itinerary.capture({"state": state, "created_at": created})
    assert saved.label.startswith("제주 여행 · ")

    # 예전 자동 이름은 다시 열어도 새 규칙으로 바뀌고, 사용자가 붙인 이름은 그대로 남는다
    old = saved.model_copy(update={"label": "렌터카 예약 확정 안내 (HL-0115) · 2026.12.21"})
    session = {"state": state, "created_at": created, "label": old.label, "named": old.named}
    assert Itinerary.capture(session).label.startswith("제주 여행 · ")
    named = Itinerary.capture({**session, "label": "가족 여행 · 2026.12.21", "named": True})
    assert named.label == saved.label.replace("제주 여행", "가족 여행") and named.named  # 이름은 그대로, 만든 날은 떠나는 날로
    assert Itinerary.model_validate_json(named.model_dump_json()).named


def test_item_added_after_a_quiet_delay_is_calculated(gmail_trip):
    """늦는 일정이 없어 조용히 넘긴 지연도, 나중에 넣은 일정이 늦으면 화면과 채팅에 나온다."""
    client, inbox = gmail_trip
    data = client.get("/bookings").json()
    client.post("/trip", json={"selected": {c["id"]: {} for c in data["cards"]}})
    inbox.append(DELAY)
    assert client.get("/trip").json()["steps"][-1]["decision"] == "silent_no_impact"
    r = client.post("/items", json={"name": "점심", "at": "2027-01-15T12:10:00+09:00"})
    assert r.status_code == 200, r.text
    lunch = r.json()["trip"]["items"][-1]["id"]
    step = r.json()["trip"]["steps"][-1]
    assert step["shown"]["impact"]["at_risk"] == [lunch] and step["decision"] == "intervene"
    assert "기존 이동 제안" not in r.json()["message"]
    for text in ("점심 상태 알려줘", "내 일정에 문제 있어?"):
        assert "영향 있는 일정: 점심" in client.post("/chat", json={"text": text}).json()["reply"], text
    assert client.delete(f"/items/{lunch}").status_code == 200
    view = client.get("/trip").json()
    assert not (view["steps"][-1]["shown"]["impact"] or {}).get("at_risk")
    assert "점심" not in client.post("/chat", json={"text": "내 일정에 문제 있어?"}).json()["reply"]
    client.post("/options", json={"max_extra_cost": 50000})  # 취향만 바꿔도 사라진 위험이 살아나지 않는다
    assert client.get("/trip").json()["steps"][-1]["decision"] != "intervene"


def test_claim_outside_rental_hours_is_settled_without_asking(gmail_trip):
    client, _ = gmail_trip
    data = client.get("/bookings").json()
    client.post("/trip", json={"selected": {c["id"]: {} for c in data["cards"]}})
    car = next(i for i in api._S["state"].items if i.type == "rental")
    car.opens = "08:00"
    reply = client.post("/chat", json={"text": "렌터카 11시 40분에서 1시 30분으로 바꿨어"}).json()["reply"]
    assert "13:30" in reply and "인가요" not in reply
    assert api._S["provenance"][car.id]["claimed"]["value"][11:16] == "13:30"
    asked = client.post("/chat", json={"text": "렌터카 11시에서 9시로 바꿨어"}).json()["reply"]
    assert "오전 9시인가요" in asked or "09:00" in asked
    assert "인가요" not in client.post("/chat", json={"text": "렌터카 2시간 늦게 바꿨어"}).json()["reply"]
    assert api._S["provenance"][car.id]["claimed"]["value"][11:16] != "02:00"
