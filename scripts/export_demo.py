"""시연 화면(#32)용 기록을 frontend/public/records/에 만든다. 저장된 응답(cached)만 써서 유료 호출이 없다.

python scripts/export_demo.py              # 지금 배포본의 장면이 하나라도 빠지면 아무것도 바꾸지 않고 실패
python scripts/export_demo.py --drop S8    # S8을 만들지 않고 배포본에서 뺀다(저장된 응답이 있어도)

임시 폴더에 다 만든 뒤 검사를 통과해야 교체한다(#270). 필수 = 지금 index.json에 있는 장면(--drop 제외)과
정적 예약 목록 bookings.json(booking_extract가 만든다, 여기서는 지우지 않고 검사만).
저장된 응답이 없는 새 장면은 "선택 건너뜀"으로 따로 알리고, 캐시가 생기면 다시 돌리면 화면에 나타난다.
S3 수하물 '있어요' 갈래(S3-bag-yes, #272)는 답만 바꿔 따로 녹화한다(키 필요, 비용 발생):
python -c "from reroute.pipeline import runner; from scripts.export_demo import BAG_YES; runner.replay('S3', 'replay', answers=BAG_YES)"
"""

import argparse
import contextlib
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv

from reroute.agent.cache import CacheMiss
from reroute.pipeline import runner
from reroute.tools.loader import DATA, load_all_scenarios
from reroute.tools.policy import OPTION_NAMES, get_option

OUT = ROOT / "frontend" / "public" / "records"
KEEP = "bookings.json"  # 이 스크립트가 만들지 않는 파일: 교체할 때 건드리지 않는다
# 수하물 '있어요' 갈래(#272): 같은 첫 소식이라 화면이 S3의 답 버튼으로 이어 준다
BAG_YES = {"EVT-302": {"value": True, "body": "네, 위탁 수하물이 있어요."}}
# (화면용 키, 시나리오, 예산, 바꾼 답). 예산 비교·회신·다른 답 장면은 저장된 응답이 있을 때만 들어간다
EXTRA = [("S1-b10000", "S1", 10000, None), ("E14", "E14", None, None), ("E15", "E15", None, None),
         ("S3-bag-yes", "S3", None, BAG_YES)]


def titles() -> dict[str, str]:
    # 평가 정답(expected)은 읽지 않는다: 제목만
    rows = [*load_all_scenarios("dev"), *load_all_scenarios("eval")]
    return {r["scenario_id"]: r.get("title", r["scenario_id"]) for r in rows}


def replay_cached(sid: str, budget: int | None, runs_dir: Path, answers: dict | None = None) -> dict:
    try:
        return runner.replay(sid, "cached", runs_dir, budget, answers)
    except CacheMiss:
        # 로컬 녹화(runs/cache)가 저장소 예제(sample-data/cache)와 첫 질문이 같으면 로컬 답이 먼저 읽혀
        # 예제 흐름이 끊긴다(예: S1 1만 원 녹화가 S1을 가림). 로컬 캐시가 없는 빈 폴더에서 예제만으로 한 번 더.
        # ponytail: runs/cache가 상대 경로라 cwd로 비켜 간다. 캐시 폴더를 인자로 받게 되면 그걸로 바꾼다
        with tempfile.TemporaryDirectory() as tmp, contextlib.chdir(tmp):
            return runner.replay(sid, "cached", runs_dir, budget, answers)


def shipped() -> set[str]:
    """지금 배포본의 장면 ID. 처음 만들 때(목록 없음)는 비어 있다."""
    index = OUT / "index.json"
    return {s["id"] for s in json.loads(index.read_text(encoding="utf-8"))["scenarios"]} if index.exists() else set()


def check_run(log: Path, state: Path) -> None:
    """기록 한 벌: 로그는 줄마다 JSON이고 비어 있지 않으며, 상태에는 단계 목록이 있다."""
    lines = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines() if line.strip()]
    if not lines or not isinstance(json.loads(state.read_text(encoding="utf-8")).get("steps"), list):
        raise ValueError("빈 기록")


def bookings_problem() -> str | None:
    """키 없이 여는 정적 예약 화면의 목록. 문제가 없으면 None."""
    try:
        cards = json.loads((OUT / KEEP).read_text(encoding="utf-8"))["cards"]
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return f"{KEEP}: {type(exc).__name__}"
    return None if cards else f"{KEEP}: 예약 카드 없음"


