"""Slack 제안은 앱에 직접 반영하지 않는다. 승인할 때 근거와 일정이 모두 같아야 한다."""

import io
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from threading import Event, Thread
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient

from reroute import api
from reroute.pipeline import slack, slack_cards, slack_source, slack_watch

AT = "2027-05-24T20:00:00+09:00"
LATER = "2027-05-24T21:00:00+09:00"


def change(watch, key="a", **values):
    watch.changes.append({"event_id": key, "item_id": "APT-1", "item": "친구와 저녁 약속",
                          "change": "changed", "after": AT, "status": "confirmed", **values})
    watch.proofs[key] = {"source": f"C123/{key}", "at": datetime.fromisoformat("2027-05-24T14:02:00+09:00"),
                         "alias": "동행자B", "quote": "8시로 하자"}


@pytest.fixture
def room(monkeypatch):
    for name in ("SUPABASE_URL", "SUPABASE_PUBLISHABLE_KEY", "REROUTE_SLACK_LIVE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("REROUTE_MODE", "cached")
    monkeypatch.setattr(api, "_S", {})
    with TestClient(api.app) as client:
        assert client.post("/reset", json={"scenario_id": "S1"}).is_success
        watch = api._S["slack_watch"] = slack_watch.Watch()
        watch.channel = slack_source.Channel("C123", "제주여행")
        watch.generation = "start"
        watch.signal = Event()
        monkeypatch.setattr(api.chat, "reply", lambda *a: pytest.fail("모델 경로 호출"))
        monkeypatch.setattr(api.agent, "run", lambda *a: pytest.fail("모델 경로 호출"))
        yield client, watch


def notice(client):
    """판정한 알림 하나. 화면(GET)에서는 합의되지 않은 제안이 침묵하므로 판정 전체에서 읽는다."""
    r = client.get("/slack/watch")
    assert r.is_success
    (current,) = slack_cards.judged(api._S, api._now(api._S))["notices"]
    return current


def test_unconfirmed_proposals_are_silent_on_screen(room):
    """합의되지 않은 제안은 화면에 띄우지 않는다(판정 기록에는 남아 나중의 동의로 이어진다)."""
    client, watch = room
    change(watch, status="proposed")
    assert client.get("/slack/watch").json()["notices"] == []
    assert slack_cards.judged(api._S, api._now(api._S))["notices"][0]["phase"] == "proposed"
    watch.changes[-1]["status"] = "confirmed"  # 뒤에 동의가 나오면 그때 보인다
    assert [n["phase"] for n in client.get("/slack/watch").json()["notices"]] == ["confirmed"]


def confirm(client, card, ok=True):
    return client.post("/chat/confirm", json={"card_id": card, "ok": ok})


@pytest.mark.parametrize("case", ["unchanged", "edited", "deleted", "push", "stop", "expired", "failed",
                                  "early_edit", "early_delete", "late_reversal", "recheck_timeout",
                                  "smalltalk_push", "smalltalk_api", "smalltalk_both", "smalltalk_edit"])
def test_external_approval_continues_across_rate_limit(room, monkeypatch, case):
    """두 번째 페이지는 사용자 요청 밖에서 읽고, 확인이 끝나도 자동 승인하지 않는다."""
    client, watch = room
    state = api._S["state"]
    watch.started_at = datetime.fromisoformat("2027-05-24T13:59:00+09:00")
    watch.since = watch.started_at - timedelta(days=1)
    account = SimpleNamespace(team="T_EXTERNAL", token_for=lambda _: "fixture")
    watch.channel = slack_source.Channel("C123", "그룹 DM", True, account)
    monkeypatch.setattr(slack_source, "deployed", lambda: True)
    monkeypatch.delenv("REROUTE_SLACK_HOME_TEAM_ID", raising=False)
    clock = [100.0]
    for module in (slack_watch, slack_source):
        monkeypatch.setattr(module, "monotonic", lambda: clock[0])
    monkeypatch.setattr(slack_source, "_slots", {})
    monkeypatch.setattr(slack_watch, "APPROVAL_WAIT", 0.1)
    rows = [{"ts": str(1811134800 + i), "user": "UA" if i == 0 else "UB", "text": text}
            for i, text in enumerate(["저녁 9시로 미루자", "좋아", *(["잡담"] * 14)])]
    watch._apply(state, slack.to_events(rows, "C123", state), watch.started_at)
    watch.cursor = {"ts": rows[-1]["ts"], "threads": {}}
    card = notice(client)["card"]["card_id"]
    calls, workers = [], []
    waiting, resume = Event(), Event()

    def wait(seconds):
        waiting.set()
        assert resume.wait(5)
        clock[0] += seconds
        return watch.signal is None

    def worker(**kwargs):
        workers.append(Thread(**kwargs))
        return workers[-1]

    def page(req, timeout):
        query = parse_qs(urlsplit(req.full_url).query)
        calls.append(query.get("cursor", ["first"])[0])
        if "cursor" in query:
            if case == "failed":
                raise TimeoutError
            data = {"ok": True, "messages": rows[:-15][::-1]}
        else:
            if case == "recheck_timeout" and len(calls) > 1:
                raise TimeoutError
            data = {"ok": True, "messages": rows[-15:][::-1], "response_metadata": {"next_cursor": "second"}}
        return io.BytesIO(json.dumps(data).encode())

    monkeypatch.setattr(slack_watch, "Thread", worker)
    monkeypatch.setattr(watch.signal, "wait", wait)
    monkeypatch.setattr(slack_source.urllib.request, "urlopen", page)
    original = state.model_dump()
    try:
        assert confirm(client, card).status_code == 409
        assert waiting.wait(1)
        assert "다시 확인하고" in notice(client)["card"]["impact"]
        assert confirm(client, card).status_code == 409
        assert len(workers) == 1
        if case == "edited":
            rows[0].update(text="저녁 8시로 미루자", edited={"ts": "1811134899"})
        elif case == "deleted":
            rows[0] = {"ts": rows[0]["ts"], "subtype": "message_deleted"}
        elif case == "early_edit":
            rows[1].update(text="아니 안 돼", edited={"ts": "1811134899"})
        elif case == "early_delete":
            rows[1] = {"ts": rows[1]["ts"], "subtype": "message_deleted"}
        elif case.startswith("smalltalk"):
            msg = {"ts": "1811134899", "text": "ㅋㅋㅋ", "user": "UC"}
            if case != "smalltalk_api":
                watch.push = True
                monkeypatch.setattr(watch.account, "token_for", account.token_for)
                watch.receive(watch.signal, msg)
            if case != "smalltalk_push":
                rows.append(msg)
            if case == "smalltalk_edit":
                rows[1].update(text="아니 안 돼", edited={"ts": "1811134900"})
        elif case == "late_reversal":
            rows.append({"ts": "1811134899", "text": "아니 취소하자", "user": "UB"})
        elif case == "stop":
            watch.stop()
    finally:
        resume.set()
        for thread in workers:
            thread.join(2)
            assert not thread.is_alive()
    assert api._S["state"].model_dump() == original
    if case == "stop":
        assert calls == ["first"]
        return
    success = case in ("unchanged", "smalltalk_push", "smalltalk_api", "smalltalk_both")
    expected = ["first", "second"] + ([] if case == "failed" else ["first"])
    if case in ("smalltalk_api", "smalltalk_both", "smalltalk_edit", "late_reversal"):
        expected.append("second")  # 새 글 때문에 다음 쪽으로 밀린 동의까지 다시 확인
    assert calls == expected
    if success:
        ready = notice(client)["card"]
        assert ready["card_id"] == card and "다시 승인" in ready["impact"]
    if case == "push":
        watch.push = True
        monkeypatch.setattr(watch.account, "token_for", account.token_for)
        watch.receive(watch.signal, {"ts": "1811134999", "text": "아니 취소하자", "user": "UA"})
    if case == "expired":
        clock[0] += 120
        rows[0] = {"ts": rows[0]["ts"], "subtype": "message_deleted"}
    resume.clear()
    result = confirm(client, card)
    resume.set()
    for thread in workers:
        thread.join(2)
    if success:
        assert result.status_code == 200 and calls == expected
        assert next(i for i in api._S["state"].items if i.id == "APT-1").at == LATER
    else:
        assert result.status_code in (404, 409) and api._S["state"].model_dump() == original


@pytest.mark.parametrize("case", ["busy", "both_ready", "while_checking", "expired", "stop"])
def test_external_approval_keeps_results_per_card(room, monkeypatch, case):
    client, watch = room
    watch.started_at = datetime.fromisoformat("2027-05-24T13:59:00+09:00")
    watch.channel = slack_source.Channel("C123", "그룹 DM", True, SimpleNamespace(team="T_EXTERNAL"))
    monkeypatch.setattr(slack_source, "deployed", lambda: True)
    monkeypatch.delenv("REROUTE_SLACK_HOME_TEAM_ID", raising=False)
    monkeypatch.setattr(slack_watch, "APPROVAL_WAIT", 0.05)
    clock = [100.0]
    monkeypatch.setattr(slack_watch, "monotonic", lambda: clock[0])
    change(watch, "a", item_id="CAR-1")
    change(watch, "b", item_id="HTL-1")
    calls, workers = [], []
    waiting, resume = Event(), Event()

    def read(channel, *args, verified, **kwargs):
        calls.append(channel.approval_sources)
        waiting.set()
        assert resume.wait(4)
        verified.update(channel.approval_sources)
        return [], {"ts": "1811134899", "threads": {}}

    def worker(**kwargs):
        workers.append(Thread(**kwargs))
        return workers[-1]

    def cards():
        return [n["card"] for n in client.get("/slack/watch").json()["notices"]]

    monkeypatch.setattr(slack_source, "read", read)
    monkeypatch.setattr(slack_watch, "Thread", worker)
    a, b = [v["card_id"] for v in cards()]

    def begin(card):
        waiting.clear()
        resume.clear()
        assert confirm(client, card).status_code == 409 and waiting.wait(1)

    def finish():
        resume.set()
        for thread in workers:
            thread.join(2)
            assert not thread.is_alive()

    try:
        begin(a)
        if case == "busy":
            other = confirm(client, b)
            assert other.status_code == 409 and "다른 카드" in other.json()["reply"]
            assert len(calls) == 1
            return
        finish()
        begin(b)
        assert "다시 승인" in cards()[0]["impact"]
        if case == "while_checking":
            assert confirm(client, a).status_code == 200
            assert len(calls) == 2
            return
        finish()
        assert len(calls) == 2 and calls[0] != calls[1]
        if case == "expired":
            clock[0] += 46
            resume.clear()
            assert confirm(client, a).status_code == 409
            assert len(calls) == 3
            return
        if case == "stop":
            watch.stop()
            assert confirm(client, a).status_code in (404, 409)
            return
        assert all("다시 승인" in x["impact"] for x in cards())
        assert confirm(client, a).status_code == 200
        assert confirm(client, b).status_code == 200
        assert len(calls) == 2
    finally:
        finish()


@pytest.mark.parametrize("more_pages", [False, True])
def test_long_range_approval_rechecks_from_thread_root_or_holds(room, monkeypatch, more_pages):
    client, watch = room
    state = api._S["state"]
    watch.started_at = datetime.fromisoformat("2027-05-24T15:00:00+09:00")
    watch.since = watch.started_at - timedelta(days=14)
    account = SimpleNamespace(team="T-EXTERNAL", token_for=lambda cid: "fixture")
    watch.channel = slack_source.Channel("C123", "그룹 DM", True, account)
    monkeypatch.setattr(slack_source, "deployed", lambda: True)
    monkeypatch.setattr(slack_source, "_slots", {})
    monkeypatch.delenv("REROUTE_SLACK_HOME_TEAM_ID", raising=False)
    root = "1811134700.000001"
    first, second = "1811134800.000001", "1811134860.000002"
    thread = {"ts": root, "user": "U0", "text": "얘들아", "reply_count": 2}
    proposal = {"ts": first, "thread_ts": root, "user": "UA", "text": "저녁 9시로 미루자"}
    agreement = {"ts": second, "thread_ts": root, "user": "UB", "text": "좋아"}
    watch._apply(state, slack.to_events([thread, proposal, agreement], "C123", state), watch.started_at)
    watch.cursor = {"ts": str(watch.started_at.timestamp()), "threads": {root: second, "1811034000": "1811034005"}}
    calls = []

    def page(request, **kwargs):
        url = urlsplit(request.full_url)
        params = parse_qs(url.query)
        calls.append((url.path, params["oldest"][0]))
        assert params["limit"] == ["15"]
        if url.path.endswith(".history"):
            messages = [thread]
        else:
            assert params["ts"] == [root]
            messages = [thread, proposal, agreement]
        data = {"ok": True, "messages": messages}
        if more_pages:
            data["response_metadata"] = {"next_cursor": "more"}
        return io.BytesIO(json.dumps(data).encode())

    monkeypatch.setattr(slack_source.urllib.request, "urlopen", page)
    before = state.model_dump()
    response = confirm(client, notice(client)["card"]["card_id"])
    assert calls[0] == ("/api/conversations.history", "1811134700.000000")
    assert watch.cursor["threads"]["1811034000"] == "1811034005"
    assert watch.since == watch.started_at - timedelta(days=14)
    if more_pages:
        assert response.status_code == 409 and "확인 중" in response.json()["reply"]
        assert watch.recheck and not watch.recheck.done.is_set()
        watch.stop()
        assert api._S["state"].model_dump() == before
    else:
        assert response.status_code == 200
        assert calls[1:] == [("/api/conversations.replies", root)]


@pytest.mark.parametrize("thread", [False, True])
@pytest.mark.parametrize("missing", ["proposal", "agreement", "placeholder", "edited", None])
def test_approval_checks_messages_before_cursor_even_without_delete_event(room, monkeypatch, thread, missing):
    """삭제 이벤트 없이 원글 또는 합의만 사라졌다. 커서는 이미 두 글을 지났다."""
    client, watch = room
    state = api._S["state"]
    watch.started_at = datetime.fromisoformat("2027-05-24T13:59:00+09:00")
    watch.channel = slack_source.Channel("C123", "그룹 DM", True, SimpleNamespace(token_for=lambda cid: "fixture"))
    monkeypatch.setattr(slack_source, "deployed", lambda: False)
    first, second = "1811134800.000001", "1811134860.000002"
    proposal = {"ts": first, "user": "UA", "text": "저녁 9시로 미루자"}
    agreement = {"ts": second, "user": "UB", "text": "좋아"}
    if thread:
        proposal["reply_count"] = 1
        agreement["thread_ts"] = first
    calls = []

    class Clock(datetime):
        @classmethod
        def now(cls, tz):
            return datetime.fromtimestamp(1811134900, tz)

    def page(request, **kwargs):
        url = urlsplit(request.full_url)
        params = parse_qs(url.query)
        assert params["channel"] == ["C123"]
        calls.append(url.path)
        if url.path.endswith(".history"):
            rows = [proposal] if thread else [proposal, agreement]
        else:
            assert thread and url.path.endswith(".replies") and params["ts"] == [first]
            rows = [proposal, agreement]
        return io.BytesIO(json.dumps({"ok": True, "messages": [r for r in rows if r]}).encode())

    monkeypatch.setattr(slack, "datetime", Clock)
    monkeypatch.setattr(slack_source.urllib.request, "urlopen", page)
    assert watch.refresh_before_approval(state)
    cid = notice(client)["card"]["card_id"]
    assert watch.count == 2
    calls.clear()
    if missing == "proposal":
        proposal = None
    elif missing == "agreement":
        agreement = None
    elif missing == "placeholder":
        agreement = {**agreement, "subtype": "tombstone", "text": "deleted"}
    elif missing == "edited":
        # 제안의 수정 시각도 기존 커서보다 앞선다. 원문 ID만 같다고 승인하면 안 된다.
        watch.cursor["ts"] = "1811134890.000003"
        proposal = {**proposal, "edited": {"ts": "1811134830.000003"}, "text": "저녁 10시로 미루자"}
    before = state.model_dump()
    response = confirm(client, cid)
    assert response.status_code == (409 if missing else 200)
    assert len(calls) == (2 if thread and proposal else 1)
    assert watch.count == 2
    if missing:
        assert api._S["state"].model_dump() == before
        assert "보류" in response.json()["reply"]
        assert all("card" not in n for n in client.get("/slack/watch").json()["notices"])
    else:
        assert next(i.at for i in api._S["state"].items if i.id == "APT-1") == LATER


@pytest.mark.parametrize("reply", ["원래대로 하자", "조회 실패", "응답 지연", "동일"])
def test_live_approval_rereads_selected_room_before_poll_interval(room, monkeypatch, reply):
    client, watch = room
    state = api._S["state"]
    watch.channel = slack_source.Channel("C123", "그룹 DM", live=True)
    watch.started_at = api._S["scenario_time"]
    events = slack.to_events([
        {"ts": "1811134800.000001", "user": "UA", "text": "저녁 9시로 미루자"},
        {"ts": "1811134860.000002", "user": "UB", "text": "좋아"},
        {"ts": "1811134920.000003", "user": "UA", "text": "원래대로 하자"},
    ], "C123", state)
    calls = []
    clock = [0]
    monkeypatch.setattr(slack_watch, "monotonic", lambda: clock[0])

    def read(channel, trip, cursor, start, signal, since, *, verified=None):
        calls.append((channel.id, cursor))
        if verified is not None:
            verified.update(e.event_id for e in events[:2])
        if not cursor:
            return events[:2], 1
        if reply == "조회 실패":
            raise slack_source.ReadError("요청 제한", 60)
        if reply == "응답 지연":
            clock[0] += 12
            return [], 2
        return ([] if reply == "동일" else events[2:]), 2

    monkeypatch.setattr(slack_source, "read", read)
    assert watch.refresh_before_approval(state)
    cid = notice(client)["card"]["card_id"]
    response = confirm(client, cid)
    assert calls == [("C123", None), ("C123", 1)]
    assert response.status_code == (200 if reply == "동일" else 409)
    app = next(i for i in api._S["state"].items if i.id == "APT-1")
    assert app.at == (LATER if reply == "동일" else "2027-05-24T20:45:00+09:00")
    if reply == "조회 실패":
        assert watch.cursor == 1 and watch.error and "보류" in response.json()["reply"]
    elif reply == "응답 지연":
        assert "보류" in response.json()["reply"]
    elif reply == "동일":
        assert next(i for i in watch.latest.items if i.id == "APT-1").at == LATER
    else:
        assert "card" not in notice(client)


@pytest.mark.parametrize("target", ["CAR-1", "HTL-1", "FLT-1"])
@pytest.mark.parametrize("ok", [False, True])
def test_vendor_inquiry_records_only_simulation(room, target, ok):
    client, watch = room
    change(watch, item_id=target)
    items = client.get("/trip").json()["items"]
    card = notice(client)["card"]
    assert card["type"] == "vendor_request" and "모의 발송" in card["impact"]
    if target == "CAR-1":
        assert "19:40" in card["impact"] and "대안" in card["impact"]
    r = confirm(client, card["card_id"], ok)
    assert r.status_code == 200
    assert r.json()["trip"]["items"] == items
    records = r.json()["trip"]["vendor_requests"]
    assert len(records) == int(ok)
    if ok:
        assert records[0]["item_id"] == target and records[0]["simulated"]
    assert notice(client)["resolution"] == ("simulated" if ok else "declined")
    assert confirm(client, card["card_id"]).status_code == 404


def test_preview_then_approve_once(room):
    c, w = room
    change(w)
    original = api._S["state"].model_dump()
    card = notice(c)["card"]
    assert card["impact"] and notice(c)["card"] == card
    assert c.get("/trip").json()["slack"]["notices"][0]["card"] == card
    assert c.post("/chat/confirm", json={"card_id": card["card_id"]}).status_code == 422
    assert original == api._S["state"].model_dump()
    result = confirm(c, card["card_id"]).json()
    assert result["llm_calls"] == 0
    assert result["trip"]["schedule_log"] == [
        {"item_id": "APT-1", "before": "2027-05-24T20:45:00+09:00", "after": AT}]
    assert notice(c)["summary"] == "Slack 20:00 / 앱 20:00"
    assert notice(c)["resolution"] == "applied" and "card" not in notice(c)
    assert confirm(c, card["card_id"]).status_code == 404
    assert len(c.get("/trip").json()["schedule_log"]) == 1


def test_one_winner_for_concurrent_clicks(room):
    c, w = room
    change(w)
    card = notice(c)["card"]["card_id"]
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: confirm(c, card).status_code, range(2)))
    assert sorted(results) == [200, 404]
    assert len(c.get("/trip").json()["schedule_log"]) == 1


