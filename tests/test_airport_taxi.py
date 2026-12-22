"""실제 키·메일 없이 카카오 편도 비교와 승인 경계를 검증한다."""

from datetime import datetime, timedelta
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient

from reroute import api, flight_monitor, gmail_api, kac, trip_history
from reroute.pipeline import routes
from reroute.tools.loader import load_trip_state

NOW = datetime.fromisoformat("2027-05-24T17:50:00+09:00")


@pytest.fixture
def room(monkeypatch):
    state = load_trip_state()
    state.alternatives = []
    state.items[0].arrival_airport = "CJU"
    state.items[2].location = state.items[3].id
    state.plan = ["FLT-1", "HTL-1", "APT-1"]
    state.traveler.update(max_transfers=0, max_extra_cost=10000)
    state.items[2].at = state.items[3].checkin_until = "2027-05-24T18:51:00+09:00"
    session = {"state": state, "scenario_id": "custom", "gmail": True, "clock": "gmail", "mode": "cached",
               "onboarded": True, "seq": 0, "steps": [], "chat": [], "cards": {}, "created_at": NOW}
    monkeypatch.setattr(api, "_S", session)
    monkeypatch.setattr(gmail_api, "received", list)
    monkeypatch.setattr(api, "_now", lambda _: NOW)
    monkeypatch.setattr(routes, "clock", lambda: NOW)
    monkeypatch.setenv("REROUTE_KAKAO_REST_KEY", "fake-key-for-test")
    monkeypatch.setattr(routes, "allowed", lambda: True)
    monkeypatch.setenv("REROUTE_DAILY_MAP_CALLS", "200")
    monkeypatch.delenv("REROUTE_PUBLIC", raising=False)
    monkeypatch.delenv("RENDER_EXTERNAL_URL", raising=False)
    requests = []
    summary = {"duration": 1801, "fare": {"taxi": 9000, "toll": 1000}}

    def get(url, **kwargs):
        requests.append((url, kwargs))
        return httpx.Response(200, request=httpx.Request("GET", url), json={"routes": [{"summary": summary}]})

    monkeypatch.setattr(routes.httpx, "get", get)
    body = {"trip_id": state.trip_id, "flight_id": "FLT-1", "airport": "CJU", "destination_id": "HTL-1",
            "destination": {"latitude": 33.48, "longitude": 126.53}, "confirmed": True}
    return TestClient(api.app), body, requests, summary, state


@pytest.fixture
def airport_report(room, monkeypatch):
    """공항 감시 결과만 바꾼다. 여행 조회와 승인 모두 실제 운항정보 처리 경로를 거친다."""
    client, body, _, _, state = room
    flight = state.items[0]
    state.items[2].at = state.items[3].checkin_until = "2027-05-24T20:30:00+09:00"
    booking = {"flight": flight.flight, "depart": "2027-05-24T16:55:00+09:00", "arrive": flight.arrive,
               "departure_airport": "GMP", "location": "CJU"}
    api._S.update(gmail_booking=booking, events={})
    job = kac.Watch(flight=kac.Flight.booking(booking))
    monkeypatch.setenv("REROUTE_MODE", "cached")
    monkeypatch.setattr(flight_monitor, "active", SimpleNamespace(read=lambda f: job if f == job.flight else None))
    monkeypatch.setattr(flight_monitor, "clock", lambda: NOW)

    def report(minute, delay, status=None):
        arrival = job.flight.arrive + timedelta(minutes=delay) if delay is not None else None
        job.report = kac.Report(checked=NOW + timedelta(minutes=minute), arrival=arrival,
                                status=status or ("delayed" if delay else "scheduled"))

    return client, body, report


@pytest.mark.parametrize(("delay", "expected", "arrive"), [(120, "excluded", "20:51"), (60, "pending", "19:51")])
def test_renewed_delay_before_taxi_approval(airport_report, delay, expected, arrive):
    client, body, report = airport_report
    report(-2, delay)
    client.get("/trip")
    report(-1, 30)
    quote = client.post("/airport-taxi", json=body).json()
    assert quote["status"] == "pending" and "19:21" in quote["estimate"]["arrive"]
    report(0, delay)  # 이전과 같은 도착 시각이지만 다시 늦어진 새 소식
    ref = {"quote_id": quote["quote_id"]}
    response = client.post("/airport-taxi", json=ref)
    assert response.status_code == 409
    result = response.json()
    assert result["status"] == expected and arrive in result["estimate"]["arrive"]
    assert "airport_taxi" not in result["trip"]
    assert len({step["after_event"] for step in result["trip"]["steps"]}) == 3
    assert client.post("/airport-taxi", json=ref).status_code == 409
    if expected == "pending":
        assert result["quote_id"] != quote["quote_id"]
        approved = client.post("/airport-taxi", json={"quote_id": result["quote_id"]})
        assert approved.json()["status"] == "approved"
    else:
        assert "체크인 마감 초과" in result["reason"] and "quote_id" not in result


def test_return_to_schedule_keeps_receipt_but_invalidates_old_price(airport_report):
    client, body, report = airport_report
    report(-2, 30)
    quote = client.post("/airport-taxi", json=body).json()
    assert client.post("/airport-taxi", json={"quote_id": quote["quote_id"]}).json()["status"] == "approved"
    report(-1, None)  # 도착 시각이 비어 있으면 정시 복귀로 추정하지 않는다
    assert "airport_taxi" in client.get("/trip").json()
    report(0, 0)
    trip = client.get("/trip").json()
    assert "airport_taxi" not in trip and "다시 조회" in trip["airport_taxi_notice"]
    assert api._S["airport_taxi"].cost == 10000
    assert len(trip["steps"]) == 2
    assert "18:20" in client.post("/airport-taxi", json=body).json()["estimate"]["depart"]


