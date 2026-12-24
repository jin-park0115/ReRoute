"""장소 추천(#297)의 시연용 목록과 공통 규칙. 실제 검색은 pipeline/place_search.py. 온보딩 취향과 앞뒤 일정으로 후보를 거르고 정렬한다. 모델·네트워크 호출 없음, 같은 입력이면 같은 결과.

이동시간은 후보 파일의 값(travel_basis가 assumed면 시연용 가정값)만 쓰고 새로 만들지 않는다. 모르면 None으로 둔다.
"""

import json
from collections import Counter
from datetime import datetime
from typing import Any

from reroute.tools import schedule
from reroute.tools.loader import DATA
from reroute.tools.timeutil import add_minutes, as_utc
from reroute.types import Item, TripState

CATEGORY_LABELS = {"history": "박물관·역사", "art": "미술·전시", "cafe": "카페", "food": "맛집", "activity": "수족관·체험",
                   "shopping": "쇼핑·시장", "sea": "바다", "nature": "자연·산책"}
CATEGORIES = tuple(CATEGORY_LABELS)
PACES = {"slow": 90, "normal": 60, "fast": 30}  # 한 곳에 머무는 분
BUDGETS = {"low": 1, "mid": 2, "high": 3, "any": 3}  # 가격대 상한(low 1만 원 이하 · mid 3만 원 이하 · high 그 이상)
TIERS = {"low": 1, "mid": 2, "high": 3}
LIMIT = 3
NO_DATA = "자료 없음"
OVERNIGHT_MIN = 6 * 60  # 날짜가 달라도 이 안에 붙어 있으면 바로 앞뒤 일정으로 본다. 더 벌어지면 숙소에서 쉬었다 출발한다


def load_candidates() -> dict[str, Any]:
    return json.loads((DATA / "place_candidates.json").read_text(encoding="utf-8"))


def stay_minutes(pace: str | None) -> int:
    return PACES.get(pace or "normal", PACES["normal"])


def _times(item: Item, state: TripState) -> tuple[datetime, datetime] | None:
    """앞뒤 일정으로 볼 시각(시작, 끝). 항공은 최신 도착(지연 알림 반영), 렌터카는 인수 시각, 약속·입장권은 머무는 시간까지."""
    if item.status == "cancelled":
        return None
    if item.type in schedule.TIMED and getattr(item, "at", None):
        return schedule._span(item, state)
    point = schedule._latest_after(state, item) if item.type == "flight" and getattr(item, "arrive", None) else getattr(item, "pickup_at", None) if item.type == "rental" else None
    if not point:
        return None
    t = schedule._local(point, state)
    return t, t


def _neighbors(state: TripState, start: datetime, end: datetime) -> tuple[Item | None, Item | None]:
    """바로 앞·뒤 일정. 같은 날이거나 자정을 끼고 이어진 것만 보고, 앞 일정이 없으면 숙소에서 출발한다고 본다."""
    timed = [(i, t) for i in state.items if (t := _times(i, state))
             and (start.date() in (t[0].date(), t[1].date())
                  or min(abs(schedule._mins(start, t[1])), abs(schedule._mins(t[0], end))) <= OVERNIGHT_MIN)]
    before = max(((i, t) for i, t in timed if as_utc(t[1]) <= as_utc(start)), key=lambda x: as_utc(x[1][1]), default=None)
    after = min(((i, t) for i, t in timed if as_utc(t[0]) >= as_utc(end)), key=lambda x: as_utc(x[1][0]), default=None)
    hotel = next((i for i in state.items if i.type == "hotel" and i.status != "cancelled"), None)
    return (before[0] if before else hotel), (after[0] if after else None)


def check_place(state: TripState, place: dict, start: datetime, stay: int, now: datetime) -> tuple[str | None, int | None]:
    """(못 가는 이유, 이동시간 합). 이유가 None이면 갈 수 있다. 이동시간을 하나라도 모르면 합은 None(그 방향은 막지 않는다).

    추천 목록과 추천을 고른 일정 추가(POST /items)가 같은 검사를 쓴다.
    """
    if start.weekday() in place.get("closed_weekdays", ()):  # shortcut: 매주 쉬는 요일만 본다, 공휴일 대체 휴관·매월 휴무는 휴무 날짜 자료가 생기면
        return f"{place['name']} 휴무일({'월화수목금토일'[start.weekday()]}요일)이라 갈 수 없어요.", None
    budget = state.traveler.get("place_budget") or "any"
    if TIERS.get(place.get("price_tier"), 0) > BUDGETS[budget]:  # 가격을 모르는 곳은 여기서 막지 않는다
        return f"{place['name']}의 가격대가 정해 둔 장소 예산을 넘어요.", None
    end = add_minutes(start, stay)
    item = Item(id="PLACE-CHECK", type="appointment", name=place["name"], at=start.isoformat(), duration_min=stay,
                **{k: place[k] for k in ("opens", "closes") if place.get(k)})
    copy = state.model_copy(deep=True)
    copy.items.append(item)
    # 체크인 마감은 기존 일정 편집에서는 경고지만, 추천은 마감을 넘기는 곳을 권하지 않는다
    if found := next((c for c in schedule.conflicts(copy, item, now) if c.blocking or c.kind == "hotel_deadline"), None):
        return found.step, None
    for flight in schedule._plan_flights(state):  # 그날 타고 오는 편이 아직 도착하기 전에는 갈 수 없다(#303 리뷰)
        arrival = schedule._local(schedule._latest_after(state, flight), state)
        planned = schedule._local(flight.arrive, state)  # 자정을 넘겨 늦어져도 원래 도착일부터 막는다. 그 전 여행일은 막지 않는다
        if planned.date() <= start.date() and as_utc(start) < as_utc(arrival):
            return f"{flight.display_name} 도착({arrival:%H:%M}) 전이라 갈 수 없어요.", None
    for other in state.items:  # 항공 도착·렌터카 인수 시각이 방문 중간에 있으면 못 간다
        if (t := _times(other, state)) and t[0] == t[1] and as_utc(start) < as_utc(t[0]) < as_utc(end):
            return f"{other.display_name}({t[0]:%H:%M}) 시각과 겹쳐요.", None
    buffer = state.traveler.get("buffer_min") or 0
    before, after = _neighbors(state, start, end)
    if before is None and after is None:
        return None, None
    total: int | None = 0
    for other, gap_of in ((before, lambda t: schedule._mins(start, t[1])), (after, lambda t: schedule._mins(t[0], end))):
        if other is None:
            continue
        minutes = place.get("travel_min", {}).get(other.id)
        times = _times(other, state)
        if minutes is None:  # 이동시간을 몰라도 사용자가 정한 여유는 지킨다
            if times and gap_of(times) < buffer:
                return f"{other.display_name}과 여유 {buffer}분이 들어갈 시간이 없어요.", None
            total = None
            continue
        if times and gap_of(times) < minutes + buffer:  # 숙소처럼 시각이 없는 출발점은 시간 차를 보지 않는다
            return f"{other.display_name}까지 이동 {minutes}분{'' if place.get('live') else '(가정)'}과 여유 {buffer}분이 들어갈 시간이 없어요.", None
        total = None if total is None else total + minutes
    return None, total


