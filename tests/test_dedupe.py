"""#17 중복 차단·리비전 비교 완료 기준. 모델은 conftest의 가짜 모델만 쓴다."""

import json
from pathlib import Path

from reroute.gates.prefilter import gate_in
from reroute.pipeline.runner import replay
from reroute.tools.loader import load_trip_state
from reroute.types import Event, Proposal

ROOT = Path(__file__).resolve().parent.parent


def raw(eid, path="sample-data/events.json"):
    data = json.loads((ROOT / path).read_text(encoding="utf-8"))
    return next(e for s in data["scenarios"] for e in s["events"] if e["event_id"] == eid)


def gate_all(*events):
    """같은 여행 상태로 차례로 관문을 통과시키고 결정 목록을 돌려준다.
    통과한 소식에는 에이전트가 낸 것처럼 대기 제안을 붙인다(#18은 대기 제안이 있으면 정정 판단을 넘김)."""
    state = load_trip_state()
    out = []
    for e in events:
        event = Event.model_validate(e)
        g = gate_in(event, state)
        out.append(None if g["pass"] else g["decision"])
        if g["pass"] and not any(p.status == "pending_approval" for p in state.proposals):
            state.proposals.append(Proposal(proposal_id=f"PRP-{event.event_id}", alternative_id="ALT-TAXI"))
    return out, state


def test_s2_sms_after_email_is_silent_duplicate():
    out, state = gate_all(raw("EVT-201"), raw("EVT-202"))
    assert out == [None, "silent_duplicate"]
    assert len(state.notified) == 1 and state.notified[0]["revision"] == 2


def test_e12_email_and_sms_with_bodies():
    out, _ = gate_all(raw("EVT-1", "eval/scenarios_eval.json"), raw("EVT-2", "eval/scenarios_eval.json"))
    assert out == [None, "silent_duplicate"]


def test_correction_passes_through():
    out, state = gate_all(raw("EVT-401"), raw("EVT-402"))
    assert out == [None, None]  # 대기 제안이 있으니 정정 판단은 에이전트(#9) 몫
    assert [r["revision"] for r in state.notified] == [2, 3]


def test_same_source_reingest_and_old_version():
    first = raw("EVT-201")
    again = {**first, "event_id": "EVT-201b"}  # 같은 메일을 다시 수집
    edited_old = {**first, "event_id": "EVT-201c", "after": "2027-05-24T21:00:00+09:00",
                  "occurred_at": "2027-05-24T13:00:00+09:00"}  # 같은 ID, 내용 다르지만 더 예전
    out, _ = gate_all(first, again, edited_old)
    assert out == [None, "silent_duplicate", "silent_duplicate"]


def test_same_source_new_version_passes():
    first = raw("EVT-201")
    newer = {**first, "event_id": "EVT-201d", "after": "2027-05-24T21:00:00+09:00",
             "occurred_at": "2027-05-24T15:00:00+09:00"}
    out, _ = gate_all(first, newer)
    assert out == [None, None]


def test_late_old_news_after_correction_does_not_revert():
    late_sms = {**raw("EVT-202"), "occurred_at": "2027-05-24T14:06:00+09:00"}  # 18:00→20:30, 정정(14:40)보다 예전
    out, _ = gate_all(raw("EVT-401"), raw("EVT-402"), late_sms)
    assert out == [None, None, "silent_duplicate"]


def test_change_that_really_happens_again_is_not_blocked_by_history():
    again = {**raw("EVT-202"), "before": "2027-05-24T18:30:00+09:00",
             "occurred_at": "2027-05-24T16:00:00+09:00"}  # 정정 뒤 다시 20:30으로
    out, _ = gate_all(raw("EVT-401"), raw("EVT-402"), again)
    assert out == [None, None, None]


def test_first_load_of_past_mail_already_in_booking():
    past = {**raw("EVT-201"), "before": "2027-05-24T17:00:00+09:00", "after": "2027-05-24T18:00:00+09:00"}
    out, _ = gate_all(past)
    assert out == ["silent_duplicate"]


def test_other_operating_date_not_grouped():
    other = {**raw("EVT-202"), "before": "2027-05-31T18:00:00+09:00", "after": "2027-05-31T20:30:00+09:00"}
    out, _ = gate_all(raw("EVT-201"), other)
    assert out == [None, "silent_no_impact"]


def test_replay_s2_duplicate_costs_no_llm_call(tmp_path):
    log = {line["event_id"]: line for line in replay("S2", runs_dir=tmp_path)["log"]}
    assert log["EVT-202"]["decision"] == "silent_duplicate"
    assert log["EVT-202"]["llm_calls"] == 0