def test_return_to_schedule_with_delayed_remark(airport_report):
    client, body, report = airport_report
    report(-2, 120)
    assert len(client.get("/trip").json()["steps"]) == 1
    report(-1, 0, "delayed")
    assert len(client.get("/trip").json()["steps"]) == 2
    assert "18:20" in client.post("/airport-taxi", json=body).json()["estimate"]["depart"]
    report(0, 0, "delayed")
    assert len(client.get("/trip").json()["steps"]) == 2


def test_airport_ignores_repeats_and_older_reports(airport_report):
    client, body, report = airport_report
    report(-4, 0)
    assert not client.get("/trip").json()["steps"]
    report(-3, 30)
    client.get("/trip")
    report(-1, 30)
    assert len(client.get("/trip").json()["steps"]) == 1
    report(-2, 90)
    quote = client.post("/airport-taxi", json=body).json()
    assert len(quote["trip"]["steps"]) == 1 and "18:50" in quote["estimate"]["depart"]
    report(0, None, "cancelled")
    result = client.post("/airport-taxi", json={"quote_id": quote["quote_id"]})
    assert result.status_code == 409 and "결항" in result.json()["message"]


def test_return_to_schedule_after_restoring_approved_taxi(airport_report):
    client, body, report = airport_report
    report(-2, 30)
    quote = client.post("/airport-taxi", json=body).json()
    client.post("/airport-taxi", json={"quote_id": quote["quote_id"]})
    archive = trip_history.Itinerary.capture(api._S)
    assert archive.taxi_arrival.latest == datetime.fromisoformat("2027-05-24T18:30:00+09:00")
    api._S.update(taxi_arrival=archive.taxi_arrival, gmail_seen=set(), steps=[], events={})
    api._S["state"].notified.clear()
    api._S.pop("kac_checked", None)
    report(-3, 0)  # 저장된 정정보다 오래된 조회
    assert "airport_taxi" in client.get("/trip").json()
    report(0, 0)
    restored = client.get("/trip").json()
    assert "airport_taxi" not in restored and "다시 조회" in restored["airport_taxi_notice"]
    assert len(restored["steps"]) == 1


@pytest.mark.parametrize("cancelled", [False, True])
def test_report_changed_during_fare_lookup(airport_report, monkeypatch, cancelled):
    client, body, report = airport_report
    report(-1, 30)
    quote = client.post("/airport-taxi", json=body).json()
    original = routes.taxi_summary

    def update(*args, **kwargs):
        if cancelled:
            report(0, None, "cancelled")
        else:
            report(0, 120)
        return original(*args, **kwargs)

    monkeypatch.setattr(routes, "taxi_summary", update)
    result = client.post("/airport-taxi", json={"quote_id": quote["quote_id"]})
    assert result.status_code == 409 and "airport_taxi" not in result.json()["trip"]
    if cancelled:
        assert "결항" in result.json()["message"]
        assert "결항" in client.post("/airport-taxi", json=body).json()["message"]
    else:
        assert client.post("/airport-taxi", json=body).json()["status"] == "excluded"


def test_one_way_quote_and_approval(room):
    c, data, requests, _, state = room
    quote = c.post("/airport-taxi", json=data).json()
    assert quote["status"] == "pending"
    assert len(requests) == 1
    url, args = requests[0]
    assert url == routes.KAKAO_FUTURE
    assert args["params"] == {"origin": "126.4914,33.5104", "destination": "126.53,33.48", "summary": "true",
                              "departure_time": "202705241820"}
    assert "airport_taxi" not in quote["trip"]
    assert state.alternatives == [] and not state.proposals
    estimate = quote["estimate"]
    assert estimate["traffic_basis"] == "forecast"
    assert estimate["minutes"] == 31 and estimate["cost"] == 10000 and estimate["toll"] == 1000
    assert "18:51" in estimate["arrive"] and "정각" in quote["reason"]
    assert "추천(" not in quote["reason"]
    assert estimate["source"] == "kakao_mobility" and estimate["checked_at"] == NOW.isoformat()
    ref = {"quote_id": quote["quote_id"]}
    done = c.post("/airport-taxi", json=ref)
    assert done.is_success and done.json()["trip"]["airport_taxi"] == estimate
    assert c.post("/airport-taxi", json=ref).status_code == 409
    assert len(requests) == 2
    saved = trip_history.Itinerary.capture(api._S).model_dump_json()
    restored = trip_history.Itinerary.model_validate_json(saved)
    assert restored.airport_taxi.model_dump(mode="json") == estimate
    original = load_trip_state()
    restored.restore(original)
    assert not original.alternatives
    for secret in ("fake-key-for-test", "126.53", "33.48", "quote_id"):
        assert secret not in saved + done.text


def test_traffic_basis_change_even_with_same_cost_requires_approval(room, monkeypatch):
    c, body, requests, _, _ = room
    now = NOW + timedelta(minutes=19)
    monkeypatch.setattr(api, "_now", lambda _: now)
    monkeypatch.setattr(routes, "clock", lambda: now)
    quote = c.post("/airport-taxi", json=body).json()
    assert quote["estimate"]["traffic_basis"] == "forecast"
    now += timedelta(minutes=1)
    response = c.post("/airport-taxi", json={"quote_id": quote["quote_id"]})
    assert response.status_code == 409
    assert response.json()["estimate"]["traffic_basis"] == "current"
    assert [url for url, _ in requests] == [routes.KAKAO_FUTURE, routes.KAKAO]
    assert "departure_time" not in requests[1][1]["params"]
    assert "airport_taxi" not in response.json()["trip"]


