"""장소 추천(#297)의 실제 검색. 카카오로 근처 장소를 찾고, 카카오 길찾기로 이동시간을, 구글로 영업시간·가격대를 확인한다.

갈 수 있는지(겹침·이동·영업시간)는 시연 목록과 같은 check_place가 판단한다. 확인 못 한 값은 만들지 않고 None으로 둔다.
좌표와 검색어만 보낸다. 일정 이름과 사용자 정보는 보내지 않는다.
직접 추가할 때는 사용자가 쓴 이름이나 주소를 그대로 찾는다(search).
"""

import math
import os
import re
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from hashlib import sha256
from itertools import chain, zip_longest
from time import monotonic

import httpx

from reroute import external
from reroute.agent.nearby_chat import AIRPORTS
from reroute.pipeline import routes
from reroute.tools import place_recommendations as rules
from reroute.tools import schedule
from reroute.tools.indoor import place_coords
from reroute.tools.timeutil import as_utc

# 관심사 → (검색어들, 카카오 업종 코드, 남길 분류). 분류를 안 보면 '산책로'에 게스트하우스, '체험관'에 다이어트 업체가 섞인다
SEARCH = {
    "history": (("박물관",), None, r"박물관|기념관|문화유적"),
    "art": (("미술관",), None, r"미술관|전시관|갤러리"),
    "cafe": (("카페",), "CE7", r"카페"),
    "food": (("맛집",), "FD6", r"^음식점 > (?!카페|간식|패스트푸드)"),
    "activity": (("아쿠아리움", "테마파크"), None, r"아쿠아리움|과학관|테마파크|동물원|체험여행|관광농원"),
    "shopping": (("시장", "소품샵"), None, r"시장|인테리어장식판매|기념품"),
    "sea": (("해수욕장",), None, r"해수욕장"),
    "nature": (("수목원", "공원"), None, r"^여행 > .*(?:공원|수목원|숲|계곡|산책)"),
}
DEFAULT = ("nature", "food", "cafe")  # 관심사를 안 골랐을 때. 8종류를 다 찾으면 호출이 많다
RADIUS = 20000  # 카카오 최대 반경(m)
# 항공편만 있으면 도착 도시의 시내에서 찾는다. 공항에서 찾으면 터미널 안 가게만 나온다
DOWNTOWN = {"CJU": ("제주 시내", {"latitude": 33.4996, "longitude": 126.5312}), "PUS": ("부산 시내", {"latitude": 35.1577, "longitude": 129.0592}),
            "GMP": ("서울 시내", {"latitude": 37.5663, "longitude": 126.9779}), "ICN": ("서울 시내", {"latitude": 37.5663, "longitude": 126.9779})}
BATCH, MAX_CHECKS = 3, 9
CLOSED = re.compile(r"휴관|휴업|휴무|폐관|폐업")
# 검색어가 지역 이름으로 시작하면("부산 해운대", "서울특별시 종로구 …") 여행 지역을 덧붙이지 않는다
REGION = re.compile(r"(?:서울|부산|대구|인천|광주|대전|울산|세종|경기|강원|충[청북남]|전[라북남]|경[상북남]|제주|서귀포|김포)"
                    r"(?:특별자치도|특별자치시|특별시|광역시|[북남]?도|시)?(?=\s|$)")
GOOGLE_FIELDS = ("places.displayName,places.location,places.businessStatus,places.regularOpeningHours.periods,"
                 "places.currentOpeningHours.periods,places.priceRange,places.priceLevel")
GOOGLE_PAUSE = 3600  # 구글 하루 한도를 넘기면 이만큼 쉬고 다시 물어본다
_FOUND: OrderedDict = OrderedDict()  # shortcut: 추천에서 고른 장소를 프로세스 메모리에 둔다, 여러 대로 늘리면 공유 저장소로
_paused = -math.inf


class Unavailable(Exception):
    """지도에 한 번도 연결하지 못했다. '근처에 없음'과 구분한다."""


def enabled() -> bool:
    return bool((os.getenv("REROUTE_KAKAO_REST_KEY") or "").strip()) and external.allowed() and os.getenv("REROUTE_PLACES_LIVE") != "0"


