"""#21 실행기 완료 기준. 가짜 모델만 씀(conftest)."""

import json

import pytest

import reroute.__main__ as cli
from reroute.agent import agent, tools_read
from reroute.pipeline import runner
from reroute.tools.loader import load_scenario


@pytest.fixture(autouse=True)
def runs(tmp_path, monkeypatch):
    monkeypatch.setattr(runner, "RUNS", tmp_path)
    monkeypatch.setattr(cli, "load_dotenv", lambda: None)  # 로컬 .env의 키가 테스트에 섞이지 않게
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("REROUTE_MODE", raising=False)
    return tmp_path


def test_cli_single_scenario_without_key_runs_cached(runs, capsys):
    assert cli.main(["replay", "S1"]) == 0
    out = capsys.readouterr().out
    assert "모드: cached" in out and "S1\t성공" in out
    (log,) = runs.glob("S1-*.jsonl")
    assert {json.loads(line)["mode"] for line in log.read_text(encoding="utf-8").splitlines()} == {"cached"}


def test_all_runs_dev_set_and_skips_optional(runs):
    results = {r["scenario_id"]: r for r in runner.run_many(runner.dev_scenarios(), "cached")}
    assert list(results) == ["S1", "S2", "S3", "S4", "S5", "S6", "S7"]
    assert results["S7"]["status"] == "skipped"
    assert all(r["status"] == "ok" for sid, r in results.items() if sid != "S7")
    assert len(list(runs.glob("*.jsonl"))) == 6  # 건너뛴 S7은 기록 없음 → 채점기가 '선택 기능 미실행'으로 처리


def test_one_failure_does_not_stop_others(monkeypatch):
    real = agent.run

    def broken(event, state, mode="replay", model=None):
        if event.event_id.startswith("EVT-3"):
            raise RuntimeError("일부러 실패")
        return real(event, state, mode, model)

    monkeypatch.setattr(agent, "run", broken)
    results = {r["scenario_id"]: r for r in runner.run_many(["S2", "S3", "S5"], "cached")}
    assert results["S3"] == {"scenario_id": "S3", "status": "failed", "reason": "RuntimeError: 일부러 실패"}
    assert results["S2"]["status"] == results["S5"]["status"] == "ok"


def test_s1_timeline_records_proposal_then_approval(runs):
    runner.run_many(["S1"], "cached")
    (state_file,) = runs.glob("S1-*.state.json")
    timeline = json.loads(state_file.read_text(encoding="utf-8"))
    assert [t["after_event"] for t in timeline] == ["EVT-101", "EVT-102", "EVT-103"]
    assert timeline[0]["proposals"][0]["status"] == "pending_approval"
    assert timeline[1]["proposals"][0]["status"] == "approved"
    assert timeline[0]["notified"][0] == {"event_id": "EVT-101", "revision": 2}


def test_scenarios_start_from_fresh_state():
    first, second = runner.replay("S2", "cached"), runner.replay("S2", "cached")
    assert [l["decision"] for l in first["log"]] == [l["decision"] for l in second["log"]]
    runner.replay("S1", "cached")
    assert set(tools_read._RECORDS) <= {e.source_record_id for e in load_scenario("S1")}


@pytest.mark.parametrize(("argv", "code"), [(["replay", "S1", "--mode", "live"], 2)])
def test_live_stops_before_running(argv, code, runs):
    assert cli.main(argv) == code
    assert not list(runs.glob("*.jsonl"))


def test_needs_exactly_one_target():
    with pytest.raises(SystemExit):
        cli.main(["replay"])
    with pytest.raises(SystemExit):
        cli.main(["replay", "S1", "--all"])
