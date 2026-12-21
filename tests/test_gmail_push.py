"""Gmail 푸시(#153 후속). 가짜 Gmail service만 쓴다: 실제 Gmail·Google 인증·모델 호출 없음."""
import base64
import json

import pytest
from fastapi.testclient import TestClient
from googleapiclient.errors import HttpError

from reroute import api, gmail_push
from reroute.pipeline import gmail

GOOD = (gmail.EMAILS / "06-ke1207-delay.eml").read_bytes()
BAD = GOOD.replace(b"Date: Mon, 24 May 2027 14:05:00 +0900", b"Date: not-a-date")  # parse_mail이 ValueError


class _Call:
    def __init__(self, fn):
        self.execute = fn


class FakeGmail:
    """gmail_service()가 돌려주는 users() 자리. 읽은 메일 id와 목록 조회 인자를 기록한다."""

    def __init__(self, inbox, added=(), history_expired=False):
        self.inbox, self.added, self.history_expired = inbox, list(added), history_expired
        self.got, self.listed = [], []

    def getProfile(self, userId):
        return _Call(lambda: {"emailAddress": "demo@reroute-demo.example", "historyId": "200"})

    def watch(self, userId, body):
        return _Call(lambda: {"historyId": "100", "expiration": "9999999999999"})

    def messages(self):
        return self

    def list(self, userId, **kw):
        self.listed.append(kw)
        return _Call(lambda: {"messages": [{"id": i} for i in self.inbox]})

    def get(self, userId, id, format):
        self.got.append(id)
        raw = base64.urlsafe_b64encode(self.inbox[id]).decode()
        return _Call(lambda: {"raw": raw, "internalDate": "1811391900000"})

    def history(self):
        users = self

        class H:
            def list(self, **kw):
                def run():
                    if users.history_expired:
                        raise HttpError(type("R", (), {"status": 404, "reason": "gone"})(), b"")
                    return {"history": [{"messagesAdded": [{"message": {"id": i}} for i in users.added]}],
                            "historyId": "300"}
                return _Call(run)
        return H()


@pytest.fixture
def push(monkeypatch, tmp_path):
    for k, v in {"GMAIL_PUSH_ENABLED": "1", "GMAIL_PUSH_DB": str(tmp_path / "push.sqlite3"),
                 "GMAIL_PUSH_EMAIL": "demo@reroute-demo.example", "GMAIL_PUSH_TOPIC": "projects/p/topics/t",
                 "GMAIL_PUSH_AUDIENCE": "https://api.example/gmail/push",
                 "GMAIL_PUSH_SERVICE_ACCOUNT": "push@p.iam.gserviceaccount.com",
                 "GMAIL_PUSH_SUBSCRIPTION": "projects/p/subscriptions/s"}.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setattr(gmail_push, "_restored", True)
    received = []
    monkeypatch.setattr("reroute.gmail_api.receive_push", received.extend)
    return received


def test_personal_and_demo_push_with_supabase(push, monkeypatch):
    from reroute import gmail_watch

    monkeypatch.setenv("SUPABASE_URL", "https://example.supabase.co")
    monkeypatch.setenv("GMAIL_PERSONAL_PUSH_ENABLED", "1")
    signals = []
    fake = FakeGmail({"good": GOOD})
    monkeypatch.setattr(gmail, "gmail_service", lambda: fake)
    monkeypatch.setattr(gmail_watch, "signal", lambda address, number: signals.append((address, number)))
    monkeypatch.setattr(gmail_push.id_token, "verify_oauth2_token",
                        lambda *a: {"email": "push@p.iam.gserviceaccount.com", "email_verified": True})
    client = TestClient(api.app)
    headers = {"Authorization": "Bearer x"}
    personal, demo = "user@example.test", "Demo@reroute-demo.example"
    assert client.post("/gmail/push", json=_envelope(mailbox=personal), headers=headers).status_code == 204
    assert not fake.listed and not push
    assert client.post("/gmail/push", json=_envelope(mailbox=demo), headers=headers).status_code == 204
    assert signals == [(personal, 1), (demo, 1)]
    assert fake.got == ["good"] and len(push) == 1


