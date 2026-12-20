"""로컬 Gemma 2차 판정(선택). Ollama 없이 답만 바꿔 끼워 합치는 규칙을 본다."""

import json
from datetime import datetime
from types import SimpleNamespace

import pytest
from test_schedule_table import _msg, _run, _state

from reroute.gates import channel_filter, local_slack
from reroute.gates.local_slack import Label

NOW = datetime.fromisoformat("2027-05-24T14:00:00+09:00")
WARM = local_slack.warm  # _ollama가 바꿔 끼우기 전의 진짜 warm


@pytest.fixture
def gemma(monkeypatch):
    monkeypatch.setenv("REROUTE_LOCAL_SLACK", "1")
    for key in ("CI", "REROUTE_PUBLIC", "RENDER_EXTERNAL_URL", "RENDER"):
        monkeypatch.delenv(key, raising=False)
    answer = {}
    monkeypatch.setattr(local_slack, "ask", lambda text, state, now: answer.get("label"))
    return answer


def test_off_by_default_and_in_ci(monkeypatch):
    monkeypatch.setattr(local_slack, "ask", lambda *a: pytest.fail("로컬 모델 호출 금지"))
    monkeypatch.delenv("REROUTE_LOCAL_SLACK", raising=False)
    assert _run("저녁 약속 8시로 바꿨어")[0].decision == "change_confirmed"
    monkeypatch.setenv("REROUTE_LOCAL_SLACK", "1")
    monkeypatch.setenv("CI", "true")
    assert _run("저녁 약속 8시로 바꿨어")[0].decision == "change_confirmed"


def test_agreement_keeps_rule_and_unavailable_model_keeps_rule(gemma):
    gemma["label"] = Label(decision="confirmed", item="APT-1", after="05-24 20:00", quote="8시로 바꿨어")
    assert _run("저녁 약속 8시로 바꿨어")[0].decision == "change_confirmed"
    gemma["label"] = None
    assert _run("저녁 약속 8시로 바꿨어")[0].decision == "change_confirmed"


@pytest.mark.parametrize(("gemma_says", "expected"), [("proposed", "change_proposed"), ("clue", "clue_only_unverified"),
                                                      ("none", "clue_only_unverified")])
def test_disagreement_never_raises_certainty(gemma, gemma_says, expected):
    gemma["label"] = Label(decision=gemma_says, item="APT-1", after=None, quote="8시로 바꿨어")
    d, _ = _run("저녁 약속 8시로 바꿨어")
    assert d.decision == expected
    assert d.schedule_change.after is not None  # 시각은 규칙이 읽은 값


def test_rule_missed_proposal_becomes_proposal_with_evening_time(gemma):
    text = "밥약 7시반으로 미뤄도 되나 애들한테 물어봄"
    gemma["label"] = Label(decision="proposed", item="APT-1", after="05-24 07:30", quote="7시반으로 미뤄도 되나")
    d, _ = _run(text)
    assert d.decision == "change_proposed"
    assert d.schedule_change.after.strftime("%H:%M") == "19:30"  # 지금(14시)보다 이른 오전 시각은 저녁으로


def test_model_alone_never_confirms(gemma):
    gemma["label"] = Label(decision="confirmed", item="APT-1", after="05-24 20:00", quote="8시 어떰")
    d, _ = _run("그건 그쪽이랑 얘기해봄 ㅋㅋ 8시 어떰")
    assert d.decision == "clue_only_unverified"
    assert (d.schedule_change.item_id, d.schedule_change.after) == ("APT-1", None)


@pytest.mark.parametrize(("label", "after"), [
    (Label(decision="proposed", item="APT-1", after=None, quote="8시 어떰"), None),  # 시각 모르는 제안도 제안(알림만)
    (Label(decision="proposed", item="FLT-1", after="05-24 20:00", quote="8시 어떰"), "20:00"),  # 대화로 바꾸자는 항공편도
])
def test_model_alone_raises_a_proposal_at_most(gemma, label, after):
    gemma["label"] = label
    d, _ = _run("그건 그쪽이랑 얘기해봄 ㅋㅋ 8시 어떰")
    assert d.decision == "change_proposed"
    assert (d.schedule_change.item_id, d.schedule_change.after and f"{d.schedule_change.after:%H:%M}") == (label.item, after)