def test_decline_survives_repeat_but_allows_new_time(room):
    c, w = room
    change(w)
    assert confirm(c, notice(c)["card"]["card_id"], False).is_success
    change(w, "again")
    assert "card" not in notice(c) and notice(c)["resolution"] == "declined"
    assert "/ 앱 20:45" in notice(c)["summary"]
    assert not c.get("/trip").json()["schedule_log"]
    change(w, "later", after=LATER)
    assert "card" in notice(c) and "21:00" in notice(c)["summary"]
    change(w, "new-consensus", after=AT)
    assert "card" in notice(c) and "20:00" in notice(c)["summary"]


@pytest.mark.parametrize("reason", [
    "revision", "overlap", "must_keep", "correction", "withdrawal", "channel", "generation",
    "stopped", "missing", "cancelled", "error", "edited", "conflict", "trip",
])
def test_stale_approval_never_writes(room, reason):
    c, w = room
    change(w)
    card = notice(c)["card"]["card_id"]
    state = api._S["state"]
    if reason == "revision":
        next(i for i in state.items if i.id == "APT-1").revision += 1
    elif reason == "overlap":
        next(i for i in state.items if i.type == "ticket").at = AT
    elif reason == "must_keep":
        state.traveler["must_keep"].append("APT-1")
    elif reason == "correction":
        change(w, "b", after=LATER)
    elif reason == "withdrawal":
        change(w, "b", status="clue", why="제안을 거둠")
    elif reason == "channel":
        w.channel = slack_source.Channel("C456", "공항픽업")
    elif reason == "generation":
        w.generation = "restart"
    elif reason == "stopped":
        w.stop()
    elif reason == "missing":
        w.proofs.clear()
    elif reason == "cancelled":
        change(w, "b", change="cancelled", after=None)
    elif reason == "error":
        w.error = "연결 중단"
    elif reason == "edited":
        w.proofs["a"]["source"] = "C123/new"
    elif reason == "conflict":
        w.proofs["a"]["ambiguous"] = True
    elif reason == "trip":
        state.trip_id = "different"
    original = state.model_dump()
    r = confirm(c, card)
    assert r.status_code == 409 and "적용하지" in r.json()["reply"]
    assert api._S["state"].model_dump() == original
    assert not r.json()["trip"]["schedule_log"]


