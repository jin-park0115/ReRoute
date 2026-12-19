"""날씨와 무관한 두 지점 사이 경로·운임 조회. 실패하면 None이고 시간이나 요금을 만들지 않는다.

좌표만 보낸다. 일정 이름과 사용자 정보는 보내지 않는다.
"""

import math
import os
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import httpx

from reroute import external

GOOGLE = "https://routes.googleapis.com/directions/v2:computeRoutes"
KAKAO = "https://apis-navi.kakaomobility.com/v1/directions"
GOOGLE_TEXT = "https://places.googleapis.com/v1/places:searchText"
KAKAO_LOCAL = "https://dapi.kakao.com/v2/local/search/{}.json"
KAKAO_FUTURE = "https://apis-navi.kakaomobility.com/v1/future/directions"
ERRORS = (httpx.HTTPError, KeyError, TypeError, AttributeError, ValueError, IndexError, OverflowError)
SOON = timedelta(minutes=10)  # 이보다 늦은 출발은 현재 교통이 아니라 출발 시각 예측으로 조회한다


def allowed() -> bool:
    """CI에서는 끄고, 공개 배포에서는 시연 암호가 맞은 요청에서만 연다(external 게이트)."""
    return external.allowed()


def _minutes(value: float) -> int:
    minutes = math.ceil(value / 60)
    if not 0 < minutes <= 1440:
        raise ValueError("경로 시간 범위 오류")
    return minutes


def _transit_steps(route: dict) -> list[dict]:
    """탈 노선·정류장·시각. 도보 구간은 빼고, 없는 값은 만들지 않는다(빈 문자열·None 그대로)."""
    steps = []
    for leg in route.get("legs") or []:
        for step in leg.get("steps") or []:
            if not (t := step.get("transitDetails")):
                continue
            stops, line = t.get("stopDetails") or {}, t.get("transitLine") or {}
            steps.append({
                "line": line.get("nameShort") or line.get("name"),
                "from": (stops.get("departureStop") or {}).get("name"),
                "to": (stops.get("arrivalStop") or {}).get("name"),
                "depart": stops.get("departureTime"),
                "arrive": stops.get("arrivalTime"),
            })
    return steps


def transit(origin: dict, destination: dict, departure: datetime, detail: bool = False) -> dict | None:
    """Google Routes 대중교통. 출발 시각 기준 시간표 예측이고 운임은 1인 KRW 정수일 때만 쓴다.
    detail이면 탈 노선·정류장·시각(steps)도 받는다. 실시간 지연은 반영하지 않는다."""
    key = os.getenv("REROUTE_GOOGLE_PLACES_KEY")
    if not key or not allowed() or not external.spend():  # 실제 요청 1회 = 상한 1회
        return None

    def point(coords):
        return {"location": {"latLng": coords}}

    try:
        data = httpx.post(
            GOOGLE,
            headers={"X-Goog-Api-Key": key,
                     "X-Goog-FieldMask": "routes.duration,routes.travelAdvisory.transitFare"
                     + (",routes.legs.steps.transitDetails" if detail else "")},
            json={"origin": point(origin), "destination": point(destination),
                  "travelMode": "TRANSIT", "departureTime": departure.isoformat()},
            timeout=2,
        ).raise_for_status().json()
        route = data["routes"][0]
        fare = route.get("travelAdvisory", {}).get("transitFare") or {}
        won = (int(fare["units"]) if fare.get("currencyCode") == "KRW" and "units" in fare
               and not fare.get("nanos") else None)
        duration = route["duration"]
        if not duration.endswith("s"):
            raise ValueError("경로 시간 형식 오류")
        minutes = _minutes(float(duration[:-1]))
    except ERRORS:
        return None
    out = {"mode": "대중교통", "minutes": minutes, "fare": won if won is None or won >= 0 else None,
           "basis": "출발 시각 예측", "provider": "Google Routes"}
    if detail:
        out["steps"] = _transit_steps(route)
    return out


def taxi(origin: dict, destination: dict, departure: datetime, now: datetime) -> dict | None:
    """카카오 자동차 길찾기. 곧 출발하면 현재 교통, 아니면 미래 운행 정보로 예측한다. 택시비+통행료."""
    key = os.getenv("REROUTE_KAKAO_REST_KEY")
    if not key or not allowed() or not external.spend():
        return None

    def point(coords):
        return f"{coords['longitude']},{coords['latitude']}"

    future = departure - now > SOON
    params = {"origin": point(origin), "destination": point(destination), "summary": "true"}
    if future:
        params["departure_time"] = departure.astimezone(ZoneInfo("Asia/Seoul")).strftime("%Y%m%d%H%M")
    try:
        summary = httpx.get(
            KAKAO_FUTURE if future else KAKAO,
            headers={"Authorization": "KakaoAK " + key}, params=params, timeout=2,
        ).raise_for_status().json()["routes"][0]["summary"]
        minutes = _minutes(summary["duration"])
        given = summary.get("fare") or {}
        parts = (given.get("taxi"), given.get("toll", 0))
        fare = sum(parts) if all(type(x) is int and x >= 0 for x in parts) else None  # 누락은 0원이 아니라 미확인
    except ERRORS:
        return None
    return {"mode": "택시", "minutes": minutes, "fare": fare,
            "basis": "출발 시각 예측" if future else "현재 교통", "provider": "카카오내비"}


