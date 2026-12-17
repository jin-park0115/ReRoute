"""실제 KE1209 응답의 출발·도착 행 구조. 외부 호출 없이 시계를 전진시킨다."""

from datetime import datetime, timedelta

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from reroute import api, gmail_api, kac, kac_store
from reroute import flight_monitor as fm
from reroute.kac import KST, MIN
from reroute.pipeline import gmail

NOW = datetime(2027, 5, 24, 16, 0, tzinfo=KST)
BOOKING = {
    "flight": "KE1207",
    "departure_airport": "GMP",
    "location": "CJU",
    "depart": "2027-05-24T16:55:00+09:00",
    "arrive": "2027-05-24T18:00:00+09:00",
}
F = kac.Flight.booking(BOOKING)
DELAY = NOW + 270 * MIN


def response(etd=None, remark=None):
    rows = [
        {"io": "O", "airFln": "KE1207", "airport": "GMP", "city": "CJU", "std": "1655", "etd": "1710"},
        {
            "io": "I",
            "airFln": "KE1207",
            "airport": "CJU",
            "city": "GMP",
            "std": "1800",
            "etd": etd,
            "rmkKor": remark,
        },
    ]
    return {"response": {"header": {"resultCode": "00"}, "body": {"items": {"item": rows}}}}


def test_identify_exact_domestic_arrival():
    assert kac.parse(response(), F, NOW).arrival is None
    assert kac.parse(response("2030"), F, NOW).arrival == DELAY
    assert kac.parse(response("0015"), F, NOW).arrival.date() == NOW.date() + timedelta(days=1)
    assert kac.parse(response(None, "결항"), F, NOW).status == "cancelled"
    assert kac.parse(response("1850", "도착"), F, NOW).status == "arrived"
    assert kac.Flight.booking({**BOOKING, "location": "ICN"}) is None
    with pytest.raises(kac.LookupFailure):
        kac.parse(response(), F, NOW + timedelta(days=1))
    for key in ("city", "airport", "std", "airFln", "io"):
        data = response()
        data["response"]["body"]["items"]["item"][1][key] = "wrong"
        with pytest.raises(kac.LookupFailure):
            kac.parse(data, F, NOW)
    data = response()
    rows = data["response"]["body"]["items"]["item"]
    rows.append(rows[-1])
    with pytest.raises(kac.LookupFailure):
        kac.parse(data, F, NOW)


@pytest.fixture
def worker(monkeypatch, tmp_path):
    w = fm.Monitor(kac_store.Local(tmp_path / "cache.sqlite3"), "unused")
    monkeypatch.setattr(fm, "active", w)
    monkeypatch.setattr(fm, "clock", lambda: NOW)
    monkeypatch.setattr(kac, "lookup", lambda key, f, now: kac.parse(response(), f, now))
    return w


def test_shared_cache_restart_and_normal_slots(worker):
    for _ in range(100):
        worker.register(F)
    midnight = NOW.replace(hour=0)
    worker.tick(midnight - MIN)
    assert worker.used == 0
    worker.tick(midnight)
    assert worker.used == 1
    restarted = fm.Monitor(worker.store, "unused")
    restarted.register(F)
    restarted.tick(midnight + MIN)
    assert restarted.used == 1
    for time in [F.depart - n * MIN for n in (180, 60, 30, 10, 0)] + [F.arrive - 30 * MIN, F.arrive]:
        assert restarted.read(F).due == time
        restarted.tick(time)
    assert restarted.used == 8
    restarted.tick(midnight + timedelta(days=1))
    assert not restarted.jobs and not restarted.used


def test_notice_breaks_cache_and_conflict_retries(worker, monkeypatch):
    worker.register(F)
    worker.tick(NOW)
    assert worker.used == 1
    worker.register(F, DELAY.isoformat(), NOW, True)
    worker.tick(NOW + MIN)
    assert worker.used == 2
    assert worker.read(F).compare(DELAY.isoformat()) == "unconfirmed"
    assert worker.read(F).due == NOW + 4 * MIN
    worker.register(F, DELAY.isoformat(), NOW, True)
    worker.tick(NOW + 2 * MIN)
    assert worker.used == 2
    monkeypatch.setattr(kac, "lookup", lambda key, f, now: kac.parse(response("2000"), f, now))
    worker.tick(NOW + 4 * MIN)
    assert worker.read(F).compare(DELAY.isoformat()) == "conflict"
    assert worker.read(F).due == NOW + 9 * MIN
    monkeypatch.setattr(kac, "lookup", lambda key, f, now: kac.parse(response("2030"), f, now))
    worker.tick(NOW + 9 * MIN)
    assert worker.read(F).compare(DELAY.isoformat()) == "verified"