@pytest.mark.parametrize("change", ["delay", "cancelled", "removed", "airport", "number", "legacy"])
def test_saved_estimate_requires_recheck_after_flight_change(room, change):
    c, body, requests, _, state = room
    ref = c.post("/airport-taxi", json=body).json()["quote_id"]
    assert c.post("/airport-taxi", json={"quote_id": ref}).json()["status"] == "approved"
    flight = state.items[0]
    if change == "delay":
        state.notified.append({"event_id": "delay", "revision": 1, "key": {
            "trip_id": state.trip_id, "flight": flight.flight, "flight_date": "2027-05-24",
            "after": "2027-05-24T21:00:00+09:00"}})
    elif change == "cancelled":
        api._S["cancelled_arrivals"] = {flight.id}
    elif change == "removed":
        flight.status = "cancelled"
    elif change == "airport":
        flight.arrival_airport = "GMP"
    elif change == "number":
        flight.flight = "RR123"
    else:
        api._S["airport_taxi"].flight_arrival = None
    current = c.get("/trip").json()
    assert "airport_taxi" not in current and "다시 조회" in current["airport_taxi_notice"]
    if change == "cancelled":
        assert "결항" in current["airport_taxi_notice"]
    if change == "delay":
        assert "도착 시각" in current["airport_taxi_notice"]
    assert api._S["airport_taxi"].cost == 10000 and len(requests) == 2


@pytest.mark.parametrize("change, reason", [
    ("time", "체크인 마감 초과"), ("price", "예산 초과"), ("meeting", "지각"),
    ("unknown_leg", "이동 시간 확인"), ("location", "확인 필요"),
])
def test_existing_ground_rules(room, change, reason):
    c, body, _, row, state = room
    if change == "time":
        row["duration"] += 60
    elif change == "price":
        row["fare"]["toll"] += 1
    elif change == "meeting":
        state.items[2].at = "2027-05-24T18:50:00+09:00"
    elif change == "unknown_leg":
        state.items[2].location = "다른 곳"
    else:
        state.items[2].location = None
    result = c.post("/airport-taxi", json=body).json()
    assert result["status"] == "excluded" and reason in result["reason"]
    assert "quote_id" not in result


def test_direct_does_not_report_hotel_arrival(room):
    c, body, _, _, state = room
    state.legs = []  # 약속 직행 뒤 체크인 구간이 없는 별도 여행
    state.items[2].location = "약속 장소"
    body["destination_id"] = "APT-1"
    quote = c.post("/airport-taxi", json=body).json()
    assert "직행" in quote["reason"] and "숙소" not in quote["reason"]
    assert "별도 확인" in quote["note"]
    state.items[2].at = "2027-05-24T18:49:00+09:00"
    changed = c.post("/airport-taxi", json={"quote_id": quote["quote_id"]})
    assert changed.status_code == 409 and "2분 지각" in changed.json()["reason"]
    assert "airport_taxi" not in changed.json()["trip"]


@pytest.mark.parametrize("change", ["same_cost", "minutes", "expired", "budget", "revision", "delay"])
def test_changed_terms_require_new_approval(room, monkeypatch, change):
    c, body, requests, row, state = room
    state.items[2].at = state.items[3].checkin_until = "2027-05-24T19:50:00+09:00"
    first = c.post("/airport-taxi", json=body).json()["quote_id"]
    if change == "same_cost":
        row["fare"].update(taxi=9500, toll=500)
    elif change == "minutes":
        row["duration"] += 60
    elif change == "expired":
        monkeypatch.setattr(api, "_now", lambda _: NOW + timedelta(minutes=5))
    elif change == "budget":
        state.traveler["max_extra_cost"] += 500
    elif change == "revision":
        state.items[3].revision += 1
    else:
        state.notified.append({"event_id": "delay", "revision": 1, "key": {
            "trip_id": state.trip_id, "flight": state.items[0].flight, "flight_date": "2027-05-24",
            "after": "2027-05-24T18:15:00+09:00"}})
    result = c.post("/airport-taxi", json={"quote_id": first})
    assert result.status_code == 409
    revised = result.json()
    assert revised["quote_id"] != first and "airport_taxi" not in revised["trip"]
    assert c.post("/airport-taxi", json={"quote_id": first}).status_code == 409
    assert c.post("/airport-taxi", json={"quote_id": revised["quote_id"]}).json()["status"] == "approved"
    assert len(requests) == 3


@pytest.mark.parametrize("change", ["key", "trip", "airport", "template", "cancelled", "missing_bag", "closed", "demo"])
def test_no_request_without_confirmed_context(room, monkeypatch, change):
    c, body, requests, _, state = room
    if change == "key":
        monkeypatch.delenv("REROUTE_KAKAO_REST_KEY")
    elif change == "trip":
        body["trip_id"] = "other"
    elif change == "airport":
        body["airport"] = "GMP"
    elif change == "template":
        state.items[0].arrival_airport = None
    elif change == "cancelled":
        state.items[3].status = "cancelled"
    elif change == "missing_bag":
        state.traveler["checked_bag"] = None
    elif change == "closed":
        api._S["cancelled_arrivals"] = {"FLT-1"}
    else:
        api._S["scenario_id"] = "S1"
    assert c.post("/airport-taxi", json=body).status_code in (409, 412)
    assert not requests


