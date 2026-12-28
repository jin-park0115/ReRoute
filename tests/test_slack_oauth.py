"""개인 계정 OAuth. 실제 Slack, 키, 메시지 없이 권한과 여행 경계를 검증한다."""

from datetime import UTC, datetime
from threading import Event
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from fastapi.testclient import TestClient

from reroute import api
from reroute.pipeline import slack_oauth as oauth
from reroute.pipeline import slack_source as source
from reroute.pipeline import slack_watch as watch

ORIGIN = "https://127.0.0.1:5173"
HEADERS = {"origin": ORIGIN, "X-Slack-Session": "b" * 32}
TOKEN = "xoxp-fixture-only"


def test_external_workspace_quota_per_method_and_cancellable(monkeypatch):
    monkeypatch.setattr(source, "_slots", {})
    monkeypatch.setattr(source, "monotonic", lambda: 1)
    stop = Event()
    source._pace("TA", "history", stop, False)
    source._pace("TB", "history", stop, False)
    source._pace("TA", "replies", stop, False)
    with pytest.raises(source.ReadError) as error:
        source._pace("TA", "history", stop, True)
    assert error.value.retry >= 60
    stop.set()
    with pytest.raises(source.ReadError, match="중지"):
        source._pace("TA", "history", stop, False)


def test_external_workspace_pages_and_link(monkeypatch):
    from contextlib import closing
    from io import BytesIO

    monkeypatch.setenv("REROUTE_PUBLIC", "1")
    monkeypatch.delenv("REROUTE_SLACK_HOME_TEAM_ID", raising=False)
    monkeypatch.setattr(source, "_slots", {})
    monkeypatch.setattr(source, "live_enabled", lambda: True)
    account = SimpleNamespace(team="TA", token_for=lambda cid: TOKEN)
    with pytest.raises(source.ReadError, match="워크스페이스"):
        source.select("https://app.slack.com/client/TB/G123", account)
    channel = source.select("https://app.slack.com/client/TA/G123", account)
    assert channel.limited
    limits = []

    def page(req, **kwargs):
        limits.append(parse_qs(urlsplit(req.full_url).query)["limit"])
        return closing(BytesIO(b'{"ok":true,"messages":[]}'))

    monkeypatch.setattr(source.urllib.request, "urlopen", page)
    source.read(channel, SimpleNamespace(trip_id="test"), None, datetime.now(UTC), Event())
    assert limits == [["15"]]
    monkeypatch.setenv("REROUTE_SLACK_HOME_TEAM_ID", "TA")
    assert not channel.limited


