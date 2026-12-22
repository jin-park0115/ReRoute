"""핵심 4(S38: 택시 추천 → 비용 때문에 거절 → 리무진)를 실제 모델로 한 번 녹화한다. 유료 호출 5회 안팎.

저장소 폴더에서, .env에 OPENAI_API_KEY가 있어야 한다.
    python scripts/record_s38.py
정답과 일치할 때만 저장하고, 시연 화면 기록까지 바꾼다. 커밋과 푸시는 하지 않는다.
"""
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

WORK = Path(__file__).resolve().parents[1]
sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def main():
    sys.path.insert(0, str(WORK))

    from dotenv import load_dotenv

    load_dotenv(WORK / ".env")  # 키는 읽기만 하고 출력하지 않는다
    if not os.getenv("OPENAI_API_KEY"):
        raise SystemExit(".env에 OPENAI_API_KEY가 없어요.")
    os.environ.update(LLM_MODEL="gpt-6-luna", LLM_MODEL_SMALL="", LLM_MODEL_LARGE="", OPENAI_MODEL_SMALL="", OPENAI_MODEL_LARGE="")

    from langchain_core.tracers.context import collect_runs
    from langchain_core.tracers.langchain import wait_for_all_tracers

    from eval.grade import grade
    from reroute.agent import config
    from reroute.agent.cache import export_cache
    from reroute.pipeline import runner
    from reroute.tools.loader import load_all_scenarios
    from reroute.tools.policy import OPTION_NAMES, get_option

    if config.pick_model(False) != config.RECORDED_MODEL:
        raise SystemExit(f"녹화 모델이 {config.RECORDED_MODEL}이 아니에요: {config.pick_model(False)}")
    row = next(s for s in load_all_scenarios("dev") if s["scenario_id"] == "S38")

    def check(out):
        result = grade(row, out["log"])
        picked = out["final_state"].proposals[0].alternative_id if out["final_state"].proposals else None
        ok = (result["correct"] and result["at_risk_match"] and not result["missing_required_citations"]
              and not result["unsupported_claims"] and picked == "ALT-TAXI")
        return ok, picked

    # 녹화 캐시는 현재 폴더 기준이라 빈 임시 폴더에서 돌린다. 내 컴퓨터의 다른 녹화(runs/cache)는 건드리지 않는다
    os.chdir(tempfile.mkdtemp())
    for attempt in (1, 2):
        shutil.rmtree("runs", ignore_errors=True)
        print(f"녹화 {attempt}번째… (1분쯤)")
        with collect_runs() as runs:
            out = runner.replay("S38", "replay", runs_dir=WORK / "runs" / "s38")
        ok, picked = check(out)
        print("추천:", picked, "· 모델 호출", out["log"][0]["llm_calls"], "회 · 정답과", "일치" if ok else "불일치")
        print("판단:", out["log"][0]["reason"])
        if ok:
            break
    else:
        raise SystemExit("두 번 다 정답과 달라서 저장하지 않았어요. 위 내용을 팀에 공유해 주세요.")
    wait_for_all_tracers()
    print("저장한 응답", len(export_cache()), "개")

    # 키 없이 저장소 기록만으로 다시 돌려 본다
    shutil.rmtree("runs", ignore_errors=True)
    out = runner.replay("S38", "cached", runs_dir=WORK / "runs" / "s38-check")
    if not check(out)[0]:
        raise SystemExit("저장한 기록의 재생이 정답과 달라요. 커밋하지 마세요.")

    records = WORK / "frontend" / "public" / "records"
    shutil.copyfile(out["path"], records / "S38.jsonl")
    shutil.copyfile(out["path"].with_suffix(".state.json"), records / "S38.state.json")
    index_path = records / "index.json"
    raw = index_path.read_text(encoding="utf-8")
    index = json.loads(raw)
    entry = next(s for s in index["scenarios"] if s["id"] == "S38")
    entry.update(title=row["title"], options={k: get_option(out["final_state"], k) for k in OPTION_NAMES})
    index_path.write_text(json.dumps(index, ensure_ascii=False, indent=1) + raw[len(raw.rstrip()):], encoding="utf-8", newline="\n")

    roots = [r for r in runs.traced_runs if r.parent_run_id is None and r.name == "LangGraph"]
    if config.langsmith_enabled() and roots:
        trace = str(roots[0].id)
        (WORK / "sample-data" / "core_traces.json").write_text(json.dumps({"S38": trace}, indent=2) + "\n", encoding="utf-8", newline="\n")
        print("LangSmith 트레이스 ID:", trace)
    else:
        print("LangSmith가 꺼져 있어 트레이스 ID는 남기지 않았어요.")

    print("끝났어요. sample-data와 frontend/public/records의 변경을 커밋해 주세요.")


if __name__ == "__main__":
    main()