@pytest.mark.parametrize("bad", [{"confirmed": False}, {"destination": None},
                                {"destination": {"latitude": 0, "longitude": 0}}, {"cost": 1}])
def test_unconfirmed_points_and_client_prices_rejected(room, bad):
    c, body, requests, _, _ = room
    assert c.post("/airport-taxi", json={**body, **bad}).status_code == 422
    assert not requests


@pytest.mark.parametrize("bad", [{"fare": {"taxi": 500}}, {"fare": {"toll": 0}}, {"fare": {"taxi": 0, "toll": 0}},
                                {"fare": {"taxi": True, "toll": 0}}, {"duration": -1}, {"duration": None}])
def test_incomplete_quote_is_not_free_or_sample(room, bad):
    c, body, _, row, _ = room
    row.update(bad)
    result = c.post("/airport-taxi", json=body)
    assert result.status_code == 409 and "estimate" not in result.json()
    assert "42000" not in result.text


def test_failure_on_confirm_never_reuses_quote(room, monkeypatch):
    c, body, _, _, _ = room
    ref = c.post("/airport-taxi", json=body).json()["quote_id"]

    def fail(*args, **kwargs):
        raise httpx.ConnectTimeout("fake-key-for-test")

    monkeypatch.setattr(routes.httpx, "get", fail)
    failed = c.post("/airport-taxi", json={"quote_id": ref})
    assert failed.status_code == 409 and "fake-key-for-test" not in failed.text
    assert c.post("/airport-taxi", json={"quote_id": ref}).status_code == 409
    assert "airport_taxi" not in c.get("/trip").json()


@pytest.mark.parametrize("travel, expected", [(None, "excluded"), (11, "excluded"), (10, "pending")])
def test_meeting_first_checks_onward_hotel_leg(room, travel, expected):
    c, body, _, _, state = room
    state.plan = ["FLT-1", "APT-1", "HTL-1"]
    state.items[3].checkin_until = "2027-05-24T20:01:00+09:00"
    state.legs[-1]["travel_min"] = travel
    result = c.post("/airport-taxi", json={**body, "destination_id": "APT-1"}).json()
    assert result["status"] == expected
    assert ("quote_id" in result) == (expected == "pending")


def test_confirmed_point_is_bound_to_the_destination(room):
    c, body, requests, _, state = room
    state.items[3].place_coords = dict(body["destination"])
    first = c.post("/airport-taxi", json=body).json()
    state.items[3].place_coords["latitude"] = 33.5
    result = c.post("/airport-taxi", json={"quote_id": first["quote_id"]})
    assert result.status_code == 409 and len(requests) == 1
    assert "airport_taxi" not in result.json()["trip"]


def test_no_shared_public_session(room, monkeypatch):
    c, body, requests, _, _ = room
    monkeypatch.setenv("REROUTE_PUBLIC", "1")
    assert c.post("/airport-taxi", json=body).status_code == 403
    assert not requests


def test_approval_respects_shared_map_limit(room, monkeypatch):
    c, body, requests, _, _ = room
    monkeypatch.setenv("REROUTE_DAILY_MAP_CALLS", "1")
    first = c.post("/airport-taxi", json=body).json()
    result = c.post("/airport-taxi", json={"quote_id": first["quote_id"]})
    assert result.status_code == 409 and "한도" in result.json()["message"]
    assert "airport_taxi" not in result.json()["trip"] and len(requests) == 1


def test_disabled_map_gate_makes_no_request(room, monkeypatch):
    c, body, requests, _, _ = room
    monkeypatch.setattr(routes, "allowed", lambda: False)
    assert c.post("/airport-taxi", json=body).status_code == 409
    assert not requests


def test_no_route_cannot_approve_even_with_a_summary(room, monkeypatch):
    c, body, _, summary, _ = room
    def get(url, **kwargs):
        return httpx.Response(200, request=httpx.Request("GET", url),
                              json={"routes": [{"result_code": 1, "summary": summary}]})
    monkeypatch.setattr(routes.httpx, "get", get)
    result = c.post("/airport-taxi", json=body)
    assert result.status_code == 409 and "estimate" not in result.json()


def test_destination_edit_discards_manual_coordinates_before_lookup(room):
    c, body, requests, _, state = room
    first = c.post("/airport-taxi", json=body).json()
    state.items[3].location = "바뀐 숙소 주소"
    result = c.post("/airport-taxi", json={"quote_id": first["quote_id"]})
    assert result.status_code == 409 and "목적지" in result.json()["message"]
    assert "quote_id" not in result.json() and len(requests) == 1


def _ask(c, text="공항에서 숙소까지 택시비 얼마야?", **extra):
    answer = c.post("/chat", json={"text": text, **extra})
    assert answer.status_code == 200, answer.text
    assert answer.json()["llm_calls"] == 0
    return answer.json()["trip"]["chat"][-1]


def _confirm(c, msg, ok=True, status=200):
    response = c.post("/chat/confirm", json={"card_id": msg["card"]["card_id"], "ok": ok})
    assert response.status_code == status, response.text
    return response.json()["trip"]["chat"][-1]


