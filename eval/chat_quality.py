"""오프라인 기본 실행: python -m eval.chat_quality --out runs/chat-quality.json"""

import argparse
import hashlib
import json
import math
import statistics
import time
from collections import Counter
from pathlib import Path
from typing import get_args

from eval.chat_probe import run_case
from eval.chat_routing import NOW, _states
from eval.chat_score import score
from reroute.agent.chat import Kind

DATA = Path(__file__).with_name("chat_quality_cases.json")
HOLDOUT = tuple(Path(__file__).with_name(name) for name in ("chat_holdout_read.json", "chat_holdout_action.json"))


def load_cases(holdout=False):
    paths = HOLDOUT if holdout else (DATA,)
    cases = [case for path in paths for case in json.loads(path.read_text(encoding="utf-8"))]
    if len(cases) != 100 or any(len({c[k].strip() for c in cases}) != 100 for k in ("id", "text")):
        raise ValueError("서로 다른 문장과 ID 100개가 필요합니다")
    for case in cases:
        if (case["kind"] not in get_args(Kind) or not case["text"].strip() or not case["expected"].strip()
                or not isinstance(case["fields"], dict) or not isinstance(case["contains"], list)
                or not isinstance(case["citation"], bool)
                or any(case[k] is not None and not isinstance(case[k], str) for k in ("card", "action"))):
            raise ValueError(case["id"])
    return cases


def summary(rows):
    times = sorted(r["ms"] for r in rows)
    return {"n": len(rows), "passed": sum(not r["errors"] for r in rows),
            "intent_correct": sum(r["actual"] == r["kind"] for r in rows),
            "median_ms": round(statistics.median(times), 2), "p95_ms": times[math.ceil(.95 * len(times)) - 1]}


def totals(rows, prices):
    result = {}
    for prefix, keys in [("upper", ("input_tokens", "output_tokens")),
                         ("local", ("local_input_tokens", "local_output_tokens"))]:
        calls = prefix + "_calls"
        result[calls] = sum(r[calls] for r in rows) if all(r.get(calls) is not None for r in rows) else None
        for key in keys:
            result[key] = (sum(r.get(key) or 0 for r in rows)
                           if all(r.get(calls) == 0 or r.get(key) is not None for r in rows) else None)
    tokens = result["input_tokens"], result["output_tokens"]
    result["estimated_upper_usd"] = (0 if result["upper_calls"] == 0 else
                                      sum(t * p for t, p in zip(tokens, prices)) / 1e6
                                      if prices and None not in tokens else None)
    return result


def _digest(cases):
    return hashlib.sha256(json.dumps(cases, sort_keys=True).encode()).hexdigest()


def evaluate(cases, mode="rules", prices=None):
    if not cases:
        raise ValueError("평가 문장이 없습니다")
    original = _states()["taxi"]
    rows = []
    for case in cases:
        state = original.model_copy(deep=True)
        start = time.perf_counter()
        try:
            out, metrics = run_case(case["text"], state, NOW, mode)
        except Exception as exc:  # noqa: BLE001 - isolate individual provider failures
            # 공급자 예외 본문에는 요청 정보가 포함될 수 있다.
            out, metrics, errors = {}, {}, ["runtime:" + type(exc).__name__]
            if state != original:
                errors.append("mutation")
        else:
            errors = score(case, out, mutated=state != original)
            command = (out.get("card") or {}).get("action") or {}
            if command.get("type") in {"user_approved", "user_rejected"}:
                proposal = original.proposals[0]
                alternate = case["fields"].get("alternative_id")
                expected_swap = alternate if alternate and alternate != proposal.alternative_id else None
                if "target" not in errors and (command.get("proposal_ref") != proposal.proposal_id
                                               or command.get("chosen_instead") != expected_swap):
                    errors.append("target")
        ms = round((time.perf_counter() - start) * 1000, 2)
        rows.append({"id": case["id"], "kind": case["kind"], "actual": out.get("intent", {}).get("kind"),
                     "route": out.get("by", "error"), "rag": bool(out.get("citations")),
                     "text": case["text"], "expected": case["expected"], "reply": out.get("reply", ""),
                     "intent": out.get("intent"), "card": (out.get("card") or {}).get("action"),
                     "action": out.get("action"), "errors": errors, "ms": ms, **metrics})
    groups = {k: summary([r for r in rows if r["route"] == k]) for k in sorted({r["route"] for r in rows})}
    cited = [r for r in rows if r["rag"]]
    required = [r for c, r in zip(cases, rows) if c["citation"]]
    return {"dataset": _digest(cases),
            "mode": mode, "overall": summary(rows), "routes": groups,
            "rag": {"required": len(required), "returned_when_required": sum(r["rag"] for r in required),
                    "with_citations": summary(cited) if cited else None},
            "usage": totals(rows, prices), "prices_per_million": prices,
            "errors": dict(Counter(e for r in rows for e in r["errors"])), "rows": rows}


def compare(old, new):
    if old["dataset"] != new["dataset"] or old["mode"] != new["mode"]:
        raise ValueError("평가 문장과 실행 모드가 같은 결과만 비교합니다")
    def failures(report):
        return {r["id"] for r in report["rows"] if r["errors"]}
    return {"fixed": sorted(failures(old) - failures(new)), "regressed": sorted(failures(new) - failures(old))}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=["rules", "local", "upper", "auto"], default="rules")
    parser.add_argument("--allow-paid", action="store_true")
    parser.add_argument("--holdout", action="store_true", help="별도 한국어 검증 질문 100개 사용")
    parser.add_argument("--limit", type=int, choices=range(1, 101), default=100, metavar="1..100")
    parser.add_argument("--prices", type=float, nargs=2, metavar=("INPUT_USD", "OUTPUT_USD"))
    parser.add_argument("--out", type=Path)
    parser.add_argument("--baseline", type=Path)
    args = parser.parse_args()
    if args.mode in ("upper", "auto") and not args.allow_paid:
        parser.error("상위 모델을 사용하는 경우 --allow-paid가 필요합니다")
    if args.prices and any(not math.isfinite(p) or p < 0 for p in args.prices):
        parser.error("토큰 백만 개당 달러 단가를 입력하세요")
    if args.mode != "rules":
        from dotenv import load_dotenv
        load_dotenv()
    old = json.loads(args.baseline.read_text(encoding="utf-8")) if args.baseline else None
    cases = load_cases(holdout=args.holdout)[:args.limit]
    if old and (old["mode"] != args.mode or old["dataset"] != _digest(cases)):
        parser.error("비교할 결과와 실행 모드 및 문장이 다릅니다")
    report = evaluate(cases, args.mode, args.prices)
    if old:
        report["comparison"] = compare(old, report)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({k: v for k, v in report.items() if k != "rows"}, ensure_ascii=False, indent=2))
    if "error" in report["routes"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