def _ask(kind, **params) -> list[dict]:
    return httpx.get(routes.KAKAO_LOCAL.format(kind), params=params, timeout=3,
                     headers={"Authorization": "KakaoAK " + os.environ["REROUTE_KAKAO_REST_KEY"]},
                     ).raise_for_status().json()["documents"]


def _kakao(query, center, group):
    params = {"query": query, "x": center["longitude"], "y": center["latitude"], "radius": RADIUS, "size": 15,
              **({"category_group_code": group} if group else {})}

    def fetch():
        try:
            return _ask("keyword", **params)
        except routes.ERRORS:
            return None

    return external.cached(("kakao_places", query, group, *center.values()), fetch)


def _spot(doc) -> dict | None:
    try:
        address = doc.get("road_address_name") or doc["address_name"]
        # 주소 검색 결과에는 ID가 없다. 다시 찾을 때 같은 곳인지 맞춰 볼 표시로 주소의 해시를 쓴다
        spot_id = doc.get("id") or "ADDR-" + sha256(address.encode()).hexdigest()[:16]
        coords = routes._coords(doc["y"], doc["x"])
        return coords and {"id": "KAKAO-" + spot_id, "name": doc.get("place_name") or address, "location": address, "coords": coords}
    except routes.ERRORS:
        return None


def _spots(text: str) -> list[dict] | None:
    """이름이나 주소로 찾은 곳. 숫자가 있으면 주소로 먼저 찾는다. 연결하지 못했거나 하루 상한이면 None."""
    def fetch():
        found = []
        for kind in ("address", "keyword") if re.search(r"\d", text) else ("keyword",):
            if not external.spend():
                return None
            try:
                found = [spot for doc in _ask(kind, query=text, size=15) if (spot := _spot(doc))]
            except routes.ERRORS:
                return None
            if found:
                break
        return found

    return external.cached(("kakao_spots", text), fetch, spend_once=False)


def search(query: str, area: str = "") -> dict:
    """직접 추가할 장소 최대 5곳. 여행 지역(area)에서 먼저 찾고 없으면 전국에서 찾는다.
    돌려주는 query는 실제로 찾은 말이다. 일정에 저장했다가 그대로 다시 찾는다."""
    tries = [("", query)]
    if area and not REGION.match(query):
        tries.insert(0, (area, f"{area} {query}"))
    for where, text in tries:
        found = _spots(text)
        if found is None:
            raise Unavailable
        if found:
            break
    found = sorted(found, key=lambda p: p["name"].replace(" ", "") != query.replace(" ", ""))  # 이름이 똑같은 곳을 맨 위로
    return {"places": [{"id": p["id"], "name": p["name"], "address": p["location"]} for p in found[:5]], "query": text, "area": where}


def spot(place_id: str, query: str) -> dict | None:
    """검색 결과에서 고른 곳. 방금 찾은 말이면 캐시에서 꺼낸다."""
    return next((p for p in _spots(query) or [] if p["id"] == place_id), None)


def _candidates(category, center) -> list[dict] | None:
    queries, group, keep = SEARCH[category]
    answers = [_kakao(q, center, group) for q in queries]
    if all(a is None for a in answers):
        return None
    out = {}
    for doc in chain.from_iterable(zip_longest(*(a or [] for a in answers))):  # 검색어마다 번갈아
        try:
            if not doc or not re.search(keep, doc["category_name"]) or CLOSED.search(doc["place_name"]):
                continue
            brand = doc["category_name"].split(" > ")[-1]  # 프랜차이즈는 마지막 분류가 상호다(스타벅스)
            if category in ("cafe", "food") and brand != "카페" and doc["place_name"].startswith(brand):
                continue
            if any(doc["place_name"].startswith(p["name"] + " ") for p in out.values()):  # 같은 곳의 부속 시설
                continue
            coords = place_coords({"latitude": float(doc["y"]), "longitude": float(doc["x"])})
            if coords:
                out["KAKAO-" + doc["id"]] = {
                    "id": "KAKAO-" + doc["id"], "name": doc["place_name"], "category": category, "coords": coords,
                    "location": doc.get("road_address_name") or doc["address_name"], "source": doc["place_url"], "live": True}
        except routes.ERRORS:
            continue
    return list(out.values())