@pytest.mark.parametrize("gmail", [True, False])
def test_chat_taxi_route_then_save_and_read(room, gmail, monkeypatch):
    c, body, requests, _, state = room
    if not gmail:
        api._S.pop("gmail")
        api._S["clock"] = "live"
        monkeypatch.setattr(gmail_api, "received", lambda: pytest.fail("메일 조회 금지"))
        monkeypatch.setattr(gmail_api, "pending_airport_change", lambda *_: pytest.fail("메일 감시 연결 없음"))
    assert c.get("/trip").json()["taxi_airports"] == {"FLT-1": "CJU"}
    state.items[3].place_coords = body["destination"]
    prompt = _ask(c)
    assert "예상 요금 조회" in prompt["card"]["buttons"] and not requests
    assert "_context" not in prompt["card"]
    assert c.post("/chat/confirm", json={"card_id": prompt["card"]["card_id"]}).status_code == 422
    quote = _confirm(c, prompt)
    for text in ("10,000원", "18:51", "카카오모빌리티", "통행료 1,000원", "해솔 스테이"):
        assert text in quote["text"]
    assert len(requests) == 1 and not api._S.get("airport_taxi")
    assert "quote_id" not in str(quote)
    assert "저장했어요" in _confirm(c, quote)["text"] and len(requests) == 2
    assert api._S["airport_taxi"].cost == 10000
    assert c.post("/chat/confirm", json={"card_id": quote["card"]["card_id"], "ok": True}).status_code == 404
    assert "10,000원" in _ask(c, "저장한 택시 견적 보여줘")["text"]
    state.items[3].revision += 1
    expired = _ask(c, "저장한 택시 견적 보여줘")["text"]
    assert "목적지" in expired and "10,000원" not in expired and len(requests) == 2


@pytest.mark.parametrize("venue", ["공항 카페", "새 약속"])
def test_slack_meeting_only_becomes_taxi_destination_after_user_approval(room, monkeypatch, venue):
    from threading import Event

    from reroute.pipeline import slack_source, slack_watch

    c, body, requests, _, state = room
    api._S.pop("gmail")
    api._S.update(clock="live", events={})
    state.items, state.plan, state.legs = [state.items[0]], ["FLT-1"], []
    state.traveler["must_keep"] = []
    monkeypatch.delenv("REROUTE_SLACK_LIVE", raising=False)
    watch = api._S["slack_watch"] = slack_watch.Watch()
    watch.channel = slack_source.Channel("C123", "제주여행")
    watch.generation, watch.signal = "start", Event()
    watch.changes.append({"event_id": "cafe", "item_id": None, "item": venue, "change": "new",
                          "after": "2027-05-24T20:00:00+09:00", "status": "confirmed"})
    watch.proofs["cafe"] = {"source": "C123/cafe", "at": NOW, "alias": "동행자B", "quote": "8시로 하자"}
    searches = []

    def search(query):
        searches.append(query)
        return [("공항 카페 · 제주시 예제길 10", body["destination"])]

    monkeypatch.setattr(routes, "taxi_places", search)
    question = "공항에서 약속 장소까지 택시비 얼마야?"
    assert "찾지 못했어요" in _ask(c, question)["text"]
    notice, = c.get("/slack/watch").json()["notices"]
    _confirm(c, notice)
    prompt = _ask(c, question)
    assert not requests and not searches
    if venue == "새 약속":
        assert "정확한 장소명" in prompt["text"] and not prompt["card"]
        return
    assert "공항 카페" in prompt["text"]
    quote = _confirm(c, _confirm(c, prompt))
    assert searches == ["공항 카페"]
    assert "공항 카페" in quote["text"] and len(requests) == 1
    assert "저장했어요" in _confirm(c, quote)["text"] and len(requests) == 2


def test_taxi_without_gmail_rechecks_airport_and_cancellation(room):
    c, body, requests, _, state = room
    api._S.pop("gmail")
    api._S["clock"] = "live"
    flight = state.items[0]
    flight.arrival_airport, flight.destination = None, "gmp"
    body["airport"] = "GMP"
    assert c.get("/trip").json()["taxi_airports"] == {"FLT-1": "GMP"}
    ref = c.post("/airport-taxi", json=body).json()["quote_id"]
    api._S["cancelled_arrivals"] = {flight.id}
    assert not c.get("/trip").json()["taxi_airports"]
    assert c.post("/airport-taxi", json={"quote_id": ref}).status_code == 409
    assert len(requests) == 1 and "airport_taxi" not in api._S


@pytest.mark.parametrize("problem", ["demo", "finished", "public", "no_flight", "no_code", "conflict"])
def test_no_external_taxi_without_personal_trip_and_confirmed_airport(room, monkeypatch, problem):
    c, body, requests, _, state = room
    api._S.pop("gmail")
    api._S["clock"] = "live"
    if problem == "demo":
        api._S["clock"] = "demo"
    elif problem == "finished":
        api._S["finished_at"] = NOW
    elif problem == "public":
        monkeypatch.setenv("REROUTE_PUBLIC", "1")
    elif problem == "no_flight":
        state.items = [state.items[3]]
    elif problem == "no_code":
        state.items[0].arrival_airport = None  # 예제 location만 남는다.
    else:
        state.items[0].destination = "GMP"
    assert not c.get("/trip").json().get("taxi_airports")
    answer = api.taxi_chat.reply(api._S, "공항 택시 견적 보여줘")
    assert not answer or not answer["card"]
    assert c.post("/airport-taxi", json=body).status_code in (403, 409, 412)
    assert not requests


