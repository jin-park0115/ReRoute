"""#161. 합의 판정은 #141 담당. 여기서는 시작 시점과 읽기·중지 경계를 검증한다."""

import io
import json
import threading
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from fastapi.testclient import TestClient

from reroute import api
from reroute.gates import local_slack
from reroute.pipeline import slack_oauth as oauth
from reroute.pipeline import slack_source as source
from reroute.pipeline import slack_watch as watch
from reroute.tools.loader import load_scenario_inputs


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.delenv("REROUTE_SLACK_LIVE", raising=False)
    monkeypatch.setenv("REROUTE_MODE", "cached")
    monkeypatch.delenv("RENDER_EXTERNAL_URL", raising=False)
    monkeypatch.delenv("REROUTE_PUBLIC", raising=False)
    monkeypatch.delenv("SUPABASE_URL", raising=False)
    monkeypatch.delenv("SUPABASE_PUBLISHABLE_KEY", raising=False)


@pytest.mark.parametrize("failure", [None, "gmail", "airport"])
def test_shutdown_releases_all_watchers(monkeypatch, failure):
    local, personal = watch.Watch(), watch.Watch()
    signals = [threading.Event(), threading.Event()]
    local.signal, personal.signal = signals
    monkeypatch.setattr(api, "_S", {"slack_watch": local, "slack_lease": object()})
    monkeypatch.setattr(api.trip_memory, "_active", {"trip": {"slack_watch": personal}})
    stopped = []

    def stop(name):
        assert not api._LOCK.locked()
        stopped.append(name)
        if failure == name:
            raise RuntimeError(name)

    monkeypatch.setattr(api.gmail_push, "stop", lambda: stop("gmail"))
    monkeypatch.setattr(api.flight_monitor, "shutdown", lambda: stop("airport"))
    if failure:
        with pytest.raises(RuntimeError, match=failure):
            api.stop_gmail_push()
    else:
        api.stop_gmail_push()
    assert stopped == ["gmail", "airport"]
    assert all(signal.is_set() for signal in signals)
    assert "slack_lease" not in api._S


@pytest.mark.parametrize("interrupt", ["retry", "stop", "revoke"])
def test_external_history_after_twenty_pages(monkeypatch, interrupt):
    """21쪽에서 멈춰도 읽은 위치를 잃지 않고, 해제된 연결로는 더 읽지 않는다."""
    monkeypatch.setenv("REROUTE_PUBLIC", "1")
    monkeypatch.delenv("REROUTE_SLACK_HOME_TEAM_ID", raising=False)
    channel = source.Channel("G1", "test", live=True, account=SimpleNamespace(team="T1", token_for=lambda _: "test"))
    w = watch.Watch()
    w.channel, w.signal = channel, threading.Event()
    start = datetime.now(UTC)
    since = start - timedelta(days=3)
    rows = [{"ts": f"{since.timestamp() + i:.6f}", "text": "안녕", "user": "U1"} for i in range(300, -1, -1)]
    waits, sent = [], []

    def pace(team, method, stopped, approval):
        assert team == "T1" and not approval
        waits.append(method)
        if len(waits) == 21 and interrupt == "stop":
            stopped.set()

    def check_access():
        if len(waits) == 21 and interrupt == "revoke":
            raise source.ReadError("연결 해제")

    def page(req, timeout):
        query = parse_qs(urlsplit(req.full_url).query)
        assert query["limit"] == ["15"] and float(query["oldest"][0]) == (since - timedelta(microseconds=1)).timestamp()
        offset = int(query.get("cursor", ["0"])[0])
        sent.append(offset)
        if len(sent) == 21:
            raise TimeoutError
        nxt = str(offset + 15) if offset + 15 < len(rows) else ""
        return io.BytesIO(json.dumps({"ok": True, "messages": rows[offset:offset + 15],
                                      "response_metadata": {"next_cursor": nxt}}).encode())

    w.recovery = SimpleNamespace(check_access=check_access)
    monkeypatch.setattr(source, "_pace", pace)
    monkeypatch.setattr(source.urllib.request, "urlopen", page)
    state = SimpleNamespace(trip_id="test", tz="Asia/Seoul")
    with pytest.raises(source.ReadError):
        w._poll(w.signal, channel, state, start, since)
    assert w.cursor is None and len(waits) == 21
    if interrupt != "retry":
        assert len(sent) == 20
        return
    events, cursor = source.read(channel, state, w.cursor, start, w.signal, since)
    assert len(sent) == len(waits) == 42 and cursor["ts"] == f"{start.timestamp():.6f}"
    assert [e.source_record_id for e in events] == ["G1/" + row["ts"] for row in reversed(rows)]


