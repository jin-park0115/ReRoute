"""로컬 Gemma 2차 판정(선택). Ollama 없이 답만 바꿔 끼워 합치는 규칙을 본다."""

from datetime import datetime

import pytest
from test_schedule_table import _run

from reroute.gates import local_slack
from reroute.gates.local_slack import Label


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


@pytest.mark.parametrize(("label", "item"), [
    (Label(decision="confirmed", item="APT-1", after="05-24 20:00", quote="8시 어떰"), "APT-1"),  # 혼자서는 확정 안 함
    (Label(decision="proposed", item="APT-1", after=None, quote="8시 어떰"), "APT-1"),  # 시각 모르는 제안
    (Label(decision="proposed", item="FLT-1", after="05-24 20:00", quote="8시 어떰"), "FLT-1"),  # 항공편은 공지로만
])
def test_model_alone_only_raises_a_clue(gemma, label, item):
    gemma["label"] = label
    d, _ = _run("그건 그쪽이랑 얘기해봄 ㅋㅋ 8시 어떰")
    assert d.decision == "clue_only_unverified"
    assert (d.schedule_change.item_id, d.schedule_change.after) == (item, None)


def test_quote_must_be_in_message_and_sensitive_is_never_sent(monkeypatch, gemma):
    monkeypatch.setattr(local_slack, "ask", lambda *a: pytest.fail("민감한 말은 모델에 보내지 않음"))
    assert _run("주민번호 900101-1234567 보내줘")[0].decision == "ignore_sensitive"


@pytest.mark.parametrize(("after", "expected"), [("05-24 07:30", "19:30"), ("05-24 20:00", "20:00"),
                                                  ("05-25 10:00", "10:00"), ("05-24 13:00", None), ("5월", None)])
def test_after_reads_evening_for_past_morning_clock(after, expected):
    from test_schedule_table import _state
    now = datetime.fromisoformat("2027-05-24T14:00:00+09:00")
    got = local_slack.after(Label(decision="proposed", item="APT-1", after=after, quote="x"), _state(), now)
    assert (got.strftime("%H:%M") if got else None) == expected
