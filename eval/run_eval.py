"""평가 실행(#114): 시나리오를 차례로 돌리며 AI 호출 상한을 지키고, 실행 기록과 결과표를 남긴다.

    python -m eval.run_eval --mode replay --out runs/eval-1218 --log docs/eval-runs.md   # 실제 모델(유료)
    python -m eval.run_eval --mode cached --out runs/eval-check                          # 녹화 재생(무료)

상한(12/15 결정): 시나리오 하나 30회, 전체 1회 150회. 상한에 닿으면 그 호출을 하기 전에 멈추고
"상한 초과"로 기록한다(상한을 넘는 호출은 0회). 호출 수는 실행 기록의 llm_calls와 같은 기준(모델 호출 시작 수)이다.
replay·live는 캐시를 읽지 않아 호출 수 = 실제 요청 수(#267). cached는 녹화 재생 단계 수라 유료 호출·비용은 0으로 따로 적는다.
실행 폴더에 manifest.json(실행 ID·커밋·모드·모델·호출 수·토큰·추정 비용)과 report.md(채점표)를 쓴다.
"""

import argparse
import json
import subprocess
import sys
from collections import Counter
from contextvars import ContextVar
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.tracers.context import register_configure_hook

from eval import grade
from reroute import config
from reroute.agent import cache
from reroute.agent import config as agent_config
from reroute.config import ModeError, resolve_mode
from reroute.pipeline import runner
from reroute.tools.loader import load_all_scenarios

ROOT = Path(__file__).resolve().parents[1]
PRICES = Path(__file__).with_name("prices.json")
SCENARIO_CAP = 30
RUN_CAP = 150


class CapExceeded(RuntimeError):
    """호출 상한에 닿음. 그 호출은 하지 않는다."""


class CallMeter(BaseCallbackHandler):
    """이 실행 안의 모든 모델 호출을 센다. 상한이면 호출 시작 전에 멈춘다(raise_error라 예외가 실행까지 올라간다)."""

    raise_error = True

    def __init__(self, scenario_cap: int = SCENARIO_CAP, run_cap: int = RUN_CAP):
        self.scenario_cap, self.run_cap = scenario_cap, run_cap
        self.total = self.scenario = self.ended = 0
        self.tokens: dict[str, Counter] = {}

    def start(self) -> None:
        self.scenario = 0

    def _count(self) -> None:
        if self.total >= self.run_cap:
            raise CapExceeded(f"전체 평가 상한 {self.run_cap}회")
        if self.scenario >= self.scenario_cap:
            raise CapExceeded(f"시나리오 상한 {self.scenario_cap}회")
        self.total += 1
        self.scenario += 1

    def on_chat_model_start(self, serialized, messages, **kwargs) -> None:
        self._count()

    def on_llm_start(self, serialized, prompts, **kwargs) -> None:
        self._count()

    def on_llm_end(self, response, **kwargs) -> None:
        """토큰 수(모델별). 녹화 재생이면 녹화 당시 값이라 비용은 상한 추정이다."""
        self.ended += 1  # 응답까지 온 호출. cached에서 녹화가 없어(CacheMiss) 멈춘 호출은 빠진다
        for gens in response.generations:
            for g in gens:
                message = getattr(g, "message", None)
                usage = getattr(message, "usage_metadata", None) or {}
                model = (getattr(message, "response_metadata", None) or {}).get("model_name") or "unknown"
                c = self.tokens.setdefault(model, Counter())
                c["input"] += usage.get("input_tokens", 0)
                c["output"] += usage.get("output_tokens", 0)


_METER: ContextVar[CallMeter | None] = ContextVar("reroute_eval_meter", default=None)
register_configure_hook(_METER, inheritable=True)  # 이 변수에 넣은 계량기는 모든 LangChain 실행의 콜백에 붙는다