@pytest.fixture
def client(monkeypatch):
    with TestClient(api.app) as c:
        assert c.post("/reset", json={"scenario_id": "S1"}).is_success
        monkeypatch.setattr(api.chat, "reply", lambda *a, **kw: pytest.fail("모델 경로 호출"))
        yield c


def action(c, name, value=""):
    return c.post("/slack/watch", json={"action": name, "value": value})


def status(c):
    return c.get("/slack/watch").json()


def message(c, text):
    result = c.post("/chat", json={"text": text}).json()
    assert result["llm_calls"] == 0
    return result


@pytest.mark.parametrize("target", [
    "#제주여행", "C-TRIP-JEJU", "https://trip.slack.com/archives/C-TRIP-JEJU",
    "https://app.slack.com/client/T123/C-TRIP-JEJU",
])
def test_select_does_not_read(client, monkeypatch, target):
    monkeypatch.setattr(source, "read", lambda *a: pytest.fail("승인 전 수신"))
    answer = message(client, f"슬랙 {target} 채널 읽어줘")
    state = status(client)
    assert state["phase"] == "ready" and state["ticket"] and state["channel"] == "제주여행"
    assert not state["active"] and state["last_ok"] is None
    assert "예제" in answer["reply"] and "slack.com" not in str(answer)
    assert "기다리고" in message(client, "지금 어느 채널 읽고 있어?")["reply"]


@pytest.mark.parametrize("target", ["", "제주", "#제주여행 #공항픽업", "다른채널",
                                     "https://trip.slack.com.invalid/archives/C-TRIP-JEJU"])
def test_unknown_channel_cancels_preview(client, target):
    prev = action(client, "select", "제주여행").json()["trip"]["slack"]
    assert action(client, "select", target).json()["trip"]["slack"]["phase"] == "error"
    assert action(client, "start", prev["ticket"]).status_code == 412
    assert not status(client)["active"]


def test_explicit_confirmation_stop_restart_and_reset(client, monkeypatch):
    calls = []
    ready = threading.Event()

    def read(channel, state, cursor, start, signal, since):
        calls.append((channel.name, cursor, start, signal))
        ready.set()
        return [], 1

    monkeypatch.setattr(source, "read", read)
    action(client, "select", "제주여행")
    ticket = status(client)["ticket"]
    assert action(client, "start", ticket).is_success and ready.wait(2)
    assert action(client, "start", ticket).status_code == 412
    assert action(client, "select", "공항픽업").status_code == 412
    assert len(calls) == 1 and status(client)["active"]
    assert "제주여행" in message(client, "지금 어느 채널 읽고 있어?")["reply"]
    assert client.get("/trip").json()["slack"]["channel"] == "제주여행"
    message(client, "슬랙 감지 중지")
    assert calls[0][-1].is_set() and status(client)["phase"] == "stopped"
    assert action(client, "start", ticket).status_code == 412
    ready.clear()
    action(client, "select", "#공항픽업")
    assert action(client, "start", status(client)["ticket"]).is_success and ready.wait(2)
    assert calls[1][:2] == ("공항픽업", None) and calls[1][2] > calls[0][2]
    assert client.post("/reset", json={"scenario_id": "S1"}).is_success
    assert calls[1][-1].is_set() and not status(client)["active"]


def test_public_demo_never_uses_token(client, monkeypatch):
    monkeypatch.setenv("REROUTE_PUBLIC", "1")
    monkeypatch.setenv("REROUTE_SLACK_LIVE", "1")
    monkeypatch.setattr(oauth, "_credentials", lambda: pytest.fail("공개 서버의 토큰 접근"))
    action(client, "select", "제주여행")
    assert not status(client)["live"]
    assert action(client, "start", status(client)["ticket"]).is_success
    signal = api._S["slack_watch"].signal
    api.stop_gmail_push()
    assert signal.is_set()


def test_late_response_ignored_after_stop(monkeypatch):
    state, _ = load_scenario_inputs("S1")
    worker = watch.Watch()
    worker.prepare("제주여행")
    old = worker.signal = threading.Event()

    def read(*args):
        worker.stop()
        worker.prepare("공항픽업")
        return [object()], 1

    monkeypatch.setattr(source, "read", read)
    worker._run(old, worker.channel, state, datetime.now(UTC))
    assert worker.channel.name == "공항픽업" and worker.ticket
    assert worker.last_ok is None and not worker.count


