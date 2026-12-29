"""#307. 실제 Slack 호출 없이 서명부터 여행별 감지와 복구·승인까지 확인한다."""

import hmac
import json
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from reroute import api
from reroute.gates import channel_filter, local_slack
from reroute.pipeline import (
    slack,
    slack_cards,
    slack_events,
    slack_oauth,
    slack_source,
    slack_watch,
)
from reroute.tools.loader import load_scenario_inputs

STAMP = 1811134790
SECRET = "test-signature-only"
FIRST = "1811134800.000001"
SECOND = "1811134860.000002"
THIRD = "1811134920.000003"
PROPOSAL = {"ts": FIRST, "user": "UA", "text": "저녁 9시로 미루자"}
AGREE = {"ts": SECOND, "user": "UB", "thread_ts": FIRST, "text": "좋아"}


def post(client, payload, *, timestamp=STAMP, secret=SECRET):
    body = json.dumps(payload, ensure_ascii=False).encode()
    digest = hmac.digest(secret.encode(), f"v0:{timestamp}:".encode() + body, "sha256").hex()
    return client.post("/slack/events", content=body, headers={
        "x-slack-request-timestamp": str(timestamp), "x-slack-signature": "v0=" + digest,
        "content-type": "application/json",
    })


def send(client, message, *, team="TA", room="C123", kind="mpim", eid="Ev1"):
    payload = {"type": "event_callback", "team_id": team, "event_id": eid,
               "event": {"type": "message", "channel_type": kind, "channel": room, **message}}
    response = post(client, payload)
    assert response.status_code == 200 and response.json() == {"ok": True}


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("SLACK_SIGNING_SECRET", SECRET)
    monkeypatch.setattr(slack_source, "live_enabled", lambda: True)
    monkeypatch.setattr(slack_oauth, "live_enabled", lambda: True)
    monkeypatch.setattr(slack_source, "deployed", lambda: True)
    monkeypatch.setattr(slack_events, "time", lambda: STAMP)
    monkeypatch.setattr(slack_events, "_subscriptions", {})
    monkeypatch.setattr(slack_source, "read", lambda *a, **k: pytest.fail("예상 밖 Slack 조회"))
    monkeypatch.setattr(api.agent, "run", lambda *a, **k: pytest.fail("모델 호출"))
    return TestClient(api.app)


@pytest.fixture
def create(client, monkeypatch):
    class Clock(datetime):
        @classmethod
        def now(cls, tz):
            return datetime.fromtimestamp(STAMP, tz)

    monkeypatch.setattr(slack_watch, "datetime", Clock)
    monkeypatch.setattr(slack_watch, "Thread", lambda **kw: SimpleNamespace(start=lambda: None))
    sessions = []

    def start(team="TA", room="C123", *, ready=False):
        watch = slack_watch.Watch()
        watch.account.team = team
        watch.account._token = slack_oauth._CIPHER.encrypt(b"fixture-only")
        watch.account._allowed = {room}
        state, _ = load_scenario_inputs("S1")
        session = {"state": state, "slack_watch": watch}
        sessions.append(session)
        watch.prepare(room)
        if not ready:
            watch.start(watch.ticket, state)
        return session, watch

    yield start
    for session in sessions:
        slack_watch.release(session)


def poll(monkeypatch, watch, messages, during=None, *, approve=False):
    events = slack.to_events(messages, watch.channel.id, watch.latest)
    nxt = {"ts": THIRD, "threads": {FIRST: SECOND}}

    def read(channel, state, cursor, *args, **kwargs):
        if during:
            during()
        return events, nxt

    monkeypatch.setattr(slack_source, "read", read)
    if approve:
        return watch.refresh_before_approval(watch.latest)
    return watch._read(watch.signal, watch.channel, watch.latest, watch.started_at, watch.since)


