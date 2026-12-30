"""#119 슬랙 읽기 어댑터. 예제 파일과 가짜 API만 쓴다(토큰 없음)."""

import io
import json
from datetime import UTC, datetime
from urllib.parse import parse_qs, urlsplit

import pytest

from reroute.gates import channel_filter
from reroute.pipeline import slack
from reroute.tools.loader import load_trip_state


class FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def fake_opener(payload, seen):
    def opener(request, timeout):
        seen.append(request)
        return FakeResponse(json.dumps(payload).encode("utf-8"))
    return opener


def test_example_chat_becomes_events_without_system_messages():
    chat, = slack.load_examples()
    events = slack.to_events(chat["messages"], chat["channel"], load_trip_state(), chat["users"])
    assert len(events) == len(chat["messages"]) - 1  # 채널 참여 알림 제외
    first = events[0]
    assert (first.source, first.source_record_id, first.author) == ("slack", "C-TRIP-JEJU/1811134800.000100", "동행자A")
    assert first.occurred_at.isoformat().startswith("2027-05-24T14:00:00") and first.occurred_at.utcoffset().seconds == 9 * 3600
    assert first.occurred_at.utcoffset() is not None


def test_example_summary_hides_ignored_text():
    chat, = slack.load_examples()
    state = load_trip_state()
    rows = slack.summarize(slack.to_events(chat["messages"], chat["channel"], state, chat["users"]), state)
    decisions = [r["decision"] for r in rows]
    assert decisions == ["change_proposed", "change_confirmed", "ignore_sensitive", "change_proposed", "ignore_private"]
    assert channel_filter.changes(state)[-1]["settled"] == channel_filter.SETTLED  # 새 약속 제안 뒤 반대 없이 넘어감 → 확정
    assert "3333" not in json.dumps(rows, ensure_ascii=False)


def test_read_new_uses_cursor_and_sends_token_only_in_header(tmp_path):
    seen = []
    payload = {"ok": True, "messages": [
        {"ts": "1811134860.000200", "user": "U-B", "text": "9시 어때?"},
        {"ts": "1811134800.000100", "user": "U-A", "text": "저녁 9시로 미루자"},
        {"ts": "1811134900.000300", "bot_id": "B1", "text": "봇 알림"},
    ]}
    cursor = tmp_path / "cursor.json"
    now = datetime(2027, 5, 24, 6, 0, tzinfo=UTC)
    events, next_ts = slack.read_new("C1", "xoxb-test", load_trip_state(), cursor, fake_opener(payload, seen), now=now)
    assert [e.text for e in events] == ["저녁 9시로 미루자", "9시 어때?"]  # 오래된 순, 봇 제외
    assert not cursor.exists()  # 처리하기 전에는 커서를 옮기지 않는다
    assert f"oldest={(now - slack.FIRST_LOOKBACK).timestamp():.6f}" in seen[0].full_url  # 처음엔 최근 24시간만
    request = seen[0]
    assert request.get_header("Authorization") == "Bearer xoxb-test" and "xoxb" not in request.full_url
    slack.commit_cursor("C1", next_ts, cursor)
    assert json.loads(cursor.read_text(encoding="utf-8")) == {"C1": "1811134900.000300"}
    # 다음 읽기는 커서 이후만 요청하고, 같은 메시지가 다시 와도 이벤트로 만들지 않는다
    events, _ = slack.read_new("C1", "xoxb-test", load_trip_state(), cursor, fake_opener(payload, seen), now=now)
    assert events == []


def test_slack_markup_is_decoded_so_phone_numbers_are_caught():
    assert slack.plain("<@U123> 연락은 <tel:01012345678|010-1234-5678> &lt;급함&gt;") == \
        "@동행자 연락은 010-1234-5678 <급함>"


def test_rate_limit_is_reported_without_token():
    import urllib.error

    def opener(request, timeout):
        raise urllib.error.HTTPError(request.full_url, 429, "Too Many Requests", {"Retry-After": "30"}, None)

    with pytest.raises(RuntimeError) as err:
        slack.fetch("C1", "xoxb-secret", opener=opener)
    assert "429" in str(err.value) and "30초" in str(err.value) and "xoxb" not in str(err.value)


def test_api_error_does_not_leak_token():
    with pytest.raises(RuntimeError) as err:
        slack.fetch("C1", "xoxb-secret", opener=fake_opener({"ok": False, "error": "not_in_channel"}, []))
    assert "not_in_channel" in str(err.value) and "xoxb" not in str(err.value)