def test_untimed_local_proposal_is_not_confirmed_by_one_ok(gemma):
    gemma["label"] = Label(decision="proposed", item="APT-1", after=None, quote="밥약 내일로 하면 어때")
    d, state = _run("밥약 내일로 하면 어때")
    assert d.decision == "change_proposed" and d.schedule_change.after is None
    gemma["label"] = None
    reply = channel_filter.handle(_msg("ㅇㅋ", 1).model_copy(update={"author": "동행자B"}), state)
    assert reply.decision != "change_confirmed"  # 시각 없는 확정을 만들지 않는다


@pytest.mark.parametrize(("text", "expected"), [
    ("체크인 30분만 늦춰달라고 하자", "05-24 19:30"), ("1시간 당기는 거 어때", "05-24 18:00"),
    ("하루 미루자", None),  # 날짜 단위 이동은 읽지 않는다
    ("8시로 하자", None),
])
def test_shift_is_computed_from_the_item_time(text, expected):
    from zoneinfo import ZoneInfo
    item = next(i for i in _state().items if i.id == "APT-1")
    got = local_slack.shifted(item, text, ZoneInfo("Asia/Seoul"))
    assert (got.strftime("%m-%d %H:%M") if got else None) == expected


def test_relative_time_beats_the_model_time(gemma):
    gemma["label"] = Label(decision="proposed", item="APT-1", after="05-24 21:00", quote="30분만 늦추자")
    d, _ = _run("그건 그렇고 밥약 30분만 늦추자")
    assert d.decision == "change_proposed" and f"{d.schedule_change.after:%H:%M}" == "19:30"


def test_prompt_lists_chat_nicknames_for_items():
    prompt = local_slack.system(_state(), NOW)
    assert "밥약" in prompt and "렌카" in prompt and "비행기" in prompt


@pytest.mark.parametrize(("text", "mentioned"), [
    ("렌카 그냥 내일 돌려주면 안됨?", True), ("해솔 사장님 좋으시던데", True), ("박물관 굳이?", True),
    ("배터리 10퍼 남음 충전기 누구 있어?", False), ("점심 뭐먹지", False),
])
def test_mentions_item_by_name_or_chat_nickname(text, mentioned):
    assert local_slack.mentions_item(text, _state()) is mentioned


def test_chatter_without_our_items_is_not_sent_to_the_model(monkeypatch, gemma):
    monkeypatch.setattr(local_slack, "ask", lambda *a: pytest.fail("우리 일정 이야기가 없는 잡담은 모델에 보내지 않음"))
    assert _run("배터리 10퍼 남음 충전기 누구 있어?")[0].decision == "ignore_private"


def test_chatter_about_our_items_still_gets_a_second_look(monkeypatch, gemma):
    text = "렌트카 반납 그냥 내일로 하면 안됨? 오늘 너무 빡세"  # 규칙은 잡담으로 버리는 말
    asked = []
    label = Label(decision="proposed", item="CAR-1", after=None, quote="반납 그냥 내일로 하면 안됨?")
    monkeypatch.setattr(local_slack, "ask", lambda t, s, n: (asked.append(t), label)[1])
    d, _ = _run(text)
    assert asked == [text] and d.decision == "change_proposed"


def test_quote_must_be_in_message_and_sensitive_is_never_sent(monkeypatch, gemma):
    monkeypatch.setattr(local_slack, "ask", lambda *a: pytest.fail("민감한 말은 모델에 보내지 않음"))
    assert _run("주민번호 900101-1234567 보내줘")[0].decision == "ignore_sensitive"


@pytest.mark.parametrize(("after", "expected"), [("05-24 07:30", "19:30"), ("05-24 20:00", "20:00"),
                                                  ("05-25 10:00", "10:00"), ("05-24 13:00", None), ("5월", None)])
def test_after_reads_evening_for_past_morning_clock(after, expected):
    got = local_slack.after(Label(decision="proposed", item="APT-1", after=after, quote="x"), _state(), NOW)
    assert (got.strftime("%H:%M") if got else None) == expected


def test_tier_is_recorded_and_disagreement_is_shown(gemma):
    text = "저녁 약속 8시로 바꿨어"
    gemma["label"] = None  # 모델이 답하지 않음 → 규칙 결과 그대로
    _, state = _run(text)
    assert channel_filter.changes(state)[-1]["tier"] == "rule"
    gemma["label"] = Label(decision="confirmed", item="APT-1", after="05-24 20:00", quote="8시로 바꿨어")
    d, state = _run(text)
    assert channel_filter.changes(state)[-1]["tier"] == "rule" and local_slack.DIFFERENT not in d.reason
    gemma["label"] = Label(decision="proposed", item="APT-1", after=None, quote="8시로 바꿨어")
    d, state = _run(text)
    record = channel_filter.changes(state)[-1]
    assert (record["tier"], record["rule_status"], record["status"]) == ("local", "confirmed", "proposed")
    assert local_slack.DIFFERENT in d.reason


