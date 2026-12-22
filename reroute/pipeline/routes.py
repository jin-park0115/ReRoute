"""날씨와 무관한 두 지점 사이 경로·운임 조회. 실패하면 None이고 시간이나 요금을 만들지 않는다.

좌표만 보낸다. 일정 이름과 사용자 정보는 보내지 않는다.
"""

import logging
import math
import os
import re
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import httpx

from reroute import external

GOOGLE = "https://routes.googleapis.com/directions/v2:computeRoutes"
KAKAO = "https://apis-navi.kakaomobility.com/v1/directions"
GOOGLE_TEXT = "https://places.googleapis.com/v1/places:searchText"
KAKAO_LOCAL = "https://dapi.kakao.com/v2/local/search/{}.json"
KAKAO_TRANSIT = "https://dapi.kakao.com/v2/routing/publictraffic"
KAKAO_FUTURE = "https://apis-navi.kakaomobility.com/v1/future/directions"
ERRORS = (httpx.HTTPError, KeyError, TypeError, AttributeError, ValueError, IndexError, OverflowError)
SOON = timedelta(minutes=10)  # 이보다 늦은 출발은 현재 교통이 아니라 출발 시각 예측으로 조회한다
TIMETABLE = timedelta(days=7)  # 이보다 먼 대중교통은 시간표가 없다(2027 출발은 빈 응답 확인): 같은 요일·시각으로 조회
SEOUL = ZoneInfo("Asia/Seoul")
NO_TIMETABLE = "막차·배차 확인 필요"  # 카카오맵 대중교통은 출발 시각을 받지 않는다


def allowed() -> bool:
    """CI에서는 끄고, 공개 배포는 하루 상한·캐시로 막는다(external 게이트)."""
    return external.allowed()


def clock() -> datetime:
    """실제 현재 시각. 시연 시계(now)는 2027년이라 '곧 출발'·시간표 판단은 이것으로 한다."""
    return datetime.now(UTC)


def _aware(at: datetime) -> datetime:
    return at if at.tzinfo else at.replace(tzinfo=SEOUL)  # 시간대 없는 일정 시각은 서울 시각으로 본다


def future(departure: datetime) -> bool:
    return _aware(departure) - clock() > SOON


def slot(departure: datetime) -> tuple:
    """캐시 키용 출발 구분: UTC 분(시간대가 달라도 겹치지 않게), 택시 예측 여부, 버스 대체 조회 시각."""
    at = _aware(departure)
    query, estimated = _timetable_departure(at)
    utc = lambda t: t.astimezone(UTC).strftime("%Y%m%d%H%M")
    return utc(at), future(at), utc(query) if estimated else None


def _timetable_departure(departure: datetime) -> tuple[datetime, bool]:
    """먼 출발이면 앞으로 7일 안의 같은 요일·같은 서울 시각으로 바꾼다. (조회 시각, 추정 여부)"""
    real = clock().astimezone(SEOUL)
    if _aware(departure) - real <= TIMETABLE:
        return departure, False
    local = _aware(departure).astimezone(SEOUL)
    at = real.replace(hour=local.hour, minute=local.minute, second=0, microsecond=0)
    at += timedelta(days=(local.weekday() - real.weekday()) % 7)
    return (at + timedelta(days=7) if at <= real else at), True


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


def _kakao_route(route: dict, detail: bool) -> dict:
    props = route["properties"]
    fare = (props.get("fare") or {}).get("value")
    out = {"mode": "대중교통", "minutes": _minutes(props["totalTime"]),
           "fare": fare if type(fare) is int and fare >= 0 else None, "basis": NO_TIMETABLE, "provider": "카카오맵"}
    if detail:
        out["kind"] = {"BUS": "버스", "SUBWAY": "지하철", "BUS_AND_SUBWAY": "버스+지하철"}.get(props.get("type"))
        out["steps"] = [{"line": (p.get("vehicles") or [{}])[0].get("name"),
                         "from": (p.get("stops") or [{}])[0].get("name"), "to": (p.get("stops") or [{}])[-1].get("name"),
                         "depart": None, "arrive": None}
                        for p in (step["properties"] for step in route["steps"]) if p["type"] != "WALKING"]
    return out


