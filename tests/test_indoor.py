import json
from datetime import datetime
from pathlib import Path

import pytest

from reroute.tools.indoor import recommend_indoor
from reroute.types import Item, TripState

NOW = datetime.fromisoformat("2027-05-25T09:00:00+09:00")
ROWS = json.loads(
    (Path(__file__).parents[1] / "sample-data/indoor.json").read_text(encoding="utf8")
)


@pytest.fixture
def trip():
    item = Item(
        id="walk",
        type="appointment",
        outdoor=True,
        location="제주 애월",
        at="2027-05-25T10:30:00+09:00",
        duration_min=60,
    )
    return TripState(trip_id="demo", tz="Asia/Seoul", traveler={}, items=[item])


def choices(trip, rows=ROWS, **kwargs):
    return recommend_indoor(trip, "walk", NOW, rows, travel_allowed=True, **kwargs)[
        "options"
    ]


def test_rank_and_budget_without_changes(trip):
    before = trip.model_dump()
    result = choices(trip, interests=("공예",), budget_krw=3000)
    assert [o["id"] for o in result] == ["demo-1", "demo-0"]
    assert result[0]["return_at"] == "2027-05-25T11:22:00+09:00"
    assert all(o["example"] and o["source"].endswith(o["id"]) for o in result)
    assert trip.model_dump() == before


@pytest.mark.parametrize("lat,lng,example,keep", [
    (33.41, 126.35, False, True), (33.41, 126.35, True, False),
    (33.46, 126.32, False, False), (95, 181, False, False), (0, 0, False, False),
    (None, 126, False, False),
])
def test_map_only_uses_search_result_coordinates(trip, lat, lng, example, keep):
    coords = {"latitude": lat, "longitude": lng}
    row = {**ROWS[0], "coords": coords, "example": example}
    place, = choices(trip, [row])
    assert place["place_coords"] == (coords if keep else None)


def test_area_and_closure(trip):
    trip.items[0].weather_area = "서울 종로"
    assert [o["id"] for o in choices(trip)] == ["demo-3"]
    trip.items[0].at = "2027-05-26T10:30:00+09:00"
    assert not choices(trip)


@pytest.mark.parametrize(
    "change",
    [
        {"hours": {}},
        {"hours": {"2027-05-25": ["11:00", "15:00"]}},
        {"hours": {"2027-05-25": ["10:00", "11:14"]}},
        {"visit_min": 51},
        {"source": " "},
        {"price_krw": None},
        {"indoor": False},
        {"one_way_min": -1},
    ],
)
def test_exclusions(trip, change):
    assert not choices(trip, [ROWS[0] | change], budget_krw=10000)


def test_travel_block_and_failure(trip):
    assert not recommend_indoor(trip, "walk", NOW, ROWS, travel_allowed=False)[
        "options"
    ]
    failed = recommend_indoor(trip, "walk", NOW, None, travel_allowed=True)
    assert not failed["options"] and "조회" in failed["message"]


def test_protected_and_conflicting(trip):
    trip.traveler["must_keep"] = ["walk"]
    assert not choices(trip)
    trip.traveler.clear()
    trip.items.append(
        Item(id="reserved", type="ticket", at="2027-05-25T11:25:00+09:00")
    )
    assert not choices(trip)


def test_limit_unique_and_exact_fit(trip):
    rows = [ROWS[0] | {"id": str(i), "visit_min": 50} for i in [3, 1, 1, 4, 2]]
    assert [o["id"] for o in choices(trip, rows)] == ["1", "2", "3"]


def test_weather_s25_preserves_ticket():
    root = Path(__file__).parents[1] / "sample-data"
    trip = TripState.model_validate_json((root / "trip_state.json").read_bytes())
    scenario = json.loads((root / "scenarios/weather.json").read_bytes())["scenarios"][
        0
    ]
    walk = next(i for i in trip.items if i.id == "APT-1")
    for key, value in scenario["state_overrides"].items():
        if key.startswith("items.APT-1."):
            setattr(walk, key.split(".")[-1], value)
    trip.plan = scenario["state_overrides"]["plan"]
    before = trip.model_dump()
    result = recommend_indoor(trip, walk.id, NOW, ROWS, travel_allowed=True)
    assert len(result["options"]) == 3, result["message"]
    assert trip.model_dump() == before


def test_reason_shows_both_legs_and_max_stay(trip):
    """갈 때·올 때 시간과, 다음 일정(여기선 원래 일정 끝)에 늦지 않게 머물 수 있는 최대 시간을 같이 보여 준다."""
    for o in choices(trip):
        assert "갈 때" in o["reason"] and "올 때" in o["reason"] and "최대" in o["reason"]
        stay = int(o["reason"].split("최대 ")[1].split("분")[0])
        visit = int(o["reason"].split("기본 관람 ")[1].split("분")[0])
        assert stay >= visit  # 통과한 후보는 기본 관람 시간 이상 머물 수 있다