def scenario_ids(sets: list[str], ids: list[str] | None) -> list[str]:
    found = [s["scenario_id"] for kind in sets for s in load_all_scenarios(kind)]
    if ids:
        missing = sorted(set(ids) - set(found))
        if missing:
            raise ValueError(f"없는 시나리오: {', '.join(missing)}")
        return [sid for sid in found if sid in ids]
    return found


def run(ids: list[str], mode: str, out: Path, meter: CallMeter | None = None) -> list[dict[str, Any]]:
    """시나리오마다 status: ok·failed·skipped·cap_exceeded·not_run(전체 상한에 닿아 시작하지 않음)."""
    meter = meter or CallMeter()
    rows = []
    token = _METER.set(meter)
    try:
        for sid in ids:
            if sid in runner.OPTIONAL:
                rows.append({"scenario_id": sid, "status": "skipped", "reason": runner.OPTIONAL[sid], "llm_calls": 0})
                continue
            if meter.total >= meter.run_cap:
                rows.append({"scenario_id": sid, "status": "not_run", "reason": f"전체 평가 상한 {meter.run_cap}회 도달",
                             "llm_calls": 0})
                continue
            meter.start()
            before, ended = dict(cache.ORIGIN), meter.ended
            try:
                res = runner.replay(sid, mode, out)
                row = {"status": "ok", "reason": "", "path": Path(res["path"]).name,
                       "recorded_calls": sum(l["llm_calls"] for l in res["log"])}
            except CapExceeded as exc:
                row = {"status": "cap_exceeded", "reason": str(exc)}
            except Exception as exc:  # noqa: BLE001 — 녹화 없음·데이터 오류는 사유로 남기고 다음 시나리오로(run_many와 같음)
                row = {"status": "failed", "reason": f"{type(exc).__name__}: {exc}"}
            # 실제 응답 출처(#268): 응답까지 온 호출만 나눈다. 녹화가 없어 멈춘 시도는 공급자 응답이 아니다(#287 재리뷰)
            origin = runner._origin(meter.ended - ended, cache.ORIGIN["cache"] - before["cache"])
            rows.append({"scenario_id": sid, **row, "llm_calls": meter.scenario, "model_origin": origin})
    finally:
        _METER.reset(token)
    return rows


def _git(*args: str) -> str:
    try:
        return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, check=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return ""


def estimate_cost(tokens: dict[str, Counter], prices: dict[str, Any]) -> dict[str, Any]:
    """prices.json: {"모델": {"input_per_1m": 숫자, "output_per_1m": 숫자}}, 통화는 currency. 없는 모델은 미입력."""
    total, missing = 0.0, []
    for model, c in tokens.items():
        p = prices.get("models", {}).get(model)
        if not p:
            missing.append(model)
            continue
        total += c["input"] / 1e6 * p["input_per_1m"] + c["output"] / 1e6 * p["output_per_1m"]
    return {"amount": round(total, 4) if not missing else None, "currency": prices.get("currency"),
            "missing_prices": sorted(missing)}


def manifest(rows, meter: CallMeter, mode: str, out: Path, started: datetime, prices: dict) -> dict[str, Any]:
    small, large = config.models()
    cached = mode == "cached"
    cost = ({"amount": 0.0, "currency": prices.get("currency"), "missing_prices": []} if cached
            else estimate_cost(meter.tokens, prices))
    if cached:  # cached는 .env와 상관없이 녹화한 모델로 재생한다(make_model과 같은 기준, #287 리뷰)
        small = large = agent_config.RECORDED_MODEL
    return {
        "run_id": out.name, "started_at": started.isoformat(), "finished_at": datetime.now(UTC).isoformat(),
        "commit": _git("rev-parse", "HEAD"), "dirty": bool(_git("status", "--porcelain", "--untracked-files=no")),
        "mode": mode, "models": {"small": small, "large": large},
        "caps": {"scenario": meter.scenario_cap, "run": meter.run_cap},
        "llm_calls": meter.total,  # 상한 기준(모델 호출 시작 수). 재생 실패한 시도도 들어간다
        "paid_llm_calls": 0 if cached else meter.total, "replayed_calls": meter.ended if cached else 0,
        "model_origin": {k: sum(r.get("model_origin", {}).get(k, 0) for r in rows) for k in ("provider", "cache")},
        "cap_exceeded": [r["scenario_id"] for r in rows if r["status"] == "cap_exceeded"],
        "tokens": {m: dict(c) for m, c in meter.tokens.items()},
        "cost_estimate": cost,
        "scenarios": rows,
    }


