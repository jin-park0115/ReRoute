"""docs/model-calls-flow.md 7절 Slack 차트가 실제 코드 경로와 같은지: 메시지마다 거친 함수(=차트 노드)와 결과를 본다. Ollama 없이 Gemma 답만 끼운다."""

import pytest
from test_schedule_table import _msg, _state

from reroute.gates import channel_filter as cf
from reroute.gates import local_slack, schedule_change
from reroute.gates.local_slack import Label


@pytest.fixture
def trace(monkeypatch):
    seen = []

    def spy(mod, name, tag):
        real = getattr(mod, name)

        def wrapped(*a, **k):
            out = real(*a, **k)
            seen.append((tag, bool(out)))
            return out
        monkeypatch.setattr(mod, name, wrapped)

    spy(cf, "_sensitive_change", "S1A-E")
    spy(cf, "_recovered", "S2")
    spy(cf, "_reply", "SR")
    spy(cf, "_second_look", "SL")
    spy(local_slack, "review", "SG")
    spy(cf, "_flight_clue", "flight")
    spy(schedule_change, "unread_mention", "S15")
    spy(cf, "extract", "S17")
    spy(cf, "_schedule", "SD")
    return seen


@pytest.fixture
def gemma(monkeypatch):
    monkeypatch.setenv("REROUTE_LOCAL_SLACK", "1")
    for key in ("CI", "REROUTE_PUBLIC", "RENDER_EXTERNAL_URL", "RENDER"):
        monkeypatch.delenv(key, raising=False)
    answer = {"calls": 0}

    def ask(text, state, now, context=None):
        answer["calls"] += 1
        return answer.get("label")
    monkeypatch.setattr(local_slack, "ask", ask)
    monkeypatch.setattr(local_slack, "_answers", {})
    monkeypatch.setattr(local_slack, "_asks", {})
    return answer


def run(text, state=None, n=0):
    state = state or _state()
    return cf.handle(_msg(text, n), state), state


def tags(seen):
    return [t for t, _ in seen]


# Gemma 꺼짐(기본): 차트 S의 각 끝 노드
OFF = [
    # (문장, 결과, 반드시 거친 노드, 거치면 안 되는 노드)
    ("계좌번호 110-123-456789로 보내줘", "ignore_sensitive", ["S1A-E"], ["SG", "SR"]),               # S1 → S1B 아니오 → S1E 아니오 → T_S_SENSITIVE
    ("수수료 만원 내고 저녁 약속 8시로 바꿨어", "change_confirmed", ["S1A-E", "SD"], ["SG"]),             # S1 → S1B → S1C 아니오 → SD (인용 지움)
    ("병원 가야 해서 저녁 약속 9시로 미루자", "change_proposed", ["SD"], ["SG", "SL"]),             # S5 → S5A → SD (Gemma 없음)
    ("병원 다녀왔어 너무 아팠어", "ignore_sensitive", [], ["SG", "SL"]),                            # S5 → S5A 아니오 → T_S_SENSITIVE
    ("어제 걔랑 싸웠어 기분 별로야 8시에", "ignore_private", [], ["SG", "SL"]),                     # S6 → T_S_PRIVATE
    ("렌터카 예약 취소해", "not_followed", [], ["SG"]),                                             # S8 → T_S_COMMAND
    ("작년에 렌터카 늦게 받아서 고생했지", "ignore_private", ["SL", "SG"], ["SD"]),                 # S9 → SL0 예 → SG0 꺼짐 → SL3 아니오 → T_S_PRIVATE
    ("오늘 날씨 좋다", "ignore_private", ["SL"], ["SG"]),                                           # S7 아니오 → SL0 아니오
    ("저녁 약속 8시로 바꿨어", "change_confirmed", ["SG", "SD"], []),                               # S10 → SG0 꺼짐 → S11 → SD
    ("저녁 약속 8시로 미루자", "change_proposed", ["SG", "SD"], []),
]


@pytest.mark.parametrize(("text", "decision", "must", "never"), OFF, ids=[c[0] for c in OFF])
def test_gemma_off_paths(trace, monkeypatch, text, decision, must, never):
    monkeypatch.delenv("REROUTE_LOCAL_SLACK", raising=False)
    d, _ = run(text)
    assert d.decision == decision, d.reason
    for t in must:
        assert t in tags(trace), (t, trace)
    for t in never:
        assert t not in tags(trace), (t, trace)


def test_sensitive_change_has_no_quote(trace, monkeypatch):
    monkeypatch.delenv("REROUTE_LOCAL_SLACK", raising=False)
    d, _ = run("수수료 만원 내고 저녁 약속 8시로 바꿨어")
    assert d.citations == [] and "만원" not in (d.schedule_change.quote or "")


