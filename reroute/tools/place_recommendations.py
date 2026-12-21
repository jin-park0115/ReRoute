"""장소 추천(#297). 온보딩 취향과 앞뒤 일정으로 후보를 거르고 정렬한다. 모델·네트워크 호출 없음, 같은 입력이면 같은 결과.

이동시간은 후보 파일의 값(travel_basis가 assumed면 시연용 가정값)만 쓰고 새로 만들지 않는다. 모르면 None으로 둔다.
"""

import json
from datetime import datetime
from typing import Any

from reroute.tools import schedule
from reroute.tools.loader import DATA
from reroute.tools.timeutil import add_minutes, as_utc
from reroute.types import Item, TripState

CATEGORIES = ("food", "cafe", "sea", "sightseeing", "photo", "shopping")
PACES = {"slow": 90, "normal": 60, "fast": 30}  # 한 곳에 머무는 분
BUDGETS = {"low": 1, "mid": 2, "high": 3, "any": 3}  # 가격대 상한(low 1만 원 이하 · mid 3만 원 이하 · high 그 이상)
TIERS = {"low": 1, "mid": 2, "high": 3}
LIMIT = 3
NO_DATA = "자료 없음"


def load_candidates() -> dict[str, Any]:
    return json.loads((DATA / "place_candidates.json").read_text(encoding="utf-8"))


def stay_minutes(pace: str | None) -> int:
    return PACES.get(pace or "normal", PACES["normal"])


def _times(item: Item, state: TripState) -> tuple[datetime, datetime] | None:
    """앞뒤 일정으로 볼 시각(시작, 끝). 항공은 도착, 렌터카는 인수 시각, 약속·입장권은 머무는 시간까지."""
    if item.status == "cancelled":
        return None
    if item.type in schedule.TIMED and getattr(item, "at", None):
        return schedule._span(item, state)
    point = getattr(item, "arrive", None) if item.type == "flight" else getattr(item, "pickup_at", None) if item.type == "rental" else None
    if not point:
        return None
    t = schedule._local(point, state)
    return t, t


def _neighbors(state: TripState, start: datetime, end: datetime) -> tuple[Item | None, Item | None]:
    """같은 날의 바로 앞·뒤 일정. 그날 앞 일정이 없으면 숙소에서 출발한다고 본다."""
    day = start.date()
    timed = [(i, t) for i in state.items if (t := _times(i, state)) and t[0].date() == day]
    before = max(((i, t) for i, t in timed if as_utc(t[1]) <= as_utc(start)), key=lambda x: as_utc(x[1][1]), default=None)
    after = min(((i, t) for i, t in timed if as_utc(t[0]) >= as_utc(end)), key=lambda x: as_utc(x[1][0]), default=None)
    hotel = next((i for i in state.items if i.type == "hotel" and i.status != "cancelled"), None)
    return (before[0] if before else hotel), (after[0] if after else None)


def _fits(state: TripState, place: dict, start: datetime, end: datetime) -> tuple[bool, int | None]:
    """(앞뒤 일정 사이에 들어가는지, 이동시간 합). 이동시간을 하나라도 모르면 합은 None이고 그 방향은 막지 않는다."""
    buffer = state.traveler.get("buffer_min") or 0
    before, after = _neighbors(state, start, end)
    total: int | None = 0
    for other, gap_of in ((before, lambda t: schedule._mins(start, t[1])), (after, lambda t: schedule._mins(t[0], end))):
        if other is None:
            continue
        minutes = place.get("travel_min", {}).get(other.id)
        if minutes is None:
            total = None
            continue
        times = _times(other, state)
        if times and gap_of(times) < minutes + buffer:  # 숙소처럼 시각이 없는 출발점은 시간 차를 보지 않는다
            return False, None
        total = None if total is None else total + minutes
    return True, total


def recommend_places(state: TripState, at: datetime, now: datetime, data: dict[str, Any],
                     category: str | None = None) -> dict[str, Any]:
    """{places: 최대 3곳, reason: 없으면 '자료 없음'}. at은 시간대가 있는 시각."""
    traveler = state.traveler
    interests = set(traveler.get("place_interests") or [])
    cap = BUDGETS[traveler.get("place_budget") or "any"]
    stay = stay_minutes(traveler.get("pace"))
    taken = {getattr(i, "place_id", None) for i in state.items if i.status != "cancelled"}
    start = schedule._local(at, state)
    end = add_minutes(start, stay)
    assumed = data.get("travel_basis") == "assumed"

    picked = []
    for place in data["places"]:
        if category and place["category"] != category or place["id"] in taken:
            continue
        tier = TIERS.get(place.get("price_tier"))
        if tier is None and traveler.get("place_budget") not in (None, "any") or (tier or 0) > cap:
            continue  # 가격을 모르면 '상관없어요'일 때만
        item = Item(id="PLACE-CHECK", type="appointment", name=place["name"], at=start.isoformat(), duration_min=stay,
                    **{k: place[k] for k in ("opens", "closes") if place.get(k)})
        copy = state.model_copy(deep=True)
        copy.items.append(item)
        if any(c.blocking for c in schedule.conflicts(copy, item, now)):
            continue
        ok, travel = _fits(state, place, start, end)
        if ok:
            picked.append((place, travel))

    # 관심사 일치 → 이동시간을 아는 곳 → 이동시간 짧은 순 → id
    picked.sort(key=lambda p: (p[0]["category"] not in interests, p[1] is None, p[1] or 0, p[0]["id"]))
    places = [{"id": p["id"], "name": p["name"], "location": p["location"], "category": p["category"],
               "price_tier": p.get("price_tier"), "duration_min": stay, "travel_min": travel,
               "travel_assumed": assumed and travel is not None, "source": p["source"]}
              for p, travel in picked[:LIMIT]]
    return {"places": places, "reason": None if places else NO_DATA}


def find_place(data: dict[str, Any], place_id: str) -> dict | None:
    return next((p for p in data["places"] if p["id"] == place_id), None)