def test_bad_header_value_does_not_leak_token():
    # 토큰 끝에 줄바꿈이 섞이면 http.client가 토큰이 든 ValueError를 낸다 → 토큰 없는 메시지로 바꾼다
    def opener(request, timeout):
        raise ValueError(f"Invalid header value {request.get_header('Authorization')!r}")

    with pytest.raises(RuntimeError) as err:
        slack.fetch("C1", "xoxb-secret\n", opener=opener)
    assert "xoxb" not in str(err.value) and err.value.__cause__ is None and err.value.__suppress_context__


def test_cli_without_token_refuses(monkeypatch, capsys, tmp_path):
    monkeypatch.delenv("SLACK_BOT_TOKEN", raising=False)
    monkeypatch.delenv("SLACK_CHANNEL", raising=False)
    monkeypatch.setattr(slack, "ENV_FILE", tmp_path / "none.env")  # 개발자 PC의 진짜 .env를 읽지 않게
    assert slack.main(["--slack"]) == 1
    assert slack.main([]) == 0
    assert "change_confirmed" in capsys.readouterr().out


def test_fetch_follows_pages_so_no_message_is_skipped():
    pages = [
        {"ok": True, "has_more": True, "response_metadata": {"next_cursor": "p2"},
         "messages": [{"ts": "3.0", "text": "c"}, {"ts": "2.0", "text": "b"}]},
        {"ok": True, "has_more": False, "messages": [{"ts": "1.0", "text": "a"}]},
    ]
    seen = []

    def opener(request, timeout):
        seen.append(request.full_url)
        return FakeResponse(json.dumps(pages[len(seen) - 1]).encode("utf-8"))

    assert [m["text"] for m in slack.fetch("C1", "xoxb-test", opener=opener)] == ["a", "b", "c"]
    assert "cursor=p2" in seen[1]


@pytest.mark.parametrize("size", [300, 301, 615])
@pytest.mark.parametrize("thread", [False, True])
def test_external_long_conversation_reads_every_page_once(size, thread):
    # history는 최신순, replies는 오래된 순으로 온다.
    rows = [{"ts": f"{i}.000001", "text": str(i)} for i in range(1, size + 1)]
    pages = rows if thread else rows[::-1]
    seen = []

    def opener(request, timeout):
        params = parse_qs(urlsplit(request.full_url).query)
        assert params["limit"] == ["15"]
        offset = int(params.get("cursor", ["0"])[0])
        seen.append(offset)
        data = {"ok": True, "messages": pages[offset:offset + 15]}
        if offset + 15 < size:
            data["response_metadata"] = {"next_cursor": str(offset + 15)}
        return FakeResponse(json.dumps(data).encode())

    if thread:
        got = slack.fetch_replies("C1", "test", "0", "0", opener=opener, limit=15)
    else:
        got = slack.fetch("C1", "test", "0", opener=opener, limit=15)
    assert got == rows
    assert seen == list(range(0, size, 15))


@pytest.mark.parametrize("thread", [False, True])
@pytest.mark.parametrize("edited", [False, True])
def test_external_approval_rechecks_evidence_without_replaying_each_page(tmp_path, thread, edited):
    """4쪽 중 앞서 읽은 근거와 최신 글만 다시 읽는다. 근거 수정은 재확인 실패다."""
    calls = []
    root = {"ts": "1811134800", "user": "UA", "text": "약속", "reply_count": 60}
    rows = [{"ts": str(1811134801 + i), "user": "UB", "text": "좋아"} for i in range(60)]
    if not thread:
        rows.reverse()
    key = "SLK-" + rows[17]["ts"]

    def opener(req, timeout):
        url = urlsplit(req.full_url)
        if thread and url.path.endswith(".history"):
            return FakeResponse(json.dumps({"ok": True, "messages": [root]}).encode())
        offset = int(parse_qs(url.query).get("cursor", ["0"])[0])
        if edited and offset == 15 and offset in calls:
            rows[17].update(text="아니", edited={"ts": "1811134999"})
        calls.append(offset)
        data = {"ok": True, "messages": rows[offset:offset + 15]}
        if offset < 45:
            data["response_metadata"] = {"next_cursor": str(offset + 15)}
        return FakeResponse(json.dumps(data).encode())

    def read():
        return slack.read_new("G1", "test", load_trip_state(), tmp_path / "cursor.json", opener, limit=15,
                              now=datetime(2027, 5, 24, 6, tzinfo=UTC), verified=set(), approval_sources=frozenset({key}))

    if edited:
        with pytest.raises(slack.ApprovalChanged):
            read()
    else:
        read()
    assert calls == [0, 15, 30, 45, 15] + ([] if thread or edited else [0])


