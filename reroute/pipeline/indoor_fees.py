"""공공데이터포털 전국박물관미술관정보표준데이터(15017323)의 성인 기본 관람료."""

from datetime import date
from functools import lru_cache
from math import cos, hypot, radians
from time import time

import httpx

SOURCE = "https://www.data.go.kr/data/15017323/standard.do"
BASE = "https://www.data.go.kr/download/"


@lru_cache(maxsize=1)
def _catalog(day: int):
    """공개 JSON 다운로드. 여행 정보는 보내지 않고 성공한 결과만 하루 단위로 재사용한다."""
    headers = {"Referer": SOURCE, "X-Requested-With": "XMLHttpRequest"}
    with httpx.Client(headers=headers, timeout=4) as client:
        meta = (
            client.get(BASE + "columList.json?pk=15017323&ext=JSON")
            .raise_for_status()
            .json()
        )
        table = meta["tableVO"]
        params = {
            "publicDataPk": 15017323,
            "colNmList": table["colNmList"],
            "totalCount": meta["totalCount"],
            "svcTableNm": table["svcTableNm"],
            "page": 1,
            "perPage": 10000,
        }
        rows = (
            client.get(BASE + "standard.json", params=params).raise_for_status().json()
        )
    if not isinstance(rows, list) or len(rows) != int(meta["totalCount"]):
        raise ValueError("incomplete museum data")
    catalog = {}
    for r in rows:
        if isinstance(r, dict) and isinstance(r.get("FCLTY_NM"), str):
            catalog.setdefault("".join(r["FCLTY_NM"].split()), []).append(r)
    return catalog


def enrich(rows, day):
    candidates = [
        r
        for r in rows
        if r.get("kind") in ("museum", "art_gallery", "art_museum") and r.get("coords")
    ]
    if not candidates:
        return
    try:
        catalog = _catalog(int(time() // 86400))
    except (httpx.HTTPError, ValueError, TypeError, KeyError):
        return
    for row in candidates:
        try:
            lat, lon = row["coords"]["latitude"], row["coords"]["longitude"]
            matches = [
                r
                for r in catalog.get("".join(row["name"].split()), [])
                if hypot(
                    lat - float(r["LATITUDE"]),
                    (lon - float(r["LONGITUDE"])) * cos(radians(lat)),
                )
                * 111320
                <= 150
            ]
            if len(matches) != 1:
                continue
            r = matches[0]
            stamp = date.fromisoformat(r["REFERENCE_DATE"])
            fee = r["ADULT_CHRGE"]
            if (
                not 0 <= (day - stamp).days <= 365
                or not fee.isdecimal()
                or (r.get("ETC_CHRGE_INFO") or "").strip()
            ):
                continue
            row.update(price_krw=None, admission=int(fee), fee_date=stamp.isoformat())
        except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
            continue
