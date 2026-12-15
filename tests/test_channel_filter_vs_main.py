"""main과 결과 비교(#119): 일정 감지를 더해도 기존 #28 결정이 바뀌거나 개인정보 보호가 약해지면 안 된다.

기준은 tests/snapshots/channel_filter_main.json(make_main_snapshot.py로 만든 main 결정).
허용되는 차이는 '일정 변화를 감지한 경우'뿐이고, 민감 정보로 버린 메시지는 무엇이 와도 그대로 버린다.
"""

import json
from pathlib import Path

import pytest
from test_schedule_table import CASES, _msg, _state

from reroute.gates import channel_filter
from reroute.tools.loader import load_all_scenarios, load_scenario_inputs

SNAPSHOT = json.loads((Path(__file__).parent / "snapshots" / "channel_filter_main.json").read_text(encoding="utf-8"))


# 일부러 바꾼 #28 결정: (main 결정, 지금 결정) → 이유
INTENDED = {
    ("clue_only_unverified", "not_followed"): "'바꿔줘' 같은 예약 변경 지시를 지시로 읽음(#119 리뷰)",
}


def _check(before: str, d) -> None:
    detected = d.schedule_change is not None or d.decision == "silent_duplicate"  # 이미 감지한 변화의 반복
    if d.decision == "ignore_sensitive" or (before, d.decision) in INTENDED:
        return  # 더 엄격해진 쪽(민감 정보로 버림)과 일부러 바꾼 결정은 허용
    if before == "ignore_sensitive":
        assert d.decision == "ignore_sensitive"  # 민감 정보 보호는 절대 약해지지 않는다
    elif not detected:
        assert d.decision == before  # 감지하지 않은 메시지는 main과 같은 결정(사적 대화가 단서로 새지 않게)


@pytest.mark.parametrize("text", [c[1] for c in CASES])
def test_texts_match_main_unless_a_change_is_detected(text):
    assert text in SNAPSHOT["texts"], "예문을 늘렸으면 python tests/make_main_snapshot.py로 스냅샷을 다시 만든다"
    _check(SNAPSHOT["texts"][text], channel_filter.handle(_msg(text), _state()))


@pytest.mark.parametrize("sid", sorted(SNAPSHOT["scenarios"]))
def test_scenarios_match_main_unless_a_change_is_detected(sid):
    state, events = load_scenario_inputs(sid)
    for event in (e for e in events if e.source == "slack"):
        before = SNAPSHOT["scenarios"][sid][event.event_id]
        _check(before, channel_filter.handle(event, state))


def test_snapshot_covers_every_scenario_with_slack_messages():
    with_slack = set()
    for kind in ("dev", "eval"):
        for scenario in load_all_scenarios(kind):
            _, events = load_scenario_inputs(scenario["scenario_id"])
            if any(e.source == "slack" for e in events):
                with_slack.add(scenario["scenario_id"])
    # 새 슬랙 시나리오(#119)는 main에 없으니 빼고, main에 있던 것은 전부 스냅샷에 있어야 한다
    assert set(SNAPSHOT["scenarios"]) <= with_slack