def test_external_repeated_page_token_does_not_loop():
    seen = []
    data = {"ok": True, "messages": [], "response_metadata": {"next_cursor": "same"}}
    with pytest.raises(RuntimeError):
        slack.fetch("C1", "test", opener=fake_opener(data, seen), limit=15)
    assert len(seen) == 2


def test_external_overlapping_pages_keep_latest_edit():
    first = {"ts": "2.0", "text": "변경", "edited": {"ts": "3.0"}}
    pages = iter([
        {"ok": True, "messages": [first], "response_metadata": {"next_cursor": "p2"}},
        {"ok": True, "messages": [{"ts": "2.0", "text": "원문"}, {"ts": "1.0", "text": "처음"}]},
    ])

    def opener(request, timeout):
        return FakeResponse(json.dumps(next(pages)).encode())

    assert slack.fetch("C1", "test", opener=opener, limit=15) == [{"ts": "1.0", "text": "처음"}, first]


@pytest.mark.parametrize("thread", [False, True])
def test_late_edit_does_not_skip_new_message_between_pages(tmp_path, thread):
    """마지막 쪽의 수정 시각보다 일찍 올라온 새 글도 다음 조회에 한 번 읽는다."""
    now = datetime(2027, 5, 24, 6, 0, tzinfo=UTC)
    path, state = tmp_path / "cursor.json", load_trip_state()

    def post(i):
        return {"ts": f"{1811134800 + i}.000001", "text": str(i), "user": "UA"}

    root = dict(post(0), reply_count=301)
    rows = [post(i) for i in range(1, 302)]
    if thread:
        for row in rows:
            row["thread_ts"] = root["ts"]
    else:
        rows.reverse()
    late = rows[-1]
    late.update(text="수정", edited={"ts": post(303)["ts"]})

    def opener(req, timeout):
        url = urlsplit(req.full_url)
        if thread and url.path.endswith(".history"):
            return FakeResponse(json.dumps({"ok": True, "messages": [root]}).encode())
        offset = int(parse_qs(url.query).get("cursor", ["0"])[0])
        nxt = str(offset + 15) if offset + 15 < len(rows) else ""
        return FakeResponse(json.dumps({"ok": True, "messages": rows[offset:offset + 15],
                                        "response_metadata": {"next_cursor": nxt}}).encode())

    def poll():
        events, cursor = slack.read_new("G1", "test", state, path, opener, now=now, limit=15)
        slack.commit_cursor("G1", cursor, path)
        return [e.text for e in events]

    assert poll().count("수정") == 1
    new = post(302)
    if thread:
        new["thread_ts"] = root["ts"]
    rows.insert(len(rows) if thread else 0, new)
    assert poll() == ["302"]
    assert poll() == []
    late.update(text="재수정", edited={"ts": post(304)["ts"]})
    assert poll() == ["재수정"]
    assert poll() == []
    after = post(305)
    if thread:
        after["thread_ts"] = root["ts"]
    rows.insert(len(rows) if thread else 0, after)
    assert poll() == ["305"]
    assert "G1#edits" not in slack.read_cursor(path)


def test_restore_only_requested_edit_without_replaying_other_edits(tmp_path):
    path = tmp_path / "cursor.json"
    now = datetime(2027, 5, 24, 6, 0, tzinfo=UTC)
    rows = [{"ts": f"181113480{i}.000001", "text": f"수정 {i}", "user": "UA",
             "edited": {"ts": f"181113490{i}.000001"}} for i in range(2)]
    opener = fake_opener({"ok": True, "messages": rows}, [])
    state = load_trip_state()
    events, cursor = slack.read_new("G1", "test", state, path, opener, now=now)
    slack.commit_cursor("G1", cursor, path)
    assert cursor["ts"] == rows[-1]["ts"]
    restored, nxt = slack.read_new("G1", "test", state, path, opener, now=now,
                                  context=frozenset({events[0].event_id}))
    assert restored == events[:1] and nxt == cursor
    assert not slack.read_new("G1", "test", state, path, opener, now=now)[0]


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("edited", [False, True])
def test_duplicate_parent_keeps_reply_and_latest_text(tmp_path, reverse, edited):
    parent = {"ts": "1811134800.000001", "text": "제안", "user": "UA"}
    reply = {"ts": "1811134900.000001", "thread_ts": parent["ts"], "user": "UB", "text": "좋아"}
    pages = [dict(parent), dict(parent, reply_count=1, latest_reply=reply["ts"])]
    if edited:
        pages[0].update(text="수정한 제안", edited={"ts": "1811134850.000001"})
    if reverse:
        pages.reverse()
    calls = []

    def opener(req, timeout):
        url = urlsplit(req.full_url)
        if url.path.endswith(".replies"):
            calls.append(url)
            return FakeResponse(json.dumps({"ok": True, "messages": [parent, reply]}).encode())
        i = int("cursor" in parse_qs(url.query))
        return FakeResponse(json.dumps({"ok": True, "messages": [pages[i]],
                                        "response_metadata": {"next_cursor": "" if i else "p2"}}).encode())

    now = datetime(2027, 5, 24, 6, 0, tzinfo=UTC)
    path = tmp_path / "cursor.json"
    events, cursor = slack.read_new("G1", "test", load_trip_state(), path, opener, now=now, limit=15)
    assert len(calls) == 1
    assert [e.text for e in events] == ["수정한 제안" if edited else "제안", "좋아"]
    slack.commit_cursor("G1", cursor, path)
    assert not slack.read_new("G1", "test", load_trip_state(), path, opener, now=now, limit=15)[0]