def test_failures_charge_budget_and_retry(worker, monkeypatch):
    def fail(*args):
        raise kac.LookupFailure()

    monkeypatch.setattr(kac, "lookup", fail)
    worker.register(F)
    worker.tick(NOW)
    worker.tick(NOW + MIN)
    worker.tick(NOW + 2 * MIN)
    assert worker.used == 2
    worker.tick(NOW + 4 * MIN)
    assert worker.used == 3
    assert worker.read(F).due == F.depart - 30 * MIN
    assert fm.view(BOOKING, None)["airport_check"]["state"] == "unavailable"


def test_budget_and_spacing(worker):
    worker.limit = 10
    worker.register(F)
    worker.tick(NOW)
    assert not worker.store.call("reserve", NOW, cap=10)["reserved"]
    for n in range(1, 9):
        worker.store.call("reserve", NOW + n * MIN, cap=10)
    worker.day = None
    worker.tick(NOW + 25 * MIN)
    assert worker.used == 9
    worker.register(F, DELAY.isoformat(), NOW + 26 * MIN)
    worker.tick(NOW + 26 * MIN)
    assert worker.used == 10
    worker.tick(NOW + 29 * MIN)
    assert not worker.store.call("reserve", NOW + 30 * MIN, cap=10)["reserved"]


def test_approval_guard(worker, monkeypatch):
    with pytest.raises(HTTPException) as exc:
        fm.approval_check(BOOKING, DELAY.isoformat())
    assert exc.value.status_code == 409
    monkeypatch.setattr(kac, "lookup", lambda key, f, now: kac.parse(response("2030"), f, now))
    worker.tick(NOW)
    fm.approval_check(BOOKING, DELAY.isoformat())
    with pytest.raises(HTTPException):
        fm.approval_check(BOOKING, (DELAY + MIN).isoformat())
    monkeypatch.setattr(fm, "clock", lambda: NOW + 3 * MIN)
    with pytest.raises(HTTPException):
        fm.approval_check(BOOKING, DELAY.isoformat())
    worker.tick(NOW + 3 * MIN)
    assert worker.used == 2


def tagged(name):
    m = gmail.parse_mail((gmail.EMAILS / name).read_bytes(), gmail.load_senders())
    return m.model_copy(
        update={"subject": "[ReRoute 테스트] " + m.subject, "text": "[ReRoute 연동 테스트]\n" + m.text}
    )


def test_public_endpoint_does_not_poll_or_leak_private_mail(worker, monkeypatch):
    for name in ("_public_flight_inbox", "_booking_inbox", "_inbox"):
        monkeypatch.setattr(gmail_api, name, None)
    monkeypatch.setenv("GMAIL_PUSH_ENABLED", "1")
    monkeypatch.setenv("KAC_TICK_TOKEN", "only-test")
    client = TestClient(api.app)
    assert client.post("/internal/kac/tick").status_code == 403
    assert client.post("/internal/kac/tick", headers={"X-KAC-Token": "only-test"}).status_code == 204
    ticket = tagged("01-ke1207-ticket.eml")
    delay = tagged("06-ke1207-delay.eml")
    gmail_api.receive_push([ticket, delay.model_copy(update={"subject": "개인 메일"})])
    monkeypatch.setattr(kac, "lookup", lambda key, f, now: kac.parse(response("1850"), f, now))
    worker.tick(NOW)
    for _ in range(5):
        data = client.get("/gmail/public-flight").json()
        assert data["airport_check"]["state"] == "api_only"
        assert "18:50" in data["arrival"]
        assert "20:30" not in str(data)
    assert worker.used == 1
    assert len(gmail_api._public_flight_inbox.state.notified) == 1


