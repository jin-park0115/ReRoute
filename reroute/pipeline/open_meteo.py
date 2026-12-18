"""Open-Meteo 시간별 강수·바람 예보. 공개된 지역별 좌표만 전송한다."""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from uuid import uuid4

import httpx

from reroute.tools.timeutil import as_utc
from reroute.tools.weather import Forecast
from reroute.types import Event, Item, TripState

URL = "https://api.open-meteo.com/v1/forecast"
AREAS = {
    "제주 애월": (33.46, 126.32), "제주시": (33.50, 126.53), "서귀포": (33.25, 126.56),
    "제주 성산": (33.46, 126.94), "서울": (37.57, 126.98), "부산": (35.18, 129.08),
    "일본 도쿄": (35.68, 139.69), "일본 오사카": (34.69, 135.50), "일본 교토": (35.01, 135.77),
    "일본 후쿠오카": (33.59, 130.40), "일본 삿포로": (43.06, 141.35), "일본 나하": (26.21, 127.68),
}
UNITS = {"precipitation_probability": "%", "precipitation": "mm", "wind_speed_10m": "m/s", "wind_gusts_10m": "m/s"}
INTERVAL = timedelta(minutes=30)
HORIZON = timedelta(days=7)


def fetch(area: str) -> Forecast:
    """현지 날짜 경계와 무관하게 UTC로 읽는다. 조회 시각은 공급자의 발표 시각과 구분한다."""
    lat, lon = AREAS[area]
    response = httpx.get(URL, params={
        "latitude": lat, "longitude": lon, "hourly": ",".join(UNITS),
        "wind_speed_unit": "ms", "precipitation_unit": "mm",
        "timezone": "GMT", "forecast_days": 9,
    }, timeout=8, follow_redirects=False)
    response.raise_for_status()
    data = response.json()
    if data["utc_offset_seconds"] != 0 or any(data["hourly_units"][k] != v for k, v in UNITS.items()):
        raise ValueError("예보의 시간대 또는 확률 단위를 확인해 주세요.")
    if not (abs(data["latitude"] - lat) <= 0.5 and abs(data["longitude"] - lon) <= 0.5):
        raise ValueError("예보 지역이 일치하지 않아요.")
    # 강수량과 돌풍은 직전 한 시간, 풍속은 정각 순간값이다. 같은 구간의 시작 풍속을 붙인다.
    hourly = data["hourly"]
    times = [datetime.fromisoformat(t) for t in hourly["time"]]
    wind = dict(zip(times, hourly["wind_speed_10m"], strict=True))
    metrics = []
    for t, mm, gust in zip(times, hourly["precipitation"], hourly["wind_gusts_10m"], strict=True):
        speed = wind.get(t - timedelta(hours=1))
        metrics.append(None if None in (mm, speed, gust) else
                       {"precipitation_mm": mm, "wind_ms": speed, "gust_ms": gust})
    return Forecast.parse({"area": area, "timezone": "UTC", "issued_at": datetime.now(UTC),
                           "hourly": {**hourly, "metrics": metrics}})


@dataclass
class Entry:
    forecast: Forecast | None
    retry_at: datetime


class Cache:
    """감시 스레드 한 개에서만 읽는다. 같은 지역의 성공과 실패를 여행 간에 공유한다."""

    def __init__(self):
        self.entries: dict[str, Entry] = {}
        self.blocked_until = datetime.min.replace(tzinfo=UTC)

    def read(self, area: str, now: datetime) -> Entry:
        entry = self.entries.get(area)
        if entry and now < entry.retry_at:
            return entry
        if now < self.blocked_until:
            return Entry(None, self.blocked_until)
        try:
            entry = Entry(fetch(area), now + INTERVAL)
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code == 429:
                delay = exc.response.headers.get("Retry-After", "")
                seconds = int(delay) if delay.isdigit() and len(delay) < 9 else 0
                self.blocked_until = now + max(INTERVAL, timedelta(seconds=seconds))
                return Entry(None, self.blocked_until)
            entry = Entry(None, now + timedelta(minutes=10))
        except (httpx.HTTPError, ValueError, TypeError, KeyError, AttributeError, OverflowError):
            entry = Entry(None, now + timedelta(minutes=10))
        self.entries[area] = entry
        return entry


def event_for(state: TripState, item: Item, forecast: Forecast, now: datetime) -> Event:
    """일정과 그 전후 세 시간의 후보만 인용한다. 같은 값의 재조회는 같은 원문 ID를 쓴다."""
    start = as_utc(item.at)
    end = start + timedelta(minutes=getattr(item, "duration_min", None) or 60)
    stop = end + timedelta(hours=3)
    hours = {t: p for t, p in forecast.hours.items() if start - timedelta(hours=3) < t and t - timedelta(hours=1) < stop}
    subset = Forecast.parse(forecast.payload(hours))
    body = subset.text(state.tz)
    digest = sha256(f"{start.isoformat()}|{end.isoformat()}|{body}".encode()).hexdigest()[:20]
    return Event(event_id=f"WX-{uuid4().hex}", source="weather", type="weather_forecast",
                 trip_id=state.trip_id, sender_verified=True, occurred_at=now, tz=state.tz,
                 source_record_id=f"OPEN-METEO-{digest}", body=body, weather_item=item.id,
                 forecast=forecast.payload(hours))
