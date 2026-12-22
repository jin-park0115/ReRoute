"""시나리오 실행(replay)과 오프라인 개인화 시연(memory-demo)."""

import argparse
import sys
from pathlib import Path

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
    r.add_argument("--budget", type=int, help="추가 비용 한도(원)만 바꿔서 실행 (#32 예산 비교 시연용)")
    r.add_argument("--out", type=Path, help="기록 폴더 (기본 runs/)")
    demo = sub.add_parser("memory-demo", help="S5 거절 이력만 바꾸며 추천 순위 비교")
    demo.add_argument("--out", type=Path, default=runner.RUNS / "demo", help="시연 기록 폴더")
    demo.add_argument("--mode", choices=["scripted", "replay"],
                      help="Deep Agents 실행 방식. scripted는 테스트 모델, replay는 과금 가능. 기본은 규칙만 실행")
    demo.add_argument("--langsmith", action="store_true", help="네 시점을 한 트레이스로 전송 (기본 scripted)")
    pref = sub.add_parser("preference-demo", help="S34의 같은 지연에서 예산·거절 이력만 바꾸며 추천 비교 (모델 호출 없음)")
    pref.add_argument("--out", type=Path, default=runner.RUNS / "demo", help="비교 기록 폴더")
    a = p.parse_args(argv)
    if a.cmd == "preference-demo":
        from reroute.pipeline import preference_demo

        preference_demo.run_demo(a.out)
        return 0
    if a.cmd == "memory-demo":
        from reroute.pipeline.memory_demo import run_demo

        try:
            run_demo(a.out, mode=a.mode, publish=a.langsmith)
        except (ModeError, ValueError, RuntimeError) as exc:
            print(exc, file=sys.stderr)
            return 2
        return 0
    if bool(a.scenario) == a.all:
        r.error("시나리오 ID 하나나 --all 중 하나만 주세요")
    # 예산을 바꾼 기록이 runs/에 섞이면 채점기가 정답과 다르다고 채점함. --out runs 같은 우회도 막음
    if a.budget is not None and (a.out is None or a.out.resolve() == runner.RUNS.resolve()):
        r.error("--budget은 runs/가 아닌 --out 폴더와 함께 주세요 (예: --out demo/records)")

    load_dotenv()  # 모드 결정이 .env의 키·REROUTE_MODE를 봐야 함
    try:
        choice = resolve_mode(a.mode)
    except ModeError as exc:
        print(exc, file=sys.stderr)
        return 2
    print(f"모드: {choice.mode} ({choice.note})")

    results = runner.run_many(runner.dev_scenarios() if a.all else [a.scenario], choice.mode, a.out, a.budget)
    for res in results:
        print(f"{res['scenario_id']}\t{LABEL[res['status']]}\t{res['reason']}")
    counts = {k: sum(res["status"] == k for res in results) for k in LABEL}
    print(" · ".join(f"{LABEL[k]} {n}" for k, n in counts.items()))
    return 1 if counts["failed"] else 0


if __name__ == "__main__":
    sys.exit(main())
