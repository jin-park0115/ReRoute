"""#161. 실제 Slack·모델 없이 같은 근거로 알림과 질문 답변을 검증한다."""

import threading
from datetime import datetime
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from reroute import api
from reroute.pipeline import slack_evidence as ev
from reroute.pipeline import slack_source, slack_watch
from reroute.tools.loader import load_scenario_inputs

DAY = "2027-05-24"
AT = datetime.fromisoformat(f"{DAY}T14:02:00+09:00")
WHEN = f"{DAY}T20:00:00+09:00"


@pytest.fixture
def session():
    state, _ = load_scenario_inputs("S1")
    dinner = next(i for i in state.items if i.id == "APT-1")
    dinner.at = f"{DAY}T19:00:00+09:00"
    return {"state": state, "events": {}, "steps": []}


def row(key="a", **values):
    return {"event_id": key, "item": "친구와 저녁 약속", "item_id": "APT-1", "status": "proposed",
            "after": WHEN, "change": "changed", "who": "동행자A", **values}


def proof(key="a", **values):
    return {"alias": "동행자A", "quote": "8시로 하자", "at": AT, "source": key, **values}


def test_notice_tracks_updates_in_place_and_current_app_time(session):
    proposal = row()
    proofs = {"a": proof(), "b": proof("b", alias="동행자B")}
    watch = session["slack_watch"] = slack_watch.Watch()
    watch.channel = slack_source.Channel("C-TRIP-JEJU", "제주여행")
    watch.changes = [proposal]
    watch.proofs = proofs

    def ask():
        return slack_watch.control(session, "ask", "저녁 몇 시로 정했어?")

    assert "제안" in ask() and "동행자A" in ask()
    proposal.update(ask=True, settled_by="b")
    assert "동의 미확인" in ask() and "동행자B" not in ask()
    proposal.update(ask=False, status="confirmed")
    assert "Slack 20:00 / 앱 19:00" in ask() and "동행자B" in ask()
    assert "명시적 합의" in ask()
    next(i for i in session["state"].items if i.id == "APT-1").at = WHEN
    assert "Slack 20:00 / 앱 20:00" in ask()
    watch.stop()
    assert "근거가 없어요" in ask()


def test_repeated_confirmation_correction_and_cancellation(session):
    proofs = {k: proof(k) for k in "abcde"}
    rows = [row(), row("b", status="confirmed"), row("c", status="confirmed")]

    def ask():
        notices = ev.notices(session, rows, proofs, "제주여행")
        assert len(notices) == 1
        return ev.answer("저녁 취소됐어?", notices)

    assert "취소에 합의한 근거는 없어요" in ask()
    rows.append(row("d", status="confirmed", after=f"{DAY}T21:00:00+09:00"))
    assert "21:00" in ask() and "20:00" not in ask()
    rows.append(row("e", status="confirmed", change="cancelled", after=None))
    assert "Slack 취소 / 앱 19:00" in ask() and "취소에 합의했어요" in ask()
    assert "21:00" not in ask()


@pytest.mark.parametrize(("why", "phase"), [
    ("제안을 거둠", "withdrawn"), ("단념 · 일정 그대로", "withdrawn"),
    ("확정 뒤 반대 의견", "conflict"), ("미확인", "clue"),
])
def test_unsettled_never_reports_agreement(session, why, phase):
    rows = [row(status="confirmed"), row("b", status="clue", why=why)]
    result = ev.notices(session, rows, {"a": proof(), "b": proof("b")}, "제주여행")
    assert result[0]["phase"] == phase
    assert "명시적 합의" not in ev.answer("저녁 몇 시로 정했어?", result)


def test_ambiguous_time_and_edited_post(session):
    rows = [row(), row("b", status="confirmed")]
    proofs = {"a": proof(), "b": proof("b")}
    reply = SimpleNamespace(event_id="b", text="21:00 좋아")
    ev.check_agreement(rows, reply, proofs)
    notices = ev.notices(session, rows, proofs, "제주여행")
    assert "엇갈려요" in ev.answer("몇 시야?", notices)
    ev.invalidate_edit(rows, proofs, SimpleNamespace(source_record_id="a"))
    assert not rows


def test_two_topics_and_timezones(session):
    rows = [row(), row("b", item_id=None, item="공항 카페", change="new", status="confirmed",
                       after="2027-05-25T01:00:00+00:00")]
    proofs = {"a": proof(), "b": proof("b", at=datetime.fromisoformat("2026-12-17T06:10:00+00:00"))}
    notices = ev.notices(session, rows, proofs, "공항픽업")
    assert "어떤 약속" in ev.answer("몇 시로 정했어?", notices)
    reply = ev.answer("카페 어디야?", notices)
    assert "공항 카페" in reply and "05/25 10:00" in reply and "2026-12-17 15:10" in reply
    assert "장소 근거가 없어요" in ev.answer("저녁 어디야?", notices)
    assert "근거가 없어요" in ev.answer("점심 언제야?", notices)