def _km(a, b) -> float:
    lat = math.radians((a["latitude"] + b["latitude"]) / 2)
    return math.hypot(a["latitude"] - b["latitude"], (a["longitude"] - b["longitude"]) * math.cos(lat)) * 111.2


def _plain(name):
    return re.sub(r"\W", "", name).lower()


def _bare(name, place) -> str:
    """이름 앞의 지역명(부산, 제주특별자치도…)만 뗀다. 별관·지점처럼 다른 곳을 뜻하는 말은 남긴다."""
    words = [_plain(w) for w in place["location"].split()[:3]]
    words += [re.sub(r"(특별자치도|특별자치시|특별시|광역시|시|군|구|읍|면|동)$", "", w) for w in words]
    name = _plain(name)
    while word := next((w for w in sorted(words, key=len, reverse=True) if len(w) > 1 and name.startswith(w) and name != w), None):
        name = name[len(word):]
    return name


def _google(place, fresh=False) -> dict | None:
    """이름과 위치가 모두 맞는 구글 장소가 하나로 정해질 때만 쓴다. 다른 곳의 영업시간을 붙이지 않는다.
    fresh: 저장 직전에는 캐시를 건너뛰고 새로 묻는다. 새로 못 받으면 추천 때 받은 값으로 검사한다."""
    key = (os.getenv("REROUTE_GOOGLE_PLACES_KEY") or "").strip()
    if not key:
        return None

    def fetch():
        global _paused
        if monotonic() - _paused < GOOGLE_PAUSE or not external.spend():
            return None
        try:
            r = httpx.post(routes.GOOGLE_TEXT, timeout=3, headers={"X-Goog-Api-Key": key, "X-Goog-FieldMask": GOOGLE_FIELDS},
                           json={"textQuery": place["name"], "languageCode": "ko", "pageSize": 3,
                                 "locationBias": {"circle": {"center": place["coords"], "radius": 500}}})
            if r.status_code == 429:
                _paused = monotonic()
            return r.raise_for_status().json().get("places", [])
        except routes.ERRORS:
            return None

    mine, same = _bare(place["name"], place), []
    slot = ("google_place", place["id"])
    rows = external.cached(slot, fetch, fresh, spend_once=False)
    if rows is None and fresh:
        rows = external.cached(slot, lambda: None, False, spend_once=False)
    for found in rows or []:
        try:
            if _bare(found["displayName"]["text"], place) == mine:
                same.append((_km(place["coords"], found["location"]), found))
        except routes.ERRORS:
            continue
    close = [found for far, found in same if far <= 0.15]
    if not close and place["category"] in ("sea", "nature"):  # 해변·공원은 지도마다 찍는 점이 멀다
        close = [found for far, found in same if far <= 1.5]
    return close[0] if len(close) == 1 else None


def _hours(found, start: datetime, stay: int) -> dict:
    """방문 날짜의 영업시간. 일주일 안이면 이번 주(임시 휴무 반영), 그보다 멀면 평소 요일 기준."""
    ahead = (start.date() - datetime.now(start.tzinfo).date()).days
    known = found.get("currentOpeningHours") if 0 <= ahead <= 6 else None
    periods = (known or found.get("regularOpeningHours") or {}).get("periods")
    if not periods:
        return {}
    try:
        if len(periods) == 1 and "close" not in periods[0]:
            return {"hours_known": True}  # 24시간
        spans = []
        for p in periods:
            if p["open"]["day"] != (start.weekday() + 1) % 7:  # 구글은 일요일이 0
                continue
            clock = lambda t: f"{t.get('hour', 0):02d}:{t.get('minute', 0):02d}"
            # shortcut: 자정을 넘겨 머무는 방문은 못 간다고 본다, 심야 일정을 추천하게 되면 날짜까지 비교
            spans.append((clock(p["open"]), clock(p["close"]) if p["close"]["day"] == p["open"]["day"] else "23:59"))
        if not spans:
            return {"hours_known": True, "closed_weekdays": [start.weekday()]}
        arrive, leave = f"{start:%H:%M}", f"{start + timedelta(minutes=stay):%H:%M}"
        fits = next((s for s in spans if s[0] <= arrive and leave <= s[1]), spans[0])  # 쉬는 시간이 있으면 구간이 여럿
        return {"hours_known": True, "opens": fits[0], "closes": fits[1]}
    except routes.ERRORS:
        return {}