@pytest.mark.parametrize("status", ["proposed", "clue"])
def test_unconfirmed_never_gets_a_card(room, status):
    c, w = room
    change(w, status=status)
    assert "card" not in notice(c)


@pytest.mark.parametrize(("target", "reason"), [
    ("CAR-1", "업체"), ("FLT-1", "업체"), ("HTL-1", "업체"), ("TKT-1", "업체"), ("APT-1", "꼭 지킬"),
])
def test_protected_cancellation(room, target, reason):
    c, w = room
    api._S["state"].traveler["must_keep"].append("APT-1")
    change(w, change="cancelled", item_id=target, after=None)
    report = notice(c)
    assert reason in report["blocked"] and "card" not in report
    assert not c.get("/trip").json()["vendor_requests"]


@pytest.mark.parametrize("ok", [True, False])
def test_cancel_only_personal_appointment(room, ok):
    c, w = room
    change(w, change="cancelled", after=None)
    r = confirm(c, notice(c)["card"]["card_id"], ok)
    assert r.status_code == 200 and r.json()["llm_calls"] == 0
    item = next(i for i in r.json()["trip"]["items"] if i["id"] == "APT-1")
    assert (item["status"] == "cancelled") == ok
    assert bool(r.json()["trip"]["schedule_log"]) == ok
    assert "card" not in notice(c)