@pytest.mark.parametrize("prefix,related", [
    ("", True), ("2026년 5월 24일 ", False), ("5월 24일 ", True), ("2027-05-24 ", True), ("KE1207 ", True),
])
def test_history_discussion_without_flight_or_date_keeps_objection(create, monkeypatch, prefix, related):
    session, watch = create()
    start = datetime(2026, 12, 20, tzinfo=UTC)
    watch.started_at = start
    watch.since, watch.range_label = slack_watch._history("2026-12-01", start, session["state"].tz)
    first = str(start.timestamp() - 86400)
    if not prefix:
        # 편명이 없는 여행도 이전 대화 조회를 계속할 수 있어야 한다.
        for item in watch.latest.items:
            if item.type == "flight":
                del item.flight
    messages = [
        {**PROPOSAL, "ts": first, "text": prefix + "저녁 약속 10시로 미루자"},
        {**AGREE, "ts": str(float(first) + 5), "thread_ts": first, "text": "싫어"},
    ]
    poll(monkeypatch, watch, messages)
    status = watch.status(session)
    assert status["history_count"] == 2
    if related:
        assert [n["phase"] for n in status["notices"]] == ["conflict"]
        assert "“싫어”" in status["notices"][0]["evidence"]
    else:
        assert not watch.changes and not status["notices"]


@pytest.mark.parametrize("question", ["렌터카 취소된 거야?", "렌터카 취소했어?", "렌터카 취소한거야? 다른 얘기하자"])
def test_cancellation_question_is_not_a_proposal(client, create, question):
    session, watch = create()
    send(client, {**PROPOSAL, "text": question})
    send(client, {"ts": SECOND, "user": "UB", "text": "안돼 내 카메라"}, eid="Ev2")
    assert watch.count == 2 and not watch.changes and not watch.status(session)["notices"]


@pytest.mark.parametrize("reply", ["안돼 내 카메라", "나는 자전거 타는 거 싫어해", "오늘 축구 못할 것 같아"])
def test_unrelated_negative_message_is_not_a_vote(client, create, reply):
    session, watch = create()
    send(client, {**PROPOSAL, "text": "렌터카 예약 취소했어"})
    send(client, {"ts": SECOND, "user": "UB", "text": reply}, eid="Ev2")
    assert [n["phase"] for n in watch.status(session)["notices"]] == ["confirmed"]
    send(client, {"ts": THIRD, "user": "UC", "text": "난 반대"}, eid="Ev3")
    assert [n["phase"] for n in watch.status(session)["notices"]] == ["conflict"]


def test_only_verified_slack_can_verify_url_or_send(client, monkeypatch):
    body = {"type": "url_verification", "challenge": "test-challenge"}
    assert post(client, body).json() == {"challenge": body["challenge"]}
    assert client.post("/slack/events", json=body).status_code == 401
    assert post(client, body, secret="wrong").status_code == 401
    for delta in (-301, 301):
        assert post(client, body, timestamp=STAMP + delta).status_code == 401
    assert post(client, ["not an object"]).status_code == 400
    assert post(client, {"text": "a" * 1048576}).status_code == 413
    monkeypatch.delenv("SLACK_SIGNING_SECRET")
    assert post(client, body).status_code == 404


def test_delivery_is_scoped_to_active_room_and_generation(client, create):
    _, first = create()
    _, second = create()
    _, another_team = create(team="TB")
    _, another_room = create(room="G321")
    _, not_started = create(ready=True)
    for kind in ("im", "channel", "group"):
        send(client, PROPOSAL, kind=kind)
    send(client, PROPOSAL, room="C111")
    send(client, {**PROPOSAL, "bot_id": "B123"})
    send(client, {**PROPOSAL, "ts": f"{STAMP - 1}.000123"})
    assert first.count == 0
    send(client, PROPOSAL)
    assert first.count == second.count == 1
    assert another_team.count == another_room.count == not_started.count == 0
    old = first.signal
    state = first.latest
    first.stop()
    send(client, AGREE, eid="Ev2")
    assert first.changes == [] and second.count == 2
    first.prepare("C123")
    first.start(first.ticket, state)
    first.receive(old, AGREE)
    assert not first.count