def test_verified_email_is_only_linked_for_same_target_and_time(session):
    original = load_scenario_inputs("S1")[1][0]
    session["steps"] = [{"after_event": original.event_id, "decision": "intervene"}]

    def matches(**fields):
        event = original.model_copy(update=fields)
        session["events"][original.event_id] = event
        notices = ev.notices(session, [row(item_id="FLT-1", after=original.after.isoformat(), status="clue")],
                             {"a": proof()}, "제주여행")
        assert len(notices) == 1 and notices[0]["phase"] == "clue"
        return "메일과 일치" in notices[0]["evidence"]

    assert matches()
    assert not matches(sender_verified=False)
    assert not matches(trip_id="OTHER")
    assert not matches(item_id="APT-1")
    assert not matches(after=AT)
    session["steps"][0]["decision"] = "hold"
    assert not matches()


def test_private_text_is_never_used_as_an_excerpt():
    msg = "홍길동 010-1234-5678 저녁 8시로 하자. 계좌 정보"
    event = SimpleNamespace(author="홍길동", text=msg, occurred_at=AT, source_record_id="m-2")
    result = ev.evidence(event, SimpleNamespace(schedule_change=SimpleNamespace(quote=msg)))
    assert result["quote"] == "저녁 8시로 하자"
    assert all(x not in str(result) for x in ("홍길동", "010", "계좌"))
    assert ev.evidence(event, None)["quote"] == ""
    assert ev.display_question("슬랙에서 홍길동 저녁 어디야?") is None
    assert ev.display_question("https://example.slack.com/archives/C123 몇 시야?") is None