def test_missing_next_cursor_never_commits_partial_results():
    data = {"ok": True, "messages": [{"ts": "2.0", "text": "처음"}], "has_more": True}
    with pytest.raises(RuntimeError, match="다음 쪽"):
        slack.fetch("C1", "test", opener=fake_opener(data, []), limit=15)


def test_thread_replies_are_read_once_and_followed_across_runs(tmp_path):
    seen = []
    parent = {"ts": "1811134800.000100", "user": "U-A", "text": "저녁 몇 시로 할까?", "reply_count": 2,
              "thread_ts": "1811134800.000100"}
    replies = [parent,
               {"ts": "1811134810.000100", "user": "U-B", "text": "9시로 미루자", "thread_ts": parent["ts"]},
               {"ts": "1811134820.000100", "user": "U-A", "text": "좋아", "thread_ts": parent["ts"],
                "subtype": "thread_broadcast"}]
    history = [parent, replies[2]]  # 채널에도 보내기 한 답글은 기록에도 나온다

    def opener(request, timeout):
        seen.append(request.full_url)
        body = {"ok": True, "messages": replies if "conversations.replies" in request.full_url else history}
        return FakeResponse(json.dumps(body).encode("utf-8"))

    cursor = tmp_path / "cursor.json"
    now = datetime(2027, 5, 24, 6, 0, tzinfo=UTC)
    events, nxt = slack.read_new("C1", "xoxb-test", load_trip_state(), cursor, opener, now=now)
    assert [e.text for e in events] == ["저녁 몇 시로 할까?", "9시로 미루자", "좋아"]  # 중복 없이 시간순
    assert any("ts=1811134800.000100" in u for u in seen if "replies" in u)
    slack.commit_cursor("C1", nxt, cursor)
    saved = json.loads(cursor.read_text(encoding="utf-8"))
    assert saved == {"C1": "1811134820.000100", "C1#threads": {"1811134800.000100": "1811134820.000100"}}

    replies.append({"ts": "1811134900.000100", "user": "U-B", "text": "9시 반은?", "thread_ts": parent["ts"]})
    parent["latest_reply"] = "1811134900.000100"  # 커서 뒤로 새 글은 없고, 기억한 스레드에 새 답글만 있다
    history[:] = [parent, replies[2]]
    events, _ = slack.read_new("C1", "xoxb-test", load_trip_state(), cursor, opener, now=now)
    assert [e.text for e in events] == ["9시 반은?"]


def test_reply_to_a_parent_read_before_it_had_replies_is_not_lost(tmp_path):
    parent = {"ts": "1811134800.000000", "user": "U-A", "text": "저녁 몇 시에 볼까"}
    reply = {"ts": "1811134900.000000", "user": "U-B", "text": "저녁 9시로 하자", "thread_ts": parent["ts"]}
    calls = []

    def opener(request, timeout):
        calls.append(request.full_url)
        body = [parent, reply] if "conversations.replies" in request.full_url else [parent]
        return FakeResponse(json.dumps({"ok": True, "messages": body}).encode("utf-8"))

    cursor, now = tmp_path / "cursor.json", datetime(2027, 5, 24, 6, 0, tzinfo=UTC)
    events, nxt = slack.read_new("C1", "x", load_trip_state(), cursor, opener, now=now)
    assert [e.text for e in events] == ["저녁 몇 시에 볼까"]
    slack.commit_cursor("C1", nxt, cursor)
    parent.update(reply_count=1, thread_ts=parent["ts"], latest_reply=reply["ts"])  # 나중에 답글이 달림
    events, _ = slack.read_new("C1", "x", load_trip_state(), cursor, opener, now=now)
    assert [e.text for e in events] == ["저녁 9시로 하자"]


