"""main과 결과 비교(#119): 일정 감지를 더해도 기존 #28 결정이 바뀌거나 개인정보 보호가 약해지면 안 된다.

기준은 tests/snapshots/channel_filter_main.json: 지금 저장소의 예문·시나리오를 main의 필터로 돌린 결정(make_main_snapshot.py).
허용되는 차이는 '일정 변화를 감지한 경우'뿐이다. 민감 정보(번호·주소·돈)나 사정(건강·연애) 때문에 버렸던 메시지는
일정 변화를 감지했을 때만 민감한 말·이유를 뺀 발췌로 남긴다(#119, 12/21: 판정은 로컬에서만 하니 실제 변화는 버리지 않는다).
"""

import json
import re
from pathlib import Path

import pytest
from test_schedule_table import CASES, _msg, _state

from reroute.gates import channel_filter, schedule_change
from reroute.tools.loader import load_all_scenarios, load_scenario_inputs

REGENERATE = "시나리오·예문을 바꿨으면 python tests/make_main_snapshot.py로 스냅샷을 다시 만든다"
SNAPSHOT = json.loads((Path(__file__).parent / "snapshots" / "channel_filter_main.json").read_text(encoding="utf-8"))


# 일부러 바꾼 #28 결정: (main 결정, 지금 결정) → 이유
INTENDED = {
    ("clue_only_unverified", "not_followed"): "'바꿔줘' 같은 예약 변경 지시를 지시로 읽음(#119 리뷰)",
}


def _identifying(text: str) -> bool:
    return (any(re.search(p, text) for p in channel_filter.SENSITIVE_PATTERNS)
            or any(w in text for w in channel_filter.SENSITIVE_WORDS))


def _outside_trip(text: str) -> bool:
    change = schedule_change.detect(_msg(text), _state())
    return change is not None and channel_filter._outside_trip(change, _state())


def _check(before: str, d, text: str) -> None:
    detected = d.schedule_change is not None or d.decision == "silent_duplicate"  # 이미 감지한 변화의 반복
    if d.decision == "ignore_private" and _outside_trip(text):
        return  # 여행 기간 밖의 새 약속은 단서로도 남기지 않고 사적 대화로 버린다(#119)
    if (before, d.decision) == ("clue_only_unverified", "ignore_private") and channel_filter._chatter(text):
        return  # 지난 일·남의 일·후기·다른 교통수단 잡담은 단서로 알리지 않는다(#119, 더 조용해지는 쪽만)
    if d.decision == "ignore_sensitive" or (before, d.decision) in INTENDED:
        return  # 더 엄격해진 쪽(민감 정보로 버림)과 일부러 바꾼 결정은 허용
    if before == "ignore_sensitive":
        # 감지한 변화(발췌)로만 남는다. 발췌·인용에는 번호·주소·돈도, 사정(이유)도 없다
        assert d.schedule_change is not None
        kept = [d.schedule_change.quote, *(c.quote for c in d.citations)]
        assert not any(_identifying(q) or any(w in q for w in channel_filter.REASON_WORDS) for q in kept)
    elif not detected:
        assert d.decision == before  # 감지하지 않은 메시지는 main과 같은 결정(사적 대화가 단서로 새지 않게)


@pytest.mark.parametrize("text", [c[1] for c in CASES])
def test_texts_match_main_unless_a_change_is_detected(text):
    assert text in SNAPSHOT["texts"], REGENERATE
    _check(SNAPSHOT["texts"][text], channel_filter.handle(_msg(text), _state()), text)


def _slack_scenarios() -> list[str]:
    out = []
    for kind in ("dev", "eval"):
        for scenario in load_all_scenarios(kind):
            _, events = load_scenario_inputs(scenario["scenario_id"])
            if any(e.source == "slack" for e in events):
                out.append(scenario["scenario_id"])
    return sorted(out)


@pytest.mark.parametrize("sid", _slack_scenarios())
def test_scenarios_match_main_unless_a_change_is_detected(sid):
    # 지금 저장소의 시나리오 파일(새 슬랙 시나리오 포함)을 main의 필터로 돌린 결정과 비교한다
    assert sid in SNAPSHOT["scenarios"], REGENERATE
    state, events = load_scenario_inputs(sid)
    for event in (e for e in events if e.source == "slack"):
        assert event.event_id in SNAPSHOT["scenarios"][sid], REGENERATE
        _check(SNAPSHOT["scenarios"][sid][event.event_id], channel_filter.handle(event, state), event.text or "")


def test_snapshot_has_no_stale_scenarios():
    assert set(SNAPSHOT["scenarios"]) == set(_slack_scenarios()), REGENERATE