def test_supabase_demo_requires_explicit_shared_setup(push, monkeypatch):
    monkeypatch.setenv("SUPABASE_URL", "https://example.supabase.co")
    monkeypatch.delenv("GMAIL_PERSONAL_PUSH_ENABLED", raising=False)
    assert not gmail_push.enabled()
    monkeypatch.setenv("GMAIL_PERSONAL_PUSH_ENABLED", "1")
    monkeypatch.delenv("GMAIL_PUSH_EMAIL")
    assert not gmail_push.enabled()
    monkeypatch.setenv("GMAIL_PUSH_EMAIL", "demo@reroute-demo.example")
    monkeypatch.setenv("GMAIL_PUSH_ENABLED", "0")
    assert not gmail_push.enabled()


def _cursor():
    with gmail_push.closing(gmail_push._db()) as db:
        return db.execute("SELECT history FROM cursor").fetchone()[0], dict(db.execute("SELECT id, data FROM mail"))


def test_unparsable_mail_does_not_stop_sync(push, monkeypatch):
    fake = FakeGmail({"good": GOOD, "bad": BAD}, added=["bad2"])
    fake.inbox["bad2"] = BAD
    monkeypatch.setattr(gmail, "gmail_service", lambda: fake)
    gmail_push._sync()  # 처음 목록과 history 양쪽에 못 읽는 메일이 있어도 끝까지 간다
    cursor, mails = _cursor()
    assert cursor == "300" and mails["bad"] is None and mails["bad2"] is None and mails["good"]
    assert [m.subject for m in push] == [gmail.parse_mail(GOOD, gmail.load_senders()).subject]
    fake.got.clear()
    fake.added = ["bad", "bad2"]
    gmail_push._sync()
    assert fake.got == []  # 못 읽은 메일은 다시 읽지 않는다


def test_expired_history_reads_recent_only(push, monkeypatch):
    fake = FakeGmail({"good": GOOD})
    monkeypatch.setattr(gmail, "gmail_service", lambda: fake)
    gmail_push._sync()
    fake.history_expired = True
    gmail_push._sync()
    assert fake.listed[-1] == gmail_push.RECENT and _cursor()[0] == "200"


def _envelope(subscription="projects/p/subscriptions/s", mailbox="demo@reroute-demo.example"):
    data = base64.urlsafe_b64encode(json.dumps({"emailAddress": mailbox, "historyId": 1}).encode()).decode()
    return {"subscription": subscription, "message": {"data": data}}


@pytest.mark.parametrize("auth,claims,body,status", [
    (None, None, _envelope(), 401),
    ("Bearer x", ValueError, _envelope(), 401),
    ("Bearer x", {"email": "other@p.iam.gserviceaccount.com", "email_verified": True}, _envelope(), 403),
    ("Bearer x", {"email": "push@p.iam.gserviceaccount.com", "email_verified": True}, _envelope("other"), 403),
    ("Bearer x", {"email": "push@p.iam.gserviceaccount.com", "email_verified": True}, _envelope(mailbox="x@y"), 403),
    ("Bearer x", {"email": "push@p.iam.gserviceaccount.com", "email_verified": True}, {"message": {}}, 400),
])
def test_push_rejects(push, monkeypatch, auth, claims, body, status):
    def verify(*a):
        if claims is ValueError:
            raise ValueError("bad signature")
        return claims
    monkeypatch.setattr(gmail_push.id_token, "verify_oauth2_token", verify)
    monkeypatch.setattr(gmail_push, "_sync", lambda: pytest.fail("거부된 푸시는 메일함을 읽지 않는다"))
    headers = {"Authorization": auth} if auth else {}
    assert TestClient(api.app).post("/gmail/push", json=body, headers=headers).status_code == status


@pytest.mark.parametrize("mailbox,synced", [("demo@reroute-demo.example", True), ("someone@example.test", False)])
def test_personal_watch_does_not_swallow_demo_mailbox_push(push, monkeypatch, mailbox, synced):
    from reroute import gmail_watch

    monkeypatch.setattr(gmail_watch, "enabled", lambda: True)
    signals, syncs = [], []
    monkeypatch.setattr(gmail_watch, "signal", lambda address, number: signals.append(address))
    monkeypatch.setattr(gmail_push, "_sync", lambda: syncs.append(1))
    monkeypatch.setattr(gmail_push.id_token, "verify_oauth2_token",
                        lambda *a: {"email": "push@p.iam.gserviceaccount.com", "email_verified": True})
    response = TestClient(api.app).post("/gmail/push", json=_envelope(mailbox=mailbox), headers={"Authorization": "Bearer x"})
    assert response.status_code == 204
    assert signals == [mailbox]  # 개인 감지 신호는 항상 접수
    assert bool(syncs) == synced  # 시연 메일함이면 기존 동기화도
