"""실내 시설을 검색한다. 중심은 직전 일정 좌표(없으면 지역 대표 좌표). 일정명은 전송하지 않는다."""

import math
import os
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import httpx

from reroute import external
from reroute.pipeline.open_meteo import AREAS

URL = "https://places.googleapis.com/v1/places:searchNearby"
TYPES = {
    "museum": "박물관",
    "art_museum": "미술",
    "art_gallery": "미술",
    "aquarium": "수족관",
    "movie_theater": "영화",
    "library": "독서",
}
FIELDS = (
    "places.location,places.id,places.displayName,places.primaryType,places.googleMapsUri,"
    "places.businessStatus,places.currentOpeningHours,places.priceLevel,routingSummaries.legs.duration"
)
VISIT_MIN = {
    "museum": 60,
    "art_museum": 60,
    "art_gallery": 40,
    "aquarium": 90,
    "movie_theater": 150,
    "library": 40,
}


def today() -> date:
    return datetime.now(ZoneInfo("Asia/Seoul")).date()  # 서버 시간대(UTC)와 무관하게 서울 날짜


def enabled():
    return bool(os.getenv("REROUTE_GOOGLE_PLACES_KEY")) and external.allowed()


def _point(value):
    day = date(**value["date"])
    return day, f"{value.get('hour', 0):02d}:{value.get('minute', 0):02d}"


def radius_for(minutes: int) -> float:
    """빈 시간(분)으로 검색 반경(m). 차 평균 시속 30km로 최소 관람 40분을 뺀 편도 거리, 3~50km(구글 상한).
    다녀올 수 있는지는 실제 이동 시간과 관람 시간으로 다시 거른다."""
    return float(min(50000, max(3000, (minutes - 40) / 2 * 500)))


def search(area: str, day: date, center: dict | None = None, radius: float = 3000.0) -> list[dict] | None:
    """center가 없으면 지역 대표 좌표에서, 있으면 그 좌표(직전 일정 위치)에서 찾는다.
    거리순은 반경을 넓혀도 가장 가까운 몇 곳만 와서 쓰지 않는다(구글 기본: 인기순, 최대 20곳)."""
    if area not in AREAS or not enabled():
        return None
    lat, lon = AREAS[area]
    center = center or {"latitude": lat, "longitude": lon}
    payload = {
        "includedPrimaryTypes": list(TYPES),
        "languageCode": "ko",
        "maxResultCount": 20,
        "locationRestriction": {"circle": {"center": center, "radius": radius}},
        "routingParameters": {"origin": center, "travelMode": "DRIVE"},
    }
    headers = {
        "X-Goog-Api-Key": os.environ["REROUTE_GOOGLE_PLACES_KEY"],
        "X-Goog-FieldMask": FIELDS,
        "Content-Type": "application/json",
    }

    def fetch():
        try:
            return httpx.post(URL, headers=headers, json=payload, timeout=3).raise_for_status().json()
        except (httpx.HTTPError, ValueError):
            return None

    data = external.cached(("places", area, center["latitude"], center["longitude"], radius), fetch)  # 검색 중심별로, 날짜와 무관
    if not isinstance(data, dict):
        return None
    places, routes = data.get("places", []), data.get("routingSummaries", [])
    if isinstance(places, list) and routes == []:
        routes = [{} for _ in places]
    if (
        not isinstance(places, list)
        or not isinstance(routes, list)
        or len(places) != len(routes)
    ):
        return None
    # Google 영업시간은 이번 주 실제 날짜만 준다: 그보다 먼 날은 같은 요일 영업시간으로 추정하고 밝힌다
    estimated = day > today() + timedelta(days=6)
    rows = []
    for place, route in zip(places, routes, strict=True):
        try:
            kind = place["primaryType"]
            if place["businessStatus"] != "OPERATIONAL" or kind not in TYPES:
                continue
            minutes = None
            if isinstance(route, dict) and route.get("legs"):
                duration = route["legs"][0]["duration"]
                if not isinstance(duration, str) or not duration.endswith("s"):
                    continue
                minutes = math.ceil(float(duration[:-1]) / 60)
            for period in place["currentOpeningHours"]["periods"]:
                start, opens = _point(period["open"])
                end, closes = _point(period["close"])
                if start == end and (start.weekday() == day.weekday() if estimated else start == day):
                    rows.append(
                        {
                            "id": place["id"],
                            "coords": place.get("location"),
                            "kind": kind,
                            "name": place["displayName"]["text"],
                            "area": area,
                            "indoor": True,
                            "hours": {day.isoformat(): [opens, closes]},
                            "one_way_min": minutes,
                            "visit_min": VISIT_MIN[kind],
                            "price_krw": 0
                            if place.get("priceLevel") == "PRICE_LEVEL_FREE"
                            else None,
                            "tags": [TYPES[kind]],
                            "source": place["googleMapsUri"],
                            "example": False,
                            **({"hours_note": "영업시간은 같은 요일 기준(추정)"} if estimated else {}),
                        }
                    )
        except (KeyError, TypeError, ValueError, IndexError, OverflowError):
            continue
    return rows