def point(item) -> dict | None:
    """일정에 저장된 좌표만 쓴다. 장소 이름으로 좌표를 추측하지 않는다."""
    coords = getattr(item, "coords", None) or {}
    lat = coords.get("latitude", getattr(item, "lat", None)) if isinstance(coords, dict) else None
    lon = coords.get("longitude", getattr(item, "lng", None)) if isinstance(coords, dict) else None
    if type(lat) in (int, float) and type(lon) in (int, float) and -90 <= lat <= 90 and -180 <= lon <= 180:
        return {"latitude": float(lat), "longitude": float(lon)}
    return None




AMBIGUOUS = "ambiguous"


def _coords(lat, lon):
    lat, lon = float(lat), float(lon)
    return {"latitude": lat, "longitude": lon} if -90 <= lat <= 90 and -180 <= lon <= 180 else None


def _kakao_place(text: str):
    """좌표, 여러 곳이면 AMBIGUOUS, 못 찾거나 실패·키 없음이면 None."""
    key = os.getenv("REROUTE_KAKAO_REST_KEY")
    if not key:
        return None
    for kind in ("address", "keyword"):  # 주소로 먼저, 없으면 장소명 검색
        if not external.spend():
            return None
        try:
            docs = httpx.get(KAKAO_LOCAL.format(kind), headers={"Authorization": "KakaoAK " + key},
                             params={"query": text, "size": 2}, timeout=2).raise_for_status().json()["documents"]
            if len(docs) > 1:
                return AMBIGUOUS
            if docs:
                return _coords(docs[0]["y"], docs[0]["x"])
        except ERRORS:
            return None
    return None


def _google_place(text: str):
    key = os.getenv("REROUTE_GOOGLE_PLACES_KEY")
    if not key or not external.spend():
        return None
    try:
        places = httpx.post(GOOGLE_TEXT, headers={"X-Goog-Api-Key": key, "X-Goog-FieldMask": "places.location"},
                            json={"textQuery": text, "languageCode": "ko", "pageSize": 2},
                            timeout=2).raise_for_status().json().get("places", [])
        if len(places) > 1:
            return AMBIGUOUS
        return _coords(places[0]["location"]["latitude"], places[0]["location"]["longitude"]) if places else None
    except ERRORS:
        return None


def _geocode(text: str) -> dict | None:
    """카카오 로컬 → 안 되면 Google 텍스트 검색. 결과가 정확히 한 곳일 때만 쓴다."""
    if not allowed():
        return None
    found = _kakao_place(text)
    if found is None:
        found = _google_place(text)
    return None if found == AMBIGUOUS else found


def geocode(text) -> dict | None:
    """예약 메일의 주소를 카카오 로컬 검색으로 좌표로 바꾼다. 실패·동명 여러 곳이면 None. 주소 글자만 보낸다."""
    text = text.strip() if isinstance(text, str) else ""
    if not 4 <= len(text) <= 200 or not allowed():
        return None
    # 상한은 카카오·Google 실제 요청마다 센다. 결과는 공통 캐시(10분)에만 둔다
    return external.cached(("geocode", text), lambda: _geocode(text), spend_once=False)


def leg(origin: dict, destination: dict, departure: datetime, now: datetime) -> dict | None:
    """택시(카카오)를 먼저, 실패하거나 키가 없으면 대중교통. 날씨 카드와 일반 챗봇이 같이 쓴다."""
    if not allowed():
        return None
    key = ("leg", tuple(origin.values()), tuple(destination.values()), departure.strftime("%Y%m%d%H%M"))
    # 택시 실패 후 대중교통까지 부르면 상한도 2회 센다(taxi·transit이 요청마다 spend)
    fetch = lambda: taxi(origin, destination, departure, now) or transit(origin, destination, departure)
    return external.cached(key, fetch, spend_once=False)


def leg_for_mode(origin: dict, destination: dict, departure: datetime, now: datetime,
                 mode: str, detail: bool = False) -> dict | None:
    """한 수단만 조회한다('taxi'|'transit'). 다른 수단으로 대신하지 않는다: 대중교통을 고른 사람에게 택시를 주지 않게."""
    if not allowed() or mode not in ("taxi", "transit"):
        return None
    key = ("leg", mode, detail, tuple(origin.values()), tuple(destination.values()), departure.strftime("%Y%m%d%H%M"))
    fetch = ((lambda: taxi(origin, destination, departure, now)) if mode == "taxi"
             else (lambda: transit(origin, destination, departure, detail)))
    return external.cached(key, fetch, spend_once=False)
