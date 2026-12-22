"""야외 일정의 강수·바람 예보와 시간 변경 후보를 비교한다. 예보는 주입받고 일정은 바꾸지 않는다."""

from dataclasses import dataclass
from datetime import datetime, timedelta
from math import isfinite
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from reroute.tools import schedule
from reroute.tools.timeutil import add_minutes, as_utc, local_time, parse_aware
from reroute.tools.weather_risk import (
    LIMITS,
    RAIN_PCT,
    Risk,
    WeatherDecision,
    WeatherReport,
    classify,
)
from reroute.types import (
    Citation,
    Decision,
    Event,
    Impact,
    Item,
    TripState,
)

HOUR = timedelta(hours=1)


@dataclass
class Forecast:
    area: str
    issued_at: datetime
    # Open-Meteo의 각 시각은 직전 한 시간의 끝이다. UTC로 비교하고 현지 시각으로 표시한다.
    hours: dict[datetime, int]
    # None은 기존 강수 확률 전용 예제만 뜻한다. 확장 예보는 모든 지표가 있어야 한다.
    metrics: dict[datetime, dict] | None = None

    @classmethod
    def parse(cls, data: dict) -> "Forecast":
        area, tz, hourly = data["area"], data["timezone"], data["hourly"]
        if not isinstance(area, str) or not area.strip():
            raise ValueError("예보 지역 누락")
        ZoneInfo(tz)
        hours = {}
        metrics = {} if "metrics" in hourly else None
        samples = hourly.get("metrics", [{}] * len(hourly["time"]))
        for stamp, pct, sample in zip(hourly["time"], hourly["precipitation_probability"], samples, strict=True):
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
            if metrics is not None and sample is not None:
                if not isinstance(sample, dict) or type(sample.get("mock_typhoon", False)) is not bool:
                    raise ValueError("잘못된 기상 지표")
                for key, *_ in LIMITS:
                    n = sample.get(key)
                    if n is not None and (type(n) not in (int, float) or not isfinite(n) or n < 0):
                        raise ValueError("기상 지표 범위 오류")
                if all(sample.get(key) is not None for key, *_ in LIMITS):
                    metrics[end] = sample
            hours[end] = pct
        valid = {t: p for t, p in hours.items() if p is not None}
        if not valid:
            raise ValueError("예보 누락")
        return cls(area, parse_aware(data["issued_at"]), valid, metrics)

    def window(self, start: datetime, end: datetime) -> tuple[int, Risk] | None:
        """일정과 겹친 모든 시간대가 채워져야 대안을 평가할 수 있다."""
        pct = self.peak(start, end, complete=True)
        if pct is None:
            return None
        rows = []
        start, end = as_utc(start), as_utc(end)
        if self.metrics is not None:
            for t in self.hours:
                if start < t and t - HOUR < end:
                    if t not in self.metrics:
                        return None
                    rows.append(self.metrics[t])
        return pct, classify(pct, rows)

    def payload(self, hours: dict[datetime, int]) -> dict:
        hourly = {"time": [t.isoformat() for t in hours], "precipitation_probability": list(hours.values())}
        if self.metrics is not None:
            hourly["metrics"] = [self.metrics.get(t) for t in hours]
        return {"area": self.area, "timezone": "UTC", "issued_at": self.issued_at.isoformat(), "hourly": hourly}

    def text(self, tz: str) -> str:
        lines = [f"{self.area} 시간별 강수 확률" if self.metrics is None else f"{self.area} 시간별 강수·바람 예보"]
        for end, pct in sorted(self.hours.items()):
            a, b = (end - HOUR).astimezone(ZoneInfo(tz)), end.astimezone(ZoneInfo(tz))
            line = f"{a:%m/%d %H:%M}~{b:%H:%M} {pct}%"
            if self.metrics is not None:
                row = self.metrics.get(end)
                if row is None:
                    line += " · 예보 누락"
                else:
                    line += (f" · 강수량 {row['precipitation_mm']:g}mm · 시작 풍속 {row['wind_ms']:g}m/s"
                             f" · 최대 돌풍 {row['gust_ms']:g}m/s")
                    if row.get("mock_typhoon"):
                        line += " · 모의 태풍 특보(시연용)"
            lines.append(line)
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


