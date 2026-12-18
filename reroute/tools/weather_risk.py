"""시간대별 예보를 ReRoute의 일정 판단용 기준으로 분류한다. 공식 특보가 아니다."""

from dataclasses import dataclass
from typing import Literal

from reroute.types import Decision, WeatherAdvice

RAIN_PCT = 60
# 지표, 이름, 단위, 주의 기준, 외부 이동 추천 보류 기준 (모두 이상)
LIMITS = (
    ("precipitation_mm", "폭우", "mm/시간", 10, 30),
    ("wind_ms", "강풍", "m/s", 10, 14),
    ("gust_ms", "돌풍", "m/s", 15, 20),
)


@dataclass(frozen=True)
class Risk:
    hazards: list[str]
    evidence: list[str]
    restrict_travel: bool = False

    @property
    def severity(self) -> str:
        return "high" if self.restrict_travel else "caution" if self.hazards else "none"


class WeatherDecision(Decision):
    """지역별 최신 카드 전체와 예보가 비어 있는 일정. 알릴 대상은 at_risk에만 둔다."""

    weather_area: str
    weather_missing: list[str]


class WeatherReport(WeatherAdvice):
    """#221·#222가 읽는 기존 날씨 카드의 확장 정보."""

    hazards: list[str]
    severity: Literal["high", "caution"]
    restrict_travel: bool
    evidence: list[str]
    provider: str
    suggested_wind_ms: float | None = None
    suggested_gust_ms: float | None = None


def classify(pct: int, samples: list[dict]) -> Risk:
    hazards, evidence = [], []
    restricted = False
    if any(row.get("mock_typhoon") for row in samples):
        hazards.append("모의 태풍")
        evidence.append("시연용 모의 태풍 특보 · 실제 발령 아님")
        restricted = True
    if samples:
        for key, label, unit, warn, stop in LIMITS:
            value = max(row[key] for row in samples)
            if value >= warn:
                hazards.append(label)
                evidence.append(f"{label} {value:g}{unit} ≥ 내부 기준 {stop if value >= stop else warn}{unit}")
                restricted |= value >= stop
    if pct >= RAIN_PCT:
        hazards.append("비")
        evidence.append(f"강수 확률 {pct}% ≥ 기준 {RAIN_PCT}%")
    return Risk(hazards, evidence, restricted)
