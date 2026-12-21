import json
import os
import subprocess
import sys

import pytest

from eval.grade import FAILURES, ROOT, grade, load_results, markdown, summarize
from reroute.tools.loader import load_all_scenarios


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.fixture
def write_run(tmp_path):
    scenarios = {s["scenario_id"]: s for kind in ("dev", "eval") for s in load_all_scenarios(kind)}

    def write(sid, run_id=None, edit=None):
        scenario = scenarios[sid]
        lines = []
        for event in scenario["events"]:
            eid = event["event_id"]
            lines.append({
                "scenario_id": sid,
                "event_id": eid,
                "mode": "replay",
                "decision": scenario["expected"]["decision_per_event"][eid],
                "reason": "",
                "at_risk": [],
                "proposal_status": None,
                "tool_calls": [],
                "llm_calls": 0,
                "citations": [],
                "ts": "2026-12-17T10:15:00Z",
            })
        if sid == "S1":
            lines[0]["citations"] = [{"source_record_id": "msg-ke1207-a1", "quote": "제주 도착 예정 시각"}]
        if edit:
            edit(lines)
        path = tmp_path / f"{run_id or sid}.jsonl"
        path.write_text("".join(json.dumps(line) + "\n" for line in lines), encoding="utf-8")
    return write


def test_citations(tmp_path, write_run):
    write_run("S1")
    row = load_results(tmp_path)[0]
    assert row["correct"] is True
    assert (row["claims"], row["unsupported_claims"], row["missing_required_citations"]) == (1, 0, [])

    failure = next(item for item in read(FAILURES)["items"] if item["id"] == "FK-RENTAL-CLOSE")
    wrong = {"source_record_id": "msg-ke1207-a1", "quote": "원문에 없는 문장"}
    write_run("S1", edit=lambda lines: lines[0]["citations"].extend([
        wrong, {"source_record_id": failure["id"], "quote": failure["condition"]}]))
    row = load_results(tmp_path)[0]
    assert (row["claims"], row["unsupported_claims"]) == (3, 1)
    assert row["unsupported_claims_list"] == [dict(event_id="EVT-101", **wrong)]


def test_only_event_text_supports_citations(tmp_path, write_run):
    timestamp = {"source_record_id": "msg-ke1207-a1", "quote": "2027-05-24T20:30:00+09:00"}
    write_run("S1", edit=lambda lines: lines[0]["citations"].append(timestamp))
    row = load_results(tmp_path)[0]
    assert row["claims"] == 2  # 같은 메일의 본문 인용은 인정한다.
    assert row["unsupported_claims_list"] == [dict(event_id="EVT-101", **timestamp)]


def test_risk_union_uses_trip_item_ids(tmp_path, write_run):
    def edit(lines):
        lines[0]["at_risk"] = ["CAR-1 렌터카 인수 — FLT-1의 도착 지연"]
        lines[1]["at_risk"] = ["HTL-1"]
        lines[2]["at_risk"] = ["APT-1과 CAR-1, 미등록 CAR-10"]

    write_run("E14", edit=edit)
    results = load_results(tmp_path)
    row = results[0]
    assert row["correct"] is True and row["at_risk_match"] is False
    assert row["at_risk_expected"] == ["APT-1", "CAR-1"]
    assert row["at_risk_actual"] == ["APT-1", "CAR-1", "FLT-1"]
    assert "위험 항목 불일치(정답 [APT-1, CAR-1] / 실제 [APT-1, CAR-1, FLT-1])" in markdown(summarize(results))


def test_last_alert_correction_clears_risk(tmp_path, write_run):
    def edit(lines):
        lines[0]["at_risk"] = ["CAR-1"]
        lines.append(dict(lines[-1], decision="silent_duplicate"))

    write_run("S4", edit=edit)
    row = load_results(tmp_path)[0]
    assert row["at_risk_actual"] == []
    assert row["at_risk_match"] is True