def test_chat_taxi_ambiguous_place_requires_selection(room, monkeypatch):
    c, body, requests, _, state = room
    state.items[3].location = "해솔로 11"
    seen = []

    def search(query):
        seen.append(query)
        return [("해솔 서쪽", {"latitude": 33.42, "longitude": 126.41}), ("해솔 동쪽", body["destination"])]

    monkeypatch.setattr(routes, "taxi_places", search)
    pick = _ask(c, "공항 택시 견적 보여줘")
    assert len(pick["card"]["choices"]) == 2 and not seen
    button = next(n for n, row in enumerate(pick["card"]["choices"]) if "해솔" in row)
    prompt = _ask(c, f"{button + 1}번", card_id=pick["card"]["card_id"], choice=button)
    assert not seen and "해솔로 11" in prompt["text"]
    choices = _confirm(c, prompt)
    assert seen == ["해솔로 11"] and not requests
    assert "latitude" not in str(choices)
    assert c.post("/chat/confirm", json={"card_id": choices["card"]["card_id"], "ok": True}).status_code == 422
    route = _ask(c, "2번")
    assert "해솔 동쪽" in route["text"] and not requests
    quote = _confirm(c, route)
    assert requests[0][1]["params"]["destination"] == "126.53,33.48"
    _confirm(c, quote, ok=False)
    assert not api._S.get("airport_taxi") and not api._S.get("pending_taxi") and len(requests) == 1
    history = str(trip_history.transcript(api._S["chat"]))
    assert "해솔로 11" not in history and "해솔 동쪽" not in history and "10,000원" not in history


def test_chat_taxi_date_boundary_and_multiple_flights(room):
    c, _, requests, _, state = room
    state.items[2].at = "2027-05-25T12:30:00+09:00"
    prompt = _ask(c, "공항 택시 견적 보여줘")
    assert "해솔" in prompt["text"] and not prompt["card"]["choices"]
    state.items[0].arrive = "2027-05-24T23:30:00+09:00"
    state.items[2].at = "2027-05-25T00:30:00+09:00"
    state.items.append(state.items[0].model_copy(update={"id": "second", "flight": "RR902"}))
    msg = _ask(c, "공항에서 약속까지 택시 견적")
    assert len(msg["card"]["choices"]) == 2
    assert all("05/25 00:30" in label for label in msg["card"]["choices"])
    assert "RR902" in _ask(c, "RR902 공항에서 약속까지 택시 견적")["text"]
    assert not requests


def test_chat_taxi_location_change_before_search(room):
    c, _, requests, _, state = room
    prompt = _ask(c)
    state.items[3].location = "다른 주소"
    assert "바뀌었어요" in _confirm(c, prompt, status=409)["text"]
    assert not requests


def test_chat_taxi_retry_and_explicit_approval(room):
    c, body, requests, summary, state = room
    state.items[3].place_coords = body["destination"]
    old = _confirm(c, _ask(c))
    summary["fare"]["taxi"] = 8000
    new = _confirm(c, old, status=409)
    assert "9,000원" in new["text"] and not api._S.get("airport_taxi")
    _ask(c, "취소")
    assert c.post("/chat/confirm", json={"card_id": new["card"]["card_id"], "ok": True}).status_code == 404
    assert not api._S.get("airport_taxi") and not api._S.get("pending_taxi") and len(requests) == 2


def test_chat_taxi_cannot_afford_or_lost_flight(room):
    c, body, requests, summary, state = room
    state.items[3].place_coords = body["destination"]
    summary["fare"]["taxi"] += 1
    excluded = _confirm(c, _ask(c), status=409)
    assert "예산" in excluded["text"] and not excluded["card"]
    summary["fare"]["taxi"] -= 1
    msg = _confirm(c, _ask(c))
    api._S["cancelled_arrivals"] = {"FLT-1"}
    assert "결항" in _confirm(c, msg, status=409)["text"]
    assert not api._S.get("airport_taxi") and len(requests) == 2


def test_airport_in_lodging_description_keeps_explicit_origin(room, monkeypatch):
    c, body, requests, _, state = room
    state.traveler["checked_bag"] = None
    hotel = next(i for i in state.items if i.type == "hotel")
    hotel.place_coords = body["destination"]
    searches = []

    def search(query):
        searches.append(query)
        return [(query, {"latitude": 33.46, "longitude": 126.94})]

    monkeypatch.setattr(routes, "taxi_places", search)
    first = _ask(c, "성산일출봉에서 공항 근처 숙소까지 택시비 얼마야?")
    assert "출발지 ‘성산일출봉’" in first["text"] and not searches
    ready = _confirm(c, first)
    assert f"성산일출봉 → {hotel.display_name}" in ready["text"] and not requests
    assert searches == ["성산일출봉"]
    quote = _confirm(c, ready)
    assert "10,000원" in quote["text"]
    params = requests[0][1]["params"]
    assert (params["origin"], params["destination"]) == ("126.94,33.46", "126.53,33.48")


@pytest.mark.parametrize("with_flight", [False, True])
def test_named_airport_as_destination_is_a_place_not_an_arrival(room, monkeypatch, with_flight):
    c, _, requests, _, state = room
    state.traveler["checked_bag"] = None
    if not with_flight:
        state.items.clear()
        state.plan.clear()
        api._S.update(gmail=False, clock="live")
        _ask(c, "장소 간 택시 견적")
    places = {"서울역": (37.55, 126.97), "김포공항": (37.56, 126.79)}
    searches = []

    def search(query):
        searches.append(query)
        lat, lon = places[query]
        return [(query, {"latitude": lat, "longitude": lon})]

    monkeypatch.setattr(routes, "taxi_places", search)
    first = _ask(c, "서울역에서 김포공항까지 택시비 얼마야?" if with_flight else "서울역에서 김포공항까지")
    assert "출발지 ‘서울역’" in first["text"] and not searches
    second = _confirm(c, first)
    assert "목적지 ‘김포공항’" in second["text"] and searches == ["서울역"]
    ready = _confirm(c, second)
    assert "서울역 → 김포공항" in ready["text"] and not requests
    assert searches == ["서울역", "김포공항"]
    quote = _confirm(c, ready)
    params = requests[0][1]["params"]
    assert (params["origin"], params["destination"]) == ("126.97,37.55", "126.79,37.56")
    _confirm(c, quote)
    assert api._S["place_taxi"].cost == 10000 and not api._S.get("airport_taxi")


