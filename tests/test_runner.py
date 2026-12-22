"""#21 실행기 완료 기준. 가짜 모델만 씀(conftest)."""

import json
from pathlib import Path

import pytest

import reroute.__main__ as cli
from reroute.agent import agent, tools_read
from reroute.pipeline import runner
from reroute.tools import loader
from reroute.tools.loader import load_scenario

ROOT = Path(__file__).resolve().parent.parent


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


def test_all_runs_dev_set(runs, tmp_path, monkeypatch):
    monkeypatch.setitem(loader.TRACKS, "dev", tmp_path / "no-tracks")  # 기존 S1~S7 녹화만 확인(트랙은 녹화 전일 수 있음)
    results = {r["scenario_id"]: r for r in runner.run_many(runner.dev_scenarios(), "cached")}
    assert list(results) == ["S1", "S2", "S3", "S4", "S5", "S6", "S7"]
    assert all(r["status"] == "ok" for r in results.values())  # S7은 #28 동행 채널 필터로 실행
    assert len(list(runs.glob("*.jsonl"))) == 7


def test_optional_scenarios_are_skipped(runs, monkeypatch):
    monkeypatch.setattr(runner, "OPTIONAL", {"S7": "선택 기능 미구현"})
    (result,) = runner.run_many(["S7"], "cached")
    assert result["status"] == "skipped" and not list(runs.glob("*.jsonl"))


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
    timeline = json.loads(state_file.read_text(encoding="utf-8"))["steps"]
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


@pytest.mark.parametrize("sid", ["S1", "E07", "E14", "E15", "E16"])
def test_vendor_followup_reaches_expected_final_state(sid):
    """승인 직후 업체 요청(waiting), 회신·마감은 #15 코드 규칙으로 → 정답의 최종 상태(#15·#21 연결)."""
    path = "eval/scenarios_eval.json" if sid.startswith("E") else "sample-data/events.json"
    expected = next(s for s in json.loads((ROOT / path).read_text(encoding="utf-8"))["scenarios"]
                    if s["scenario_id"] == sid)["expected"]
    out = runner.replay(sid, "cached")
    car = next(i for i in out["final_state"].items if i.id == "CAR-1")
    assert out["final_state"].proposals[0].status == expected["proposal_status_final"] == "approved"
    assert car.vendor_status == expected["vendor_status_final"]
    last = out["log"][-1]
    assert (last["decision"], last["llm_calls"]) == (expected["decision_per_event"][last["event_id"]], 0)
    if car.vendor_status in ("confirmed", "declined"):
        reply = load_scenario(sid)[-1]
        assert last["citations"] == [{"source_record_id": reply.source_record_id, "quote": reply.body}]
    else:
        assert last["citations"] == []


def test_s1_timeline_shows_waiting_then_confirmed(runs):
    runner.run_many(["S1"], "cached")
    (state_file,) = runs.glob("S1-*.state.json")
    car = [next(i for i in t["items"] if i["id"] == "CAR-1")
           for t in json.loads(state_file.read_text(encoding="utf-8"))["steps"]]
    assert [(c["status"], c.get("vendor_status")) for c in car] == [
        ("booked", None), ("at_risk", "waiting"), ("rescheduled", "confirmed")]


def test_direct_replay_writes_to_patched_runs(runs):
    # replay()를 직접 불러도 바뀐 RUNS를 따라야 함(전엔 정의 시점 경로라 실제 runs/에 가짜 기록이 쌓였음)
    assert runner.replay("S2", "cached")["path"].parent == runs


def test_state_file_carries_what_demo_screen_shows(runs):
    """#32: 화면이 다시 계산하지 않도록 시작 상태·원문·계산식·대안 통과/제외 이유·초안·바뀐 시각이 기록에 있다."""
    runner.run_many(["S1"], "cached")
    (state_file,) = runs.glob("S1-*.state.json")
    rec = json.loads(state_file.read_text(encoding="utf-8"))
    assert rec["budget"] == 50000
    assert next(i for i in rec["initial"]["items"] if i["id"] == "CAR-1")["pickup_at"] == "2027-05-24T19:00:00+09:00"
    first = rec["steps"][0]
    assert "20:30" in first["event"]["body"]
    assert first["shown"]["impact"]["calc_steps"]
    alts = {a["id"]: a for a in first["shown"]["alternatives"]}
    assert alts["ALT-TAXI"]["pass"] and not alts["ALT-BUS"]["pass"] and "환승" in alts["ALT-BUS"]["reason"]
    assert {d["kind"] for d in first["shown"]["drafts"]} >= {"schedule_diff", "vendor_request"}
    last_car = next(i for i in rec["steps"][-1]["items"] if i["id"] == "CAR-1")
    assert last_car["pickup_at"] != "2027-05-24T19:00:00+09:00"  # 업체 회신 뒤 바뀐 픽업 시각