def _tier(found) -> str | None:
    """원화 가격 범위가 있을 때만 가격대를 말한다. 구글의 '저렴함' 표시는 금액이 아니라 쓰지 않는다."""
    try:
        if found.get("priceLevel") == "PRICE_LEVEL_FREE":
            return "low"
        top = found["priceRange"]["endPrice"]
        return None if top["currencyCode"] != "KRW" else "low" if int(top["units"]) <= 10000 else "mid" if int(top["units"]) <= 30000 else "high"
    except routes.ERRORS:
        return None


def _airport(item) -> str | None:
    """바로 앞뒤 일정으로 볼 때 항공은 도착지다."""
    return getattr(item, "arrival_airport", None) or getattr(item, "location", None)


def _point(item) -> dict | None:
    if item.type == "flight":
        return AIRPORTS[_airport(item)][1] if _airport(item) in AIRPORTS else None
    return place_coords(getattr(item, "place_coords", None)) or routes.point(item)


def _center(state, start, stay, near) -> tuple[str, dict] | None:
    """(기준 이름, 좌표). 입력한 지역 → 바로 앞뒤 일정 → 시각이 가장 가까운 일정 순."""
    if near:
        docs = routes._kakao_matches(near, 1)
        try:
            return near, {"latitude": float(docs[0]["y"]), "longitude": float(docs[0]["x"])}
        except routes.ERRORS:
            return None
    alive = [i for i in state.items if i.status != "cancelled"]
    gap = lambda i: abs((as_utc(t[0]) - as_utc(start)).total_seconds()) if (t := rules._times(i, state)) else math.inf
    for item in (*rules._neighbors(state, start, start + timedelta(minutes=stay)), *sorted(alive, key=gap)):
        if item and (point := _point(item)):
            return DOWNTOWN[_airport(item)] if item.type == "flight" else (item.display_name, point)
    return None


def verify(state, place, start, stay, now, *, fresh=False) -> tuple[str | None, int | None, dict]:
    """(못 가는 이유, 이동시간 합, 이동시간·영업시간을 채운 장소). 추천과 일정 추가가 같이 쓴다."""
    place = {k: v for k, v in place.items() if k not in ("travel_min", "opens", "closes", "closed_weekdays", "hours_known", "price_tier")}
    before, after = rules._neighbors(state, start, start + timedelta(minutes=stay))
    ends = [(i.id, p, i is after) for i in (before, after) if i and (p := _point(i))]
    # 직선거리를 고속도로 최고 속도(시속 120km)로 가도 늦는 곳은 조회하지 않고 뺀다
    rough = place | {"travel_min": {i: int(_km(p, place["coords"]) / 120 * 60) for i, p, _ in ends}}
    if error := rules.check_place(state, rough, start, stay, now)[0]:
        return error, None, place
    found = _google(place, fresh)
    if found:
        if found.get("businessStatus") not in (None, "OPERATIONAL"):
            return f"{place['name']}은 지금 영업하지 않아요.", None, place
        place |= _hours(found, start, stay) | {"price_tier": _tier(found)}
    travel = {}
    for other, point, leaving in ends:
        way = (place["coords"], point) if leaving else (point, place["coords"])
        leg = (routes.road_segment(*way) or {}).get("leg")
        if leg:
            travel[other] = leg["minutes"]
    place["travel_min"] = travel
    return (*rules.check_place(state, place, start, stay, now), place)