def test_push_thread_duplicate_recovery_then_approval(client, create, monkeypatch):
    session, watch = create()
    now = datetime.fromtimestamp(STAMP, UTC)
    original = session["state"].model_dump()
    send(client, PROPOSAL)
    send(client, PROPOSAL)
    send(client, AGREE, eid="Ev2")
    assert watch.cursor is None and watch.count == 2
    assert watch.status()["last_push"]
    assert session["state"].model_dump() == original
    card = slack_cards.panel(session, now)["notices"][0]["card"]["card_id"]
    assert poll(monkeypatch, watch, [PROPOSAL, AGREE]) == 300
    assert watch.count == 2 and watch.cursor["ts"] == THIRD
    send(client, AGREE, eid="Ev3")
    assert watch.count == 2 and slack_cards.panel(session, now)["notices"][0]["card"]["card_id"] == card
    monkeypatch.setattr(slack_source, "read", lambda *args, **kw: (
        slack.to_events([{"ts": THIRD, "text": "원래대로 하자", "user": "UA"}], "C123", watch.latest),
        watch.cursor))
    assert slack_cards.confirm(session, card, True, now)[1] == 409
    assert session["state"].model_dump() == original


def test_recover_missing_earlier_proposal(client, create, monkeypatch):
    session, watch = create()
    send(client, AGREE)
    send(client, PROPOSAL, eid="Ev2")
    assert not watch.cursor
    assert poll(monkeypatch, watch, [PROPOSAL, AGREE]) == 300
    assert watch.count == 2
    assert watch.status(session)["notices"][0]["phase"] == "confirmed"


def test_concurrent_delivery_cannot_be_approved_from_an_older_read(client, create, monkeypatch):
    _, watch = create()
    assert not poll(monkeypatch, watch, [], lambda: send(client, PROPOSAL), approve=True)
    assert watch.count == 1 and not watch.cursor and watch.error
    assert poll(monkeypatch, watch, [PROPOSAL]) == 300
    assert watch.count == 1 and not watch.error


def test_edit_after_read_does_not_hide_earlier_push(client, create):
    _, watch = create()
    watch.cursor = {"ts": FIRST, "edits": {FIRST: THIRD}}
    revised = {**PROPOSAL, "edited": {"ts": THIRD}}
    send(client, {"subtype": "message_changed", "message": revised, "previous_message": PROPOSAL})
    assert not watch.pending and watch.count == 0
    send(client, {"ts": SECOND, "user": "UB", "text": "점심 먹자"}, eid="Ev2")
    assert watch.count == 1


def test_push_edit_from_earlier_thread_page_is_not_hidden(client, create):
    _, watch = create()
    watch.cursor = {"ts": FIRST, "threads": {FIRST: THIRD}, "scans": {FIRST: float(SECOND)}}
    revised = {**AGREE, "text": "아니", "edited": {"ts": "1811134900.000001"}}
    send(client, {"subtype": "message_changed", "message": revised, "previous_message": AGREE})
    assert watch.count == 1
    send(client, AGREE, eid="Ev2")
    assert watch.count == 1


def test_edit_delete_and_delayed_original(client, create, monkeypatch):
    session, watch = create()
    revised = {**PROPOSAL, "text": "저녁 8시로 미루자", "edited": {"ts": SECOND}}
    send(client, {"subtype": "message_changed", "message": revised, "previous_message": PROPOSAL})
    send(client, PROPOSAL, eid="Ev2")
    assert watch.count == 1 and "20:00" in watch.changes[0]["after"]
    assert PROPOSAL["text"] not in str(watch.status(session))
    assert not poll(monkeypatch, watch, [PROPOSAL], approve=True)
    assert watch.cursor is None and "20:00" in watch.changes[0]["after"]
    assert poll(monkeypatch, watch, [revised]) == 300
    assert post(client, {"type": "event_callback", "event_id": "Ev3", "team_id": "TA", "event": {
        "type": "message", "subtype": "message_deleted", "channel": "C123", "deleted_ts": FIRST,
    }}).is_success
    send(client, PROPOSAL, eid="Ev4")
    assert not watch.status(session)["notices"]


def test_retry_after_does_not_block_push_or_allow_approval(client, create, monkeypatch):
    _, watch = create()

    def limited(*args, **kwargs):
        raise slack_source.ReadError("요청 제한", 65)

    monkeypatch.setattr(slack_source, "read", limited)
    assert watch._read(watch.signal, watch.channel, watch.latest, watch.started_at, None) == 65
    send(client, PROPOSAL)
    assert watch.count == 1 and watch.error and not watch.refresh_before_approval(watch.latest)
    assert poll(monkeypatch, watch, [PROPOSAL]) == 300
    assert not watch.error and watch.count == 1