def _kakao_transit(origin: dict, destination: dict, detail: bool) -> dict | None:
    """카카오맵 대중교통(국내). 출발 시각을 넣을 수 없어 막차가 끊긴 시각에도 경로가 나온다. 탈 시각도 없다."""
    key = os.getenv("REROUTE_KAKAO_REST_KEY")
    if not key or not key.strip() or not allowed():
        return None
    if not external.spend():
        return _kakao_failed("하루 조회 상한")
    try:
        data = httpx.get(
            KAKAO_TRANSIT, headers={"Authorization": "KakaoAK " + key}, timeout=3,
            params={"start_x": origin["longitude"], "start_y": origin["latitude"],
                    "end_x": destination["longitude"], "end_y": destination["latitude"]},
        ).raise_for_status().json()
        if data["status"] != "OK":
            return _kakao_failed(f"status {str(data['status'])[:40]}")
        first, *rest = [_kakao_route(route, detail) for route in data["routes"]]
        # 첫 경로가 비싼 공항버스면 예산에 맞는 지하철이 있어도 빠지므로, 가장 싼 경로를 함께 넘긴다
        cheaper = [r for r in rest if r["fare"] is not None and (first["fare"] is None or r["fare"] < first["fare"])]
        if detail and cheaper:
            first["cheaper"] = min(cheaper, key=lambda r: (r["fare"], r["minutes"]))
        return first
    except httpx.HTTPStatusError as exc:
        # 카카오는 사용 한도를 넘겨도 400을 준다: 본문의 코드로만 구분된다(-10이 한도 초과, 12/22 실측)
        code = re.search(r'"code"\s*:\s*(-?\d+)', exc.response.text)
        return _kakao_failed(f"HTTP {exc.response.status_code}" + (f", 코드 {code[1]}" if code else ""))
    except ERRORS as exc:
        return _kakao_failed(type(exc).__name__)


def _kakao_failed(reason: str) -> None:
    """Google로 넘어간 이유를 서버 로그에 남긴다. 오류 메시지에는 좌표가 든 주소가 섞여 있어 종류만 쓴다."""
    logging.getLogger(__name__).warning("카카오맵 대중교통 실패, Google Routes로 조회 (%s)", reason)


def transit(origin: dict, destination: dict, departure: datetime, detail: bool = False) -> dict | None:
    """국내는 카카오맵을 먼저, 해외이거나 실패하면 Google Routes로 조회한다."""
    korea = all(33 <= p["latitude"] <= 39 and 124 <= p["longitude"] <= 132 for p in (origin, destination))
    return (_kakao_transit(origin, destination, detail) if korea else None) or _google_transit(
        origin, destination, departure, detail)


def _google_transit(origin: dict, destination: dict, departure: datetime, detail: bool) -> dict | None:
    """Google Routes 대중교통. 출발 시각 기준 시간표 예측이고 운임은 1인 KRW 정수일 때만 쓴다.
    detail이면 탈 노선·정류장·시각(steps)도 받는다. 실시간 지연은 반영하지 않는다.
    7일보다 먼 출발은 같은 요일·시각 시간표로 조회하고 기준에 '(추정)'을 밝힌다(steps도 그 날 시간표)."""
    key = os.getenv("REROUTE_GOOGLE_PLACES_KEY")
    if not key or not allowed() or not external.spend():  # 실제 요청 1회 = 상한 1회
        return None

    def point(coords):
        return {"location": {"latLng": coords}}

    query, estimated = _timetable_departure(_aware(departure))
    try:
        data = httpx.post(
            GOOGLE,
            headers={"X-Goog-Api-Key": key,
                     "X-Goog-FieldMask": "routes.duration,routes.travelAdvisory.transitFare"
                     + (",routes.legs.steps.transitDetails" if detail else "")},
            json={"origin": point(origin), "destination": point(destination),
                  "travelMode": "TRANSIT", "departureTime": query.isoformat()},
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
           "basis": "동일 요일·시각 시간표 기준(추정)" if estimated else "출발 시각 예측", "provider": "Google Routes"}
    if detail:
        out["steps"] = _transit_steps(route)
    return out


def taxi_summary(origin: dict, destination: dict, *, forecast: datetime | None = None) -> dict | None:
    """카카오 편도 원자료. 예측 시각을 지정하지 않으면 항상 조회 당시의 교통 기준이다."""
    key = os.getenv("REROUTE_KAKAO_REST_KEY")
    if not key or not key.strip() or not allowed() or not external.spend():
        return None

    def point(coords):
        return f"{coords['longitude']},{coords['latitude']}"

    params = {"origin": point(origin), "destination": point(destination), "summary": "true"}
    if forecast:
        params["departure_time"] = _aware(forecast).astimezone(SEOUL).strftime("%Y%m%d%H%M")
    try:
        route = httpx.get(
            KAKAO_FUTURE if forecast else KAKAO,
            headers={"Authorization": "KakaoAK " + key}, params=params, timeout=2,
        ).raise_for_status().json()["routes"][0]
        return route["summary"] if route.get("result_code", 0) == 0 else None
    except ERRORS:
        return None


def taxi(origin: dict, destination: dict, departure: datetime, now: datetime) -> dict | None:
    """시연 시계가 아닌 실제 현재 시각 기준으로 현재 교통과 미래 예측을 구분한다."""
    ahead = future(departure)
    summary = taxi_summary(origin, destination, forecast=departure if ahead else None)
    if not summary:
        return None
    try:
        minutes = _minutes(summary["duration"])
        given = summary.get("fare") or {}
        parts = (given.get("taxi"), given.get("toll"))
        fare = sum(parts) if all(type(x) is int and x >= 0 for x in parts) else None  # 누락은 0원이 아니라 미확인
    except ERRORS:
        return None
    return {"mode": "택시", "minutes": minutes, "fare": fare,
            "basis": "출발 시각 예측" if ahead else "조회 시점 교통", "provider": "카카오내비"}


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