@pytest.mark.parametrize("with_flight", [False, True])
@pytest.mark.parametrize(("origin", "destination"), [("김포공항", "서울역"), ("제주공항", "성산일출봉")])
def test_named_airport_to_explicit_place_keeps_both_stops(room, monkeypatch, with_flight, origin, destination):
    c, _, requests, _, state = room
    if not with_flight:
        state.items.clear()
        state.plan.clear()
    state.traveler["checked_bag"] = None
    searches = []

    def search(query):
        searches.append(query)
        return [(query, {"latitude": 33.46, "longitude": 126.94 if query == origin else 126.55})]

    monkeypatch.setattr(routes, "taxi_places", search)
    first = _ask(c, f"{origin}에서 {destination}까지 택시비 얼마야?")
    assert f"출발지 ‘{origin}’" in first["text"] and not searches
    second = _confirm(c, first)
    assert f"목적지 ‘{destination}’" in second["text"] and searches == [origin]
    ready = _confirm(c, second)
    assert f"{origin} → {destination}" in ready["text"]
    assert searches == [origin, destination] and not requests


@pytest.mark.parametrize("with_flight", [False, True])
def test_taxi_budget_is_an_option_not_a_destination(room, with_flight):
    c, _, requests, _, state = room
    if not with_flight:
        state.items.clear()
        state.plan.clear()
    for text in ("택시비는 얼마까지 괜찮아", "택시비 한도 알려줘", "택시비 예산 3만 원으로"):
        assert api.taxi_chat.reply(api._S, text) is None
    limit = _ask(c, "택시비는 얼마까지 괜찮아?")
    assert "10,000원" in limit["text"] and not limit["card"]
    msg = _ask(c, "택시비 예산 3만 원으로")
    assert msg["card"]["action"] == {"type": "set_option", "name": "max_extra_cost", "value": 30000}
    assert state.traveler["max_extra_cost"] == 10000 and not requests


def test_taxi_input_does_not_capture_schedule_deadline(room):
    c, _, requests, _, state = room
    before = len(state.items)
    first = _ask(c, "장소 간 택시 견적")
    assert first["card"]["action"]["type"] == "airport_taxi"
    for text in ("내일 15:00까지", "내일 세 시까지 약속 변경해줘", "택시비는 얼마까지 괜찮아"):
        assert api.taxi_chat.reply(api._S, text) is None
    msg = _ask(c, "내일 오후 3시까지 카페 약속 추가해줘")
    assert msg["card"]["action"]["type"] == "add_item"
    assert msg["card"]["action"]["item"]["name"] == "카페"
    assert len(state.items) == before and not requests


def test_airport_taxi_matches_arriving_airport_and_registered_hotel(room):
    c, _, requests, _, state = room
    state.traveler["checked_bag"] = None
    assert "위탁 수하물" in _ask(c, "제주공항에서 숙소까지 택시비 얼마야?")["text"]
    assert "출발지 ‘김포공항’" in _ask(c, "김포공항에서 숙소까지 택시비 얼마야?")["text"]
    assert not requests


def test_unknown_airport_asks_only_for_origin_and_keeps_destination(room):
    c, _, requests, _, state = room
    prompt = _ask(c, "공항에서 성산일출봉까지 택시비 얼마야?")
    assert "제주공항" in prompt["text"] and "성산일출봉" in prompt["text"]
    state.items.clear()
    state.plan.clear()
    ask = _ask(c, "공항에서 서울역까지 택시비 얼마야?")
    assert "서울역" in ask["text"] and "출발 공항" in ask["text"]
    answer = _ask(c, "김포공항")
    assert "김포공항" in answer["text"] and "서울역" in answer["text"]
    assert not requests


def test_general_taxi_without_flights_or_saved_items(room, monkeypatch):
    c, _, requests, summary, state = room
    api._S.update(gmail=False, clock="live")
    state.items.clear()
    state.plan.clear()
    state.traveler["checked_bag"] = None
    calls = []

    def search(query):
        calls.append(query)
        return [(query, {"latitude": 37.55, "longitude": 126.97 if query == "서울역" else 126.98})]

    monkeypatch.setattr(routes, "taxi_places", search)
    prompt = _ask(c, "장소 간 택시 견적")
    assert "출발" in prompt["text"] and not prompt["card"]["buttons"]
    start = _ask(c, "서울역에서 경복궁까지")
    assert "서울역" in start["text"] and not calls
    end = _confirm(c, start)
    assert calls == ["서울역"]
    ready = _confirm(c, end)
    assert calls == ["서울역", "경복궁"] and not requests
    assert "서울역 → 경복궁" in ready["text"]
    quote = _confirm(c, ready)
    assert "10,000원" in quote["text"] and "31분" in quote["text"]
    assert requests[0][1]["params"]["origin"] == "126.97,37.55"
    summary["fare"]["taxi"] -= 500
    changed = _confirm(c, quote, status=409)
    assert "9,500원" in changed["text"] and not api._S.get("place_taxi")
    assert "저장했어요" in _confirm(c, changed)["text"]
    assert len(requests) == 3
    data = trip_history.Itinerary.capture(api._S).model_dump_json()
    assert "서울역" not in data and "경복궁" not in data and "126.97" not in data
    assert "서울역" not in str(trip_history.transcript(api._S["chat"]))
    api._S["place_taxi"] = trip_history.Itinerary.model_validate_json(data).place_taxi
    assert "9,500원" in _ask(c, "저장한 택시 견적 보여줘")["text"]