def test_new_appointment_is_linked_and_not_repeated(room):
    c, w = room
    new = {"item_id": None, "item": "공항 카페", "change": "new", "after": "2027-05-25T10:00:00+09:00"}
    change(w, **new)
    assert "미등록" in notice(c)["summary"]
    r = confirm(c, notice(c)["card"]["card_id"])
    assert r.is_success and "앱 10:00" in notice(c)["summary"]
    assert "앱 10:00" in c.post("/chat", json={"text": "슬랙에서 카페 몇 시?"}).json()["reply"]
    change(w, "repeat", **new)
    assert "card" not in notice(c)
    assert len([i for i in r.json()["trip"]["items"] if i.get("name") == "공항 카페"]) == 1


@pytest.mark.parametrize("quote,after,asked", [
    ("내일 10시에 카페 가자", "2027-05-25T10:00:00+09:00", "오전 10시인가요, 오후 10시인가요?"),
    ("내일 7시에 카페 가자", "2027-05-25T19:00:00+09:00", "오후 7시인가요, 오전 7시인가요?"),
    ("내일 오전 10시에 카페 가자", "2027-05-25T10:00:00+09:00", None),
    ("내일 저녁 7시에 카페 가자", "2027-05-25T19:00:00+09:00", None),
    ("내일 19시에 카페 가자", "2027-05-25T19:00:00+09:00", None),
    ("5시에 카페 가자", "2027-05-24T17:00:00+09:00", None),  # 오전 5시는 이미 지났다
])
def test_guessed_half_of_the_day_is_asked_on_the_card(room, quote, after, asked):
    c, w = room
    change(w, item_id=None, item="카페", change="new", after=after)
    w.proofs["a"]["quote"] = quote
    impact = notice(c)["card"]["impact"]
    assert asked in impact if asked else "인가요" not in impact