def rain_risk(state: TripState, forecast: dict | Forecast, *, watch_item: str | None = None, now: datetime | None = None) -> list[dict]:
    """명시적으로 야외인 일정에서 한 구간이라도 기준을 넘으면 알린다."""
    if isinstance(forecast, dict):
        forecast = Forecast.parse(forecast)
    risks, missing, covered = _assess(state, forecast, watch_item, now)
    if missing and not covered:
        raise ValueError("일정 시간대의 예보가 누락됐어요.")
    return risks


def _assess(state: TripState, forecast: Forecast, watch_item: str | None, now: datetime | None):
    """다른 시간대의 예보 공백이 확인된 위험을 지우지 않도록 일정별로 분리한다."""
    risks, missing, covered = [], [], False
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
        if now and as_utc(start) <= as_utc(now):
            continue
        window = forecast.window(start, end)
        if not window:
            missing.append(item.id)
            continue
        covered = True
        peak, risk = window
        if risk.hazards:
            risks.append({"item_id": item.id, "name": item.display_name, "area": forecast.area,
                          "start": start, "end": end, "peak_pct": peak, "hazards": risk.hazards,
                          "severity": risk.severity, "evidence": risk.evidence, "restrict_travel": risk.restrict_travel})
    return risks, missing, covered


def _latest(state: TripState, area: str, watch_item: str | None = None) -> dict | None:
    return next((r for r in reversed(state.notified) if r.get("weather_area") == area
                 and r.get("weather_item") == watch_item), None)


def option_check(state: TripState, item: Item, start: datetime, now: datetime) -> tuple[str, bool]:
    """충돌 대안을 추천할 때 쓰는 근거와 외부 이동 추천 보류 여부."""
    live = getattr(item, "weather_area", None)
    area = live or getattr(item, "location", None)
    if not area or (not live and getattr(item, "outdoor", False) is not True):
        return "", False
    if not live and item.id in getattr(state, "weather_pending", {}).get(area, {}).get("items", []):
        return "이 일정의 시간대 예보가 부족해 이동 추천을 보류해요", True
    latest = _latest(state, area, item.id if live else None)
    missing = ("예보를 다시 확인할 때까지 야외 이동 추천을 보류해요", True) if live else ("", False)
    if not latest or not latest.get("weather_hours") or as_utc(latest["issued_at"]) > as_utc(now):
        return missing
    issued = parse_aware(latest["issued_at"]).astimezone(ZoneInfo(state.tz))
    if live and as_utc(now) - as_utc(issued) > HOUR:
        return missing
    hours = {as_utc(t): p for t, p in latest["weather_hours"].items()}
    metrics = latest.get("weather_metrics")
    if metrics is not None:
        metrics = {as_utc(t): row for t, row in metrics.items()}
        if item.id in latest.get("restricted_items", []):
            return "이동 위험이 커서 야외 이동 추천을 보류해요. 공식 기상 정보를 확인해 주세요", True
    forecast = Forecast(area, issued, hours, metrics)
    end = add_minutes(start, getattr(item, "duration_min", None) or schedule.DEFAULT_MIN)
    window = forecast.window(start, end)
    if not window:
        return ("시간대 예보 부족으로 추천 보류", True) if metrics is not None else missing
    pct, risk = window
    source = f"Open-Meteo {issued:%m/%d %H:%M} 조회" if live else f"{issued:%m/%d %H:%M} 예보"
    note = f"{area} {source} 기준 강수 확률 최대 {pct}%"
    if metrics is not None and risk.hazards:
        note += " · " + ", ".join(risk.evidence)
    return note, risk.restrict_travel


def option_note(state: TripState, item: Item, start: datetime, now: datetime) -> str:
    note, blocked = option_check(state, item, start, now)
    return "" if blocked else note


def _late_after(state: TripState, item_id: str, end: datetime) -> str | None:
    """이 일정을 마치고 이동하면 늦는 다음 일정. 이동 시간을 아는 구간만 본다."""
    items = {i.id: i for i in state.items}
    for leg in getattr(state, "legs", None) or []:
        there = items.get(leg["to"]) if leg["from"] == item_id else None
        minutes = leg.get("travel_min")
        if not there or there.status == "cancelled" or not getattr(there, "at", None) or minutes is None:
            continue
        if as_utc(end) <= as_utc(there.at) < as_utc(add_minutes(end, minutes)):
            at = as_utc(there.at).astimezone(ZoneInfo(state.tz))
            return f"{there.display_name}까지 이동 {minutes}분, {at:%H:%M}에 늦어요"
    return None