def _kakao_matches(text: str, size: int, *, automatic=False):
    key = os.getenv("REROUTE_KAKAO_REST_KEY")
    if not key:
        return []
    for kind in ("address", "keyword"):  # 주소로 먼저, 없으면 장소명 검색
        if not external.spend(automatic=automatic):
            return []
        try:
            docs = httpx.get(KAKAO_LOCAL.format(kind), headers={"Authorization": "KakaoAK " + key},
                             params={"query": text, "size": size}, timeout=2).raise_for_status().json()["documents"]
            if docs:
                return docs[:size]
        except ERRORS:
            return []
    return []


def taxi_places(text: str, *, automatic=False) -> list[tuple[str, dict]]:
    """동명 지점은 주소를 함께 표시한다. 자동 검색은 별도 상한도 적용한다."""
    if not allowed() or not isinstance(text, str) or not 2 <= len(text) <= 200:
        return []
    found = []
    for doc in _kakao_matches(text, 5, automatic=automatic):
        try:
            name = doc.get("place_name")
            address = doc.get("road_address_name") or doc.get("address_name")
            label = " · ".join(v.strip() for v in (name, address) if isinstance(v, str) and v.strip())
            point = _coords(doc["y"], doc["x"])
            if label and point and 33 <= point["latitude"] <= 39 and 124 <= point["longitude"] <= 132:
                found.append((label, point))
        except ERRORS:
            continue
    return found


def _kakao_place(text: str):
    """좌표, 여러 곳이면 AMBIGUOUS, 못 찾거나 실패·키 없음이면 None."""
    docs = _kakao_matches(text, 2)
    if len(docs) > 1:
        return AMBIGUOUS
    try:
        return _coords(docs[0]["y"], docs[0]["x"]) if docs else None
    except ERRORS:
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
    """택시(카카오내비)를 먼저, 실패하거나 키가 없으면 대중교통. 날씨 카드와 일반 챗봇이 같이 쓴다."""
    if not allowed():
        return None
    # 조회 기준(현재 교통/예측, 시간표 대체)이 바뀌면 같은 출발이라도 캐시를 다시 쓰지 않는다
    key = ("leg", tuple(origin.values()), tuple(destination.values()), *slot(departure))
    # 택시 실패 후 대중교통까지 부르면 상한도 2회 센다(taxi·transit이 요청마다 spend)
    fetch = lambda: taxi(origin, destination, departure, now) or transit(origin, destination, departure)
    return external.cached(key, fetch, spend_once=False)


def leg_for_mode(origin: dict, destination: dict, departure: datetime, now: datetime,
                 mode: str, detail: bool = False) -> dict | None:
    """한 수단만 조회한다('taxi'|'transit'). 다른 수단으로 대신하지 않는다: 대중교통을 고른 사람에게 택시를 주지 않게."""
    if not allowed() or mode not in ("taxi", "transit"):
        return None
    key = ("leg", mode, detail, tuple(origin.values()), tuple(destination.values()), *slot(departure))
    fetch = ((lambda: taxi(origin, destination, departure, now)) if mode == "taxi"
             else (lambda: transit(origin, destination, departure, detail)))
    return external.cached(key, fetch, spend_once=False)


def road_segment(origin: dict, destination: dict) -> dict | None:
    """자동차 경로 좌표와 같은 응답에서 얻은 예상 시간·거리. 찾지 못하면 None(직선으로 대신하지 않는다)."""
    key = os.getenv("REROUTE_KAKAO_REST_KEY")
    if not key or not key.strip() or not allowed():
        return None

    def fetch():
        try:
            route = httpx.get(
                KAKAO, headers={"Authorization": "KakaoAK " + key}, timeout=3,
                params={"origin": f"{origin['longitude']},{origin['latitude']}",
                        "destination": f"{destination['longitude']},{destination['latitude']}"},
            ).raise_for_status().json()["routes"][0]
            if route.get("result_code", 0) != 0:
                return None
            xy = [v for section in route["sections"] for road in section["roads"] for v in road["vertexes"]]
            path = [[round(xy[i + 1], 5), round(xy[i], 5)] for i in range(0, len(xy) - 1, 2)]
            if not path:
                return None
            summary = route.get("summary") or {}
            leg = None
            if isinstance(summary, dict):
                seconds, meters = summary.get("duration"), summary.get("distance")
                if type(seconds) is int and 0 < seconds <= 86400:
                    leg = {"minutes": _minutes(seconds)}
                    if type(meters) is int and meters > 0:
                        leg["meters"] = meters
            return {"path": path, "leg": leg}
        except ERRORS:
            return None

    return external.cached(("road_segment", tuple(origin.values()), tuple(destination.values())), fetch)