def test_lost_access_removes_subscription(client, create, monkeypatch):
    _, watch = create()

    def denied(*args, **kwargs):
        raise slack_source.ReadError("권한 없음")

    monkeypatch.setattr(slack_source, "read", denied)
    assert watch._read(watch.signal, watch.channel, watch.latest, watch.started_at, None) is None
    assert not slack_events._subscriptions
    send(client, PROPOSAL)
    assert not watch.count and watch.error


def test_recovery_fills_gap_before_push_without_double_count(client, create, monkeypatch):
    session, watch = create()
    send(client, AGREE)
    assert watch.count == 1 and watch.cursor is None
    assert poll(monkeypatch, watch, [PROPOSAL, AGREE]) == 300
    assert watch.count == 2
    assert [r["status"] for r in watch.changes] == ["proposed", "confirmed"]
    notice, = slack_cards.panel(session, datetime.fromtimestamp(STAMP, UTC))["notices"]
    assert notice["phase"] == "confirmed" and notice["card"]["card_id"]
    assert not watch.pending and watch.checkpoint is None


def test_disabled_keeps_existing_delays(client, create, monkeypatch):
    monkeypatch.delenv("SLACK_SIGNING_SECRET")
    _, watch = create()
    assert not watch.push and not slack_events._subscriptions
    monkeypatch.delenv("REROUTE_SLACK_HOME_TEAM_ID", raising=False)
    assert poll(monkeypatch, watch, []) == 90
    monkeypatch.setenv("REROUTE_SLACK_HOME_TEAM_ID", "TA")
    assert poll(monkeypatch, watch, []) == 30


@pytest.mark.parametrize("text,reply,phase", [
    ("다음주 부산 여행 숙소 체크인 3시로 바꾸자", "좋아", "clue"),
    ("부산 렌터카 인수 11시로 당기자", "ㅇㅋ", "clue"),
    ("렌터카 인수 1시간 늦추자", "좋아", "clue"),
    ("렌터카 인수 1시간 늦추자", "렌터카 인수 1시간 늦추자", "clue"),
    ("렌터카 예약 취소했어", "좋아", "clue"),
    ("KE12070 렌터카 인수 1시간 늦추자", "좋아", "clue"),
    ("5월 24일 렌터카 인수 1시간 늦추자", "좋아", "confirmed"),
    ("KE1207 렌터카 인수 1시간 늦추자", "좋아", "confirmed"),
])
def test_pretrip_discussion_needs_trip_evidence(create, monkeypatch, text, reply, phase):
    session, watch = create()
    start = datetime(2026, 12, 21, tzinfo=UTC)
    watch.started_at = start
    watch.since, _ = slack_watch._history("2026-12-01", start, session["state"].tz)
    first = str(start.timestamp() - 2 * 86400)
    poll(monkeypatch, watch, [
        {**PROPOSAL, "ts": first, "text": text},
        {**AGREE, "ts": str(float(first) + 5), "thread_ts": first, "text": reply},
    ])
    assert watch.history_count == 2
    notice, = slack_cards.judged(session, start)["notices"]  # 단서도 판정에는 남는다(화면은 침묵)
    assert notice["phase"] == phase
    if phase == "clue":
        assert "card" not in notice and "여행" in notice["summary"]
        assert all(row["status"] == "clue" for row in watch.changes)


@pytest.mark.parametrize("text,kind,when", [
    ("부산 렌터카 인수 11시로 당기자", "rental", "11시"),
    ("내일 저녁 9시 30분으로 숙소 체크인 변경하자", "hotel", "내일 저녁 9시 30분"),
])
def test_pretrip_local_proposal_stays_a_clue(monkeypatch, text, kind, when):
    state, _ = load_scenario_inputs("S1")
    item = next(i for i in state.items if i.type == kind)
    label = local_slack.Label(decision="proposed", item=item.id, quote=text, after=when, when=when)
    monkeypatch.setattr(local_slack, "enabled", lambda: True)
    monkeypatch.setattr(local_slack, "ask", lambda message, *_: label if text == message else None)
    ts = datetime(2026, 12, 21, tzinfo=UTC).timestamp()
    first, reply = slack.to_events([{"user": "UA", "ts": str(ts), "text": text},
                                    {"user": "UB", "ts": str(ts + 5), "text": "좋아"}], "C123", state)
    result = channel_filter.handle(first, state)
    assert result.schedule_change.status == "clue"
    assert result.schedule_change.after is not None
    if kind == "hotel":
        assert result.schedule_change.after.date().isoformat() == "2026-12-22"
        assert "여행 기간" in result.reason
    channel_filter.handle(reply, state)
    assert all(row["status"] == "clue" and not row.get("options") for row in channel_filter.changes(state))