STATUS_KO = {"ok": "완료", "failed": "실패", "skipped": "건너뜀", "cap_exceeded": "상한 초과", "not_run": "실행 안 함"}


def _calls(m: dict[str, Any]) -> str:
    if m["mode"] == "cached":
        # 끝까지 재생된 단계만 센다. 녹화가 없어 멈춘 시도는 상한 집계(llm_calls)에만 남긴다(#287 리뷰)
        tried = f" (시도 {m['llm_calls']}회)" if m["llm_calls"] != m["replayed_calls"] else ""
        return f"유료 0회 · 녹화 재생 {m['replayed_calls']}단계{tried}"
    return f"{m['llm_calls']}회"


def report_md(m: dict[str, Any], report: dict[str, Any]) -> str:
    cost = m["cost_estimate"]
    lines = [f"# 평가 실행 {m['run_id']}", "",
             f"- 커밋 `{m['commit'][:7]}`" + (" (커밋 안 된 변경 있음)" if m["dirty"] else ""),
             f"- 모드 `{m['mode']}` · 모델 `{m['models']['small']}` / 애매한 판단 `{m['models']['large']}`",
             (f"- AI 호출 {_calls(m)} (상한: 시나리오 {m['caps']['scenario']} · 전체 {m['caps']['run']})"
             f" · 실제 공급자 응답 {m['model_origin']['provider']} · 기록 재생 {m['model_origin']['cache']}"),
             "- 실측으로 집계: " + _measured(report),
             "- 상한 초과: " + (", ".join(m["cap_exceeded"]) or "없음"),
             "- 추정 비용: " + (f"{cost['amount']} {cost['currency']}" if cost["amount"] is not None
                            else f"가격 미입력({', '.join(cost['missing_prices'])}), eval/prices.json에 넣으면 계산"),
             "", "| 시나리오 | 상태 | AI 호출 | 사유 |", "|---|---|---|---|"]
    lines += [f"| {r['scenario_id']} | {STATUS_KO[r['status']]} | {r['llm_calls']} | {r['reason'] or '—'} |"
              for r in m["scenarios"]]
    return "\n".join(lines) + "\n\n" + grade.markdown(report).replace("# 자동 채점 결과", "## 자동 채점", 1)


def _measured(report) -> str:
    """정확도에 들어간 실행 중 응답을 모두 공급자에서 받은 실행 수와 ID(#268). 규칙만 쓴 실행은 따로 센다."""
    parts = []
    for group, data in report["sets"].items():
        runs, origins = data.get("measured_runs", []), data.get("origins", {})
        parts.append(f"{group} 실측 {len(runs)}건" + (f"({', '.join(runs)})" if runs else "")
                     + f" · 재생 {origins.get('cached', 0)} · 혼합 {origins.get('mixed', 0)} · 규칙만 {origins.get('rules', 0)}")
    return " / ".join(parts) or "—"


def _rate(report, group, key):
    r = report["sets"].get(group, {}).get("metrics", {}).get(key)
    return f"{r['numerator']}/{r['denominator']}" if r and r["denominator"] else "—"


def log_row(m: dict[str, Any], report: dict[str, Any]) -> str:
    cost = m["cost_estimate"]
    cells = [m["run_id"], m["started_at"][:16].replace("T", " "), f"`{m['commit'][:7]}`" + ("*" if m["dirty"] else ""),
             m["mode"], f"{_calls(m)} (실제 {m.get('model_origin', {}).get('provider', '?')})",
             ", ".join(m["cap_exceeded"]) or "0",
             _rate(report, "dev", "accuracy"), _rate(report, "eval", "accuracy"),
             f"{cost['amount']} {cost['currency']}" if cost["amount"] is not None else "가격 미입력"]
    return "| " + " | ".join(cells) + " |"


