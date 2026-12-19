"""지역 대표 좌표와 실내 후보 사이의 왕복 경로 추정."""

import math
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import httpx

from reroute import external

GOOGLE = "https://routes.googleapis.com/directions/v2:computeRoutes"
KAKAO = "https://apis-navi.kakaomobility.com/v1/directions"


def _transit(origin, destination, departure):
    def point(coords):
        return {"location": {"latLng": coords}}

    data = (
        httpx.post(
            GOOGLE,
            headers={
                "X-Goog-Api-Key": os.environ["REROUTE_GOOGLE_PLACES_KEY"],
                "X-Goog-FieldMask": "routes.duration,routes.travelAdvisory.transitFare",
            },
            json={
                "origin": point(origin),
                "destination": point(destination),
                "travelMode": "TRANSIT",
                "departureTime": departure.isoformat(),
            },
            timeout=2,
        )
        .raise_for_status()
        .json()
    )
    route = data["routes"][0]
    fare = route.get("travelAdvisory", {}).get("transitFare") or {}
    won = (
        int(fare["units"])
        if fare.get("currencyCode") == "KRW"
        and "units" in fare
        and not fare.get("nanos")
        else None
    )
    duration = route["duration"]
    if not duration.endswith("s"):
        raise ValueError
    return math.ceil(float(duration[:-1]) / 60), won


def _taxi(origin, destination, departure):
    def point(coords):
        return f"{coords['longitude']},{coords['latitude']}"

    route = (
        httpx.get(
            KAKAO,
            headers={
                "Authorization": "KakaoAK " + os.environ["REROUTE_KAKAO_REST_KEY"]
            },
            params={
                "origin": point(origin),
                "destination": point(destination),
                "summary": "true",
            },
            timeout=2,
        )
        .raise_for_status()
        .json()["routes"][0]["summary"]
    )
    return math.ceil(route["duration"] / 60), route["fare"]["taxi"] + route["fare"][
        "toll"
    ]


def enrich(rows, center, start):
    # 후보는 indoor_search.search(external.allowed 게이트)에서만 온다: 여기서는 상한과 캐시만 본다
    fresh = external.FRESH.get()

    def leg_once(leg, origin, destination, departure):
        key = (leg.__name__, tuple(origin.values()), tuple(destination.values()), departure.isoformat())
        result = external.cached(key, lambda: leg(origin, destination, departure), fresh)
        if result is None:  # 오늘 조회 한도: 값을 만들지 않고 이 후보를 건너뛴다
            raise ValueError
        return result

    def lookup(row):
        target = row["coords"]
        taxi = bool(os.getenv("REROUTE_KAKAO_REST_KEY"))
        leg = _taxi if taxi else _transit
        try:
            outbound, a = leg_once(leg, center, target, start)
            back, b = leg_once(
                leg, target, center, start + timedelta(minutes=outbound + row["visit_min"])
            )
            if not (0 < outbound <= 1440 and 0 < back <= 1440):
                return
            fare = a + b if all(type(x) is int and x >= 0 for x in (a, b)) else None
            admission = row.get("admission", row["price_krw"])
            row.update(
                one_way_min=outbound,
                return_min=back,
                mode="택시" if taxi else "대중교통",
                fare=fare,
                admission=admission,
                price_krw=admission + fare
                if admission is not None and fare is not None
                else None,
            )
        except (
            httpx.HTTPError,
            KeyError,
            TypeError,
            AttributeError,
            ValueError,
            IndexError,
            OverflowError,
        ):
            return

    candidates = [
        r
        for r in rows
        if r.get("coords") and (r["one_way_min"] is None or r.get("fee_date"))
    ][:3]
    if candidates:
        with ThreadPoolExecutor(max_workers=3) as pool:
            list(pool.map(lookup, candidates))