def test_slack_past_date_is_not_private_chat():
    state, _ = load_scenario_inputs("S1")
    event, = slack.to_events([{**PROPOSAL, "text": "2026년 5월 24일 저녁 약속 10시로 미루자",
                              "ts": str(datetime(2026, 12, 19, tzinfo=UTC).timestamp())}], "C123", state)
    decision = channel_filter.handle(event, state)
    assert decision.decision == "silent_no_impact" and channel_filter.ignored(decision)
    assert state.ignored_log[-1]["reason"] == "past_date"
    assert not channel_filter.changes(state)


@pytest.mark.parametrize("model", [False, True])
@pytest.mark.parametrize("day", ["내일", "12월 22일"])
def test_separate_plan_outside_trip_is_not_a_hotel_change(monkeypatch, model, day):
    state, _ = load_scenario_inputs("S1")
    state = type(state).model_validate_json(state.model_dump_json().replace("2027-05-24", "2027-01-15")
                                           .replace("2027-05-25", "2027-01-16"))
    hotel = next(i for i in state.items if i.type == "hotel")
    when = f"{day} 저녁 9시 30분"
    text = f"{when}에 제주도 신라 호텔 숙박"
    label = local_slack.Label(decision="proposed", item=hotel.id, quote=text, after=when, when=when)
    monkeypatch.setattr(local_slack, "enabled", lambda: model)
    monkeypatch.setattr(local_slack, "ask", lambda message, *_: label if model and message == text else None)
    ts = datetime(2026, 12, 21, tzinfo=UTC).timestamp()
    first, reply = slack.to_events([{"user": "UA", "ts": str(ts), "text": text},
                                    {"user": "UB", "ts": str(ts + 5), "text": "좋아"}], "C123", state)
    result = channel_filter.handle(first, state)
    assert result.decision == "silent_no_impact" and channel_filter.ignored(result)
    assert not result.citations and state.ignored_log[-1]["reason"] == "outside_trip"
    channel_filter.handle(reply, state)
    assert not channel_filter.changes(state)


def test_separate_plan_blocks_agreement_with_earlier_proposal(create, monkeypatch):
    session, watch = create()
    start = datetime(2026, 12, 21, tzinfo=UTC)
    watch.started_at = start
    watch.since, _ = slack_watch._history("2026-12-01", start, session["state"].tz)
    ts = start.timestamp() - 60
    poll(monkeypatch, watch, [
        {**PROPOSAL, "ts": str(ts), "text": "5월 24일 렌터카 인수 1시간 늦추자"},
        {**PROPOSAL, "ts": str(ts + 5), "text": "내일 저녁 9시 30분에 제주도 신라 호텔 숙박"},
        {"user": "UB", "ts": str(ts + 10), "text": "좋아"},
    ])
    assert watch.history_count == 3
    assert [c["status"] for c in watch.changes] == ["proposed"]


@pytest.mark.parametrize("text", [
    "내일 저녁 9시 30분으로 숙소 체크인 미루자",
    "내일 저녁 9시 30분에 해솔 스테이 호텔 숙박",
    "5월 24일 또는 12월 22일 저녁 9시 30분에 제주도 신라 호텔 숙박",
    "5월 23일 저녁 9시 30분에 제주도 신라 호텔 숙박",
])
def test_keep_existing_or_ambiguous_hotel_clue(monkeypatch, text):
    state, _ = load_scenario_inputs("S1")
    monkeypatch.setattr(local_slack, "enabled", lambda: False)
    ts = datetime(2026, 12, 21, tzinfo=UTC).timestamp()
    first, = slack.to_events([{"user": "UA", "ts": str(ts), "text": text}], "C123", state)
    result = channel_filter.handle(first, state)
    assert result.schedule_change and result.schedule_change.status == "clue"
