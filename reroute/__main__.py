"""python -m reroute replay S1 | --all [--mode replay|cached|live] (#21·#22)."""

import argparse
import sys

from dotenv import load_dotenv

from reroute.config import ModeError, resolve_mode
from reroute.pipeline import runner

LABEL = {"ok": "성공", "failed": "실패", "skipped": "건너뜀"}


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m reroute")
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("replay", help="예제 시나리오를 관문 → 에이전트 순서로 처리하고 runs/에 기록")
    r.add_argument("scenario", nargs="?", help="시나리오 ID (예: S1, E02)")
    r.add_argument("--all", action="store_true", help="개발용 시나리오 전체(S1~S7)")
    r.add_argument("--mode", choices=["replay", "cached", "live"])
    a = p.parse_args(argv)
    if bool(a.scenario) == a.all:
        r.error("시나리오 ID 하나나 --all 중 하나만 주세요")

    load_dotenv()  # 모드 결정이 .env의 키·REROUTE_MODE를 봐야 함
    try:
        choice = resolve_mode(a.mode)
    except ModeError as exc:
        print(exc, file=sys.stderr)
        return 2
    print(f"모드: {choice.mode} ({choice.note})")

    results = runner.run_many(runner.dev_scenarios() if a.all else [a.scenario], choice.mode)
    for res in results:
        print(f"{res['scenario_id']}\t{LABEL[res['status']]}\t{res['reason']}")
    counts = {k: sum(res["status"] == k for res in results) for k in LABEL}
    print(" · ".join(f"{LABEL[k]} {n}" for k, n in counts.items()))
    return 1 if counts["failed"] else 0


if __name__ == "__main__":
    sys.exit(main())