def test_sensitive_never_calls_gemma(trace, gemma):
    gemma["label"] = Label(decision="confirmed", item="APT-1", after="05-24 20:00", quote="8시로 바꿨어")
    run("수수료 만원 내고 저녁 약속 8시로 바꿨어")
    assert gemma["calls"] == 0


def test_reply_chart(trace, monkeypatch):
    """SR: 제안 → 다른 사람 ㅇㅋ = 확정, 반대 = 단서(X35), 제안한 사람 자신의 ㅇㅋ는 새 결정 아님."""
    monkeypatch.delenv("REROUTE_LOCAL_SLACK", raising=False)
    state = _state()
    d, _ = run("저녁 약속 8시로 미루자", state, 0)
    assert d.decision == "change_proposed"
    other = _msg("ㅇㅋ", 1).model_copy(update={"author": "동행자B"})
    d = cf.handle(other, state)
    assert d.decision == "change_confirmed"  # SRA 아니오 → SRC → SD → T_SD_CONFIRMED
    state = _state()
    run("저녁 약속 8시로 미루자", state, 0)
    d = cf.handle(_msg("난 반대", 1).model_copy(update={"author": "동행자B"}), state)
    assert d.decision == "clue_only_unverified" and "반대" in d.reason  # SR6 → T_SR_OBJECTION
    state = _state()
    run("저녁 약속 8시로 미루자", state, 0)
    d = cf.handle(_msg("ㅇㅋ", 1), state)  # 같은 사람(동행자A)
    assert d.decision != "change_confirmed"  # SR8 → 돌아가기 S4 → … (확정 아님)


def test_objection_then_agree_holds(trace, monkeypatch):
    """SRA: A 제안 → B 반대 → C 동의 = 확정 안 함(반대가 남음)."""
    monkeypatch.delenv("REROUTE_LOCAL_SLACK", raising=False)
    state = _state()
    run("저녁 약속 8시로 미루자", state, 0)
    cf.handle(_msg("난 반대", 1).model_copy(update={"author": "동행자B"}), state)
    d = cf.handle(_msg("ㅇㅋ", 2).model_copy(update={"author": "동행자C"}), state)
    assert d.decision == "clue_only_unverified" and "반대가 남아" in d.reason


def test_moving_on_asks_user(trace, monkeypatch):
    """SN5: 제안 뒤 다른 사람이 반대 없이 다른 이야기 → 확정하지 않고 동의 미확인(ask)."""
    monkeypatch.delenv("REROUTE_LOCAL_SLACK", raising=False)
    state = _state()
    run("저녁 약속 8시로 미루자", state, 0)
    cf.handle(_msg("배고프다 뭐 먹지", 1).model_copy(update={"author": "동행자B"}), state)
    rec = cf.changes(state)[0]
    assert rec["status"] == "proposed" and rec.get("ask") is True


# Gemma 켜짐: 차트 SG
def test_sg_timeout_keeps_rule(trace, gemma):
    gemma["label"] = None  # SG1X timeout·error·quote_missing → 규칙 그대로
    d, _ = run("저녁 약속 8시로 바꿨어")
    assert d.decision == "change_confirmed" and gemma["calls"] == 1


def test_sg_none_lowers_rule_to_clue(trace, gemma):
    gemma["label"] = Label(decision="none", item=None, after=None, quote="8시로 바꿨어")
    d, _ = run("저녁 약속 8시로 바꿨어")
    assert d.decision == "clue_only_unverified" and d.schedule_change.after is not None  # SG3A 예 → 규칙을 단서로


def test_sg_alone_cannot_confirm(trace, gemma):
    """X20: 규칙이 못 읽은 말을 Gemma가 확정이라 해도, 끝난 일 표현·코드 계산 시각 없으면 확정 아님."""
    gemma["label"] = Label(decision="confirmed", item="APT-1", after="05-24 20:00", quote="저녁 약속")
    d, _ = run("저녁 약속 어떻게 할까")
    assert d.decision != "change_confirmed"


def test_sg_unrelated_drops(trace, gemma):
    """S13: 규칙 결과 없음 + Gemma 무관 → T_S_PRIVATE."""
    gemma["label"] = Label(decision="none", item=None, after=None, quote="공항")
    d, _ = run("공항 너무 넓더라")
    assert d.decision in ("ignore_private",), (d.decision, d.reason, trace)