def recommend(state, at: datetime, now: datetime, category: str | None = None, near: str | None = None) -> dict:
    traveler = state.traveler
    interests = set(traveler.get("place_interests") or [])
    stay = rules.stay_minutes(traveler.get("pace"))
    start = schedule._local(at, state)
    out = {"places": [], "reason": None, "total": 0, "checked": 0, "live": True, "area": None, "need_area": False,
           "pace": traveler.get("pace") or "normal", "place_budget": traveler.get("place_budget") or "any"}
    # 그 시각에 다른 일정이 있으면 어디든 못 간다: 검색하지 않는다
    if error := rules.check_place(state, {"name": "추천 장소"}, start, stay, now)[0]:
        return out | {"reason": error}
    center = _center(state, start, stay, near)
    if center is None:
        return out | {"need_area": True, "reason": f"'{near}'을(를) 찾지 못했어요. 도시나 동네 이름으로 써 주세요." if near else None}
    out["area"], point = center
    if not (33 <= point["latitude"] <= 39 and 124 <= point["longitude"] <= 132):
        return out | {"reason": "아직 국내 장소만 찾을 수 있어요."}

    kinds = [category] if category else [c for c in rules.CATEGORIES if c in interests] or list(DEFAULT)
    with ThreadPoolExecutor(max_workers=8) as pool:
        lists = list(pool.map(lambda c: _candidates(c, point), kinds))
        if all(rows is None for rows in lists):
            raise Unavailable
        used, pool_ = rules.taken(state), {}
        for place in chain.from_iterable(zip_longest(*(rows or [] for rows in lists))):  # 관심사마다 한 곳씩 번갈아
            if place and place["id"] not in used:
                pool_.setdefault(place["id"], place)
        queue, picked = list(pool_.values()), []
        out["total"] = len(queue)
        for i in range(0, min(len(queue), MAX_CHECKS), BATCH):
            batch = queue[i:i + BATCH]
            for error, travel, place in pool.map(lambda p: verify(state, p, start, stay, now), batch):
                out["checked"] += 1
                if error is None:  # 가격을 모르면 빼지 않고 '가격 정보 없음'으로 보여 준다
                    picked.append((place, travel))
            if len(picked) >= rules.LIMIT:
                break
    for place, travel in picked[:rules.LIMIT]:
        _FOUND[place["id"]] = place
        _FOUND.move_to_end(place["id"])
        out["places"].append({
            **{k: place[k] for k in ("id", "name", "location", "category", "source")},
            "match": rules.CATEGORY_LABELS[place["category"]] if place["category"] in interests else None,
            "price_tier": place.get("price_tier"), "duration_min": stay, "travel_min": travel, "travel_assumed": False,
            "opens": place.get("opens"), "closes": place.get("closes"), "hours_known": place.get("hours_known", False)})
    while len(_FOUND) > 500:
        _FOUND.popitem(last=False)
    return out | {"reason": None if out["places"] else rules.NO_DATA}


def find(place_id: str) -> dict | None:
    return _FOUND.get(place_id)


def relive(state) -> bool:
    """다시 연 여행의 카카오 장소를 실시간으로 다시 찾는다. 저장된 것은 ID와 우리 검색 조건(종류·지역 또는 직접 찾은 말)뿐이다.
    지도에 연결하지 못한 곳이 있으면 True(나중에 다시 묻는다).
    shortcut: 카카오에는 ID 조회가 없어 같은 조건으로 검색해 ID를 맞춘다. 검색에 안 나오면 저장용 이름으로 남는다."""
    lost = [i for i in state.items
            if i.status != "cancelled" and not getattr(i, "relocated", False) and rules.unresolved(i)]
    texts = list({i.place_query for i in lost if getattr(i, "place_query", None)})
    with ThreadPoolExecutor(max_workers=8) as pool:  # 여행 잠금을 쥔 채라 한꺼번에 묻는다
        spots = dict(zip(texts, pool.map(_spots, texts), strict=True))
    failed = False
    for item in lost:
        place, category = find(item.place_id), getattr(item, "place_category", None)
        if query := getattr(item, "place_query", None):
            rows = spots[query]
        elif place is None and category in SEARCH:
            center = _center(state, schedule._local(item.at, state), item.duration_min, getattr(item, "place_near", None))
            rows = center and _candidates(category, center[1])
        else:
            rows = []
        failed |= rows is None
        if place := place or next((p for p in rows or [] if p["id"] == item.place_id), None):
            if rules.kakao_named(item):  # 예약 메일이나 사용자가 붙인 이름은 그대로 둔다
                item.name = place["name"]
            item.location = place["location"]
            item.coords = item.place_coords = place["coords"]
            item.kakao = {"name": place["name"], "location": place["location"]}
    return failed
