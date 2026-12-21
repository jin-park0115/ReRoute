"""온보딩 두 화면에서 선택한 값은 여행별 지정이 없을 때 사용하는 계정 기본값이다."""

from fastapi import HTTPException

from reroute.tools import policy
from reroute.tools.loader import load_trip_state

SHARED = frozenset({
    "max_extra_cost", "buffer_min", "decide_style", "allow_flight_change",
    "checked_bag", "heavy_luggage", "preferred_transport",
    "place_interests", "pace", "place_budget",
})


def defaults(scenario_id):
    if scenario_id == "custom":
        # 제주 예제의 위탁 수하물과 무거운 짐을 사용자의 다른 여행에 가정하지 않는다.
        return {"max_extra_cost": 50000, "checked_bag": None, "heavy_luggage": False}
    original = load_trip_state(scenario_id)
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
        # 위탁 수하물 '모름'은 여행에서만 지정할 수 있다.
        # 가고 싶은 곳(#297)만 목록 값이다
        if isinstance(value, dict) or (isinstance(value, list) and key != "place_interests") \
                or (key == "checked_bag" and type(value) is not bool):
            raise HTTPException(422, "설정값을 확인해 주세요.")
        if error := policy._check_option(None, key, value):
            raise HTTPException(422, error)
