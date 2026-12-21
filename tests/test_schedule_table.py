"""#119 예문 표(schedule_cases.py)와 항상 지켜야 할 규칙. 규칙을 고칠 때 회귀를 바로 잡으려고 둔다."""

import itertools
import json

import pytest
from schedule_cases import CASES, HARMLESS_PREFIX, HARMLESS_SUFFIX

from reroute.gates import channel_filter, schedule_change, utterance
from reroute.tools.loader import load_trip_state
from reroute.types import Event

SENT = "2027-05-24T14:00:00+09:00"


def _state():
    state = load_trip_state()
    next(i for i in state.items if i.id == "APT-1").at = "2027-05-24T19:00:00+09:00"
    return state


def _msg(text, n=0):
    return Event(event_id=f"T{n}", source="slack", source_record_id=f"C/{n}", trip_id="TRIP-JEJU-01",
                 type="channel_message", occurred_at=SENT, text=text, author="동행자A")


def _run(text, state=None, n=0):
    state = state or _state()
    return channel_filter.handle(_msg(text, n), state), state


@pytest.mark.parametrize(("kind", "text", "decision", "change", "status", "item_id", "after"), CASES,
                         ids=[f"{c[0]}:{c[1]}" for c in CASES])
def test_case_table(kind, text, decision, change, status, item_id, after):
    d, _ = _run(text)
    sc = d.schedule_change
    detected = schedule_change.detect(_msg(text), _state())
    if change and sc is None and detected is not None and channel_filter._outside_trip(detected, _state()):
        # 여행 기간 밖의 새 약속: 날짜는 표대로 읽되(감지기), 필터는 사적 대화로 버린다(#119)
        sc, decision = detected, "ignore_private"
    got = (sc.change, sc.status, sc.item_id, sc.after and f"{sc.after:%m-%d %H:%M}") if sc else (None,) * 4
    assert got == (change, status, item_id, after)
    if decision is None:
        assert not d.decision.startswith("change_")
    else:
        assert d.decision == decision


# ---- 항상 지켜야 할 규칙: 예문 표 + 앞뒤 말을 붙인 변형 전부에 대해 ----
TEXTS = [c[1] for c in CASES]
VARIANTS = sorted({p + t + s for t in TEXTS for p, s in itertools.product(HARMLESS_PREFIX, HARMLESS_SUFFIX)})


@pytest.mark.parametrize("text", VARIANTS)
def test_invariants(text):
    state = _state()
    items_before = [i.model_dump(mode="json") for i in state.items]
    d, _ = _run(text, state)
    # 1. 감지만 한다: 일정 항목은 절대 바뀌지 않는다(버린 기록 ignored_log에는 사유만 쌓인다)
    assert [i.model_dump(mode="json") for i in state.items] == items_before
    assert text.strip() not in json.dumps(state.ignored_log, ensure_ascii=False)
    # 2. 버린 메시지는 원문·감지 결과를 어디에도 남기지 않는다
    if d.decision.startswith("ignore_"):
        assert d.citations == [] and d.schedule_change is None
        assert text.strip() not in d.reason
    # 3. 감지 결과와 결정이 맞는다
    sc = d.schedule_change
    if sc is not None:
        assert d.decision == {"confirmed": "change_confirmed", "proposed": "change_proposed",
                              "clue": "clue_only_unverified"}[sc.status]
        assert sc.status != "confirmed" or sc.after is not None or sc.change == "cancelled"
        if sc.after is not None:
            assert sc.after.utcoffset() is not None
            assert f"{sc.after:%Y-%m-%d}" >= SENT[:10]  # 지난 날짜로 잡지 않는다
        # 4. 감지 목록에 원문이 없다, AI 입력(state.model_dump)에도 없다
        assert all("quote" not in c for c in channel_filter.changes(state))
        assert text.strip() not in json.dumps(state.model_dump(mode="json"), ensure_ascii=False)
    # 5. 같은 메시지를 다시 보내면 새 변화가 아니다
    again = channel_filter.handle(_msg(text, 1), state)
    if sc is not None and (sc.after is not None or sc.change == "cancelled") and (sc.item_id or sc.change == "new"):
        assert again.decision == "silent_duplicate"
    else:
        assert not again.decision.startswith("change_")


SAMPLE = [t for t in TEXTS if not t.startswith(("어제", "어젯밤"))]


@pytest.mark.parametrize("text", SAMPLE)
def test_sensitive_prefix_never_leaks(text):
    # 번호가 섞여도 일정 변화는 잡을 수 있다. 그래도 번호는 인용·감지 결과·사유·감지 기록 어디에도 없다
    state = _state()
    d, _ = _run("내 번호 010-1234-5678 " + text, state)
    kept = json.dumps([c.quote for c in d.citations] + [d.reason, channel_filter.changes(state)], ensure_ascii=False)
    assert "5678" not in kept and "010" not in kept
    assert d.schedule_change is None or "5678" not in d.schedule_change.quote
    if d.schedule_change is None:
        assert d.decision == "ignore_sensitive" and d.citations == []


@pytest.mark.parametrize("text", [t for t in SAMPLE if len(utterance.sentences(t)) == 1])
def test_past_talk_is_never_a_change(text):
    # 한 문장만: "어제"는 그 문장에만 걸린다("어제 버스 늦었어. 8시로 미루자"의 둘째 문장은 지금 일)
    d, _ = _run("어제 " + text)
    assert not d.decision.startswith("change_") and d.schedule_change is None


@pytest.mark.parametrize("text", SAMPLE)
def test_emotion_talk_is_dropped(text):
    d, _ = _run(text + " 진짜 짜증나")
    assert d.decision in ("ignore_private", "ignore_sensitive") and d.citations == []