def swap(stage: Path) -> None:
    """검사를 통과한 새 기록으로 폴더째 바꾼다(#270 리뷰). 같은 상위 폴더에 완성본(.next)을 만든 뒤
    기존 폴더를 .old로 비키고 완성본을 들인다. 들이다 실패하면 .old를 되돌려 섞인 상태를 남기지 않는다.
    이 스크립트가 만들지 않는 파일(bookings.json, *.json* 아닌 파일)은 완성본에 그대로 옮겨 둔다."""
    nxt, old = OUT.with_name(OUT.name + ".next"), OUT.with_name(OUT.name + ".old")
    for leftover in (nxt, old):
        shutil.rmtree(leftover, ignore_errors=True)
    try:
        shutil.copytree(OUT, nxt, ignore=lambda _, names: [n for n in names if ".json" in n and n != KEEP])
        for new in stage.iterdir():
            shutil.copy2(new, nxt / new.name)
        os.replace(OUT, old)  # 여기까지 실패하면 기존 폴더는 손대지 않은 그대로
    except OSError:
        shutil.rmtree(nxt, ignore_errors=True)
        raise
    try:
        os.replace(nxt, OUT)
    except OSError:
        os.replace(old, OUT)
        shutil.rmtree(nxt, ignore_errors=True)
        raise
    shutil.rmtree(old, ignore_errors=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="시연 화면용 기록 내보내기 (저장된 응답만)")
    parser.add_argument("--drop", action="append", default=[], metavar="ID", help="일부러 뺄 장면 ID: 만들지 않고, 배포본에 있어도 필수에서 뺀다")
    args = parser.parse_args(argv)
    # python -m reroute와 같이 .env의 LangSmith 설정을 읽어 기록을 만들 때도 추적이 남게 한다.
    # 모드는 아래에서 cached로 고정이라 모델 키가 있어도 유료 호출은 없다
    load_dotenv(ROOT / ".env")
    OUT.mkdir(parents=True, exist_ok=True)
    before = shipped()
    required = before - set(args.drop)
    trip = json.loads((DATA / "trip_state.json").read_text(encoding="utf-8"))
    names = titles()
    jobs = [(sid, sid, None, None) for sid in runner.dev_scenarios() if sid not in runner.OPTIONAL] + EXTRA
    jobs = [job for job in jobs if job[0] not in args.drop]  # 뺀 장면은 저장된 응답이 있어도 만들지 않는다
    scenarios, failed = [], {}
    with tempfile.TemporaryDirectory() as tmp:
        raw, stage = Path(tmp) / "raw", Path(tmp) / "stage"
        stage.mkdir()
        for key, sid, budget, answers in jobs:
            try:
                out = replay_cached(sid, budget, raw, answers)
                log = Path(out["path"])
                check_run(log, log.with_suffix(".state.json"))
            except Exception as exc:  # noqa: BLE001 — 저장된 응답 없음·깨진 기록: 장면 하나만 실패로 모은다
                failed[key] = type(exc).__name__
                continue
            log.with_suffix(".state.json").replace(stage / f"{key}.state.json")
            log.replace(stage / f"{key}.jsonl")
            # 설정 화면(#109)이 옵션이 같은 기록을 고르도록 실행에 쓴 옵션 값을 싣는다(기본값 포함)
            options = {name: get_option(out["final_state"], name) for name in OPTION_NAMES}
            scenarios.append({"id": key, "scenario_id": sid, "title": names.get(sid, sid), "budget": budget,
                              "options": options, "log": f"{key}.jsonl", "state": f"{key}.state.json"})
        made = {s["id"] for s in scenarios}
        problems = [f"{key}\t{failed.get(key, '내보낼 목록에 없음')}" for key in sorted(required - made)]
        if problem := bookings_problem():
            problems.append(problem)
        skipped = sorted(failed.keys() - required)
        if skipped:
            print("선택 건너뜀(저장된 응답 없음, 배포본에도 없던 장면):", ", ".join(f"{k}({failed[k]})" for k in skipped))
        if problems:
            print("필수 자료 누락. 기존 기록을 그대로 둡니다:", *problems, sep="\n  ", file=sys.stderr)
            return 1
        index = {
            "trip": {
                "trip_id": trip["trip_id"], "tz": trip["tz"],
                "max_transfers": trip["traveler"]["max_transfers"],
                # 대안 기록에는 ID만 있어서 이름·소요 시간은 여행 데이터에서 가져온다
                "alternatives": [{k: a[k] for k in ("id", "name", "travel_min")} for a in trip["alternatives"]],
            },
            "scenarios": scenarios,
        }
        (stage / "index.json").write_text(json.dumps(index, ensure_ascii=False, indent=1), encoding="utf-8")
        try:
            swap(stage)
        except OSError as exc:
            print(f"교체 실패({type(exc).__name__}). 기존 기록을 그대로 둡니다: {exc}", file=sys.stderr)
            return 1
    print(f"{len(scenarios)}건 → {OUT}  (추가: {sorted(made - before) or '없음'}, 뺌: {sorted(before - made) or '없음'})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