def test_move_near_the_old_time_is_not_asked(room):
    c, w = room  # 20:45 약속을 "8시로 하자"
    change(w)
    assert "인가요" not in notice(c)["card"]["impact"]


def test_overlap_and_late_risk(room):
    c, w = room
    ticket = next(i for i in api._S["state"].items if i.type == "ticket")
    change(w, after=ticket.at)
    assert "겹쳐" in notice(c)["blocked"] and "card" not in notice(c)
    change(w, "b", after=AT)
    assert "에는 갈 수 없어요" in notice(c)["card"]["impact"]


MORNING = "2027-05-24T08:00:00+09:00"


@pytest.mark.parametrize("whole", [True, False])
def test_routie_asks_the_time_and_the_answer_still_needs_a_card(room, whole):
    # 시각을 하나로 못 정한 말: 루티가 묻고, 사용자가 고른 시각도 일정을 바로 바꾸지 않는다(확정이면 확인 카드)
    client, watch = room
    before = api._S["state"].model_copy(deep=True)
    change(watch, status="clue", after=None, question="친구와 저녁 약속 시각이 05/24 08:00 · 05/24 20:00 중 언제인가요?",
           options=[MORNING, AT], confirm=whole)
    asked = notice(client)
    assert asked["question"].endswith("중 언제인가요?") and "card" not in asked
    assert [o["label"] for o in asked["options"]] == ["05/24 08:00", "05/24 20:00"]
    assert all(o["choice_id"].startswith("SLQ-") and "value" not in o for o in asked["options"])  # 원문 ID·값은 서버에만
    r = client.post("/slack/watch", json={"action": "answer", "value": asked["options"][1]["choice_id"]})
    assert r.is_success and "앱 일정은 아직 그대로" in r.json()["reply"]
    assert api._S["state"].items == before.items
    answered = notice(client)
    assert "question" not in answered and "사용자가 시각을 고름" in answered["label"]
    if not whole:
        assert answered["phase"] == "clue" and "card" not in answered
        return
    assert answered["phase"] == "confirmed" and answered["card"]
    assert confirm(client, answered["card"]["card_id"]).is_success
    assert next(i for i in api._S["state"].items if i.id == "APT-1").at.startswith("2027-05-24T20:00")


