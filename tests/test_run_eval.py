"""평가 실행(#114): 호출 상한·실행 기록. 녹화 재생(cached)만 써서 유료 호출 0회."""

import json

import pytest
from langchain_core.language_models.fake_chat_models import FakeListChatModel

from eval import run_eval


def test_meter_counts_like_recorded_calls(tmp_path):
    meter = run_eval.CallMeter()
    (row,) = run_eval.run(["S1"], "cached", tmp_path, meter)
    assert row["status"] == "ok" and row["llm_calls"] == row["recorded_calls"] == meter.total > 0


@pytest.mark.parametrize("recorded", [False, True])
def test_recorded_replay_is_not_counted_as_measured(tmp_path, monkeypatch, recorded):
    """#268: 응답을 기록에서 꺼냈으면 AI 호출 수가 있어도 공급자 응답 0, 채점에서 실측 정확도에 안 들어간다.
    (테스트의 가짜 모델은 캐시를 거치지 않아 녹화 재생은 기록 조회를 흉내 낸다)"""
    from eval import grade
    from reroute.agent import cache

    if recorded:
        real = run_eval.runner.agent.run

        def replayed(event, state, mode):
            d = real(event, state, mode)
            cache.ORIGIN["cache"] += d.llm_calls
            return d

        monkeypatch.setattr(run_eval.runner.agent, "run", replayed)
    (row,) = run_eval.run(["S1"], "cached", tmp_path, run_eval.CallMeter())
    n = row["llm_calls"]
    assert n > 0 and row["model_origin"] == ({"cache": n, "provider": 0} if recorded else {"cache": 0, "provider": n})
    graded = next(r for r in grade.load_results(tmp_path) if r["scenario_id"] == "S1")
    assert graded["origin"] == ("cached" if recorded else "live")


def test_scenario_cap_stops_before_the_extra_call(tmp_path):
    meter = run_eval.CallMeter(scenario_cap=2)
    rows = run_eval.run(["S1", "S2"], "cached", tmp_path, meter)
    assert [(r["status"], r["llm_calls"]) for r in rows] == [("cap_exceeded", 2), ("cap_exceeded", 2)]
    assert "시나리오 상한 2회" in rows[0]["reason"] and meter.total == 4


def test_run_cap_skips_the_rest(tmp_path):
    meter = run_eval.CallMeter(run_cap=5)
    rows = run_eval.run(["S1", "S2", "S3"], "cached", tmp_path, meter)
    assert [r["status"] for r in rows] == ["ok", "cap_exceeded", "not_run"]
    assert meter.total == 5


def test_meter_only_counts_inside_run():
    meter = run_eval.CallMeter()
    token = run_eval._METER.set(meter)
    try:
        FakeListChatModel(responses=["a"]).invoke("hi")
    finally:
        run_eval._METER.reset(token)
    FakeListChatModel(responses=["b"]).invoke("hi")  # 밖에서는 세지 않는다
    assert meter.total == 1


def test_cost_needs_prices():
    tokens = {"m": run_eval.Counter(input=2_000_000, output=1_000_000)}
    assert run_eval.estimate_cost(tokens, {})["missing_prices"] == ["m"]
    priced = run_eval.estimate_cost(tokens, {"currency": "USD", "models": {"m": {"input_per_1m": 1, "output_per_1m": 4}}})
    assert priced == {"amount": 6.0, "currency": "USD", "missing_prices": []}


def test_main_writes_manifest_report_and_log(tmp_path, monkeypatch):
    out, log = tmp_path / "run-a", tmp_path / "eval-runs.md"
    assert run_eval.main(["--mode", "cached", "--out", str(out), "--only", "S1", "--log", str(log)]) == 0
    m = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    assert m["run_id"] == "run-a" and len(m["commit"]) == 40 and m["mode"] == "cached"
    assert m["llm_calls"] > 0 and m["cap_exceeded"] == [] and m["caps"] == {"scenario": 30, "run": 150}
    assert "## 자동 채점" in (out / "report.md").read_text(encoding="utf-8")
    rows = [l for l in log.read_text(encoding="utf-8").splitlines() if l.startswith("| run-a ")]
    assert len(rows) == 1 and "| cached |" in rows[0]


@pytest.mark.parametrize("args", [["--run-cap", "200"], ["--scenario-cap", "31"]])
def test_caps_can_only_go_down(tmp_path, args):
    with pytest.raises(SystemExit):
        run_eval.main(["--mode", "cached", "--out", str(tmp_path / "x"), *args])


def test_out_folder_must_be_new(tmp_path):
    (tmp_path / "old.jsonl").write_text("", encoding="utf-8")
    with pytest.raises(SystemExit):
        run_eval.main(["--mode", "cached", "--out", str(tmp_path)])