def test_middle_decision_and_duplicates(tmp_path, write_run):
    write_run("S2", edit=lambda lines: lines[1].update(decision="intervene"))
    row = load_results(tmp_path)[0]
    assert row["correct"] is False and row["duplicate"] == 1
    assert row["mismatches"] == [{
        "event_id": "EVT-202",
        "expected": "silent_duplicate",
        "actual": "intervene",
        "reason": "결정 불일치",
    }]
    assert row["missing_required_citations"] == ["msg-ke1207-a1"]

    def extra(lines):
        lines.extend([lines[0], dict(lines[0], event_id="unknown")])
    write_run("S2", edit=extra)
    row = load_results(tmp_path)[0]
    assert row["duplicate"] == 1
    assert [m["reason"] for m in row["mismatches"]] == ["반복 기록", "알 수 없는 이벤트"]


def test_event_order(tmp_path, write_run):
    write_run("S1", edit=lambda lines: lines.reverse())
    row = load_results(tmp_path)[0]
    assert row["correct"] is False
    assert "이벤트 순서 오류" in [m["reason"] for m in row["mismatches"]]


def test_latest_eligible_and_incomplete(tmp_path, write_run):
    write_run("S1", "S1-1")
    def summary():
        return summarize(load_results(tmp_path))["sets"]["dev"]
    baseline = summary()["metrics"]
    write_run("S1", "S1-3", lambda lines: lines[-1].update(mode="cached"))
    assert summary()["metrics"] == baseline
    write_run("S1", "S1-2", lambda lines: lines.pop(1))
    group = summary()
    row = next(r for r in group["rows"] if r["run_id"] == "S1-2")
    assert row["correct"] is None and row["incomplete_events"] == ["EVT-102"]
    assert group["excluded"] == {"cached": 1, "이전 실행": 1}
    assert row["at_risk_match"] is None
    assert group["metrics"]["at_risk_match"] == {"numerator": 0, "denominator": 0}
    assert group["incomplete"] == 1
    assert group["metrics"]["accuracy"] == {"numerator": 0, "denominator": 0}
    assert group["skipped"]["선택 기능 미실행"] >= 1


# #268: replay 모드라도 응답을 기록에서 꺼냈으면 실측이 아니다. 실제 응답 출처(model_origin)로 가른다
@pytest.mark.parametrize(("marks", "origin", "excluded"), [
    ([{"provider": 2, "cache": 0}, {"provider": 1, "cache": 0}], "live", None),
    ([{"provider": 0, "cache": 2}, {"provider": 0, "cache": 1}], "cached", "녹화 재생"),
    ([{"provider": 1, "cache": 0}, {"provider": 0, "cache": 1}], "mixed", "녹화·실측 혼합"),
    (None, None, None),  # 출처를 남기기 전의 기록: 모드 이름으로만 판단(예전과 같음)
])
def test_response_origin_separates_measured_runs(tmp_path, write_run, marks, origin, excluded):
    write_run("S1", "S1-1", lambda lines: lines[0].update(llm_calls=3))
    if marks is not None:
        steps = [{"after_event": eid, "model_origin": m} for eid, m in zip(["EVT-101", "EVT-102"], marks)]
        (tmp_path / "S1-1.state.json").write_text(json.dumps({"steps": steps}), encoding="utf-8")
    group = summarize(load_results(tmp_path))["sets"]["dev"]
    row = next(r for r in group["rows"] if r["run_id"] == "S1-1")
    assert row["origin"] == origin and row.get("excluded_reason") == excluded
    assert group["measured_runs"] == (["S1-1"] if origin == "live" else [])
    assert group["metrics"]["accuracy"]["denominator"] == (0 if excluded else 1)
    assert "응답 출처: 실측" in markdown(summarize(load_results(tmp_path)))


def test_rules_only_run_counts_as_measured_without_model(tmp_path, write_run):
    write_run("S1", "S1-1")  # 모델을 부르지 않은 실행(규칙 침묵·차단): 재생·실측과 무관하게 채점
    row = next(r for r in summarize(load_results(tmp_path))["sets"]["dev"]["rows"] if r["run_id"] == "S1-1")
    assert row["origin"] == "rules" and "excluded_reason" not in row