def taken(state: TripState) -> set[str]:
    """이미 일정에 넣은(취소하지 않은) 추천 장소."""
    return {pid for i in state.items if i.status != "cancelled" and (pid := getattr(i, "place_id", None))}


def recommend_places(state: TripState, at: datetime, now: datetime, data: dict[str, Any],
                     category: str | None = None) -> dict[str, Any]:
    """{places: 최대 3곳, reason: 없으면 '자료 없음', total: 살펴본 곳, available: 그중 조건에 맞는 곳}. at은 시간대가 있는 시각."""
    traveler = state.traveler
    interests = set(traveler.get("place_interests") or [])
    cap = BUDGETS[traveler.get("place_budget") or "any"]
    stay = stay_minutes(traveler.get("pace"))
    used = taken(state)
    start = schedule._local(at, state)
    assumed = data.get("travel_basis") == "assumed"

    pool = [p for p in data["places"] if (not category or p["category"] == category) and p["id"] not in used]
    picked = []
    for place in pool:
        tier = TIERS.get(place.get("price_tier"))
        if tier is None and traveler.get("place_budget") not in (None, "any") or (tier or 0) > cap:
            continue  # 가격을 모르면 '상관없어요'일 때만
        error, travel = check_place(state, place, start, stay, now)
        if error is None:
            picked.append((place, travel))

    # 이동시간을 아는 곳 → 이동시간 짧은 순 → id. 관심사는 종류마다 1곳씩 번갈아 앞에 두고 나머지는 뒤에 채운다
    picked.sort(key=lambda p: (p[1] is None, p[1] or 0, p[0]["id"]))
    seen = Counter()
    rounds = {}  # 관심사 종류 안에서 몇 번째인지
    for place, _ in picked:
        if place["category"] in interests:
            rounds[place["id"]] = seen[place["category"]]
            seen[place["category"]] += 1
    picked.sort(key=lambda p: rounds.get(p[0]["id"], len(data["places"])))  # 안정 정렬이라 같은 차례 안에서는 위 순서가 남는다
    places = [{"id": p["id"], "name": p["name"], "location": p["location"], "category": p["category"],
               "match": CATEGORY_LABELS[p["category"]] if p["category"] in interests else None,
               "price_tier": p.get("price_tier"), "duration_min": stay, "travel_min": travel,
               "travel_assumed": assumed and travel is not None, "source": p["source"]}
              for p, travel in picked[:LIMIT]]
    # 일정 추가 화면이 지금 고른 속도·예산을 같이 보여 준다(따로 묻지 않게)
    return {"places": places, "reason": None if places else NO_DATA, "total": len(pool), "available": len(picked),
            "pace": traveler.get("pace") or "normal", "place_budget": traveler.get("place_budget") or "any"}


def saved_label(category: str | None) -> str:
    """카카오 장소의 저장용 이름. 카카오는 장소 ID·URL만 저장을 허용한다(devtalk.kakao.com/t/149619)."""
    return f"카카오맵에서 고른 {CATEGORY_LABELS.get(category, '장소')}"


def is_kakao(item) -> bool:
    return str(getattr(item, "place_id", None) or "").startswith("KAKAO-")


def kakao_named(item) -> bool:
    """이름도 카카오가 준 것인가. 예약 메일이 이름을 바꿨거나 사용자가 직접 찾은(place_query) 일정은 글자가 같아도 그쪽이 붙인 이름이다."""
    return is_kakao(item) and getattr(item, "added_by", None) != "booking_mail" and not getattr(item, "place_query", None)


def unresolved(item) -> bool:
    """다시 연 여행에서 아직 카카오에 다시 물어보지 못한 장소. 저장용 이름으로 위치를 찾으면 엉뚱한 곳이 나온다."""
    return is_kakao(item) and not getattr(item, "kakao", None)


def find_place(data: dict[str, Any], place_id: str) -> dict | None:
    return next((p for p in data["places"] if p["id"] == place_id), None)
