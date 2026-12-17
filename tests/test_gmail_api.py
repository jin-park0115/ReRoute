"""Gmail 시연 API. Gmail과 외부 모델 모두 호출하지 않는다."""
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from reroute import api, gmail_api
from reroute.agent import tools_read
from reroute.agent.cache import CacheMiss
from reroute.pipeline import gmail


@pytest.fixture
def inbox(monkeypatch):
    monkeypatch.setenv("REROUTE_GMAIL_KEY", "test-only")
    monkeypatch.setattr(gmail_api, "_inbox", None)
    monkeypatch.setattr(gmail_api, "_now", lambda: datetime(2027, 5, 24, 6, tzinfo=UTC))
    mail = gmail.parse_mail((gmail.EMAILS / "06-ke1207-delay.eml").read_bytes(), gmail.load_senders())
    messages = [mail]
    monkeypatch.setattr(gmail, "read_gmail", lambda *a, **kw: messages)
    return TestClient(api.app, headers={"X-Gmail-Key": "test-only"}), messages


def test_private_and_disabled(inbox, monkeypatch):
    client, _ = inbox
    assert TestClient(api.app).post("/gmail/sync").status_code == 403
    monkeypatch.setenv("REROUTE_GMAIL_KEY", "")
    assert client.post("/gmail/sync").status_code == 503
    assert gmail_api._inbox is None


@pytest.mark.parametrize("action,result", [("approve", "apply_approved"), ("reject", "record_rejection")])
def test_real_parser_through_decision(inbox, action, result):
    client, messages = inbox
    public = dict(api._S)
    records = dict(tools_read._RECORDS)
    messages.append(messages[0])
    r = client.post("/gmail/sync")
    assert r.headers["cache-control"] == "no-store"
    latest = r.json()["latest"]
    assert latest["flight"] == "KE1207" and "20:30" in latest["after"]
    assert latest["risks"] and latest["card"]["cost"] == 42000
    assert messages[0].subject not in r.text and messages[0].text not in r.text
    body = {"action": action, "proposal_id": latest["card"]["id"]}
    assert client.post("/gmail/sync", json=body).json()["latest"]["decision"] == result
    assert client.post("/gmail/sync", json=body).status_code == 409
    assert len(gmail_api._inbox.deliveries) == (2 if action == "approve" else 0)
    assert len(gmail_api._inbox.state.proposals) == 1
    assert api._S == public and tools_read._RECORDS == records


def test_ignore_invalid_and_unrelated(inbox):
    client, messages = inbox
    m = messages.pop()
    messages.extend(m.model_copy(update=change) for change in [
        {"verified": False}, {"text": m.text.replace("KE1207", "KE9999")},
        {"received_at": m.received_at + timedelta(days=1)}, {"text": m.text.replace("20:30", "66:99")},
    ])
    assert client.post("/gmail/sync").json()["latest"] is None


def test_correction_invalidates_old_button(inbox):
    client, messages = inbox
    m = messages[0]
    card = client.post("/gmail/sync").json()["latest"]["card"]
    messages.append(m.model_copy(update={"record_id": "changed", "received_at": m.received_at + timedelta(minutes=1),
                                         "text": m.text.replace("20:30", "18:10")}))
    response = client.post("/gmail/sync", json={"action": "approve", "proposal_id": card["id"]})
    assert response.status_code == 409
    latest = client.post("/gmail/sync").json()["latest"]
    assert latest["card"] is None and latest["decision"] == "correct"
    assert not gmail_api._inbox.deliveries


def test_mail_failure_is_private_and_retries(inbox, monkeypatch):
    client, _ = inbox

    def fail(*a, **kw):
        raise RuntimeError("private-token")

    monkeypatch.setattr(gmail, "read_gmail", fail)
    r = client.post("/gmail/sync")
    assert r.status_code == 502 and "private-token" not in r.text


def test_poll_and_manual_refresh(inbox, monkeypatch):
    client, messages = inbox
    mail = messages.pop()
    messages.append(mail.model_copy(update={"text": mail.text.replace("도착", "출발")}))
    assert client.post("/gmail/sync").json()["latest"] is None
    messages[:] = [mail.model_copy(update={
        "text": "2027년 5월 24일 KE1207편 제주 도착 예정 시각이 18:00에서 20:30으로 변경되었습니다.",
    })]
    assert client.post("/gmail/sync").json()["latest"] is None
    assert client.post("/gmail/sync?refresh=true").json()["latest"]["card"]
    monkeypatch.setattr(gmail_api, "monotonic", lambda: gmail_api._inbox.checked + 30)
    assert client.post("/gmail/sync").json()["latest"]["flight"] == "KE1207"
    assert len(gmail_api._inbox.state.proposals) == 1


def test_unconfigured_server_never_starts_oauth(monkeypatch, tmp_path):
    monkeypatch.setenv("GMAIL_TOKEN_FILE", str(tmp_path / "missing.json"))
    with pytest.raises(RuntimeError, match="인증 필요"):
        gmail.read_gmail(interactive=False)


def _approve(client):
    latest = client.post("/gmail/sync").json()["latest"]
    return client.post("/gmail/sync", json={"action": "approve", "proposal_id": latest["card"]["id"]})


def _vendor():
    return gmail.parse_mail((gmail.EMAILS / "12-barun-reply.eml").read_bytes(), gmail.load_senders())


