"""예약 시각은 현지 시간으로 표시하고, 경과 시간과 순서는 UTC에서 계산한다."""

import re
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo


def parse_aware(value: str | datetime) -> datetime:
    instant = datetime.fromisoformat(value) if isinstance(value, str) else value
    if instant.utcoffset() is None:
        raise ValueError(f"시간대가 없는 시각: {value}")
    return instant


def as_utc(value: str | datetime) -> datetime:
    return parse_aware(value).astimezone(UTC)


def local_time(day: date, hhmm: str, tz: str) -> datetime:
    """현지 영업일과 HH:MM을 결합한다. DST 전환으로 불분명한 시각은 추정하지 않는다."""
    if not re.fullmatch(r"[0-9]{2}:[0-9]{2}", hhmm):
        raise ValueError(f"HH:MM 형식 필요: {hhmm}")
    if hhmm == "24:00":  # 그날 밤이 지난 다음 날 0시
        day, hhmm = day + timedelta(days=1), "00:00"
    instant = datetime.combine(day, time.fromisoformat(hhmm), ZoneInfo(tz))
    if instant.utcoffset() != instant.replace(fold=1).utcoffset():
        raise ValueError(f"시간대 전환으로 확정할 수 없는 현지 시각: {instant}")
    return instant


def add_minutes(start: datetime, minutes: int) -> datetime:
    return (as_utc(start) + timedelta(minutes=minutes)).astimezone(start.tzinfo)
