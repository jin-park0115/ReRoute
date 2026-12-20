"""시연 화면(#32)용 기록을 frontend/public/records/에 만든다. 저장된 응답(cached)만 써서 유료 호출이 없다.

python scripts/export_demo.py
저장된 응답이 없는 장면은 건너뛰고, 캐시가 생기면 다시 돌리면 화면에 나타난다.
S3 수하물 '있어요' 갈래(S3-bag-yes, #272)는 답만 바꿔 따로 녹화한다(키 필요, 비용 발생):
python -c "from reroute.pipeline import runner; from scripts.export_demo import BAG_YES; runner.replay('S3', 'replay', answers=BAG_YES)"
"""

import contextlib
import json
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
# 수하물 '있어요' 갈래(#272): 같은 첫 소식이라 화면이 S3의 답 버튼으로 이어 준다
BAG_YES = {"EVT-302": {"value": True, "body": "네, 위탁 수하물이 있어요."}}
# (화면용 키, 시나리오, 예산, 바꾼 답). 예산 비교·회신·다른 답 장면은 저장된 응답이 있을 때만 들어간다
EXTRA = [("S1-b10000", "S1", 10000, None), ("E14", "E14", None, None), ("E15", "E15", None, None),
         ("S3-bag-yes", "S3", None, BAG_YES)]


def titles() -> dict[str, str]:
    # 평가 정답(expected)은 읽지 않는다: 제목만
    rows = [*load_all_scenarios("dev"), *load_all_scenarios("eval")]
    return {r["scenario_id"]: r.get("title", r["scenario_id"]) for r in rows}


def replay_cached(sid: str, budget: int | None, answers: dict | None = None) -> dict:
    try:
        return runner.replay(sid, "cached", OUT, budget, answers)
    except CacheMiss:
        # 로컬 녹화(runs/cache)가 저장소 예제(sample-data/cache)와 첫 질문이 같으면 로컬 답이 먼저 읽혀
        # 예제 흐름이 끊긴다(예: S1 1만 원 녹화가 S1을 가림). 로컬 캐시가 없는 빈 폴더에서 예제만으로 한 번 더.
        # ponytail: runs/cache가 상대 경로라 cwd로 비켜 간다. 캐시 폴더를 인자로 받게 되면 그걸로 바꾼다
        with tempfile.TemporaryDirectory() as tmp, contextlib.chdir(tmp):
            return runner.replay(sid, "cached", OUT, budget, answers)


def main() -> int:
    # python -m reroute와 같이 .env의 LangSmith 설정을 읽어 기록을 만들 때도 추적이 남게 한다.
    # 모드는 아래에서 cached로 고정이라 모델 키가 있어도 유료 호출은 없다
    load_dotenv(ROOT / ".env")
    OUT.mkdir(parents=True, exist_ok=True)
    for old in OUT.glob("*.json*"):
        old.unlink()
    trip = json.loads((DATA / "trip_state.json").read_text(encoding="utf-8"))
    names = titles()
    jobs = [(sid, sid, None, None) for sid in runner.dev_scenarios() if sid not in runner.OPTIONAL] + EXTRA
    scenarios = []
    for key, sid, budget, answers in jobs:
        try:
            out = replay_cached(sid, budget, answers)
        except Exception as exc:  # noqa: BLE001 — 저장된 응답 없음은 건너뛰고 알린다
            print(f"{key}\t건너뜀\t{type(exc).__name__}")
            continue
        log = Path(out["path"])
        log.with_suffix(".state.json").replace(OUT / f"{key}.state.json")
        log.replace(OUT / f"{key}.jsonl")
        # 설정 화면(#109)이 옵션이 같은 기록을 고르도록 실행에 쓴 옵션 값을 싣는다(기본값 포함)
        options = {name: get_option(out["final_state"], name) for name in OPTION_NAMES}
        scenarios.append({"id": key, "scenario_id": sid, "title": names.get(sid, sid), "budget": budget,
                          "options": options, "log": f"{key}.jsonl", "state": f"{key}.state.json"})
        print(f"{key}\t완료")
    index = {
        "trip": {
            "trip_id": trip["trip_id"], "tz": trip["tz"],
            "max_transfers": trip["traveler"]["max_transfers"],
            # 대안 기록에는 ID만 있어서 이름·소요 시간은 여행 데이터에서 가져온다
            "alternatives": [{k: a[k] for k in ("id", "name", "travel_min")} for a in trip["alternatives"]],
        },
        "scenarios": scenarios,
    }
    (OUT / "index.json").write_text(json.dumps(index, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"{len(scenarios)}건 → {OUT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