def _compare(state: TripState, forecast: Forecast, now: datetime, advice: WeatherReport) -> None:
    """같은 날 세 시간 이내에서 비 가능성이 가장 낮고, 동률이면 가장 이른 시간을 고른다."""
    for minutes in range(-180, 181, 30):
        if minutes == 0:
            continue
        start, end = add_minutes(advice.start, minutes), add_minutes(advice.end, minutes)
        if start.date() != advice.start.date() or end.date() != advice.start.date() or as_utc(start) <= now:
            continue
        window = forecast.window(start, end)
        label = f"{start:%H:%M}~{end:%H:%M}"
        if not window:
            advice.comparisons.append(f"{label} 제외 · 시간대 예보 부족")
            continue
        pct, risk = window
        label += f" 최대 {pct}%"
        if risk.hazards:
            reason = "비 예보 기준 이상" if risk.hazards == ["비"] and pct >= RAIN_PCT else ", ".join(risk.evidence)
            advice.comparisons.append(f"{label} 제외 · {reason}")
            continue
        result = schedule.edit_item(state, advice.item_id, {"at": start.isoformat()}, now)
        if not result.ok:
            reason = result.message
        elif result.conflicts:
            reason = result.conflicts[0].step
        elif advice.item_id in result.at_risk:
            reason = "지각 위험"
        elif late := _late_after(state, advice.item_id, end):
            reason = late
        else:
            advice.comparisons.append(f"{label} 가능")
            if advice.suggested_pct is None or pct < advice.suggested_pct:
                advice.suggested_start, advice.suggested_pct = start, pct
                if forecast.metrics is not None:
                    rows = [row for t, row in forecast.metrics.items() if as_utc(start) < t and t - HOUR < as_utc(end)]
                    advice.suggested_wind_ms = max(row["wind_ms"] for row in rows)
                    advice.suggested_gust_ms = max(row["gust_ms"] for row in rows)
            continue
        advice.comparisons.append(f"{label} 제외 · {reason}")


