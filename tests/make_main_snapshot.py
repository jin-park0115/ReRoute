"""main의 동행 채널 필터 결정을 스냅샷으로 저장한다(#119). test_channel_filter_vs_main.py가 이 파일과 비교한다.

python tests/make_main_snapshot.py            # origin/main 기준으로 tests/snapshots/channel_filter_main.json 갱신
python tests/make_main_snapshot.py <git ref>  # 다른 기준

예문 표(schedule_cases.py)와 모든 시나리오의 슬랙 메시지를 main 코드로 돌린 결정만 저장한다(원문은 예문 표에 이미 있음).
channel_filter를 main에서 고치면 이 파일도 다시 만든다.
"""

import importlib.util
import json
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
OUT = ROOT / "tests" / "snapshots" / "channel_filter_main.json"


def load_filter(ref: str):
    source = subprocess.run(["git", "show", f"{ref}:reroute/gates/channel_filter.py"], cwd=ROOT, check=True,
                            capture_output=True, text=True, encoding="utf-8").stdout
    path = Path(tempfile.mkdtemp()) / "channel_filter_main.py"
    path.write_text(source, encoding="utf-8")
    spec = importlib.util.spec_from_file_location("channel_filter_main", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def decisions(handle) -> dict:
    """{"texts": {예문: 결정}, "scenarios": {시나리오: {이벤트: 결정}}}"""
    from test_schedule_table import CASES, _msg, _state

    from reroute.tools.loader import load_all_scenarios, load_scenario_inputs

    texts = {c[1]: handle(_msg(c[1]), _state()).decision for c in CASES}
    scenarios = {}
    for kind in ("dev", "eval"):
        for scenario in load_all_scenarios(kind):
            state, events = load_scenario_inputs(scenario["scenario_id"])
            slack = [e for e in events if e.source == "slack"]
            if slack:
                scenarios[scenario["scenario_id"]] = {e.event_id: handle(e, state).decision for e in slack}
    return {"texts": texts, "scenarios": scenarios}


def main(ref: str = "origin/main") -> None:
    sha = subprocess.run(["git", "rev-parse", "--short", ref], cwd=ROOT, check=True, capture_output=True,
                         text=True).stdout.strip()
    snapshot = {"ref": f"{ref}@{sha}", **decisions(load_filter(ref).handle)}
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(snapshot, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(f"{OUT.relative_to(ROOT)}: 예문 {len(snapshot['texts'])}개, 시나리오 {len(snapshot['scenarios'])}개 ({sha})")


if __name__ == "__main__":
    main(*sys.argv[1:])