@pytest.mark.parametrize("content", ["{깨짐", '"1811134800.0"'])
def test_broken_cursor_file_gives_a_clear_message(tmp_path, content):
    path = tmp_path / "cursor.json"
    path.write_text(content, encoding="utf-8")
    with pytest.raises(RuntimeError, match="커서 파일이 깨졌"):
        slack.read_cursor(path)


def test_next_page_is_read_even_without_has_more():
    pages = [{"ok": True, "messages": [{"ts": "2.0", "text": "a"}], "response_metadata": {"next_cursor": "P2"}},
             {"ok": True, "messages": [{"ts": "1.0", "text": "b"}]}]
    calls = []

    def opener(request, timeout):
        calls.append(request.full_url)
        return FakeResponse(json.dumps(pages[len(calls) - 1]).encode("utf-8"))

    assert [m["ts"] for m in slack.fetch("C1", "x", opener=opener)] == ["1.0", "2.0"]


@pytest.mark.parametrize("new_in_thread", [True, False])
def test_broadcast_latest_version_only_in_events_and_approval(tmp_path, new_in_thread):
    """공유 답글은 채널과 스레드 중 더 늦게 수정된 판만 승인 근거가 된다."""
    root = {"ts": "1811134800", "text": "일정", "user": "UA", "reply_count": 1}
    old = {"ts": "1811134801", "user": "UB", "text": "9시로 바꿨어", "thread_ts": root["ts"],
           "subtype": "thread_broadcast"}
    new = dict(old, text="8시로 바꿨어", edited={"ts": "1811134899"})
    history, reply = (old, new) if new_in_thread else (new, old)
    opener = _thread_opener(root, [reply], [root, history])
    now = datetime(2027, 5, 24, 6, 0, tzinfo=UTC)
    state, path, verified = load_trip_state(), tmp_path / "cursor.json", set()
    events, nxt = slack.read_new("G1", "test", state, path, opener, now=now, verified=verified)
    assert [e.text for e in events] == ["일정", "8시로 바꿨어"]
    assert verified == {"SLK-1811134800", "SLK-1811134801-e1811134899"}
    slack.commit_cursor("G1", nxt, path)
    assert slack.read_new("G1", "test", state, path, opener, now=now)[0] == []


@pytest.mark.parametrize("shared", [False, True])
def test_earlier_page_edit_before_last_reply_recovers_once(tmp_path, shared):
    root = {"ts": "1811134800", "text": "일정", "user": "UA", "reply_count": 16}
    rows = [{"ts": str(1811134800 + i), "text": f"답글 {i}", "user": "UB", "thread_ts": root["ts"]}
            for i in range(1, 17)]
    if shared:
        rows[0]["subtype"] = "thread_broadcast"
    path, state = tmp_path / "cursor.json", load_trip_state()
    now = 1811134815

    def page(request, timeout):
        url = urlsplit(request.full_url)
        data = {"ok": True}
        if url.path.endswith(".history"):
            data["messages"] = [root, rows[0]] if shared else [root]
        elif "cursor" not in parse_qs(url.query):
            data.update(messages=rows[:15], response_metadata={"next_cursor": "p2"})
        else:
            # 1쪽을 읽고 난 뒤, 뒤쪽의 새 답글이 작성되기 전에 1쪽의 첫 답글이 바뀐다.
            rows[0].update(text="수정", edited={"ts": "1811134815.5"})
            data["messages"] = rows[15:]
        return FakeResponse(json.dumps(data).encode())

    def poll(at):
        events, nxt = slack.read_new("G1", "test", state, path, page, now=datetime.fromtimestamp(at, UTC), limit=15)
        slack.commit_cursor("G1", nxt, path)
        return [event.text for event in events]

    assert len(poll(now)) == 17
    assert poll(now + 90) == ["수정"]
    assert poll(now + 180) == []


def test_broadcast_first_read_in_history_is_not_replayed_when_thread_appears(tmp_path):
    root = {"ts": "1811134800", "text": "일정", "user": "UA"}
    reply = {"ts": "1811134801", "user": "UB", "text": "9시로 바꿨어", "thread_ts": root["ts"],
             "subtype": "thread_broadcast"}
    opener = _thread_opener(root, [reply], [root, reply])
    now = datetime(2027, 5, 24, 6, 0, tzinfo=UTC)
    state, path = load_trip_state(), tmp_path / "cursor.json"
    events, nxt = slack.read_new("G1", "test", state, path, opener, now=now)
    assert [e.text for e in events] == ["일정", "9시로 바꿨어"]
    slack.commit_cursor("G1", nxt, path)
    root["reply_count"] = 1
    assert not slack.read_new("G1", "test", state, path, opener, now=now)[0]


