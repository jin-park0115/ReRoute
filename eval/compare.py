"""일반 LLM과 ReRoute의 실행 기록을 같은 기준으로 비교한다."""

import argparse
import sys
from pathlib import Path

from eval.grade import load_results, summarize


def table_row(*cells):
    return "| " + " | ".join(str(c).replace("|", r"\|").replace("\n", " ") for c in cells) + " |"


def count_detail(counts):
    detail = ", ".join(f"{reason} {n}건" for reason, n in counts.items())
    return f"{sum(counts.values())}건" + (f" ({detail})" if counts else "")


def metric_cells(group):
    metrics = group["metrics"]
    selected = [r for r in group["rows"] if r["run_id"] and "excluded_reason" not in r]
    yield f"실행 {len(selected)}건 · 건너뜀 {count_detail(group['skipped'])} · 집계 제외 {count_detail(group['excluded'])}"
    for key in ("accuracy", "false_alarm_rate", "at_risk_match", "weather"):
        rate = metrics[key]
        yield f"{rate['numerator']}/{rate['denominator']}" + ("" if rate["denominator"] else " (미측정)")
    yield metrics["duplicate"]
    yield f"{metrics['unsupported_claims']} (전체 인용 {metrics['claims']})"
    yield sum(len(r["missing_required_citations"]) for r in selected)


def scenario_cells(rows):
    for row in rows:
        if row["run_id"] is None:
            return f"건너뜀 ({row['skip_reason']})", "—"
        if "excluded_reason" not in row:
            return {True: "✅", False: "❌", None: "⏸ 미완료"}[row["correct"]], row["run_id"]
    return "집계 제외", ", ".join(f"{r['run_id']} ({r['excluded_reason']})" for r in rows)


def compare(baseline_dir, reroute_dir):
    reports = [summarize(load_results(folder))["sets"] for folder in (baseline_dir, reroute_dir)]
    summary = ["## 지표 비교", "", table_row("지표", "일반 LLM", "ReRoute"), "|---|---|---|"]
    scenarios = ["## 시나리오별 결과", "",
                 table_row("시나리오 ID", "정답 결정 순서", "일반 LLM 통과", "ReRoute 통과",
                           "일반 LLM run_id", "ReRoute run_id"), "|---|---|---|---|---|---|"]
    labels = ("실행 건수", "판단 정확도", "오경고율", "위험 항목 일치", "날씨 결과 일치",
              "중복 경고 수", "근거 없는 주장 수", "필수 근거 누락")
    for group in ("dev", "eval"):
        left, right = (report[group] for report in reports)
        by_side = []
        for data in (left, right):
            by_id = {}
            for row in data["rows"]:
                by_id.setdefault(row["scenario_id"], []).append(row)
            by_side.append(by_id)
        baseline, reroute = by_side
        for label, a, b in zip(labels, metric_cells(left), metric_cells(right), strict=True):
            summary.append(table_row(f"{group} ({len(baseline)}건) · {label}", a, b))
        for sid, rows in baseline.items():
            a, run_a = scenario_cells(rows)
            b, run_b = scenario_cells(reroute[sid])
            scenarios.append(table_row(sid, " → ".join(rows[0]["expected_decisions"]), a, b, run_a, run_b))
    return "\n".join([*summary, "", *scenarios]) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baseline_dir", type=Path)
    parser.add_argument("reroute_dir", type=Path)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    output = compare(args.baseline_dir, args.reroute_dir)
    if args.out:
        args.out.write_text(output, encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8")
    print(output, end="")


if __name__ == "__main__":
    main()
