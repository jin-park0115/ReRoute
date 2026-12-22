"""핵심 시나리오 5개(S34, S36~S39)를 가짜 모델로 재생해 정답과 맞추고, 예산·거절 이력에 따라 추천이 바뀌는지 확인한다."""

import json

import pytest
from test_hard import model

from eval.grade import grade
from reroute.agent import agent
from reroute.pipeline import preference_demo, runner
from reroute.tools.loader import load_all_scenarios

ROWS = {s["scenario_id"]: s for s in load_all_scenarios("dev")}


@pytest.mark.parametrize("sid", ["S34", "S36", "S37", "S38", "S39"])
def test_matches_answers(monkeypatch, tmp_path, sid):
    monkeypatch.setattr(agent, "make_model", model)
    out = runner.replay(sid, runs_dir=tmp_path)
    result = grade(ROWS[sid], out["log"])
    assert result["correct"] and result["at_risk_match"], result
    assert not result["missing_required_citations"] and not result["unsupported_claims"]


def test_rejection_continues_with_the_chosen_ride(monkeypatch, tmp_path):
    """S38: 택시를 거절하고 고른 리무진의 도착 시각과 초안이 거절 단계에 이어진다."""
    monkeypatch.setattr(agent, "make_model", model)
    out = runner.replay("S38", runs_dir=tmp_path)
    first, after = json.loads(out["path"].with_suffix(".state.json").read_text(encoding="utf-8"))["steps"]
    assert out["final_state"].proposals[0].alternative_id == "ALT-TAXI"
    assert next(a for a in first["shown"]["alternatives"] if a["id"] == "ALT-LIMO")["pass"]  # 화면에서 고를 수 있다
    text = {d["kind"]: d["text"] for d in after["shown"]["drafts"]}
    assert "리무진 버스, 오늘 22:18" in text["schedule_diff"] and "22:18" in text["late_notice"]
    assert "리무진 버스 선택(4,500원, 22:18" in out["log"][1]["reason"]


def test_budget_and_history_change_the_recommendation(tmp_path):
    rows = preference_demo.run_demo(tmp_path)
    assert [r["recommended"] for r in rows] == ["ALT-LIMO", "ALT-TAXI", "ALT-TAXI", "ALT-LIMO", "ALT-TAXI"]


def test_walk_leaves_time_to_reach_the_museum(monkeypatch, tmp_path):
    """산책 뒤 박물관까지 34분이라 12:30·13:00 시작은 14:00 입장에 늦는다."""
    monkeypatch.setattr(agent, "make_model", model)
    out = runner.replay("S39", runs_dir=tmp_path)
    steps = json.loads(out["path"].with_suffix(".state.json").read_text(encoding="utf-8"))["steps"]
    card, = steps[0]["shown"]["weather"]
    assert [c[:11] for c in card["comparisons"] if c.endswith("가능")] == ["12:00~13:00"]
    assert sum("이동 34분" in c for c in card["comparisons"]) == 2