def test_mail_cancellation_and_stop(worker, monkeypatch):
    box = gmail_api.Inbox(bookings=True, public_test_only=True)
    cancel = tagged("06-ke1207-delay.eml").model_copy(
        update={"text": "[ReRoute 연동 테스트]\nKE1207편 운항이 취소되었습니다."}
    )
    box.receive([tagged("01-ke1207-ticket.eml"), cancel])
    assert box.notice == "cancelled"
    monkeypatch.setattr(kac, "lookup", lambda key, f, now: kac.parse(response(None, "결항"), f, now))
    worker.tick(NOW)
    assert worker.read(F).due is None
    assert fm.view(box.booking, box.notice)["airport_check"]["state"] == "verified"
    worker.tick(NOW + 10 * MIN)
    assert worker.used == 1


def test_booking_changes_verified_and_approval_blocked_on_conflict(worker, monkeypatch):
    box = gmail_api.Inbox()
    box.receive([tagged("01-ke1207-ticket.eml"), tagged("06-ke1207-delay.eml")])
    card = box.latest["card"]["id"]
    monkeypatch.setattr(kac, "lookup", lambda key, f, now: kac.parse(response("2040"), f, now))
    worker.tick(NOW)
    box.reflect()
    assert worker.read(F).due == NOW + 3 * MIN
    assert box.airport_risks
    assert box.latest["after"] == DELAY.isoformat()
    with pytest.raises(HTTPException) as exc:
        box.answer(gmail_api.Answer(proposal_id=card, action="approve"))
    assert exc.value.status_code == 409 and not box.deliveries
    monkeypatch.setattr(kac, "lookup", lambda key, f, now: kac.parse(response("2030"), f, now))
    worker.tick(NOW + 3 * MIN)
    box.reflect()
    assert not box.airport_risks
    assert worker.read(F).due == NOW + 8 * MIN


def test_delay_recovery_does_not_jump_one_day(worker):
    box = gmail_api.Inbox(bookings=True, public_test_only=True)
    delay = tagged("06-ke1207-delay.eml")
    correction = delay.model_copy(
        update={
            "record_id": "correction",
            "received_at": delay.received_at + MIN,
            "text": delay.text.replace("18:00", "20:30").replace("20:30으로", "18:10으로"),
        }
    )
    box.receive([tagged("01-ke1207-ticket.eml"), delay, correction])
    assert box.latest["after"] == (F.arrive + 10 * MIN).isoformat()


def test_monitor_tracks_second_flight(worker):
    ticket = tagged("01-ke1207-ticket.eml")
    other = ticket.model_copy(update={"text": ticket.text.replace("KE1207", "KE1234"), "record_id": "second"})
    box = gmail_api.Inbox(bookings=True, public_test_only=True)
    box.receive(
        [
            ticket,
            other,
            tagged("06-ke1207-delay.eml").model_copy(
                update={
                    "text": "[ReRoute 연동 테스트]\nKE1234편 제주 도착 시각이 18:00에서 20:30으로 변경되었습니다."
                }
            ),
        ]
    )
    worker.tick(NOW)
    assert len(worker.jobs) == 2
    assert box.notice is None and box.others[0].notice == DELAY.isoformat()


def test_supabase_uses_scoped_token_and_public_key(monkeypatch):
    monkeypatch.setenv("SUPABASE_URL", "https://example.supabase.co")
    monkeypatch.setenv("SUPABASE_PUBLISHABLE_KEY", "test-public")
    monkeypatch.setenv("KAC_DB_TOKEN", "test-server")

    def post(url, headers, json, **kwargs):
        import httpx

        assert headers == {"apikey": "test-public"}
        assert url == "https://example.supabase.co/rest/v1/rpc/kac_monitor"
        assert json == {"p_token": "test-server", "op": "reserve", "cap": 5000}
        return httpx.Response(200, request=httpx.Request("POST", url), json={"reserved": True, "used": 1})

    monkeypatch.setattr(kac_store.httpx, "post", post)
    assert kac_store.Supabase().call("reserve", NOW, cap=5000)["reserved"]