LOG_HEADER = ("# 평가 실행 기록 (#114)\n\n실행 하나에 한 줄. 상세는 각 실행 폴더의 `report.md`·`manifest.json`. "
              "커밋 뒤 `*`는 커밋 안 된 변경이 있던 실행.\n\n"
              "| 실행 ID | 시작(UTC) | 커밋 | 모드 | AI 호출(실제 공급자) | 상한 초과 | dev 정확도 | eval 정확도 | 추정 비용 |\n"
              "|---|---|---|---|---|---|---|---|---|\n")


def append_log(path: Path, row: str) -> None:
    text = path.read_text(encoding="utf-8") if path.exists() else LOG_HEADER
    path.write_text(text.rstrip("\n") + "\n" + row + "\n", encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m eval.run_eval", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--mode", choices=["replay", "cached", "live"], required=True,
                   help="replay·live는 실제 모델(유료). cached는 녹화 재생(무료)")
    p.add_argument("--out", type=Path, required=True, help="실행 폴더(비어 있어야 함). 폴더 이름이 실행 ID")
    p.add_argument("--sets", nargs="+", default=["dev", "eval"], choices=["dev", "eval"])
    p.add_argument("--only", nargs="+", help="이 시나리오만(예: S1 E02)")
    p.add_argument("--log", type=Path, help="실행 기록 표에 한 줄 추가(예: docs/eval-runs.md)")
    p.add_argument("--scenario-cap", type=int, default=SCENARIO_CAP)
    p.add_argument("--run-cap", type=int, default=RUN_CAP)
    a = p.parse_args(argv)
    if a.scenario_cap > SCENARIO_CAP or a.run_cap > RUN_CAP:
        p.error(f"상한은 낮출 수만 있어요(시나리오 {SCENARIO_CAP}, 전체 {RUN_CAP})")
    if a.out.exists() and any(a.out.iterdir()):
        p.error(f"{a.out}가 비어 있지 않아요: 실행마다 새 폴더를 주세요(채점기가 폴더의 기록을 모두 읽음)")
    load_dotenv()
    try:
        choice = resolve_mode(a.mode)
        ids = scenario_ids(a.sets, a.only)
    except (ModeError, ValueError) as exc:
        print(exc, file=sys.stderr)
        return 2
    sys.stdout.reconfigure(encoding="utf-8")
    print(f"모드: {choice.mode} ({choice.note}) · 시나리오 {len(ids)}개 · 상한 {a.scenario_cap}/{a.run_cap}")
    started = datetime.now(UTC)
    meter = CallMeter(a.scenario_cap, a.run_cap)
    rows = run(ids, choice.mode, a.out, meter)
    a.out.mkdir(parents=True, exist_ok=True)
    prices = json.loads(PRICES.read_text(encoding="utf-8")) if PRICES.exists() else {}
    m = manifest(rows, meter, choice.mode, a.out, started, prices)
    report = grade.summarize(grade.load_results(a.out))
    (a.out / "manifest.json").write_text(json.dumps(m, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (a.out / "report.md").write_text(report_md(m, report), encoding="utf-8")
    if a.log:
        append_log(a.log, log_row(m, report))
    for r in rows:
        print(f"{r['scenario_id']}\t{STATUS_KO[r['status']]}\tAI {r['llm_calls']}회\t{r['reason']}")
    print(f"AI 호출 {meter.total}회 · 상한 초과 {len(m['cap_exceeded'])}건 · {a.out / 'report.md'}")
    return 1 if any(r["status"] in ("failed", "cap_exceeded") for r in rows) else 0


if __name__ == "__main__":
    sys.exit(main())
