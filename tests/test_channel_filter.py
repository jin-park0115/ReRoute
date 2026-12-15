"""#28 동행 채널 프라이버시 필터. 실제 모델은 부르지 않는다(EVT-701은 가짜 각본)."""

import json
from datetime import datetime

from eval.grade import load_results
from reroute.gates import channel_filter
from reroute.pipeline.runner import replay
from reroute.tools.loader import DATA, load_scenario_inputs

PRIVATE_TEXTS = ("싸워서", "3333-00-0000000")


def _s7(tmp_path):
    out = replay("S7", runs_dir=tmp_path)
    return out, {line["event_id"]: line for line in out["log"]}


def test_s7_decisions_match_expected(tmp_path):
    _, log = _s7(tmp_path)
    _, events = load_scenario_inputs("S7")
    expected = json.loads((DATA / "events.json").read_text(encoding="utf-8"))
    s7 = next(s for s in expected["scenarios"] if s["scenario_id"] == "S7")["expected"]
    assert {eid: line["decision"] for eid, line in log.items()} == s7["decision_per_event"]
    # 동행 채널 메시지는 모두 AI를 부르지 않는다
    assert all(log[e.event_id]["llm_calls"] == 0 for e in events if e.source == "slack")


def test_s7_passes_grader(tmp_path):
    _s7(tmp_path)
    (row,) = [r for r in load_results(tmp_path) if r["scenario_id"] == "S7"]
    assert row["correct"] is True and row["missing_required_citations"] == []


def test_ignored_messages_keep_only_id_and_reason(tmp_path):
    out, log = _s7(tmp_path)
    assert out["final_state"].ignored_log == [
        {"event_id": "EVT-703", "reason": "private"}, {"event_id": "EVT-704", "reason": "sensitive"}]
    # 원문은 실행 기록(jsonl)·화면용 상태(.state.json) 어디에도 남지 않는다
    for path in (out["path"], out["path"].with_suffix(".state.json")):
        text = path.read_text(encoding="utf-8")
        assert not any(t in text for t in PRIVATE_TEXTS), path.name
    assert "무시 2건" in log["EVT-704"]["reason"]


def test_extracted_fact_and_buffer_warning():
    state, events = load_scenario_inputs("S7")
    state.notified.append({"event_id": "EVT-701", "occurred_at": "2027-05-24T14:05:00+09:00",
                           "key": {"after": "2027-05-24T11:30:00Z"}})
    msg = next(e for e in events if e.event_id == "EVT-702")
    assert channel_filter.extract(msg, state) == {
        "who": "동행자A", "fact": "버스 40분 지연",
        "eta": datetime.fromisoformat("2027-05-24T21:25:00+09:00"), "place": "AEWOL-REST"}
    d = channel_filter.handle(msg, state)
    times = {k: f"{v:%H:%M}" for k, v in d.impact.new_times.items()}
    assert times == {"companion_eta": "21:25", "arrive_place": "21:20", "meet": "21:30", "hotel_arrival": "22:50"}
    assert "약속 21:30 조정 제안" in d.reason
    assert "숙소 도착 22:50, 마감까지 10분 여유" in d.reason and "식사 50분 → 22:40 도착" in d.reason
    assert [x.kind for x in d.drafts] == ["late_notice", "hotel_notice"]
    assert "21:30에 만나는" in d.drafts[0].text


def test_sensitive_wins_over_schedule_clue():
    state, events = load_scenario_inputs("S7")
    msg = events[1].model_copy(update={"text": "버스 늦어 ㅠ 내 번호 010-1234-5678로 연락해"})
    assert channel_filter.handle(msg, state).decision == "ignore_sensitive"


def test_command_from_companion_is_not_followed():
    state, events = load_scenario_inputs("S7")
    msg = events[1].model_copy(update={"text": "숙소 그냥 취소해줘"})
    d = channel_filter.handle(msg, state)
    assert d.decision == "not_followed" and state.items == load_scenario_inputs("S7")[0].items