@pytest.fixture
def local(monkeypatch):
    for key in ("REROUTE_PUBLIC", "RENDER_EXTERNAL_URL", "SUPABASE_URL", "SUPABASE_PUBLISHABLE_KEY"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("REROUTE_MODE", "cached")
    monkeypatch.setenv("REROUTE_SLACK_LIVE", "1")
    monkeypatch.setenv("SLACK_CLIENT_ID", "123.456")
    monkeypatch.setenv("SLACK_CLIENT_SECRET", "fake-secret")
    monkeypatch.setattr(api, "_S", {})
    monkeypatch.setattr(source, "_adapter", lambda: SimpleNamespace())
    monkeypatch.setattr(httpx, "post", lambda *a, **kw: pytest.fail("예상 밖 Slack POST"))
    monkeypatch.setattr(httpx, "get", lambda *a, **kw: pytest.fail("예상 밖 Slack GET"))
    with TestClient(api.app, client=("127.0.0.1", 5000), headers=HEADERS) as client:
        assert client.post("/reset", json={"scenario_id": "S1"}).is_success
        yield client


def _start(client):
    result = client.post("/slack/oauth/start")
    assert result.is_success and "fake-secret" not in result.text
    url = urlsplit(result.json()["url"])
    assert (url.scheme, url.netloc, url.path) == ("https", "slack.com", "/oauth/v2/authorize")
    params = parse_qs(url.query)
    assert params["user_scope"] == ["mpim:read,mpim:history"] and "scope" not in params
    assert params["redirect_uri"] == [ORIGIN + "/slack-callback.html"]
    return {"code": "fixture-code", "state": params["state"][0]}


def _exchange(url, **kwargs):
    assert url.endswith("/oauth.v2.access") and kwargs["auth"] == ("123.456", "fake-secret")
    assert kwargs["data"] == {"code": "fixture-code", "redirect_uri": ORIGIN + "/slack-callback.html"}
    return httpx.Response(200, json={"ok": True, "authed_user": {
        "access_token": TOKEN, "token_type": "user", "scope": "mpim:history,mpim:read"}})


def _connect(client, monkeypatch):
    data = _start(client)
    monkeypatch.setattr(httpx, "post", _exchange)
    result = client.post("/slack/oauth/finish", json=data)
    assert result.json() == {"connected": True}
    assert client.post("/slack/oauth/finish", json=data).status_code == 412
    assert client.post("/slack/oauth/start").status_code == 412
    return api._S["slack_watch"].account


@pytest.mark.parametrize("stop_action", ["stop", "disconnect"])
def test_group_selection_read_and_disconnect(local, monkeypatch, stop_action):
    account = _connect(local, monkeypatch)
    pages = []

    def groups(url, **kwargs):
        assert url == oauth.BASE + "users.conversations"
        assert kwargs["headers"] == {"Authorization": "Bearer " + TOKEN}
        params = kwargs["params"]
        assert params["types"] == "mpim" and "user" not in params
        pages.append(params.get("cursor"))
        if len(pages) == 1:
            return httpx.Response(200, json={"ok": True, "channels": [], "response_metadata": {"next_cursor": "p2"}})
        return httpx.Response(200, json={"ok": True, "channels": [
            {"id": "G123", "name": "mpdm-alpha--beta-1", "is_mpim": True},
            {"id": "C456", "is_mpim": True, "is_member": True},
            {"id": "C789", "is_channel": True},
            {"id": "D123", "is_im": True},
            {"id": "G000", "is_mpim": True, "is_archived": True},
            {"id": "G321", "is_mpim": True, "is_member": False},
        ]})

    monkeypatch.setattr(httpx, "get", groups)
    assert local.post("/slack/groups").json() == [
        {"id": "G123", "name": "mpdm-alpha--beta-1"}, {"id": "C456", "name": "그룹 DM"}]
    assert pages == [None, "p2"]
    for target in ("C789", "D123", "G000", "G321", "G999"):
        with pytest.raises(source.ReadError):
            source.select(target, account)
    tasks = []
    monkeypatch.setattr(watch, "Thread", lambda **kw: SimpleNamespace(start=lambda: tasks.append(kw["args"])))
    ready = local.post("/slack/watch", json={"action": "select", "value": "G123"})
    assert not tasks and "alpha" not in ready.text and TOKEN not in ready.text
    panel = ready.json()["trip"]["slack"]
    assert panel["connected"] and panel["ticket"]
    assert TOKEN.encode() not in account._token
    payload = {"action": "start", "value": panel["ticket"]}
    assert local.post("/slack/watch", json=payload).status_code == 412
    assert local.post("/slack/watch", json={**payload, "consent": "false"}).status_code == 422
    assert not tasks
    assert local.post("/slack/watch", json={**payload, "consent": True}).is_success
    (signal, channel, *_), = tasks
    assert channel.id == "G123" and channel.account.token_for(channel.id) == TOKEN
    assert TOKEN not in repr(channel) and TOKEN not in local.get("/trip").text

    def revoke(url, **kwargs):
        assert url == oauth.BASE + "auth.revoke" and kwargs["headers"] == {"Authorization": "Bearer " + TOKEN}
        return httpx.Response(200, json={"ok": True, "revoked": True})

    monkeypatch.setattr(httpx, "post", revoke)
    assert local.post("/slack/watch", json={"action": stop_action}).is_success
    assert signal.is_set() and not account.connected
    with pytest.raises(source.ReadError):
        account.token_for("G123")
    assert not local.get("/slack/watch").json()["connected"]


def test_tab_expiry_stops_watch_and_does_not_share_chat(local, monkeypatch):
    from threading import Event

    timers = []
    clock = [0]
    monkeypatch.setattr(api, "monotonic", lambda: clock[0])
    monkeypatch.setattr(api, "_schedule_expiry", lambda lease, seconds: timers.append((lease, seconds)))
    account = _connect(local, monkeypatch)
    worker = api._S["slack_watch"]
    signal = worker.signal = Event()
    api._S["chat"].append({"text": "이전 탭 비공개"})
    lease, seconds = timers.pop()
    assert seconds == 120
    clock[0] = 50
    assert local.post("/slack/heartbeat").json()["connected"]
    other = {"X-Slack-Session": "c" * 32}
    clock[0] = 120
    assert local.post("/slack/heartbeat", headers=other).status_code == 403
    api._expire_tab(lease)
    assert timers.pop() == (lease, 50) and account.connected
    clock[0] = 170
    api._expire_tab(lease)
    assert signal.is_set() and not account.connected and "slack_watch" not in api._S
    assert "이전 탭 비공개" in local.get("/trip").text
    fresh = local.get("/trip", headers=other)
    assert fresh.is_success and "이전 탭 비공개" not in fresh.text
    api._expire_tab(lease)
    assert api._S


def test_wrong_tab_state_expiry_denial_and_reset(local, monkeypatch):
    data = _start(local)
    for path in ("/trip", "/slack/watch"):
        assert local.get(path, headers={"X-Slack-Session": "c" * 32}).status_code == 403
    assert local.post("/slack/oauth/finish", headers={"X-Slack-Session": "c" * 32}, json=data).status_code == 403
    assert local.post("/slack/oauth/finish", json={**data, "state": "wrong"}).status_code == 412
    assert local.post("/slack/oauth/finish", json={**data, "code": ""}).status_code == 412
    assert local.post("/slack/oauth/finish", json=data).status_code == 412
    now = 0
    monkeypatch.setattr(oauth, "monotonic", lambda: now)
    data = _start(local)
    now = 301
    assert local.post("/slack/oauth/finish", json=data).status_code == 412
    data = _start(local)
    assert local.post("/reset", json={"scenario_id": "S1"}).is_success
    assert local.post("/slack/oauth/finish", json=data).status_code == 412


def test_implicit_slack_identify_does_not_enable_other_scopes(local, monkeypatch):
    def exchange(url, **kwargs):
        data = _exchange(url, **kwargs).json()
        data["authed_user"]["scope"] = "identify,mpim:history,mpim:read"
        return httpx.Response(200, json=data)

    monkeypatch.setattr(httpx, "post", exchange)
    assert local.post("/slack/oauth/finish", json=_start(local)).json() == {"connected": True}
    assert not oauth.valid_scopes("identify,mpim:history")
    assert not oauth.valid_scopes("identify,mpim:history,mpim:read,users:read")
    assert not oauth.valid_scopes("identify,mpim:history,mpim:read,chat:write")


@pytest.mark.parametrize("payload", [
    {"access_token": "xoxb-private"},
    {"authed_user": {"access_token": "xoxb-private", "scope": "mpim:read,mpim:history"}},
    {"authed_user": {"access_token": TOKEN, "scope": "mpim:read,mpim:history,chat:write"}},
    {"authed_user": {"access_token": TOKEN, "scope": "mpim:read"}},
    {"ok": False, "error": TOKEN},
])
def test_only_read_only_user_token(local, monkeypatch, payload):
    monkeypatch.setattr(httpx, "post", lambda *a, **kw: httpx.Response(200, json={"ok": True, **payload}))
    result = local.post("/slack/oauth/finish", json=_start(local))
    assert result.status_code == 412 and TOKEN not in result.text
    assert not local.get("/slack/watch").json()["connected"]


def test_revoke_failure_still_clears_token(local, monkeypatch):
    account = _connect(local, monkeypatch)
    monkeypatch.setattr(httpx, "post", lambda *a, **kw: httpx.Response(503))
    assert "직접 해제" in local.post("/slack/watch", json={"action": "disconnect"}).json()["reply"]
    assert not account.connected


def test_no_oauth_on_public_or_untrusted_origin(local, monkeypatch):
    for origin in ("https://other.example", "http://127.0.0.1:5173"):
        assert local.post("/slack/oauth/start", headers={"origin": origin}).status_code == 403
    for key in ("REROUTE_PUBLIC", "RENDER_EXTERNAL_URL"):
        monkeypatch.setenv(key, "1")
        assert local.post("/slack/oauth/start").status_code == 403
        assert local.post("/slack/groups").status_code == 403
        monkeypatch.delenv(key)


def test_session_release_drops_credentials(local, monkeypatch):
    account = _connect(local, monkeypatch)
    assert local.post("/reset", json={"scenario_id": "S1"}).is_success
    assert not account.connected

@pytest.mark.parametrize("method", ["auth.test", "users.conversations"])
def test_resume_network_error_is_retryable_without_disclosing_token(monkeypatch, method):
    def timeout(*a, **kw):
        raise httpx.ReadTimeout("private information")

    monkeypatch.setattr(httpx, "get", timeout)
    monkeypatch.setattr(httpx, "post", timeout)
    with pytest.raises(source.ReadError) as error:
        oauth._request(method)
    assert error.value.retry == 30 and "private" not in str(error.value)