def test_origin_precedes_flight_and_baggage_and_handles_choice(room, monkeypatch):
    c, _, requests, _, state = room
    state.traveler["checked_bag"] = None
    hotel = next(i for i in state.items if i.type == "hotel")
    hotel.place_coords = {"latitude": 33.48, "longitude": 126.53}
    monkeypatch.setattr(routes, "taxi_places", lambda q: [
        (q + str(i), {"latitude": 33.46, "longitude": 126.8 + i / 100}) for i in range(2)])
    choice = _confirm(c, _ask(c, "지금 성산일출봉인데 숙소까지 택시비 얼마야?"))
    assert choice["card"]["choices"] == ["성산일출봉0", "성산일출봉1"]
    chosen = _ask(c, "2번")
    assert "성산일출봉1" in chosen["text"] and not requests
    quote = _confirm(c, chosen)
    assert "10,000원" in quote["text"]
    hotel.revision += 1
    assert "바뀌었어요" in _confirm(c, quote, status=409)["text"]
    assert len(requests) == 1 and not api._S.get("place_taxi")


def test_general_taxi_recent_place_requires_confirmation_and_budget(room):
    c, _, requests, _, state = room
    state.items = [i for i in state.items if i.type in ("appointment", "hotel")]
    meeting, hotel = state.items
    meeting.place_coords = {"latitude": 33.46, "longitude": 126.82}
    hotel.place_coords = {"latitude": 33.48, "longitude": 126.53}
    assert "출발" in _ask(c, "숙소까지 택시비 얼마야?")["text"]
    meeting.at = NOW.isoformat()
    state.traveler["max_extra_cost"] = 9999
    ready = _ask(c, "숙소까지 택시비 얼마야?")
    assert "최근 일정" in ready["text"] and not requests
    message = _confirm(c, ready, status=409)["text"]
    assert "편도 총액" in message and "예산(9,999원)" in message
    assert not api._S.get("place_taxi")


def test_general_taxi_requires_current_button_and_cannot_save_after_deadline(room, monkeypatch):
    c, _, requests, _, state = room
    meeting, hotel = state.items[2:4]
    meeting.name = "부산역"
    meeting.place_coords = {"latitude": 35.115, "longitude": 129.04}
    hotel.place_coords = {"latitude": 35.16, "longitude": 129.16}
    hotel.checkin_until = (NOW + timedelta(minutes=31)).isoformat()
    text = "부산역에서 숙소까지 택시로 얼마야?"
    prompt = _ask(c, text)
    invalid = _ask(c, "1번", card_id=prompt["card"]["card_id"], choice=0)
    assert not invalid["card"] and not requests
    quote = _confirm(c, _ask(c, text))
    monkeypatch.setattr(api, "_now", lambda _: NOW + timedelta(minutes=1))
    assert "마감" in _confirm(c, quote, status=409)["text"]
    assert not api._S.get("place_taxi")


def test_chat_taxi_no_guess_or_paid_calls(room, monkeypatch):
    c, _, requests, _, state = room
    monkeypatch.setattr(routes, "taxi_places", lambda _: [])
    failed = _confirm(c, _ask(c), status=409)
    assert "정확한 위치" in failed["text"] and not failed["card"]
    state.traveler["checked_bag"] = None
    assert "위탁 수하물" in _ask(c)["text"]
    assert not requests


@pytest.mark.parametrize("text", ["택시로 해줘", "택시 승인해줘", "공항까지 택시랑 버스 비교", "공항 택시 말고 리무진"])
def test_chat_taxi_does_not_take_over_other_intents(room, text):
    assert api.taxi_chat.reply(api._S, text) is None


@pytest.mark.parametrize(("selection", "value"), [("1번", True), ("위탁 수하물 없어", False)])
def test_chat_taxi_bag_only_after_confirm(room, selection, value):
    c, _, requests, _, state = room
    state.traveler["checked_bag"] = None
    question = _ask(c)
    assert question["card"]["choices"] == ["위탁 수하물 있음", "위탁 수하물 없음"]
    prompt = _ask(c, selection)
    assert api._S["state"].traveler["checked_bag"] is None
    follow = _confirm(c, prompt)
    assert api._S["state"].traveler["checked_bag"] is value
    assert "장소 검색" in follow["card"]["buttons"] and "해솔" in follow["text"] and not requests


def test_taxi_place_search_does_not_guess_from_multiple_results(room, monkeypatch):
    calls = []

    def get(url, **kwargs):
        calls.append(kwargs["params"])
        docs = [{"place_name": "해솔", "road_address_name": "제주로 11", "y": "33.4", "x": "126.3"},
                {"place_name": "해솔", "address_name": "제주로 12", "y": "33.5", "x": "126.4"},
                {"place_name": "위치 불명", "x": "126"}]
        return httpx.Response(200, request=httpx.Request("GET", url),
                              json={"documents": docs if "keyword" in url else []})

    monkeypatch.setattr(routes.httpx, "get", get)
    rows = routes.taxi_places("해솔")
    assert [label for label, _ in rows] == ["해솔 · 제주로 11", "해솔 · 제주로 12"]
    assert calls == [{"query": "해솔", "size": 5}] * 2
    assert routes._kakao_place("해솔") == routes.AMBIGUOUS
    monkeypatch.setattr(routes, "allowed", lambda: False)
    assert not routes.taxi_places("해솔") and len(calls) == 4
