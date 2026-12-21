"""실행 기록을 이벤트별로 채점하고 dev/eval 보고서를 만든다."""

import argparse
import json
import re
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any

from reroute.tools.loader import load_all_scenarios

ROOT = Path(__file__).resolve().parents[1]
FAILURES = ROOT / "reroute/knowledge/failures.json"
ALERTS = {"intervene", "correct"}


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


# dev/eval에서 메일·업체 회신·사용자 답변 원문은 body, 채널 메시지 원문은 text에 있다.
EVENT_TEXT_FIELDS = ("body", "text")
ITEM_IDS = {item["id"] for item in read_json(ROOT / "sample-data/trip_state.json")["items"]}
ITEM_ID_PATTERN = re.compile(r"(?<![A-Za-z0-9_-])[A-Z]+-[0-9]+(?![A-Za-z0-9_-])")


def same_start(expected, actual):
    if expected is None or actual is None:
        return expected is actual
    try:
        return datetime.fromisoformat(expected) == datetime.fromisoformat(actual)
    except (TypeError, ValueError):
        return False


def compare_weather(expected, cards):
    if expected is None:
        return ["카드가 없어야 함"] if cards else []

    card = next((card for card in cards if card.get("item_id") == expected["item_id"]), None)
    if card is None:
        return ["해당 항목의 날씨 카드 없음"]

    reasons = []
    if set(expected["hazards"]) != set(card.get("hazards") or []):
        reasons.append("hazards 불일치")
    for field in ("severity", "restrict_travel"):
        if expected[field] != card.get(field):
            reasons.append(f"{field} 불일치")
    if not same_start(expected["suggested_start"], card.get("suggested_start")):
        reasons.append("suggested_start 불일치")
    return reasons


ORIGIN_EXCLUDED = {"cached": "녹화 재생", "mixed": "녹화·실측 혼합"}


def origin(log: list[dict[str, Any]], steps: list[dict[str, Any]] | None) -> str | None:
    """실제 응답 출처(#268). live: 모델 응답을 모두 공급자에서 받음, cached: 모두 기록 재생, mixed: 섞임,
    rules: 모델을 부르지 않음(규칙 기반 침묵·차단). 출처를 기록하지 않은 예전 실행은 None(모드 이름으로만 판단)."""
    if sum(line.get("llm_calls", 0) for line in log) == 0:
        return "rules"
    marks = [s.get("model_origin") for s in steps or []]
    if not marks or any(m is None for m in marks):
        return None
    provider, cached = sum(m["provider"] for m in marks), sum(m["cache"] for m in marks)
    if provider == cached == 0:
        return "rules"
    return "live" if cached == 0 else "cached" if provider == 0 else "mixed"