def test_stale_choice_is_refused(room):
    client, _ = room
    r = client.post("/slack/watch", json={"action": "answer", "value": "SLQ-" + "0" * 32})
    assert r.status_code == 404


# #266 악천후 이동 제한: Slack 합의 카드도 일반 채팅과 같은 날씨 검사를 거친다
NOON = "2027-05-25T12:00:00+09:00"


def _storm_room(monkeypatch, scenario):
    for name in ("SUPABASE_URL", "SUPABASE_PUBLISHABLE_KEY", "REROUTE_SLACK_LIVE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("REROUTE_MODE", "cached")
    monkeypatch.setattr(api, "_S", {})
    client = TestClient(api.app)
    assert client.post("/reset", json={"scenario_id": scenario}).is_success
    watch = api._S["slack_watch"] = slack_watch.Watch()
    watch.channel = slack_source.Channel("C123", "제주여행")
    watch.generation = "start"
    watch.signal = Event()
    # "애월 해안 산책 정오 12시로 미룰까?" → "그래 ㅇㅋ"로 합의된 상태
    change(watch, item_id="APT-1", item="애월 해안 산책", after=NOON)
    return client, watch


def _walk():
    return next(i for i in api._S["state"].items if i.id == "APT-1")


@pytest.mark.parametrize("scenario", ["S28", "S32"])
def test_storm_blocks_the_slack_card(monkeypatch, scenario):
    client, _ = _storm_room(monkeypatch, scenario)
    before = _walk().model_dump()
    held = notice(client)
    assert "card" not in held and "이동 위험" in held["blocked"] and "날씨 때문에 시간 변경을 보류" in held["blocked"]
    assert not any(w in held["blocked"] for w in ("대안", "다른 시간"))  # 변경을 유도하지 않는다
    assert _walk().model_dump() == before and getattr(api._S["state"], "schedule_log", []) == []


def test_restriction_after_the_card_is_refused_at_approval(monkeypatch):
    from reroute.tools import weather

    client, _ = _storm_room(monkeypatch, "S28")
    check = weather.option_check
    monkeypatch.setattr(weather, "option_check", lambda *a: ("", False))  # 카드를 띄울 때는 제한이 없었다
    card = notice(client)["card"]["card_id"]
    monkeypatch.setattr(weather, "option_check", check)  # 그 뒤 태풍으로 이동 제한
    before, log = _walk().model_dump(), list(getattr(api._S["state"], "schedule_log", []))
    r = confirm(client, card)
    assert r.status_code == 409 and "이동 위험" in r.json()["reply"] and "적용하지 않았어요" in r.json()["reply"]
    assert _walk().model_dump() == before and getattr(api._S["state"], "schedule_log", []) == log


def test_caution_only_still_approves_with_the_weather_basis(monkeypatch):
    client, _ = _storm_room(monkeypatch, "S25")  # 비 예보(주의)는 이동 제한이 아니다
    shown = notice(client)
    assert "강수 확률" in shown["card"]["impact"]
    assert confirm(client, shown["card"]["card_id"]).is_success
    assert _walk().at.startswith("2027-05-25T12:00")


def test_declining_under_storm_keeps_the_schedule(monkeypatch):
    from reroute.tools import weather

    client, _ = _storm_room(monkeypatch, "S28")
    monkeypatch.setattr(weather, "option_check", lambda *a: ("", False))
    card = notice(client)["card"]["card_id"]
    before = _walk().model_dump()
    assert confirm(client, card, ok=False).is_success
    assert _walk().model_dump() == before


# #288 리뷰 P1: 시각을 골라 만든 카드도 승인 직전에 읽은 철회·반대를 놓치지 않는다
@pytest.mark.parametrize("reply", [("UA", "원래대로 하자"), ("UB", "싫어"), None])
def test_chosen_time_card_is_refused_after_a_retraction(room, monkeypatch, reply):
    from reroute.gates import local_slack

    client, watch = room
    state = api._S["state"]
    next(i for i in state.items if i.id == "APT-1").at = "2027-05-25T14:00:00+09:00"  # 14시 기준 "8시" → 08:00·20:00 동점
    monkeypatch.setenv("REROUTE_LOCAL_SLACK", "1")
    for key in ("CI", "REROUTE_PUBLIC", "RENDER_EXTERNAL_URL", "RENDER"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(local_slack, "_answers", {})
    monkeypatch.setattr(local_slack, "_asks", {})
    label = local_slack.Label(decision="confirmed", item="APT-1", after="05-25 20:00", quote="약속 8시로 바꿔놨어",
                              when="8시로", done="바꿔놨어")
    monkeypatch.setattr(local_slack, "ask", lambda text, *a: label if "바꿔놨어" in text else None)
    watch.channel = slack_source.Channel("C123", "그룹 DM", live=True)
    watch.started_at = api._S["scenario_time"]
    messages = [{"ts": "1811134800.000001", "user": "UA", "text": "약속 8시로 바꿔놨어"}]
    if reply:
        messages.append({"ts": "1811134860.000002", "user": reply[0], "text": reply[1]})
    events = slack.to_events(messages, "C123", state)

    def read(channel, trip, cursor, *a, verified=None):
        if verified is not None:
            verified.update(e.event_id for e in events)
        return (events[:1], 1) if not cursor else (events[1:], 2)

    monkeypatch.setattr(slack_source, "read", read)
    assert watch.refresh_before_approval(state)
    asked = notice(client)
    assert "card" not in asked and len(asked["options"]) == 2
    evening = next(o for o in asked["options"] if o["label"].endswith("20:00"))
    assert client.post("/slack/watch", json={"action": "answer", "value": evening["choice_id"]}).is_success
    card = notice(client)["card"]["card_id"]
    r = confirm(client, card)  # 승인 직전 다시 읽는다: 그새 온 대답까지
    walk = next(i for i in api._S["state"].items if i.id == "APT-1")
    if reply is None:
        assert r.status_code == 200 and walk.at.startswith("2027-05-25T20:00")
    else:
        assert r.status_code == 409 and walk.at == "2027-05-25T14:00:00+09:00"


# #209 3단계: Slack 합의와 앱 값 중 무엇을 채택할지는 Conflict Resolver가 정한다
@pytest.mark.parametrize("edited", [False, True])
def test_app_edit_after_the_agreement_asks_which_one_is_right(room, edited):
    client, watch = room
    state = api._S["state"]
    apt = next(i for i in state.items if i.id == "APT-1")
    change(watch, at="2027-05-24T14:02:00+09:00", revision=apt.revision)
    if edited:  # 합의를 감지한 뒤 사용자가 앱에서 약속을 따로 21시 30분으로 옮겼다
        apt.at, apt.revision = "2027-05-24T21:30:00+09:00", apt.revision + 1
    card = notice(client)["card"]
    asked = "앱에서 따로 바꾼 시각" in card["impact"]
    assert asked is edited
    (line,) = [r for r in api._S["conflict_log"] if r["subject"] == ["appointment", "APT-1", "at"]]
    assert (line["outcome"], line["rule"]) == (("ask_user", "authority_stale") if edited else ("adopt", "authority"))
    assert line["rules_version"] == "cr-2" and len(line["claims"]) == 2
    notice(client)  # 다시 그려도 같은 판정은 한 번만 남는다
    assert len([r for r in api._S["conflict_log"] if r["subject"][1] == "APT-1"]) == 1
    r = confirm(client, card["card_id"])  # 승인은 사용자의 선택: Slack 합의 시각으로 바꾼다
    assert r.status_code == 200 and next(i for i in api._S["state"].items if i.id == "APT-1").at == AT


def test_slack_talk_never_sets_a_booking_value(room):
    client, watch = room
    change(watch, item_id="CAR-1", item="렌터카", at="2027-05-24T14:02:00+09:00")
    card = notice(client)["card"]
    assert card["type"] == "vendor_request"  # 업체 예약은 문의만
    (line,) = [r for r in api._S["conflict_log"] if r["subject"][1] == "CAR-1"]
    assert (line["outcome"], line["rule"], line["claims"][-1]["source"] if line["claims"][-1]["event_id"] == "a"
            else line["claims"][0]["source"]) == ("adopt", "authority", "slack_confirmed")
    assert "Slack 확정 합의" in line["reason"] and line["chosen"] != AT