def test_error_retries_only_after_delay_and_success(monkeypatch):
    state, _ = load_scenario_inputs("S1")
    worker = watch.Watch()
    worker.prepare("제주여행")
    signal = worker.signal = threading.Event()
    cursors, delays = [], []
    monkeypatch.setattr(watch, "monotonic", lambda: sum(delays))
    original = source.read

    def read(channel, trip, cursor, *args):
        cursors.append(cursor)
        if len(cursors) == 2:
            raise source.ReadError("요청 제한", 73)
        return original(channel, trip, cursor, *args)

    def wait(delay):
        delays.append(delay)
        if len(delays) == 2:
            assert worker.count == 1 and worker.status()["phase"] == "error"
        if len(delays) == 3:
            signal.set()

    monkeypatch.setattr(source, "read", read)
    monkeypatch.setattr(signal, "wait", wait)
    worker._run(signal, worker.channel, state, datetime.now(UTC))
    assert cursors == [None, 1, 1] and delays[1] == 73
    assert worker.count == 2 and worker.last_ok and not worker.error


def _account():
    account = oauth.Account()
    account._token = oauth._CIPHER.encrypt(b"fake")
    account._allowed = {"C123"}
    return account


def test_live_metadata_only_and_history_boundary(monkeypatch):
    monkeypatch.setenv("REROUTE_SLACK_LIVE", "1")
    start = datetime.now(UTC)
    state, events = load_scenario_inputs("S1")
    times = [start - timedelta(seconds=1), start, start + timedelta(seconds=1)]
    info = {"ok": True, "channels": [{"name": "trip", "is_mpim": True, "id": "C123"}]}
    seen = []

    def metadata(url, **kwargs):
        seen.append(url)
        assert kwargs["params"]["types"] == "mpim" and kwargs["headers"]["Authorization"] == "Bearer fake"
        return httpx.Response(200, json=info)

    def read_new(channel, token, state, cursor_path, opener):
        assert channel == "C123" and token == "fake"
        return [events[0].model_copy(update={"occurred_at": t}) for t in times], {"ts": "123"}

    adapter = SimpleNamespace(commit_cursor=lambda *a: None, read_new=read_new)
    monkeypatch.setattr(source, "_adapter", lambda: adapter)
    monkeypatch.setattr(httpx, "get", metadata)
    account = _account()
    assert account.groups() == [{"id": "C123", "name": "trip"}]
    channel = source.select("C123", account)
    assert seen == ["https://slack.com/api/users.conversations"]
    got, _ = source.read(channel, state, None, start, threading.Event())
    assert [ev.occurred_at for ev in got] == [times[-1]]
    info["channels"][0]["is_member"] = False
    assert account.groups() == []
    with pytest.raises(source.ReadError, match="목록"):
        source.select("C123", account)


@pytest.mark.parametrize(("code", "text", "delay"), [
    ("invalid_auth", "인증", None), ("missing_scope", "권한", None), ("network", "연결", 30),
    ("429", "한도", 94),
])
def test_live_error_handling(monkeypatch, code, text, delay):
    monkeypatch.setenv("REROUTE_SLACK_LIVE", "1")
    channel = source.Channel("C123", "trip", True, _account())

    def read_new(*args, opener, **kwargs):
        if code == "429":
            opener("dummy")
        raise RuntimeError("슬랙 읽기 실패: " + code)

    def limited(*a, **kw):
        raise HTTPError("dummy", 429, "private", {"Retry-After": "94"}, None)

    monkeypatch.setattr(source.urllib.request, "urlopen", limited)
    monkeypatch.setattr(source, "_adapter", lambda: SimpleNamespace(commit_cursor=lambda *a: None, read_new=read_new))
    with pytest.raises(source.ReadError, match=text) as exc:
        source.read(channel, None, None, datetime.now(UTC), threading.Event())
    assert exc.value.retry == delay and "fake" not in str(exc.value)


def test_controls_do_not_open_a_trip_or_call_a_model(monkeypatch):
    monkeypatch.setattr(api, "_S", {})
    monkeypatch.setattr(api, "reset", lambda *args: pytest.fail("여행 초기화"))
    with TestClient(api.app) as c:
        assert c.get("/slack/watch").status_code == 412
        assert action(c, "select", "제주여행").status_code == 412
        assert c.post("/chat", json={"text": "슬랙 감지 중지"}).status_code == 412