def test_broadcast_reply_read_in_thread_is_not_read_again(tmp_path):
    parent = {"ts": "1811134800.000000", "user": "U-A", "text": "저녁 몇 시?", "reply_count": 1,
              "thread_ts": "1811134800.000000"}
    reply = {"ts": "1811134900.000000", "user": "U-B", "text": "저녁 9시로 하자", "thread_ts": parent["ts"],
             "subtype": "thread_broadcast"}
    history = [parent]

    def opener(request, timeout):
        body = [parent, reply] if "conversations.replies" in request.full_url else history
        return FakeResponse(json.dumps({"ok": True, "messages": body}).encode("utf-8"))

    cursor, now = tmp_path / "cursor.json", datetime(2027, 5, 24, 6, 0, tzinfo=UTC)
    events, nxt = slack.read_new("C1", "x", load_trip_state(), cursor, opener, now=now)
    assert [e.text for e in events] == ["저녁 몇 시?", "저녁 9시로 하자"]  # 기록에 늦게 나타난 답글을 스레드에서 먼저 읽음
    slack.commit_cursor("C1", nxt, cursor)
    parent["latest_reply"] = reply["ts"]
    history[:] = [parent, reply]  # 다음 실행에서 기록에도 나타남
    events, _ = slack.read_new("C1", "x", load_trip_state(), cursor, opener, now=now)
    assert events == []


def test_changes_carry_over_between_cli_runs(monkeypatch, tmp_path, capsys):
    msgs = [[{"ts": "1811134800.000000", "user": "U-A", "text": "저녁 9시로 하자"}],
            [{"ts": "1811134900.000000", "user": "U-B", "text": "저녁 9시로 하자"},
             {"ts": "1811135000.000000", "user": "U-B", "text": "30분 더 늦게 보자"}]]
    run = iter(msgs)
    monkeypatch.setattr(slack, "CHANGES", tmp_path / "changes.json")
    monkeypatch.setattr(slack, "ENV_FILE", tmp_path / "none.env")
    monkeypatch.setenv("SLACK_BOT_TOKEN", "x")
    monkeypatch.setenv("SLACK_CHANNEL", "C1")
    monkeypatch.setattr(slack, "commit_cursor", lambda *a, **k: None)
    monkeypatch.setattr(slack, "read_new", lambda channel, token, state: (
        slack.to_events(next(run), channel, state), None))
    monkeypatch.setattr(slack, "trip_end", lambda state: datetime(2999, 1, 1, tzinfo=UTC))  # 실행 날짜와 상관없이 여행 중
    assert slack.main(["--slack"]) == 0
    assert slack.main(["--slack"]) == 0
    rows = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert [r["decision"] for r in rows] == ["change_proposed", "change_confirmed", "change_proposed"]  # 앞 실행의 제안에 동의
    assert "21:30" in rows[2]["reason"]


def test_slack_user_label_is_replaced():
    assert slack.plain("<@U07ABC|김민지> 9시 어때") == "@동행자 9시 어때"


def test_system_messages_are_not_read_as_chat():
    msgs = [{"ts": "1811134800.0", "subtype": "channel_topic", "text": "set the channel topic: 내일 저녁 9시로 하자"},
            {"ts": "1811134801.0", "subtype": "pinned_item", "text": "pinned 9시"},
            {"ts": "1811134802.0", "subtype": "thread_broadcast", "user": "U-A", "text": "9시 어때?"}]
    assert [e.text for e in slack.to_events(msgs, "C1", load_trip_state())] == ["9시 어때?"]


def test_edited_message_is_read_again_once(tmp_path):
    msg = {"ts": "1811134800.000000", "user": "U-A", "text": "저녁 8시 45분에 보자"}

    def opener(request, timeout):
        return FakeResponse(json.dumps({"ok": True, "messages": [msg]}).encode("utf-8"))

    cursor, now = tmp_path / "cursor.json", datetime(2027, 5, 24, 6, 0, tzinfo=UTC)
    _, nxt = slack.read_new("C1", "x", load_trip_state(), cursor, opener, now=now)
    slack.commit_cursor("C1", nxt, cursor)
    msg.update(text="저녁 9시 반으로 미루자", edited={"ts": "1811134900.000000"})
    events, nxt = slack.read_new("C1", "x", load_trip_state(), cursor, opener, now=now)
    assert [(e.event_id, e.text) for e in events] == [("SLK-1811134800.000000-e1811134900.000000", "저녁 9시 반으로 미루자")]
    slack.commit_cursor("C1", nxt, cursor)
    assert slack.read_new("C1", "x", load_trip_state(), cursor, opener, now=now)[0] == []


