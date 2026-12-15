import json
import subprocess
import sys

from eval.grade import ROOT


def test_compare_cli(tmp_path):
    baseline, reroute = (tmp_path / name for name in ("baseline", "reroute"))
    event = {"scenario_id": "E08", "event_id": "EVT-E08-1", "mode": "replay",
             "decision": "silent_no_impact", "citations": []}
    for folder, runs in (
        (baseline, [("E08-a", event), ("E08-b", dict(event, decision="intervene"))]),
        (reroute, [("E08-c", event), ("E08-d", dict(event, mode="cached", decision="intervene"))]),
    ):
        folder.mkdir()
        for run_id, line in runs:
            (folder / f"{run_id}.jsonl").write_text(json.dumps(line) + "\n", encoding="utf-8")
    output = tmp_path / "compare.md"
    result = subprocess.run([sys.executable, "-m", "eval.compare", str(baseline), str(reroute),
                             "--out", str(output)], cwd=ROOT, check=True, capture_output=True, encoding="utf-8")
    report = output.read_text(encoding="utf-8")
    assert result.stdout == report
    assert "| eval (17건) · 판단 정확도 | 0/1 | 1/1 |" in report
    assert "| eval (17건) · 위험 항목 일치 | 1/1 | 1/1 |" in report
    assert "| eval (17건) · 오경고율 | 1/1 | 0/1 |" in report
    assert "| dev (7건) · 판단 정확도 | 0/0 (미측정) | 0/0 (미측정) |" in report
    assert "집계 제외 1건 (이전 실행 1건)" in report and "집계 제외 1건 (cached 1건)" in report
    assert "| E08 | silent_no_impact | ❌ | ✅ | E08-b | E08-c |" in report
    assert "| 건너뜀 (선택 기능 미실행) | 건너뜀 (선택 기능 미실행) | — | — |" in report