def test_runner_records_where_each_answer_came_from(monkeypatch, tmp_path):
    from reroute.agent import cache
    from reroute.pipeline import runner

    monkeypatch.setitem(cache.ORIGIN, "cache", 0)
    seen = iter([("provider", 2), ("cache", 1)])

    def fake(event, state, mode):
        kind, n = next(seen, ("cache", 0))
        cache.ORIGIN["cache"] += n if kind == "cache" else 0
        from reroute.types import Decision
        return Decision(decision="silent_no_impact", reason="", llm_calls=n)

    monkeypatch.setattr(runner.agent, "run", fake)
    monkeypatch.setattr(runner, "gate_in", lambda e, s: {"pass": True})
    out = runner.replay("S1", "replay", tmp_path)
    steps = read(out["path"].with_suffix(".state.json"))["steps"]
    assert [s["model_origin"] for s in steps[:2]] == [{"cache": 0, "provider": 2}, {"cache": 1, "provider": 0}]


@pytest.mark.parametrize("prefix", [True, False])
def test_synthetic_and_silent(tmp_path, write_run, prefix):
    write_run("E08", "E08-1")
    def alert(lines):
        lines[0]["decision"] = "intervene"
        if not prefix:
            lines[-1]["synthetic"] = True
    write_run("E08", "synthetic-E08-2" if prefix else "E08-2", alert)
    results = load_results(tmp_path)
    actual = summarize(results)["sets"]["eval"]
    assert actual["metrics"]["accuracy"] == {"numerator": 1, "denominator": 1}
    assert actual["excluded"] == {"synthetic": 1}
    assert actual["metrics"]["false_alarm_rate"] == {"numerator": 0, "denominator": 1}
    included = summarize(results, include_synthetic=True)["sets"]["eval"]
    assert included["metrics"]["false_alarm_rate"] == {"numerator": 1, "denominator": 1}
    assert next(r for r in included["rows"] if r.get("synthetic"))["false_alarm"] is True


def test_cli(tmp_path, write_run):
    write_run("S1", "synthetic-S1")
    write_run("E08", "synthetic-E08", lambda lines: lines[0].update(decision="intervene"))
    report, output = tmp_path / "result.json", tmp_path / "report.md"
    cmd = [sys.executable, "-B", "-m", "eval.grade"]
    options = {
        "cwd": tmp_path,
        "capture_output": True,
        "encoding": "utf-8",
        "env": {**os.environ, "PYTHONPATH": str(ROOT)},
    }
    result = subprocess.run([*cmd, ".", "--include-synthetic", "--out", str(output),
                             "--json", str(report)], check=True, **options)
    assert result.stdout == output.read_text(encoding="utf-8") == markdown(read(report))
    assert "테스트용 기록 포함" in result.stdout
    dev, evaluation = result.stdout.split("## eval")
    for section in (dev, evaluation):
        assert "| run_id | scenario_id | mode |" in section
    assert "## dev" in dev and "synthetic-S1" in dev and "synthetic-E08" not in dev
    assert "synthetic-E08" in evaluation and "synthetic-S1" not in evaluation
    assert "오경고율 0/0 (미측정)" in dev
    assert "오경고율 1/1" in evaluation

    empty = tmp_path / "empty"
    for _ in range(2):
        assert "기록 없음" in subprocess.run([*cmd, str(empty)], check=True, **options).stdout
        empty.mkdir(exist_ok=True)


@pytest.fixture
def weather_run():
    scenario = {
        "scenario_id": "W1",
        "events": [{"event_id": "e1", "source_record_id": "forecast"}],
        "expected": {
            "decision_per_event": {"e1": "intervene"}, "alert_expected": True,
            "at_risk": [], "citations_required": [],
            "weather": {
                "item_id": "APT-1", "hazards": ["폭우", "비"], "severity": "caution",
                "restrict_travel": False, "suggested_start": "2027-05-25T12:00:00+09:00",
            },
        },
    }
    log = [{"scenario_id": "W1", "event_id": "e1", "mode": "replay", "decision": "intervene"}]
    return scenario, log


