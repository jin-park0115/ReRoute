"""#8 질문 판정: 가짜 calc로 확인한다. 실제 계산(#12)이 아니라 초안 식을 흉내 낸 것."""

import json
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from reroute.agent.questions import apply_answer, needs_question
from reroute.types import Event, Impact, TripState

DATA = Path(__file__).parent.parent / "sample-data"


def _state(bag):
    d = json.loads((DATA / "trip_state.json").read_text(encoding="utf-8"))
    d["traveler"]["checked_bag"] = bag
    return TripState(**d)


def _event(after="2027-05-24T19:10:00+09:00", **kw):
    base = {
        "event_id": "E", "source": "email", "source_record_id": "r", "trip_id": "T",
        "type": "flight_arrival_changed", "after": after, "occurred_at": "2027-05-24T14:00:00+09:00",
    }
    return Event(**{**base, **kw})


def fake_calc(state, event):
    """#12 초안 흉내: 도착+수하물(20/10분)+셔틀15+인수20 > 20:00 이면 CAR-1 위험."""
    bag = state.traveler["checked_bag"]
    done = event.after + timedelta(minutes=(20 if bag else 10) + 15 + 20)
    limit = datetime.fromisoformat("2027-05-24T20:00:00+09:00")
    return Impact(at_risk=["CAR-1"] if done > limit else [], calc_steps=[])


def test_s3_split_asks():
    assert needs_question(_event(), _state(None), fake_calc) == (
        "traveler.checked_bag", "위탁 수하물이 있으신가요?")


def test_s1_certain_no_question():  # 20:30 도착은 있음/없음 모두 마감 초과
    assert needs_question(_event("2027-05-24T20:30:00+09:00"), _state(None), fake_calc) is None


def test_known_value_or_already_asked_no_question():
    assert needs_question(_event(), _state(True), fake_calc) is None
    asked = _state(None)
    asked.notified.append({"question": "traveler.checked_bag"})
    assert needs_question(_event(), asked, fake_calc) is None


def test_apply_answer_copy_only():
    s = _state(None)
    ev = _event(type="user_answer", field="traveler.checked_bag", value=False, after=None)
    new = apply_answer(s, ev)
    assert new.traveler["checked_bag"] is False and s.traveler["checked_bag"] is None
    # 답을 받은 뒤엔 결과가 확정: 19:10 + 10 + 15 + 20 = 19:55 → 위험 없음
    assert fake_calc(new, _event()).at_risk == []


def test_unknown_field_raises():
    with pytest.raises(ValueError):
        apply_answer(_state(None), _event(type="user_answer", field="x.y", value=1, after=None))


def _scenario(sid):
    sc = json.loads((DATA / "events.json").read_text(encoding="utf-8"))["scenarios"]
    return next(s for s in sc if s["scenario_id"] == sid)["events"]


def test_real_calc_s3_asks_s1_does_not():
    from reroute.tools.calc import propagate_delay
    s3, s1 = _scenario("S3")[0], _scenario("S1")[0]
    assert needs_question(Event(**s3), _state(None), propagate_delay)
    # S1 20:30: 수하물을 몰라도 렌터카 불가가 확실하니 묻지 않는다
    assert needs_question(Event(**s1), _state(None), propagate_delay) is None
