"""Gmail 시연 API. Gmail과 외부 모델 모두 호출하지 않는다."""
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from reroute import api, gmail_api
from reroute.agent import tools_read
from reroute.pipeline import gmail


@pytest.fixture
def inbox(monkeypatch):
    monkeypatch.setenv("REROUTE_GMAIL_KEY", "test-only")
    monkeypatch.setattr(gmail_api, "_inbox", None)
    monkeypatch.setattr(gmail_api.agent, "make_model", lambda *a, **kw: pytest.fail("model called"))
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