def test_disagreement_keeps_the_rule_why(gemma):
    """why는 다른 단계가 정해 둔 말로 비교한다(아파서·반대 등). 로컬 모델이 상태만 낮추고 why는 규칙 것 그대로."""
    rule, state = _run("저녁 약속 8시로 바꿨어")
    sick = rule.schedule_change.model_copy(update={"why": "아파서"})
    gemma["label"] = Label(decision="clue", item="APT-1", after=None, quote="8시로 바꿨어")
    got = local_slack.review(_msg("저녁 약속 8시로 바꿨어", 1), state, sick)
    assert (got.status, got.why) == ("clue", "아파서")
    assert local_slack.tier(sick, got) == {"tier": "local", "rule_status": "confirmed"}
    assert local_slack.tier(sick, sick) == {"tier": "rule"}


def test_personal_reasons_are_never_sent_to_the_model(monkeypatch, gemma):
    monkeypatch.setattr(local_slack, "ask", lambda *a: pytest.fail("병원·아픈 사정이 든 말은 모델에 보내지 않음"))
    assert _run("병원 가야 해서 저녁 약속 8시로 바꿨어")[0].decision == "change_confirmed"


def test_reading_the_rule_missed_is_marked_local_even_after_agreement(gemma):
    text = "그건 그쪽이랑 얘기해봄 ㅋㅋ 8시 어떰"
    gemma["label"] = Label(decision="proposed", item="APT-1", after="05-24 20:00", quote="8시 어떰")
    d, state = _run(text)
    assert d.decision == "change_proposed" and local_slack.READ_BY_LOCAL in d.reason
    assert (channel_filter.changes(state)[-1]["tier"], channel_filter.changes(state)[-1]["rule_status"]) == ("local", None)
    gemma["label"] = None
    reply = channel_filter.handle(_msg("ㅇㅋ", 1).model_copy(update={"author": "동행자B"}), state)
    assert reply.decision == "change_confirmed"  # 확정은 사람의 동의로, 항목·시각은 로컬 모델이 읽은 값
    assert channel_filter.changes(state)[-1]["tier"] == "local" and local_slack.READ_BY_LOCAL in reply.reason


def _ollama(monkeypatch, content=None, error=None):
    """Ollama 대신 답하는 가짜 연결. 받은 주소·https 여부·시간 제한·요청 본문과 warm 호출 수를 seen에 남긴다."""
    seen = {"warm": 0}

    class Connection:
        secure = False

        def __init__(self, host, port, timeout):
            seen.update(host=host, port=port, timeout=timeout, secure=self.secure)

        def request(self, method, path, body, headers):
            if error:
                raise error
            seen.update(path=path, payload=json.loads(body))

        def getresponse(self):
            return SimpleNamespace(status=200, read=lambda _n=None: json.dumps({"message": {"content": content}}).encode())

        def close(self):
            pass

    class SecureConnection(Connection):
        secure = True

    monkeypatch.setattr(local_slack, "HTTPConnection", Connection)
    monkeypatch.setattr(local_slack, "HTTPSConnection", SecureConnection)
    monkeypatch.setattr(local_slack, "warm", lambda: seen.update(warm=seen["warm"] + 1))
    return seen


def _answer(**values):
    return json.dumps({"decision": "proposed", "item": "APT-1", "after": "05-24 20:00", "quote": "8시로 미루자"} | values)


def test_ask_waits_briefly_and_keeps_the_model_loaded(monkeypatch):
    seen = _ollama(monkeypatch, _answer())
    label = local_slack.ask("저녁 약속 8시로 미루자", _state(), NOW)
    assert (label.decision, label.item, label.after) == ("proposed", "APT-1", "05-24 20:00")
    assert (seen["secure"], seen["host"], seen["port"], seen["path"]) == (False, "127.0.0.1", 11434, "/api/chat")
    assert seen["timeout"] == local_slack.TIMEOUT <= 3  # 메시지마다 기다려도 슬랙 처리가 밀리지 않게
    assert seen["payload"]["model"] == local_slack.DEFAULT_MODEL
    assert seen["payload"]["keep_alive"] == -1 and seen["payload"]["think"] is False