@pytest.mark.parametrize(("target", "topic", "expected"), [
    ("제주여행", "저녁 몇 시로 정했어?", "Slack 20:00 / 앱 20:45"),
    ("공항픽업", "슬랙에서 카페 어디야?", "공항 카페"),
])
def test_panel_and_chat_use_the_same_proof(monkeypatch, target, topic, expected):
    for key in ("SUPABASE_URL", "SUPABASE_PUBLISHABLE_KEY", "REROUTE_SLACK_LIVE"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("REROUTE_MODE", "cached")
    snapshots = []

    def run(worker, signal, channel, state, start, since):
        def wait(seconds):
            snapshots.append(worker.status({"state": state}))
            if worker.count == 2 or len(snapshots) > 2:
                signal.set()

        monkeypatch.setattr(signal, "wait", wait)
        worker._run(signal, channel, state, start, since)

    queued = []

    class Deferred:
        def __init__(self, *, target, args, **options):
            self.worker = target.__self__
            self.args = args

        def start(self):
            queued.append((self.worker, *self.args))

    monkeypatch.setattr(slack_watch, "Thread", Deferred)
    monkeypatch.setattr(api.chat, "reply", lambda *a: pytest.fail("모델 경로 진입"))
    with TestClient(api.app) as client:
        assert client.post("/reset", json={"scenario_id": "S1"}).is_success
        res = client.post("/chat", json={"text": f"슬랙 #{target} 읽어줘"}).json()
        ticket = res["trip"]["slack"]["ticket"]
        assert client.post("/slack/watch", json={"action": "start", "value": ticket}).is_success
        run(*queued.pop())
        assert snapshots[0]["notices"][0]["phase"] == "proposed"
        notices = client.get("/slack/watch").json()["notices"]
        assert len(notices) == 1 and notices[0]["phase"] == "confirmed"
        answer = client.post("/chat", json={"text": topic}).json()
        assert expected in answer["reply"] and notices[0]["evidence"] in answer["reply"]
        assert answer["llm_calls"] == 0 and not answer["card"]
        assert answer["trip"]["chat"][-2]["text"] == topic
        assert "동행자B" in answer["reply"] and "동행자A" not in answer["reply"]
        client.post("/chat", json={"text": "슬랙 감지 중지"})
        assert not client.get("/slack/watch").json()["notices"]
        assert "근거가 없어요" in client.post("/chat", json={"text": "슬랙에서 저녁 몇 시?"}).json()["reply"]



def test_unrelated_reply_and_multiple_open_times_need_confirmation(session):
    event = SimpleNamespace(event_id="b", source_record_id="b", author="동행자B",
                            occurred_at=AT, text="오늘 날씨 좋다")
    decision = SimpleNamespace(schedule_change=SimpleNamespace(quote="좋다"))
    proofs = {"a": proof(), "b": ev.evidence(event, decision)}
    rows = [row(), row("b", status="confirmed")]
    assert ev.notices(session, rows, proofs, "제주여행")[0]["phase"] == "inferred"
    event.text = "좋다!"
    proofs["b"] = ev.evidence(event, decision)
    assert ev.notices(session, rows, proofs, "제주여행")[0]["phase"] == "confirmed"
    rows.insert(1, row("c", after=f"{DAY}T21:00:00+09:00"))
    ev.check_agreement(rows, event, proofs)
    assert ev.notices(session, rows, proofs, "제주여행")[0]["phase"] == "conflict"


def test_short_agreement_only_counts_unresolved_proposals(session):
    # S20의 시각 합의가 끝난 뒤 취소 제안에 동의한다.
    rows = [row(), row("b", status="confirmed"), row("c", after=None, change="cancelled"),
            row("d", after=None, change="cancelled", status="confirmed")]
    proofs = {k: proof(k) for k in "abcd"}
    ev.check_agreement(rows, SimpleNamespace(event_id="d", text="좋아"), proofs)
    notice, = ev.notices(session, rows, proofs, "제주여행")
    assert notice["phase"] == "confirmed" and notice["change"] == "cancelled"


def test_duplicate_receive_and_other_channel_ignored(monkeypatch, session):
    watch = slack_watch.Watch()
    watch.prepare("제주여행")
    stop = watch.signal = threading.Event()
    events, _ = slack_source.read(watch.channel, session["state"], None, AT, stop)
    other = events[0].model_copy(update={"channel": "C-OTHER", "event_id": "other"})
    wrong = events[0].model_copy(update={"trip_id": "OTHER", "event_id": "another"})
    monkeypatch.setattr(slack_source, "read", lambda *a: ([*events, other, wrong, *events], 1))
    monkeypatch.setattr(stop, "wait", lambda _: stop.set())
    watch._run(stop, watch.channel, session["state"], AT)
    assert watch.count == 1 and len(watch.changes) == 1
    assert not watch.error


@pytest.mark.parametrize(("thread", "first", "second", "ambiguous"), [
    ("C/1", None, None, False),  # 20시 원글에만 답한 경우
    ("C/1", "C/1", "C/2", False),  # 서로 다른 스레드
    (None, None, "C/2", False),  # 채널 본문에서 답한 경우
    ("C/1", None, "C/1", True),  # 같은 스레드에 두 제안이 열림
    (None, None, None, True),
])
def test_short_reply_counts_proposals_in_the_same_conversation(session, thread, first, second, ambiguous):
    rows = [row(root="C/1", thread=first), row("b", root="C/2", thread=second, after=f"{DAY}T21:00:00+09:00"),
            row("c", thread=thread, status="confirmed")]
    proofs = {k: proof(k) for k in "abc"}
    ev.check_agreement(rows, SimpleNamespace(event_id="c", text="ㅇㅋ", thread=thread), proofs)
    notice, = ev.notices(session, rows, proofs, "제주여행")
    assert notice["phase"] == ("conflict" if ambiguous else "confirmed")


@pytest.mark.parametrize(("target", "expected"), [(0, "20:00"), (1, "21:00"), (None, None)])
def test_141_reply_reaches_only_its_own_schedule_card(session, monkeypatch, target, expected):
    slack = pytest.importorskip("reroute.pipeline.slack", reason="#141 병합 후 스레드 통합 검증")
    from reroute.pipeline import slack_cards

    posts = [{"ts": "1811134800.000001", "user": "UA", "text": "저녁 8시로 미루자"},
             {"ts": "1811134860.000002", "user": "UA", "text": "아니면 저녁 9시로 미룰까"},
             {"ts": "1811134920.000003", "user": "UB", "text": "ㅇㅋ"}]
    if target is not None:
        posts[2]["thread_ts"] = posts[target]["ts"]
    state = session["state"]
    events = slack.to_events(posts, "C1", state)
    worker = session["slack_watch"] = slack_watch.Watch()
    worker.channel = slack_source.Channel("C1", "제주여행", True)
    signal = worker.signal = threading.Event()
    monkeypatch.setattr(slack_source, "read", lambda *args: (events, 1))
    monkeypatch.setattr(signal, "wait", lambda _: signal.set())
    worker._run(signal, worker.channel, state.model_copy(deep=True), AT)
    assert worker.error is None and worker.count == 3
    notice, = slack_cards.panel(session, AT)["notices"]
    if expected:
        assert notice["phase"] == "confirmed" and "card" in notice
        assert notice["summary"] == f"Slack {expected} / 앱 19:00"
    else:
        assert notice["phase"] != "confirmed" and "card" not in notice
    assert next(i for i in state.items if i.id == "APT-1").at == f"{DAY}T19:00:00+09:00"