def test_preview_respects_retry_after(monkeypatch):
    calls = []
    now = 100
    monkeypatch.setenv("REROUTE_SLACK_LIVE", "1")
    account = _account()
    monkeypatch.setattr(oauth, "monotonic", lambda: now)

    def metadata(*args, **kwargs):
        calls.append(now)
        return httpx.Response(429, headers={"Retry-After": "90"})

    monkeypatch.setattr(httpx, "get", metadata)
    for now in (100, 189, 190):
        with pytest.raises(source.ReadError, match="한도"):
            account.groups()
    assert calls == [100, 190]


def test_live_watch_reads_only_from_local_requests(client, monkeypatch):
    monkeypatch.setenv("REROUTE_SLACK_LIVE", "1")
    monkeypatch.setattr(source, "select", lambda *_: pytest.fail("외부에서 채널 정보 조회"))
    assert action(client, "select", "C123").status_code == 403
    assert client.post("/chat", json={"text": "슬랙 #제주여행 읽어줘"}).status_code == 403


@pytest.mark.parametrize(("choice", "hours"), [("now", 0), ("24h", 24), ("3d", 72), ("7d", 168)])
def test_lookback_from_start(choice, hours):
    start = datetime(2027, 5, 24, 5, 30, tzinfo=UTC)
    since, _ = watch._history(choice, start, "Asia/Seoul")
    assert since == (start - timedelta(hours=hours) if hours else None)


def test_date_in_trip_timezone_and_invalid_selection_keeps_ticket(client, monkeypatch):
    start = datetime(2027, 5, 23, 16, 30, tzinfo=UTC)
    monkeypatch.setattr(api, "_now", lambda _: start)
    ready = action(client, "select", "제주여행").json()["trip"]["slack"]
    assert ready["today"] == "2027-05-24" and ready["timezone"] == "Asia/Seoul"
    ticket = ready["ticket"]
    seen = []
    done = threading.Event()

    def read(channel, state, cursor, at, signal, since):
        seen.append((at, since))
        done.set()
        return [], 2

    monkeypatch.setattr(source, "read", read)
    payload = {"action": "start", "value": ticket}
    for choice, code in [("2027-05-25", 412), ("2027-02-30", 412), ("all", 422), ("", 422)]:
        assert client.post("/slack/watch", json={**payload, "lookback": choice}).status_code == code
        assert status(client)["ticket"] == ticket and not seen
    result = client.post("/slack/watch", json={**payload, "lookback": "2027-05-24"}).json()
    assert done.wait(2) and seen == [(start, datetime(2027, 5, 23, 15, tzinfo=UTC))]
    assert "2027-05-24" in result["reply"] and result["llm_calls"] == 0
    action(client, "stop")
    next_ticket = action(client, "select", "제주여행").json()["trip"]["slack"]["ticket"]
    done.clear()
    assert action(client, "start", next_ticket).is_success and done.wait(2)
    assert seen[-1] == (start, None) and status(client)["range_label"] == "지금부터"
    action(client, "stop")


def test_example_history_processed_once_before_live_updates(client, monkeypatch):
    queued = []

    class Deferred:
        def __init__(self, *, target, args, **kwargs):
            self.task = target, args

        def start(self):
            queued.append(self.task)

    monkeypatch.setattr(watch, "Thread", Deferred)
    ticket = action(client, "select", "제주여행").json()["trip"]["slack"]["ticket"]
    result = client.post("/slack/watch", json={"action": "start", "value": ticket, "lookback": "3d"}).json()
    assert "최근 3일" in result["reply"] and result["llm_calls"] == 0
    run, args = queued.pop()
    signal = args[0]
    counts = []

    def tick(seconds):
        counts.append(run.__self__.count)
        if len(counts) == 2:
            signal.set()

    monkeypatch.setattr(signal, "wait", tick)
    run(*args)
    panel = status(client)
    assert counts == [2, 2] and panel["history_count"] == 2
    notice, = panel["notices"]
    assert notice["phase"] == "confirmed" and "20:00" in notice["summary"]
    assert "이전 대화 2건, 새 메시지 0건" in message(client, "지금 어느 채널 읽고 있어?")["reply"]
    assert not client.get("/trip").json()["schedule_log"]
    action(client, "stop")