def test_weather_unspecified(weather_run):
    scenario, log = weather_run
    card = scenario["expected"].pop("weather")
    row = grade(scenario, log, [{"shown": {"weather": [card]}}])
    assert row == grade(scenario, log)
    assert row["weather_match"] is None and row["weather_mismatches"] == []
    assert row["correct"] is True and row["actual_decisions"] == ["intervene"]


@pytest.mark.parametrize("utc", ["2027-05-25T03:00:00Z", "2027-05-25T03:00:00+00:00", None])
def test_weather_card_match(weather_run, utc):
    scenario, log = weather_run
    expected = scenario["expected"]["weather"]
    if utc is None:
        expected["suggested_start"] = None
    card = dict(expected, hazards=["비", "폭우"], suggested_start=utc)
    steps = [{"shown": {}}, {"shown": {"weather": [dict(card, item_id="CAR-1"), card]}}]
    row = grade(scenario, log, steps)
    assert row["weather_match"] is True and row["weather_mismatches"] == []


@pytest.mark.parametrize(("field", "value", "reason"), [
    ("suggested_start", "2027-05-25T12:00:00Z", "suggested_start"),
    ("suggested_start", None, "suggested_start"),
    ("restrict_travel", True, "restrict_travel"),
    ("severity", "high", "severity"),
    ("hazards", ["비"], "hazards"),
    ("item_id", "CAR-1", "날씨 카드 없음"),
])
def test_weather_card_mismatch(weather_run, field, value, reason):
    scenario, log = weather_run
    expected = scenario["expected"]["weather"]
    card = {**expected, field: value}
    row = grade(scenario, log, [{"shown": {"weather": [expected]}}, {"shown": {"weather": [card]}}])
    assert row["weather_match"] is False and row["correct"] is True
    assert any(reason in message for message in row["weather_mismatches"])


@pytest.mark.parametrize("shown", [{}, {"weather": []}, {"weather": None}])
def test_weather_null(weather_run, shown):
    scenario, log = weather_run
    card = scenario["expected"]["weather"]
    scenario["expected"]["weather"] = None
    steps = [{"shown": {"weather": [card]}}]
    row = grade(scenario, log, steps)
    assert row["weather_match"] is False and "카드가 없어야 함" in row["weather_mismatches"]
    assert grade(scenario, log, [*steps, {"shown": shown}])["weather_match"] is True


def test_weather_unmeasured(weather_run):
    scenario, log = weather_run
    for steps in (None, []):
        assert grade(scenario, log, steps)["weather_match"] is None
    assert grade(scenario, [], [{"shown": {}}])["weather_match"] is None


def test_weather_report(weather_run, tmp_path, monkeypatch):
    scenario, log = weather_run
    scenarios = [dict(scenario, scenario_id=sid) for sid in ("W1", "W2", "W3", "W4")]
    monkeypatch.setattr("eval.grade.load_all_scenarios", lambda kind: scenarios if kind == "dev" else [])
    for sid in ("W1", "W2", "W3"):
        path = tmp_path / f"{sid}-run.jsonl"
        path.write_text(json.dumps(dict(log[0], scenario_id=sid)), encoding="utf-8")
        if sid != "W3":
            cards = [scenario["expected"]["weather"]] if sid == "W1" else []
            state = {"steps": [{"shown": {"weather": cards}}]}
            path.with_suffix(".state.json").write_text(json.dumps(state), encoding="utf-8")

    report = summarize(load_results(tmp_path))
    group = report["sets"]["dev"]
    assert group["metrics"]["weather"] == {"numerator": 1, "denominator": 2}
    assert group["metrics"]["accuracy"] == {"numerator": 3, "denominator": 3}
    rows = {row["scenario_id"]: row for row in group["rows"]}
    assert rows["W3"]["weather_match"] is None and "화면 기록 없음" in rows["W3"]["weather_mismatches"]
    assert rows["W4"]["weather_match"] is None
    output = markdown(report)
    assert "- 날씨 결과 일치 1/2" in output and "- 날씨 결과 일치 0/0 (미측정)" in output
    assert "날씨 카드 없음" in output and "화면 기록 없음" in output