def _summary(a: WeatherReport) -> str:
    current = f"{a.name}({a.start:%H:%M}~{a.end:%H:%M}) " + ", ".join(a.evidence) + "."
    if a.restrict_travel:
        return current + " 외부 이동 추천을 보류해요. 공식 기상 정보를 확인해 주세요."
    if a.suggested_start:
        if a.suggested_wind_ms is None or a.suggested_gust_ms is None:
            return f"{current} {a.suggested_start:%H:%M}에 시작하면 강수 확률은 최대 {a.suggested_pct}%이고 감지 기준 미만이에요."
        return (f"{current} {a.suggested_start:%H:%M} 시작 시 강수 확률 최대 {a.suggested_pct}%, "
                f"풍속 최대 {a.suggested_wind_ms:g}m/s, 돌풍 최대 {a.suggested_gust_ms:g}m/s로 감지 기준 미만이에요.")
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
        if getattr(event, "weather_item", None) and forecast.metrics and any(
                row.get("mock_typhoon") for row in forecast.metrics.values()):
            raise ValueError("실시간 예보에 모의 특보를 사용할 수 없어요.")
        if as_utc(forecast.issued_at) > now:
            raise ValueError("아직 발표되지 않은 예보")
        watch_item = getattr(event, "weather_item", None)
        risks, missing, covered = _assess(state, forecast, watch_item, now)
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError, ZoneInfoNotFoundError):
        return Decision(decision="hold", reason="시간대별 예보가 누락되거나 일치하지 않아 판단을 보류해요.")
    calls = ["rain_risk"]
    latest = _latest(state, forecast.area, watch_item)
    pending = getattr(state, "weather_pending", {})
    prior_gap = pending.get(forecast.area) if not watch_item else None
    if any(r and as_utc(r["issued_at"]) > as_utc(forecast.issued_at) for r in (latest, prior_gap)):
        return Decision(decision="silent_duplicate", reason="더 최근의 예보가 있어요.", tool_calls=calls)
    same = not watch_item and latest is not None and as_utc(latest["issued_at"]) == as_utc(forecast.issued_at)
    hours = {t.isoformat(): p for t, p in forecast.hours.items()}
    metrics = None if forecast.metrics is None else {t.isoformat(): row for t, row in forecast.metrics.items()}
    if same and (latest.get("weather_hours") != hours or latest.get("weather_metrics") != metrics):
        return Decision(decision="hold", reason="같은 발표 시각의 예보가 서로 달라요.", tool_calls=calls)
    # 예보가 빈 일정은 경고를 발송한 이력과 분리한다. 지난 예보로 보류를 해제할 수 없다.
    snapshot = {"weather_area": forecast.area, "weather_missing": missing, "tool_calls": calls}
    gap = ""
    if missing:
        names = [item.display_name for item in state.items if item.id in missing]
        gap = f" {', '.join(names)} 일정은 시간대별 예보가 부족해 판단을 보류해요."
        if not watch_item:
            pending[forecast.area] = {"items": missing, "issued_at": forecast.issued_at.isoformat()}
            state.weather_pending = pending
        if not covered:
            return WeatherDecision(decision="hold", reason=gap.strip(), **snapshot)
    elif prior_gap:
        pending.pop(forecast.area)
        if not pending:
            del state.weather_pending
    # 알림과 현재 카드의 수명은 다르다. 바뀐 일정만 알리고 근거는 모두 최신으로 유지한다.
    previous = (latest or {}).get("weather_signatures", {})
    signatures, reports, alerts = {}, [], []
    for risk in risks:
        advice = WeatherReport(**risk, issued_at=forecast.issued_at, source_record_id=event.source_record_id,
                               provider="Open-Meteo" if watch_item else "예제", comparisons=[])
        if not advice.restrict_travel:
            _compare(state, forecast, now, advice)
        reports.append(advice)
        signature = [advice.hazards, advice.severity, advice.restrict_travel,
                     advice.suggested_start.isoformat() if advice.suggested_start else None]
        signatures[advice.item_id] = signature
        if previous.get(advice.item_id) != signature:
            alerts.append(advice)

    # 누락은 해제가 아니다. 해당 일정은 추천을 막고, 재조회 때 직전 경고와 비교한다.
    for item_id in missing:
        if item_id in previous:
            signatures[item_id] = previous[item_id]
    record = {
        "event_id": event.event_id, "source": event.source, "source_record_id": event.source_record_id,
        "occurred_at": event.occurred_at.isoformat(), "revision": None, "key": None,
        "weather_area": forecast.area, "issued_at": forecast.issued_at.isoformat(),
        **({"weather_item": watch_item} if watch_item else {}),
        "weather_hours": hours, "weather_metrics": metrics, "weather_signatures": signatures,
        "restricted_items": [r.item_id for r in reports if r.restrict_travel],
        "weather_items": [r.item_id for r in reports], "missing_items": missing,
    }
    if latest and (watch_item or same or (not alerts and signatures == previous)):
        state.notified.remove(latest)
    state.notified.append(record)
    if any(not a.restrict_travel for a in reports):
        calls.append("compare_weather_times")
    if not alerts:
        if not reports and missing:
            return WeatherDecision(decision="hold", reason=gap.strip(), **snapshot)
        if reports or (latest and not latest["weather_items"] and not latest.get("missing_items")):
            return WeatherDecision(decision="silent_duplicate", weather=reports, **snapshot,
                                   reason="위험과 추천이 같아 근거만 갱신했어요." + gap)
        return WeatherDecision(decision="silent_no_impact", **snapshot,
                               reason="기상 위험 기준에 해당하는 예정된 야외 일정이 없어요.")
    ids = [a.item_id for a in alerts]
    steps = [f"{a.name} {a.start:%H:%M}~{a.end:%H:%M} · {', '.join(a.evidence)}" for a in alerts]
    return WeatherDecision(decision="intervene", at_risk=ids, reason=" ".join(map(_summary, alerts)) + gap,
                           impact=Impact(at_risk=ids, calc_steps=steps), weather=reports, **snapshot,
                           citations=[Citation(source_record_id=event.source_record_id, quote=quote)])