@pytest.mark.parametrize("failure", ["html", "url", "list"])
def test_network_and_format_errors_are_reported_clearly(failure):
    import urllib.error

    def opener(request, timeout):
        if failure == "url":
            raise urllib.error.URLError("down")
        return FakeResponse(b"<html>" if failure == "html" else b"[]")

    with pytest.raises(RuntimeError, match="슬랙 읽기 실패") as err:
        slack.fetch("C1", "xoxb-secret", opener=opener)
    assert "xoxb" not in str(err.value)


def test_broken_changes_file_gives_a_clear_message(monkeypatch, tmp_path):
    path = tmp_path / "changes.json"
    path.write_text("{깨짐", encoding="utf-8")
    monkeypatch.setattr(slack, "CHANGES", path)
    with pytest.raises(RuntimeError, match="감지 목록 파일이 깨졌"):
        slack.load_changes()


def test_changes_are_kept_per_channel(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(slack, "CHANGES", tmp_path / "changes.json")
    monkeypatch.setattr(slack, "ENV_FILE", tmp_path / "none.env")
    monkeypatch.setenv("SLACK_BOT_TOKEN", "x")
    monkeypatch.setattr(slack, "commit_cursor", lambda *a, **k: None)
    msg = [{"ts": "1811134800.000000", "user": "U-A", "text": "저녁 9시로 하자"}]
    monkeypatch.setattr(slack, "read_new", lambda channel, token, state: (slack.to_events(msg, channel, state), None))
    for channel in ("C1", "C2"):
        monkeypatch.setenv("SLACK_CHANNEL", channel)
        assert slack.main(["--slack"]) == 0
    rows = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert [r["decision"] for r in rows] == ["change_proposed", "change_proposed"]


def test_trip_end_is_the_latest_schedule_time():
    state = load_trip_state()
    assert slack.trip_end(state).isoformat() == "2027-05-25T14:00:00+09:00"  # 박물관 입장
    channel_filter.changes(state).append({"after": "2027-06-30T10:00:00+09:00", "status": "clue"})  # 단서는 늘리지 않음
    assert slack.trip_end(state).isoformat() == "2027-05-25T14:00:00+09:00"
    channel_filter.changes(state).append({"after": "2027-05-26T10:00:00+09:00", "status": "confirmed"})  # 확정은 그 시각
    assert slack.trip_end(state).isoformat() == "2027-05-26T10:00:00+09:00"
    channel_filter.changes(state).append({"after": "2027-06-30T10:00:00+09:00", "status": "confirmed"})  # 최대 하루
    assert slack.trip_end(state).isoformat() == "2027-05-26T14:00:00+09:00"


def _row(event_id="E1", **extra):
    """감지 목록 한 건(저장 파일 모양 그대로)."""
    return {"event_id": event_id, "change": "changed", "status": "confirmed", "item_id": "APT-1",
            "before": "2027-05-24T19:00:00+09:00", "after": "2027-05-24T21:00:00+09:00", **extra}


def test_forget_changes_removes_only_this_trip(tmp_path):
    path = tmp_path / "changes.json"
    path.write_text(json.dumps({"TRIP-A/C1": [_row(why="아파서")], "TRIP-A/C2": [_row()], "TRIP-B/C1": [_row()]}),
                    encoding="utf-8")
    assert slack.forget_changes("TRIP-A", path) == 2
    assert json.loads(path.read_text(encoding="utf-8")) == {"TRIP-B/C1": [_row()]}
    assert slack.forget_changes("TRIP-A", path) == 0


def test_clear_memory_also_clears_channel_changes():
    from reroute.tools import policy

    state = load_trip_state()
    channel_filter.changes(state).append({"item_id": "APT-1", "why": "아파서"})
    policy.clear_memory(state.trip_id, state=state)
    assert channel_filter.changes(state) == []


def test_changes_are_dropped_after_the_trip_ends(monkeypatch, tmp_path, capsys):
    path = tmp_path / "changes.json"
    trip = load_trip_state().trip_id
    path.write_text(json.dumps({f"{trip}/C1": [_row("old", why="아파서")]}), encoding="utf-8")
    monkeypatch.setattr(slack, "CHANGES", path)
    monkeypatch.setattr(slack, "ENV_FILE", tmp_path / "none.env")
    monkeypatch.setenv("SLACK_BOT_TOKEN", "x")
    monkeypatch.setenv("SLACK_CHANNEL", "C1")
    monkeypatch.setattr(slack, "commit_cursor", lambda *a, **k: None)
    calls = []

    def fail(*_a, **_k):  # 끝난 여행은 슬랙을 읽지 않는다(읽기가 실패해도 정리는 이미 끝남)
        calls.append(1)
        raise RuntimeError("429")

    monkeypatch.setattr(slack, "read_new", fail)
    monkeypatch.setattr(slack, "trip_end", lambda state: datetime(2020, 1, 1, tzinfo=UTC))  # 이미 끝난 여행
    assert slack.main(["--slack"]) == 0
    assert "감지 목록 1건을 지웠습니다" in capsys.readouterr().out
    assert json.loads(path.read_text(encoding="utf-8")) == {} and calls == []


def test_broken_change_record_is_reported(tmp_path):
    path = tmp_path / "changes.json"
    path.write_text(json.dumps({"TRIP-A/C1": [{}]}), encoding="utf-8")  # 칸이 빠진 기록
    with pytest.raises(RuntimeError, match="깨졌습니다"):
        slack.load_changes(path)


def test_forget_flag_clears_saved_changes(monkeypatch, tmp_path, capsys):
    path = tmp_path / "changes.json"
    path.write_text(json.dumps({f"{load_trip_state().trip_id}/C1": [_row("a"), _row("b")]}), encoding="utf-8")
    monkeypatch.setattr(slack, "CHANGES", path)
    assert slack.main(["--forget"]) == 0
    assert "2건" in capsys.readouterr().out and json.loads(path.read_text(encoding="utf-8")) == {}


def _thread_opener(parent, replies, history):
    def opener(request, timeout):
        body = [parent, *replies] if "conversations.replies" in request.full_url else history
        return FakeResponse(json.dumps({"ok": True, "messages": body}).encode("utf-8"))
    return opener


def test_edited_thread_reply_is_read_again(tmp_path):
    parent = {"ts": "1811134800.000000", "user": "U-A", "text": "저녁 몇 시?", "reply_count": 1,
              "thread_ts": "1811134800.000000", "latest_reply": "1811134810.000000"}
    reply = {"ts": "1811134810.000000", "user": "U-B", "text": "저녁 9시로 하자", "thread_ts": parent["ts"]}
    opener = _thread_opener(parent, [reply], [parent])
    cursor, now = tmp_path / "cursor.json", datetime(2027, 5, 24, 6, 0, tzinfo=UTC)
    events, nxt = slack.read_new("C1", "x", load_trip_state(), cursor, opener, now=now)
    slack.commit_cursor("C1", nxt, cursor)
    reply.update(text="저녁 10시로 하자", edited={"ts": "1811134820.000000"})  # latest_reply는 그대로
    events, _ = slack.read_new("C1", "x", load_trip_state(), cursor, opener, now=now)
    assert [e.text for e in events] == ["저녁 10시로 하자"]
    assert events[0].occurred_at.timestamp() == 1811134820  # 고친 시각


def test_edited_message_is_ordered_by_edit_time(tmp_path):
    first = {"ts": "1811134800.000000", "user": "U-A", "text": "저녁 10시로 하자", "edited": {"ts": "1811134820.000000"}}
    second = {"ts": "1811134810.000000", "user": "U-B", "text": "저녁 9시로 하자"}
    events = slack.to_events([first, second], "C1", load_trip_state())
    merged = sorted(events, key=lambda e: e.occurred_at)
    assert [e.text for e in merged] == ["저녁 9시로 하자", "저녁 10시로 하자"]


def test_thread_older_than_a_day_is_not_read(tmp_path):
    parent = {"ts": "1811134800.000000", "user": "U-A", "text": "저녁 몇 시?", "reply_count": 1,
              "thread_ts": "1811134800.000000"}
    reply = {"ts": "1811134900.000000", "user": "U-B", "text": "약속 감기라 취소", "thread_ts": parent["ts"]}
    calls = []

    def opener(request, timeout):
        calls.append(request.full_url)
        return _thread_opener(parent, [reply], [parent])(request, timeout)

    cursor = tmp_path / "cursor.json"
    cursor.write_text(json.dumps({"C1": "1810700000.000000"}), encoding="utf-8")  # 7일쯤 전 커서
    now = datetime.fromtimestamp(1811134800 + 5 * 86400, UTC)  # 첫 글은 5일 전
    events, nxt = slack.read_new("C1", "x", load_trip_state(), cursor, opener, now=now)
    assert not any("conversations.replies" in u for u in calls)
    assert [e.text for e in events] == ["저녁 몇 시?"] and nxt["threads"] == {}


def test_speakers_get_distinct_labels_without_names():
    msgs = [{"ts": "1811134800.000000", "user": "U-A", "text": "저녁 9시로 하자"},
            {"ts": "1811134810.000000", "user": "U-B", "text": "좋아"}]
    a, b = (e.author for e in slack.to_events(msgs, "C1", load_trip_state()))
    assert a != b and a.startswith("동행자-") and "U-A" not in a