def test_s1_dry_run_and_reply(inbox, monkeypatch):
    client, messages = inbox
    start = client.post("/gmail/sync").json()
    assert start["deliveries"] == [] and start["followup"] is None
    assert [d["kind"] for d in start["latest"]["drafts"]] == ["schedule_diff", "vendor_request", "late_notice"]
    result = _approve(client).json()
    assert result["followup"]["status"] == "waiting"
    assert [(r["item"], r["channel"], r["result"]) for r in result["deliveries"]] == [
        ("CAR-1", "email", "dry_run"), ("APT-1", "sms", "dry_run")]
    vendor = _vendor()
    monkeypatch.setattr(gmail_api, "_now", lambda: vendor.received_at + timedelta(minutes=1))
    messages.append(vendor.model_copy(update={"text": vendor.text + "\n> " + messages[0].text}))
    done = client.post("/gmail/sync?refresh=true").json()
    assert done["followup"]["label"] == "픽업 확정 · 이동 시간 확인 필요"
    assert done["followup"]["pickup"].startswith("2027-05-25T09:00")
    assert client.post("/gmail/sync?refresh=true").json() == done


@pytest.mark.parametrize("failure", ["withdrawn", "expired", "citation", "late"])
def test_approval_is_atomic(inbox, failure, monkeypatch):
    client, _ = inbox
    client.post("/gmail/sync")
    box = gmail_api._inbox
    if failure == "citation":
        box.sources.clear()
    elif failure == "late":
        monkeypatch.setattr(gmail_api, "_now", lambda: datetime(2027, 5, 24, 13, tzinfo=UTC))
    else:
        box.state.proposals[0].status = failure
    assert _approve(client).status_code == 409
    assert box.deliveries == [] and box.followup is None
    assert box.state.proposals[0].status != "approved"


def test_vendor_not_verified_wrong_item_early_or_ambiguous(inbox, monkeypatch):
    client, messages = inbox
    _approve(client)
    m = _vendor()
    monkeypatch.setattr(gmail_api, "_now", lambda: m.received_at + timedelta(minutes=1))
    for change in ({"verified": False}, {"item": "HTL-1"}, {"received_at": m.received_at - timedelta(hours=1)},
                   {"text": "일정을 확인하고 있습니다."}):
        messages[:] = [m.model_copy(update=change)]
        assert client.post("/gmail/sync?refresh=true").json()["followup"]["status"] == "waiting"
    monkeypatch.setattr(gmail_api, "_now", lambda: datetime(2027, 5, 24, 13, tzinfo=UTC))
    assert client.post("/gmail/sync?refresh=true").json()["followup"]["status"] == "timeout"


def test_cache_miss_uses_existing_draft_builder(inbox, monkeypatch):
    def miss(mode, **kwargs):
        assert mode == "cached"
        raise CacheMiss("no recording")

    client, _ = inbox
    monkeypatch.setattr(gmail_api.agent, "make_model", miss)
    assert len(_approve(client).json()["deliveries"]) == 2


def test_decline_does_not_change_pickup(inbox, monkeypatch):
    client, messages = inbox
    _approve(client)
    reply = _vendor().model_copy(update={"text": "일정 변경 불가합니다."})
    monkeypatch.setattr(gmail_api, "_now", lambda: reply.received_at + timedelta(minutes=1))
    messages.append(reply)
    data = client.post("/gmail/sync?refresh=true").json()
    assert data["followup"]["status"] == "declined" and data["followup"]["pickup"] is None
    assert len(data["deliveries"]) == 2


def test_home_booking_then_matching_delay(inbox, monkeypatch):
    client, messages = inbox
    monkeypatch.setattr(gmail_api, "_booking_inbox", None)
    url = "/gmail/sync?bookings=true&refresh=true"
    delay = messages.pop()
    assert client.post(url).json()["booking"] is None
    ticket = gmail.parse_mail((gmail.EMAILS / "01-ke1207-ticket.eml").read_bytes(), gmail.load_senders())
    messages.append(ticket)
    booked = client.post(url).json()
    assert booked["booking"]["flight"] == "KE1207"
    assert booked["booking"]["arrive"].startswith("2027-05-24T18:00")
    assert booked["latest"] is None
    messages.append(delay.model_copy(update={"text": delay.text.replace("KE1207", "KE9999")}))
    assert client.post(url).json()["latest"] is None
    messages[-1] = delay
    changed = client.post(url).json()
    assert changed["booking"] == booked["booking"]
    assert changed["latest"]["after"].startswith("2027-05-24T20:30")
    assert not changed["latest"]["risks"]
    assert gmail_api._inbox is None


def test_public_flight_exposes_only_tagged_test_summary(inbox, monkeypatch):
    _, messages = inbox
    monkeypatch.setattr(gmail_api, "_public_flight_inbox", None)
    monkeypatch.setattr(gmail_api, "_booking_inbox", None)
    monkeypatch.setenv("GMAIL_PUSH_ENABLED", "1")
    delay = messages[0]
    booking = gmail.parse_mail((gmail.EMAILS / "01-ke1207-ticket.eml").read_bytes(), gmail.load_senders())
    public = TestClient(api.app)
    gmail_api.receive_push([booking, delay])
    assert public.get("/gmail/public-flight").json() == {"booking": None, "arrival": None}
    assert public.post("/gmail/sync").status_code == 403

    def tagged(mail):
        return mail.model_copy(update={"subject": "[ReRoute 테스트] " + mail.subject,
                                       "text": "[ReRoute 연동 테스트]\n" + mail.text})

    gmail_api.receive_push([tagged(booking), delay])
    assert public.get("/gmail/public-flight").json()["arrival"] is None
    gmail_api.receive_push([tagged(delay)])
    result = public.get("/gmail/public-flight")
    data = result.json()
    assert result.headers["cache-control"] == "no-store"
    assert set(data) == {"booking", "arrival"}
    assert set(data["booking"]) == {"flight", "departure_airport", "location", "depart", "arrive"}
    assert data["booking"]["flight"] == "KE1207"
    assert data["arrival"].endswith("20:30:00+09:00")