def test_budget_override_needs_out_and_reaches_agent(runs, tmp_path, monkeypatch):
    with pytest.raises(SystemExit):  # 예산 바꾼 기록이 runs/에 섞이면 채점이 틀어짐
        cli.main(["replay", "S1", "--budget", "10000"])
    with pytest.raises(SystemExit):  # runs/를 직접 지정하는 우회도 막음
        cli.main(["replay", "S1", "--budget", "10000", "--out", str(runs)])
    seen = []
    real = agent.run
    monkeypatch.setattr(agent, "run", lambda e, s, m="replay", model=None: (
        seen.append(s.traveler["max_extra_cost"]), real(e, s, m, model))[1])
    out = runner.replay("S2", "cached", tmp_path / "demo", budget=10000)
    assert out["path"].parent == tmp_path / "demo" and set(seen) <= {10000}
    assert json.loads(out["path"].with_suffix(".state.json").read_text(encoding="utf-8"))["budget"] == 10000
    # 같은 초에 예산만 바꿔 다시 돌려도 앞 기록이 남는다
    runner.replay("S2", "cached", tmp_path / "demo", budget=50000)
    assert {p.name.split("-")[1] for p in (tmp_path / "demo").glob("*.jsonl")} == {"b10000", "b50000"}


def test_correction_step_keeps_impact(runs):
    runner.run_many(["S4"], "cached")
    (state_file,) = runs.glob("S4-*.state.json")
    step = next(s for s in json.loads(state_file.read_text(encoding="utf-8"))["steps"] if s["after_event"] == "EVT-402")
    assert step["shown"]["impact"]["calc_steps"]
    assert step["proposals"][0]["status"] == "withdrawn"


def test_answer_override_runs_the_other_branch_without_touching_the_scenario(runs, monkeypatch):
    # #272: S3 수하물 '있어요' 갈래. 첫 소식은 같고 사용자 답만 바뀐다(원래 시나리오 파일은 그대로)
    from scripts.export_demo import BAG_YES

    seen = []

    def fake_run(event, state, mode, model=None):
        seen.append((event.event_id, getattr(event, "value", None), event.body))
        return agent.Decision(decision="hold", reason="테스트")

    monkeypatch.setattr(agent, "run", fake_run)
    out = runner.replay("S3", "cached", runs, answers=BAG_YES)
    assert seen[-1] == ("EVT-302", True, "네, 위탁 수하물이 있어요.")
    assert out["path"].name.startswith("S3-alt-")
    seen.clear()
    runner.replay("S3", "cached", runs)
    assert seen[-1][:2] == ("EVT-302", False)  # 바꾼 답이 다음 실행에 남지 않는다


def test_answer_override_only_changes_user_answers_with_valid_values(runs):
    with pytest.raises(ValueError, match="사용자 답이 아닌"):
        runner.replay("S3", "cached", runs, answers={"EVT-301": {"body": "다른 소식"}})


@pytest.mark.parametrize("answers, message", [
    ({"EVT-typo": {"value": True, "body": "네"}}, "없는 이벤트: EVT-typo"),
    ({"EVT-302": {"value": "false", "body": "아니요"}}, "true/false만"),
    ({"EVT-302": {"value": True}}, "본문도 함께"),
    ({"EVT-302": {"event_id": "X", "value": True, "body": "네"}}, "value·body만"),
    ({"EVT-302": {"type": "flight_cancelled"}}, "value·body만"),
])
def test_answer_override_rejects_bad_keys_before_saving(runs, answers, message):
    # #286 리뷰: 잘못된 갈래가 대체 기록으로 저장되지 않게 실행 전에 멈춘다
    with pytest.raises(ValueError, match=message):
        runner.replay("S3", "cached", runs, answers=answers)
    assert not list(runs.glob("S3*"))