@pytest.mark.parametrize(("url", "where"), [
    ("http://localhost:11434", (False, "127.0.0.1", 11434, "/api/chat")),  # IPv6로 먼저 잇느라 2초 늦지 않게
    ("http://100.101.102.103:11434", (False, "100.101.102.103", 11434, "/api/chat")),  # Tailscale
    ("http://192.168.0.7:11434/", (False, "192.168.0.7", 11434, "/api/chat")),  # 같은 사설망
    ("https://models.example.com/ollama", (True, "models.example.com", 443, "/ollama/api/chat")),  # https 프록시 뒤
])
def test_model_server_and_name_come_from_slack_only_settings(monkeypatch, url, where):
    monkeypatch.setenv("REROUTE_LOCAL_SLACK_URL", url)
    monkeypatch.setenv("REROUTE_LOCAL_SLACK_MODEL", "gemma4:12b")
    monkeypatch.setenv("LOCAL_MODEL", "gemma3:4b")  # 챗봇용 설정은 슬랙 판정과 상관없다
    monkeypatch.setenv("LOCAL_MODEL_URL", "http://127.0.0.1:9999/v1")
    seen = _ollama(monkeypatch, _answer())
    assert local_slack.ask("저녁 약속 8시로 미루자", _state(), NOW) is not None
    assert (seen["secure"], seen["host"], seen["port"], seen["path"]) == where
    assert seen["payload"]["model"] == "gemma4:12b"


@pytest.mark.parametrize("url", [
    "http://models.example.com:11434",  # 인터넷 주소를 http로: 원문이 평문으로 지나간다
    "http://8.8.8.8:11434", "http://[2001:4860::8888]:11434",
    "http://user:pw@10.0.0.1:11434",  # 계정을 주소에 넣지 않는다
    "ftp://10.0.0.1", "http://10.0.0.1:99999", "http://10.0.0.1:11434?x=1", "주소 아님",
])
def test_unsafe_model_server_turns_the_second_look_off(monkeypatch, gemma, url):
    monkeypatch.setenv("REROUTE_LOCAL_SLACK_URL", url)
    monkeypatch.setattr(local_slack, "ask", lambda *a: pytest.fail("받을 수 없는 주소로는 원문을 보내지 않음"))
    assert not local_slack.enabled()
    assert _run("저녁 약속 8시로 바꿨어")[0].decision == "change_confirmed"  # 규칙 결과 그대로


@pytest.mark.parametrize(("content", "error"), [
    (_answer(quote="9시로 미루자"), None),  # 원문에 없는 인용
    (_answer(item="APT-404"), None),  # 없는 항목
    ("JSON 아님", None),
    (None, TimeoutError("timed out")),  # 시간 제한을 넘김
    (None, ConnectionRefusedError()),  # Ollama가 꺼져 있음
])
def test_ask_gives_up_so_the_rule_result_stands(monkeypatch, content, error):
    seen = _ollama(monkeypatch, content, error)
    assert local_slack.ask("저녁 약속 8시로 미루자", _state(), NOW) is None
    assert seen["warm"] == (1 if isinstance(error, TimeoutError) else 0)  # 시간을 넘기면 뒤에서 모델을 올려 둔다


def test_warm_loads_the_model_in_the_background_one_at_a_time(monkeypatch):
    started = []

    class Thread:  # 뒤에서 돌리는 대신 바로 돌려 본다
        def __init__(self, target, name, daemon):
            assert daemon
            started.append(target)

        def start(self):
            started[-1]()

    seen = _ollama(monkeypatch)
    monkeypatch.setattr(local_slack.threading, "Thread", Thread)
    monkeypatch.setenv("REROUTE_LOCAL_SLACK_URL", "http://10.0.0.5:11434")  # 판정과 같은 서버·모델을 올린다
    monkeypatch.setenv("REROUTE_LOCAL_SLACK_MODEL", "gemma4:12b")
    WARM()
    assert (seen["host"], seen["path"]) == ("10.0.0.5", "/api/generate")
    assert seen["payload"] == {"model": "gemma4:12b", "keep_alive": -1}
    assert seen["timeout"] == local_slack.WARM_TIMEOUT > local_slack.TIMEOUT
    assert local_slack._warming.acquire(blocking=False)  # 끝나면 다음 warm을 받을 수 있다
    try:
        WARM()  # 이미 올리는 중이면 새로 시작하지 않는다
        assert len(started) == 1
    finally:
        local_slack._warming.release()