def test_history_with_141_reads_old_thread_once_and_resumes_after_failure(monkeypatch):
    monkeypatch.setenv("REROUTE_SLACK_LIVE", "1")
    channel = source.Channel("C123", "trip", True, _account())
    state, _ = load_scenario_inputs("S1")
    start = datetime.now(UTC)
    since = start - timedelta(days=7)
    boundary = f"{since.timestamp():.6f}"
    reply = f"{(start - timedelta(days=4)).timestamp():.6f}"
    later = f"{(start + timedelta(seconds=2)).timestamp():.6f}"
    starts, threads = [], []

    def page(request, **kwargs):
        url = urlsplit(request.full_url)
        params = parse_qs(url.query)
        if url.path.endswith(".history"):
            starts.append(float(params["oldest"][0]))
            rows = ([{"ts": boundary, "text": "저녁 8시로 하자", "user": "U1", "reply_count": 1}]
                    if starts[-1] < float(boundary) else [{"ts": later, "text": "확인", "user": "U2"}])
        else:
            assert url.path.endswith(".replies")
            threads.append(params["ts"][0])
            if len(threads) == 1:
                raise HTTPError("dummy", 429, "private", {"Retry-After": "61"}, None)
            rows = [{"ts": reply, "text": "좋아", "user": "U2"}]
        return io.BytesIO(json.dumps({"ok": True, "messages": rows}).encode())

    monkeypatch.setattr(source.urllib.request, "urlopen", page)
    signal = threading.Event()
    with pytest.raises(source.ReadError, match="한도"):
        source.read(channel, state, None, start, signal, since)
    first, cursor = source.read(channel, state, None, start, signal, since)
    assert [e.text for e in first] == ["저녁 8시로 하자", "좋아"]
    assert float(cursor["ts"]) == start.timestamp()
    second, _ = source.read(channel, state, cursor, start, signal, since)
    assert [e.text for e in second] == ["확인"]
    assert starts[0] == starts[1] < float(boundary) < starts[2]
    assert threads == [boundary, boundary]


@pytest.mark.parametrize("day", ["2026-12-01", "2026-12-21"])
def test_selected_date_starts_at_local_midnight_even_before_trip(monkeypatch, day):
    """출발 전 대화도 선택한 날짜부터 판정한다. 원문 확인 때도 같은 경계를 쓴다."""
    state, _ = load_scenario_inputs("S1")
    original = state.model_dump()
    start = datetime(2026, 12, 21, 5, tzinfo=UTC)
    since, label = watch._history(day, start, state.tz)
    assert since == datetime.fromisoformat(day + "T00:00:00+09:00")
    worker = watch.Watch()
    monkeypatch.setenv("REROUTE_SLACK_LIVE", "1")
    worker.started_at, worker.since, worker.range_label = start, since, label
    worker.signal = threading.Event()
    worker.channel = source.Channel("C123", "그룹 DM", True, _account())
    session = {"state": state, "slack_watch": worker}
    boundary = f"{since.timestamp():.6f}"
    first = {"ts": boundary, "user": "U1", "text": "렌터카 인수 1시간 늦추자", "reply_count": 1}
    reply = {"ts": f"{since.timestamp() + 30:.6f}", "user": "U2", "text": "좋아", "thread_ts": boundary}
    rows = [{"ts": f"{since.timestamp() - 0.000001:.6f}", "user": "U1", "text": "저녁 약속 취소하자"},
            first, *({"ts": f"{since.timestamp() + 60 + n:.6f}", "user": "U1", "text": "ㅎㅎ"} for n in range(100))]
    calls, reviewed, judged = [], [], []
    handle = watch.channel_filter.handle

    def count(event, state):
        judged.append(event.event_id)
        return handle(event, state)

    def page(request, **kwargs):
        url = urlsplit(request.full_url)
        params = parse_qs(url.query)
        oldest = float(params["oldest"][0])
        if url.path.endswith(".history"):
            calls.append(oldest)
            messages = [m for m in rows if float(m["ts"]) > oldest]
        else:
            assert url.path.endswith(".replies") and params["ts"] == [boundary]
            messages = [reply]
        return io.BytesIO(json.dumps({"ok": True, "messages": messages}).encode())

    monkeypatch.setattr(source, "deployed", lambda: False)
    monkeypatch.setattr(source.urllib.request, "urlopen", page)
    monkeypatch.setattr(watch.channel_filter, "handle", count)
    monkeypatch.setattr(local_slack, "enabled", lambda: True)
    monkeypatch.setattr(local_slack, "ask", lambda text, *_: reviewed.append(text))
    worker._poll(worker.signal, worker.channel, state, start, since)
    assert worker.history_count == worker.count == len(judged) == 102
    assert reviewed == [first["text"]]
    notice, = worker.status(session)["notices"]
    assert notice["phase"] == "clue" and "렌터카" in notice["title"]
    assert "이 여행" in notice["summary"] and "card" not in notice
    assert state.model_dump() == original
    # 정기 조회는 짧은 범위로 돌아가지만 승인 때 쓰는 답글 커서는 보존한다.
    worker._poll(worker.signal, worker.channel, state, start, since)
    assert worker.cursor["threads"][boundary] == reply["ts"]
    verified = set()
    assert worker.refresh_before_approval(state, verified=verified)
    assert set(judged) == verified
    assert len(judged) == worker.count == 102
    assert calls[0] == calls[2] == float(boundary) - 0.000001
    assert calls[1] >= calls[0]


