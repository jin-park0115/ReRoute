"""야외 일정의 비 예보와 시간 변경 후보를 비교한다. 예보는 주입받고 일정은 바꾸지 않는다."""

from dataclasses import dataclass
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from reroute.tools import schedule
from reroute.tools.timeutil import add_minutes, as_utc, local_time, parse_aware
from reroute.types import (
    Citation,
    Decision,
    Event,
    Impact,
    Item,
    TripState,
    WeatherAdvice,
)

RAIN_PCT = 60
HOUR = timedelta(hours=1)


@dataclass
class Forecast:
    area: str
    issued_at: datetime
    # Open-Meteo의 각 시각은 직전 한 시간의 끝이다. UTC로 비교하고 현지 시각으로 표시한다.
    hours: dict[datetime, int]

    @classmethod
    def parse(cls, data: dict) -> "Forecast":
        area, tz, hourly = data["area"], data["timezone"], data["hourly"]
        if not isinstance(area, str) or not area.strip():
            raise ValueError("예보 지역 누락")
        ZoneInfo(tz)
        hours = {}
        for stamp, pct in zip(hourly["time"], hourly["precipitation_probability"], strict=True):
            end = datetime.fromisoformat(stamp)
            if end.minute or end.second or end.microsecond:
                raise ValueError("매시 정각 예보 필요")
            if end.tzinfo is None:
                end = local_time(end.date(), end.strftime("%H:%M"), tz)
            end = as_utc(end)
            if end in hours:
                raise ValueError("시간대 중복")
            if pct is not None and (type(pct) is not int or not 0 <= pct <= 100):
                raise ValueError("강수 확률 범위 오류")
            hours[end] = pct
        valid = {t: p for t, p in hours.items() if p is not None}
        if not valid:
            raise ValueError("예보 누락")
        return cls(area, parse_aware(data["issued_at"]), valid)

    def text(self, tz: str) -> str:
        lines = [f"{self.area} 시간별 강수 확률"]
        for end, pct in sorted(self.hours.items()):
            a, b = (end - HOUR).astimezone(ZoneInfo(tz)), end.astimezone(ZoneInfo(tz))
            lines.append(f"{a:%m/%d %H:%M}~{b:%H:%M} {pct}%")
        return "\n".join(lines)

    def peak(self, start: datetime, end: datetime, *, complete: bool = False) -> int | None:
        start, end = as_utc(start), as_utc(end)
        values, covered = [], timedelta()
        for t, pct in self.hours.items():
            overlap = min(t, end) - max(t - HOUR, start)
            if overlap > timedelta():
                values.append(pct)
                covered += overlap
        if complete and covered != end - start:
            return None
        return max(values, default=None)


def rain_risk(state: TripState, forecast: dict | Forecast, *, watch_item: str | None = None) -> list[dict]:
    """명시적으로 야외인 일정에서 한 구간이라도 기준을 넘으면 알린다."""
    if isinstance(forecast, dict):
        forecast = Forecast.parse(forecast)
    risks = []
    for item in state.items:
        if item.status == "cancelled" or not getattr(item, "at", None):
            continue
        if watch_item:
            if item.id != watch_item or getattr(item, "weather_area", None) != forecast.area:
                continue
        elif getattr(item, "outdoor", False) is not True or getattr(item, "location", None) != forecast.area:
            continue
        start = parse_aware(item.at).astimezone(ZoneInfo(state.tz))
        end = add_minutes(start, getattr(item, "duration_min", None) or schedule.DEFAULT_MIN)
        peak = forecast.peak(start, end)
        if peak is not None and peak >= RAIN_PCT:
            risks.append({"item_id": item.id, "name": getattr(item, "name", None) or item.id, "area": forecast.area,
                          "start": start, "end": end, "peak_pct": peak})
    return risks


def _latest(state: TripState, area: str, watch_item: str | None = None) -> dict | None:
    return next((r for r in reversed(state.notified) if r.get("weather_area") == area
                 and r.get("weather_item") == watch_item), None)


def option_note(state: TripState, item: Item, start: datetime, now: datetime) -> str:
    """충돌을 풀 새 시간대의 예보도 확인한다. 강수 확률만으로 사용자의 선택을 막지는 않는다."""
    live = getattr(item, "weather_area", None)
    area = live or getattr(item, "location", None)
    if not area or (not live and getattr(item, "outdoor", False) is not True):
        return ""
    latest = _latest(state, area, item.id if live else None)
    if not latest or not latest.get("weather_hours") or as_utc(latest["issued_at"]) > as_utc(now):
        return ""
    hours = {as_utc(t): p for t, p in latest["weather_hours"].items()}
    forecast = Forecast(area, parse_aware(latest["issued_at"]), hours)
    end = add_minutes(start, getattr(item, "duration_min", None) or schedule.DEFAULT_MIN)
    pct = forecast.peak(start, end, complete=True)
    if pct is None:
        return ""
    issued = forecast.issued_at.astimezone(ZoneInfo(state.tz))
    if live:
        if as_utc(now) - as_utc(issued) > HOUR:
            return ""
        return f"{area} Open-Meteo {issued:%m/%d %H:%M} 조회 기준 강수 확률 최대 {pct}%"
    return f"{area} {issued:%m/%d %H:%M} 예보 기준 강수 확률 최대 {pct}%"


