"""#8 연결: 보류 → 질문 → 재개를 agent.run 흐름으로 확인. 실제 모델은 부르지 않는다."""

from reroute.agent import agent
from reroute.pipeline.runner import replay
from reroute.tools.loader import load_scenario_inputs


def _log(out):
    return {line["event_id"]: line for line in out["log"]}


def test_s3_asks_once_then_resumes_silent_on_no_bag(tmp_path):
    log = _log(replay("S3", runs_dir=tmp_path))
    assert (log["EVT-301"]["decision"], log["EVT-301"]["reason"], log["EVT-301"]["llm_calls"]) == (
        "hold", "질문: 위탁 수하물이 있으신가요?", 0)
    # 없음 → 19:55 인수 완료로 마감 전 → 조용히 재개
    assert (log["EVT-302"]["decision"], log["EVT-302"]["llm_calls"]) == ("resume_silent", 0)
    assert "19:55" in log["EVT-302"]["reason"]


def test_s3_yes_bag_resumes_with_intervention():
    state, events = load_scenario_inputs("S3")
    first, answer = events[0], events[1].model_copy(update={"value": True})
    assert agent.run(first, state).decision == "hold"
    d = agent.run(answer, state)
    assert d.decision == "intervene" and d.llm_calls > 0  # 있음 → 20:05로 마감 초과 → AI 판단(가짜 각본)
    assert state.traveler["checked_bag"] is True


def test_question_not_repeated():
    state, events = load_scenario_inputs("S3")
    assert agent.run(events[0], state).reason.startswith("질문")
    assert not agent.run(events[0], state).reason.startswith("질문")


def test_s1_certain_late_does_not_ask():
    state, events = load_scenario_inputs("S1")
    state.traveler["checked_bag"] = None  # 20:30 도착은 수하물과 관계없이 픽업 불가 → 묻지 않음
    assert not agent.run(events[0], state).reason.startswith("질문")
