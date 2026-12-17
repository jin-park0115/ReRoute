"""첫 화면의 네 항목만 계정 기본값으로 사용한다. 선택하지 않은 항목은 덮어쓰지 않는다."""

from fastapi import HTTPException

from reroute.tools import policy
from reroute.tools.loader import load_trip_state

SHARED = frozenset({"max_extra_cost", "buffer_min", "decide_style", "allow_flight_change"})
TRIP_ONLY = frozenset({"checked_bag", "heavy_luggage", "preferred_transport"})


def defaults(scenario_id):
    original = load_trip_state(None if scenario_id == "custom" else scenario_id)
    return {key: original.traveler[key] for key in SHARED if key in original.traveler}


def apply_preferences(state, defaults, shared, overrides):
    for key in SHARED - set(overrides):
        if key in shared:
            state.traveler[key] = shared[key]
        elif key in defaults:
            state.traveler[key] = defaults[key]
        else:
            state.traveler.pop(key, None)


def check_preferences(options):
    if not isinstance(options, dict) or options.keys() - SHARED:
        raise HTTPException(422, "공통 취향으로 사용할 수 없는 항목이에요.")
    for key, value in options.items():
        # 공통 취향은 여행의 일정 ID에 의존하지 않는다.
        if isinstance(value, (dict, list)):
            raise HTTPException(422, "설정값을 확인해 주세요.")
        if error := policy._check_option(None, key, value):
            raise HTTPException(422, error)