def _compare(state: TripState, forecast: Forecast, now: datetime, advice: WeatherAdvice) -> None:
    """같은 날 세 시간 이내에서 비 가능성이 가장 낮고, 동률이면 가장 이른 시간을 고른다."""
    for minutes in range(30, 181, 30):
        start, end = add_minutes(advice.start, minutes), add_minutes(advice.end, minutes)
        if end.date() != advice.start.date():
            break
        pct = forecast.peak(start, end, complete=True)
        label = f"{start:%H:%M}~{end:%H:%M}"
        if pct is None:
            advice.comparisons.append(f"{label} 제외 · 시간대 예보 부족")
            continue
        label += f" 최대 {pct}%"
        if pct >= RAIN_PCT:
            advice.comparisons.append(f"{label} 제외 · 비 예보 기준 이상")
            continue
        result = schedule.edit_item(state, advice.item_id, {"at": start.isoformat()}, now)
        if not result.ok:
            reason = result.message
        elif result.conflicts:
            reason = result.conflicts[0].step
        elif advice.item_id in result.at_risk:
            reason = "지각 위험"
        else:
            advice.comparisons.append(f"{label} 가능")
            if advice.suggested_pct is None or pct < advice.suggested_pct:
                advice.suggested_start, advice.suggested_pct = start, pct
            continue
        advice.comparisons.append(f"{label} 제외 · {reason}")


def _summary(a: WeatherAdvice) -> str:
    current = f"{a.name}({a.start:%H:%M}~{a.end:%H:%M}) 강수 확률이 최대 {a.peak_pct}%예요."
    if a.suggested_start:
        return f"{current} {a.suggested_start:%H:%M}에 시작하면 최대 {a.suggested_pct}%로 낮아져요."
    return f"{current} 조건에 맞는 다른 시간을 찾지 못했어요."


def handle(event: Event, state: TripState) -> Decision:
    """일정별로 같은 예보를 한 번만 알린다. 다른 여행이나 확인할 수 없는 값은 보류한다."""
    if (event.trip_id != state.trip_id or event.source != "weather" or event.type != "weather_forecast"
            or not event.sender_verified or not event.source_record_id):
        return Decision(decision="hold", reason="여행과 예보 출처를 확인할 수 없어요.")
    try:
        forecast = Forecast.parse(event.forecast)
        now = as_utc(event.occurred_at)
        quote = forecast.text(event.tz)
        if getattr(event, "body", quote) != quote:
            raise ValueError("예보 원문 불일치")
        if as_utc(forecast.issued_at) > now:
            raise ValueError("아직 발표되지 않은 예보")
        watch_item = getattr(event, "weather_item", None)
        risks = rain_risk(state, forecast, watch_item=watch_item)
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
        return Decision(decision="hold", reason="예보의 시각과 강수 확률을 확인할 수 없어요.")
    calls = ["rain_risk"]
    latest = _latest(state, forecast.area, watch_item)
    if latest and as_utc(latest["issued_at"]) > as_utc(forecast.issued_at):
        return Decision(decision="silent_duplicate", reason="더 최근의 예보가 있어요.", tool_calls=calls)
    same = not watch_item and latest is not None and as_utc(latest["issued_at"]) == as_utc(forecast.issued_at)
    hours = {t.isoformat(): p for t, p in forecast.hours.items()}
    if same and latest.get("weather_hours") != hours:
        return Decision(decision="hold", reason="같은 발표 시각의 예보가 서로 달라요.", tool_calls=calls)
    previous = set(latest["weather_items"]) if same else set()
    active = [r for r in risks if as_utc(r["start"]) > now]
    reports = []
    for risk in active:
        if risk["item_id"] in previous:
            continue
        advice = WeatherAdvice(**risk, issued_at=forecast.issued_at, source_record_id=event.source_record_id,
                               comparisons=[])
        _compare(state, forecast, now, advice)
        reports.append(advice)
    if active and not reports:
        return Decision(decision="silent_duplicate", reason="이 일정에 같은 예보를 이미 알렸어요.", tool_calls=calls)
    if reports or not same:
        if watch_item and latest:
            state.notified.remove(latest)
        state.notified.append({
            "event_id": event.event_id, "source": event.source, "source_record_id": event.source_record_id,
            "occurred_at": event.occurred_at.isoformat(), "revision": None, "key": None,
            "weather_area": forecast.area, "issued_at": forecast.issued_at.isoformat(),
            **({"weather_item": watch_item} if watch_item else {}),
            "weather_hours": hours,
            "weather_items": sorted(previous | {a.item_id for a in reports}),
        })
    if not reports:
        return Decision(decision="silent_no_impact", reason="비 예보 기준에 해당하는 예정된 야외 일정이 없어요.",
                        tool_calls=calls)
    ids = [a.item_id for a in reports]
    steps = [f"{a.name} {a.start:%H:%M}~{a.end:%H:%M} 최대 {a.peak_pct}% ≥ 기준 {RAIN_PCT}%" for a in reports]
    return Decision(decision="intervene", at_risk=ids, reason=" ".join(map(_summary, reports)),
                    impact=Impact(at_risk=ids, calc_steps=steps), weather=reports,
                    citations=[Citation(source_record_id=event.source_record_id, quote=quote)],
                    tool_calls=[*calls, "compare_weather_times"])
