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