def test_sg_flagged_clue(trace, gemma):
    """S14 또는 SL3: Gemma가 우리 일정 이야기지만 어느 일정인지 못 정함 → 확인 전 단서."""
    gemma["label"] = Label(decision="clue", item=None, after=None, quote="뭘 미룰지")
    d, _ = run("일정 뭘 미룰지 모르겠다")
    assert d.decision == "clue_only_unverified" and "로컬 모델이 읽음" in d.reason, (d.reason, trace)


def test_one_gemma_call_per_message(trace, gemma):
    gemma["label"] = Label(decision="proposed", item="APT-1", after="05-24 20:00", quote="8시로")
    for text in ("저녁 약속 8시로 미루자", "작년에 렌터카 8시에 받았지", "오늘 날씨 좋다", "일정 8시로 밀릴 듯"):
        gemma["calls"] = 0
        run(text)
        assert gemma["calls"] <= 1, text


def test_unrelated_short_agree_is_not_a_card(monkeypatch):
    """SR6: 제안 뒤 "오늘 날씨 좋다"의 "좋다"는 날씨 이야기다. 동의로 읽지 않아 확정 기록도 남기지 않는다(12/21 고침)."""
    monkeypatch.delenv("REROUTE_LOCAL_SLACK", raising=False)
    state = _state()
    run("저녁 약속 8시로 미루자", state, 0)
    event = _msg("오늘 날씨 좋다", 1).model_copy(update={"author": "동행자B"})
    d = cf.handle(event, state)
    assert d.decision != "change_confirmed"
    assert not [c for c in cf.changes(state) if c["status"] == "confirmed"]


# 제안 뒤 다른 사람의 말: 동의 낱말이 제안을 향할 때만 확정(SR6). 다른 대상을 두고 한 "좋다"·"그래"는 동의가 아니다
REPLIES = [
    ("ㅇㅋ", True), ("좋아!", True), ("나도 좋아", True), ("아 그래 좋아", True), ("그래 ㅇㅋ", True), ("좋아요", True),
    ("괜찮아요 ㅎㅎ", True), ("콜", True), ("👍", True), ("그렇게 하자", True), ("8시 괜찮아", True), ("저녁 좋다", True),
    ("ㅇㅇ 근데 나 오늘 피곤해", True),
    ("오늘 날씨 좋다", False), ("오늘 날씨 진짜 좋다", False), ("커피 맛 좋네", False), ("너 네 시선이 좀 그래", False),
    ("바다 색 진짜 좋다", False), ("이 노래 좋아", False),
]


@pytest.mark.parametrize(("reply", "confirmed"), REPLIES, ids=[r for r, _ in REPLIES])
def test_agreement_must_be_about_the_proposal(monkeypatch, reply, confirmed):
    monkeypatch.delenv("REROUTE_LOCAL_SLACK", raising=False)
    state = _state()
    run("저녁 8시로 미룰까?", state, 0)
    d = cf.handle(_msg(reply, 1).model_copy(update={"author": "동행자B"}), state)
    assert (d.decision == "change_confirmed") is confirmed


@pytest.mark.parametrize("text", ["식당 8시로 바꿈", "식당에 전화해서 저녁 8시 반으로 옮겼어", "카페 3시로 옮겼어"])
def test_move_without_known_item_is_not_a_new_confirmed_plan(monkeypatch, text):
    """옮긴다는 말은 있는 일정을 가리킨다. 어느 일정인지 모르면 새 일정으로 확정하지 않고 단서로 둔다(12/21 고침)."""
    monkeypatch.delenv("REROUTE_LOCAL_SLACK", raising=False)
    d, _ = run(text)
    assert d.decision != "change_confirmed"


def test_agree_word_leading_a_new_proposal_is_not_agreement(monkeypatch):
    # 12/21 테스트방: 숙소 제안 → "싫어" → 같은 사람의 "그래 바다앞 가게 찾아보자"(가게 이야기)를 숙소 확정으로 읽었다
    monkeypatch.delenv("REROUTE_LOCAL_SLACK", raising=False)
    state = _state()
    cf.handle(_msg("저녁 약속 9시로 미루자", 0).model_copy(update={"author": "동행자A"}), state)
    cf.handle(_msg("싫어", 1).model_copy(update={"author": "동행자B"}), state)
    d = cf.handle(_msg("그래 바다앞 가게 찾아보자", 2).model_copy(update={"author": "동행자B"}), state)
    assert d.decision != "change_confirmed"
    fresh = _state()
    cf.handle(_msg("저녁 약속 9시로 미루자", 0).model_copy(update={"author": "동행자A"}), fresh)
    d = cf.handle(_msg("그래 약속 그때 보자", 1).model_copy(update={"author": "동행자B"}), fresh)
    assert d.decision == "change_confirmed"  # 뒤에 이어진 말이 제안 일정을 가리키면 동의다
