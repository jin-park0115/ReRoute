"""규칙을 보지 않고 쓴 단톡방 예문(tests/blind_schedule_cases.json, 60개)으로 일정 변화 판정을 잰다(#119).
예문은 감지 규칙 코드를 읽지 않은 별도 에이전트가 여행 일정과 판정 기준만 보고 썼다. 실제 이름·번호는 없다.
점수는 통과 기준이 아니라 비교용: `python tests/run_blind_schedule.py` (Kiwi 끄기: REROUTE_NO_KIWI=1)."""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from test_schedule_table import _msg, _state

from reroute.gates import channel_filter, morph


def _label(d):
    sc = d.schedule_change
    kind = {"change_confirmed": "confirmed", "change_proposed": "proposed"}.get(d.decision)
    kind = kind or ("clue" if sc is not None or d.decision == "clue_only_unverified" else "none")
    after = None
    if sc is not None and kind in ("confirmed", "proposed"):
        after = "취소" if sc.change == "cancelled" else (sc.after.strftime("%m-%d %H:%M") if sc.after else None)
    return kind, after


def main() -> None:
    cases = json.loads((Path(__file__).parent / "blind_schedule_cases.json").read_text(encoding="utf-8"))
    hit = 0
    for case in cases:
        got = _label(channel_filter.handle(_msg(case["text"]), _state()))
        want = (case["decision"], case["after"] if case["decision"] in ("confirmed", "proposed") else None)
        hit += got == want
        if got != want:
            print(f"X {case['text']} | 기대 {want} | 결과 {got}")
    print(f"{'Kiwi' if morph.available() else '정규식'}: {hit}/{len(cases)}")


if __name__ == "__main__":
    main()