@pytest.fixture
def slow_reading(monkeypatch):
    """지난 대화 세 줄을 읽는 중. 둘째 줄의 판정이 release까지 멈춰 있다(모델이 느릴 때)."""
    state, _ = load_scenario_inputs("S1")
    start = datetime(2026, 12, 21, 5, tzinfo=UTC)
    worker = watch.Watch()
    worker.channel = source.Channel("C123", "그룹 DM", False, _account())
    worker.ticket = "ticket"
    rows = [{"ts": f"{start.timestamp() - 90 + n * 30:.6f}", "user": f"U{n}", "text": text}
            for n, text in enumerate(["렌터카 인수 1시간 늦추자", "좋아", "ㅎㅎ"])]
    events = source._adapter().to_events(rows, "C123", state)
    busy, release, seen = threading.Event(), threading.Event(), []
    handle = watch.channel_filter.handle

    def slow(event, batch):
        seen.append(event.event_id)
        if len(seen) == 2:
            busy.set()
            assert release.wait(5)
        return handle(event, batch)

    monkeypatch.setattr(watch.channel_filter, "handle", slow)
    monkeypatch.setattr(source, "read", lambda *_, **__: (events, {"ts": rows[-1]["ts"], "threads": {}}))
    yield SimpleNamespace(worker=worker, state=state, start=start, busy=busy, release=release, seen=seen, events=events)
    release.set()
    worker.stop()


def _status_now(worker):
    """다른 요청이 하듯 다른 스레드에서 상태를 묻는다. 판정을 기다리면 None."""
    got = []
    asking = threading.Thread(target=lambda: got.append(worker.status()), daemon=True)
    asking.start()
    asking.join(1)
    return got[0] if got else None


def test_status_answers_while_history_is_read(slow_reading):
    r = slow_reading
    r.worker.start("ticket", r.state, r.start)
    assert r.busy.wait(5)
    shown = _status_now(r.worker)
    assert shown and shown["phase"] == "running" and shown["reading"] == {"done": 1, "total": 3}
    assert shown["received"] == 0
    signal = r.worker.signal
    r.release.set()
    for _ in range(100):
        if r.worker.status()["reading"] is None:
            break
        signal.wait(0.05)
    shown = r.worker.status()
    assert shown["reading"] is None and shown["received"] == 3


def test_stop_while_history_is_read_keeps_nothing(slow_reading):
    r = slow_reading
    r.worker.start("ticket", r.state, r.start)
    assert r.busy.wait(5)
    r.worker.stop()
    assert r.worker.status()["reading"] is None and not r.worker.status()["active"]
    r.release.set()
    with r.worker.reader:  # 읽던 작업이 끝날 때까지
        pass
    assert len(r.seen) == 2 and r.worker.count == 0 and not r.worker.changes and not r.worker.proofs


def test_pick_made_while_judging_is_kept(slow_reading):
    r = slow_reading
    w = r.worker
    w.signal, w.started_at = threading.Event(), r.start
    r.release.set()
    w._poll(w.signal, w.channel, r.state, r.start, None)
    assert w.changes
    r.seen.clear()
    r.busy.clear()
    r.release.clear()
    more = [{"ts": f"{r.start.timestamp() + n:.6f}", "user": "U1", "text": "ㅎㅎ"} for n in range(1, 4)]
    r.events[:] = source._adapter().to_events(more, "C123", r.state)
    polling = threading.Thread(target=w._poll, args=(w.signal, w.channel, r.state, r.start, None), daemon=True)
    polling.start()
    assert r.busy.wait(5)
    with w.lock:
        w.changes[0]["kept"] = True
    r.release.set()
    polling.join(5)
    assert not polling.is_alive() and w.changes[0]["kept"] is True and w.count == 6