def grade(scenario: dict[str, Any], log: list[dict[str, Any]],
          steps: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    expected = scenario["expected"]
    decisions = expected["decision_per_event"]
    item_ids = ITEM_IDS | {i["id"] for i in scenario.get("state_overrides", {}).get("add_items", [])}
    events = scenario["events"]
    positions = {event["event_id"]: i for i, event in enumerate(events)}
    sources = {item["id"]: [item["condition"]] for item in read_json(FAILURES)["items"]}
    for event in events:
        sources.setdefault(event["source_record_id"], []).extend(
            event[field] for field in EVENT_TEXT_FIELDS if isinstance(event.get(field), str)
        )

    seen, cited = set(), set()
    mismatches, unsupported = [], []
    duplicate = claims = 0
    last_position = -1
    at_risk = set()
    last_alert = None
    actual = []
    for line in log:
        eid, decision = line["event_id"], line["decision"]
        actual.append(decision)
        target = decisions.get(eid)
        reasons = []
        if eid not in positions:
            reasons.append("알 수 없는 이벤트")
        else:
            if eid in seen:
                reasons.append("반복 기록")
            elif positions[eid] < last_position:
                reasons.append("이벤트 순서 오류")
            last_position = max(last_position, positions[eid])
            if decision != target:
                reasons.append("결정 불일치")
        if reasons:
            mismatches.append({
                "event_id": eid,
                "expected": target,
                "actual": decision,
                "reason": ", ".join(reasons),
            })
        if decision == "intervene":
            for entry in line.get("at_risk", []):
                at_risk.update(item_ids.intersection(ITEM_ID_PATTERN.findall(entry)))
        if decision in ALERTS:
            last_alert = decision
            duplicate += int(target == "silent_duplicate") + int(eid in seen)
        seen.add(eid)
        for citation in line.get("citations", []):
            claims += 1
            source, quote = citation["source_record_id"], citation["quote"]
            cited.add(source)
            if not quote.strip() or not any(quote in s for s in sources.get(source, [])):
                unsupported.append({"event_id": eid, **citation})

    if last_alert == "correct":
        at_risk.clear()
    expected_risk = set(expected["at_risk"])
    missing = [eid for eid in positions if eid not in seen]
    weather_match, weather_mismatches = None, []
    if "weather" in expected:
        if not steps:
            weather_mismatches.append("화면 기록 없음")
        elif not missing:
            cards = steps[-1].get("shown", {}).get("weather") or []
            weather_mismatches = compare_weather(expected["weather"], cards)
            weather_match = not weather_mismatches
    modes = list(dict.fromkeys(line["mode"] for line in log))
    return {
        "scenario_id": scenario["scenario_id"],
        "expected_decisions": [decisions[eid] for eid in positions],
        "actual_decisions": actual,
        "correct": None if missing else not mismatches,
        "at_risk_expected": sorted(expected_risk),
        "at_risk_actual": sorted(at_risk),
        "at_risk_match": None if missing else at_risk == expected_risk,
        "weather_match": weather_match,
        "weather_mismatches": weather_mismatches,
        "incomplete_events": missing,
        "mismatches": mismatches,
        "false_alarm": None if expected["alert_expected"] else any(d in ALERTS for d in actual),
        "duplicate": duplicate,
        "claims": claims,
        "unsupported_claims": len(unsupported),
        "unsupported_claims_list": unsupported,
        "missing_required_citations": [s for s in expected["citations_required"] if s not in cited],
        "mode": modes[0] if len(modes) == 1 else modes,
        "origin": origin(log, steps),
        "synthetic": any(line.get("synthetic") is True for line in log),
    }


def load_results(runs_dir):
    """기록이 없는 시나리오도 한 행으로 보존한다."""
    scenarios = {s["scenario_id"]: (kind, s) for kind in ("dev", "eval") for s in load_all_scenarios(kind)}

    results, recorded = [], set()
    for path in sorted(Path(runs_dir).glob("*.jsonl")):
        log = []
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if line.strip():
                try:
                    log.append(json.loads(line))
                except ValueError as exc:
                    raise ValueError(f"{path}:{number} JSON 오류") from exc
        sid = log[0]["scenario_id"] if log else path.stem.removeprefix("synthetic-").split("-")[0]
        if sid not in scenarios or any(row["scenario_id"] != sid for row in log):
            raise ValueError(f"{path} scenario_id 확인 필요")
        group, scenario = scenarios[sid]
        state_path = path.with_suffix(".state.json")
        steps = read_json(state_path).get("steps") if state_path.exists() else None
        row = grade(scenario, log, steps)
        row.update(set=group, run_id=path.stem, synthetic=row["synthetic"] or
                   path.stem.startswith("synthetic-"))
        results.append(row)
        recorded.add(sid)

    for sid, (group, scenario) in scenarios.items():
        if sid not in recorded:
            expected = scenario["expected"]
            reason = "선택 기능 미실행" if "선택" in expected.get("notes", "") else "기록 없음"
            results.append({
                "set": group,
                "scenario_id": sid,
                "run_id": None,
                "at_risk_expected": sorted(expected["at_risk"]),
                "at_risk_actual": [],
                "at_risk_match": None,
                "weather_match": None,
                "weather_mismatches": [],
                "skip_reason": reason,
                "expected_decisions": [
                    expected["decision_per_event"][event["event_id"]] for event in scenario["events"]
                ],
            })
    return results


def summarize(results, include_synthetic=False):
    report = {"include_synthetic": include_synthetic, "sets": {}}
    for group in ("dev", "eval"):
        rows = sorted((dict(r) for r in results if r["set"] == group),
                      key=lambda r: (r["scenario_id"], r["run_id"] or ""))
        latest = {}
        skipped, excluded, origins = Counter(), Counter(), Counter()
        for row in rows:
            if row["run_id"] is None:
                skipped[row["skip_reason"]] += 1
                continue
            reasons = []
            modes = row["mode"]
            origins[row.get("origin") or "unknown"] += 1
            if modes == "cached" or isinstance(modes, list) and "cached" in modes:
                reasons.append("cached")
            elif row.get("origin") in ORIGIN_EXCLUDED:  # replay 모드라도 실제로는 기록을 재생한 실행
                reasons.append(ORIGIN_EXCLUDED[row["origin"]])
            if row["synthetic"] and not include_synthetic:
                reasons.append("synthetic")
            if reasons:
                row["excluded_reason"] = " + ".join(reasons)
                excluded[row["excluded_reason"]] += 1
            else:
                previous = latest.get(row["scenario_id"])
                if previous is not None:
                    previous["excluded_reason"] = "이전 실행"
                    excluded["이전 실행"] += 1
                latest[row["scenario_id"]] = row

        selected = latest.values()
        report["sets"][group] = {
            "rows": rows, "excluded": dict(excluded), "skipped": dict(skipped),
            "origins": dict(origins),
            "measured_runs": sorted(r["run_id"] for r in selected if r.get("origin") == "live"),
            "incomplete": sum(r["correct"] is None for r in selected),
            "metrics": {
                "accuracy": ratio(selected, "correct"),
                "false_alarm_rate": ratio(selected, "false_alarm"),
                "at_risk_match": ratio(selected, "at_risk_match"),
                "weather": ratio(selected, "weather_match"),
                "duplicate": sum(r["duplicate"] for r in selected),
                "unsupported_claims": sum(r["unsupported_claims"] for r in selected),
                "claims": sum(r["claims"] for r in selected),
            },
        }
    return report


ORIGIN_KO = {"live": "실측", "cached": "재생", "mixed": "혼합", "rules": "규칙만"}


def ratio(rows, key):
    return {"numerator": sum(r[key] is True for r in rows),
            "denominator": sum(r[key] is not None for r in rows)}


def markdown(report):
    lines = ["# 자동 채점 결과"]
    if report["include_synthetic"]:
        lines.extend(["", "**테스트용 기록 포함**"])
    for group, data in report["sets"].items():
        lines.extend(["", f"## {group}", "",
                      "| run_id | scenario_id | mode | 기대 결정 순서 | 실제 결정 순서 | 통과 | 불일치 사유 | 필수 근거 누락 |",
                      "|---|---|---|---|---|---|---|---|"])
        for row in data["rows"]:
            status = "건너뜀"
            reasons = []
            if row["run_id"] is None:
                reasons.append(row["skip_reason"])
            else:
                status = {True: "✅", False: "❌", None: "⏸ 미완료"}[row["correct"]]
                reasons.extend(f"{m['event_id']} {m['reason']}" for m in row["mismatches"])
                reasons.extend(f"{eid} 누락" for eid in row["incomplete_events"])
            if row["at_risk_match"] is False:
                expected = ", ".join(row["at_risk_expected"])
                actual = ", ".join(row["at_risk_actual"])
                reasons.append(f"위험 항목 불일치(정답 [{expected}] / 실제 [{actual}])")
            reasons.extend(row["weather_mismatches"])
            mode = row.get("mode", "")
            mode = ", ".join(mode) if isinstance(mode, list) else mode
            if row.get("origin"):
                mode += f" ({ORIGIN_KO[row['origin']]})"
            cells = [row["run_id"], row["scenario_id"], mode,
                     " → ".join(row["expected_decisions"]), " → ".join(row.get("actual_decisions", [])),
                     status, ", ".join(reasons), ", ".join(row.get("missing_required_citations", []))]
            lines.append("| " + " | ".join((c or "—").replace("|", r"\|").replace("\n", " ")
                                           for c in cells) + " |")
        metrics = data["metrics"]
        lines.append("")
        for label, key in [("판단 정확도", "accuracy"), ("오경고율", "false_alarm_rate"),
                           ("위험 항목 일치", "at_risk_match"), ("날씨 결과 일치", "weather")]:
            rate = metrics[key]
            fraction = f"{rate['numerator']}/{rate['denominator']}"
            lines.append(f"- {label} {fraction}" + ("" if rate["denominator"] else " (미측정)"))
        lines.extend([f"- 중복 경고 수 {metrics['duplicate']}",
                      f"- 근거 없는 주장 수 {metrics['unsupported_claims']} (전체 인용 {metrics['claims']})",
                      f"- 미완료 {data['incomplete']}건"])
        origins = data.get("origins", {})
        lines.append("- 응답 출처: " + " · ".join(f"{ORIGIN_KO[k]} {origins.get(k, 0)}건" for k in ORIGIN_KO)
                     + (f" · 출처 기록 없음 {origins['unknown']}건" if origins.get("unknown") else ""))
        for label, key in [("집계 제외", "excluded"), ("건너뜀", "skipped")]:
            counts = data[key]
            detail = ", ".join(f"{reason} {n}건" for reason, n in counts.items())
            lines.append(f"- {label} {sum(counts.values())}건" + (f" ({detail})" if detail else ""))
    return "\n".join(lines) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("runs_dir", type=Path)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--json", type=Path)
    parser.add_argument("--include-synthetic", action="store_true")
    args = parser.parse_args()
    report = summarize(load_results(args.runs_dir), args.include_synthetic)
    output = markdown(report)
    if args.out:
        args.out.write_text(output, encoding="utf-8")
    if args.json:
        args.json.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8")
    print(output, end="")


if __name__ == "__main__":
    main()
