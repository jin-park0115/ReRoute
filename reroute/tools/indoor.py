"""#221 야외 일정의 원래 시간 안에 다녀올 수 있는 실내 후보. 예약·일정 변경 없음."""

from datetime import datetime
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from reroute.pipeline.open_meteo import AREAS
from reroute.tools import schedule
from reroute.tools.timeutil import add_minutes, as_utc, local_time, parse_aware
from reroute.types import TripState


def place_coords(coords: object) -> dict[str, float] | None:
    """검색과 여행 복원에 같은 기준을 적용하고 지역 중심점은 제외한다."""
    if not isinstance(coords, dict) or coords.keys() != {"latitude", "longitude"}:
        return None
    lat, lng = coords["latitude"], coords["longitude"]
    if type(lat) not in (float, int) or type(lng) not in (float, int):
        return None
    if not (-85 <= lat <= 85 and -180 <= lng <= 180) or (lat, lng) == (0, 0) or (lat, lng) in AREAS.values():
        return None
    return {"latitude": lat, "longitude": lng}


class Place(BaseModel):
    """해당 지역에서 출발해 돌아오는 예측 시간과 현지 날짜별 영업 정보."""

    model_config = ConfigDict(strict=True, str_strip_whitespace=True)
    id: str = Field(min_length=1)
    name: str = Field(min_length=1)
    area: str
    indoor: bool
    hours: dict[str, list[str] | None]  # ISO 날짜, 휴무는 null
    one_way_min: int = Field(gt=0, le=1440)
    return_min: int | None = Field(default=None, gt=0, le=1440)
    visit_min: int = Field(gt=0, le=1440)
    price_krw: int | None = Field(ge=0)
    tags: list[str]
    source: str = Field(min_length=1)
    example: bool


def recommend_indoor(
    state: TripState,
    item_id: str,
    now: datetime,
    records: list[dict] | None,
    *,
    travel_allowed: bool,
    budget_krw: int | None = None,
    interests: tuple[str, ...] = (),
    deadline: datetime | None = None,
) -> dict:
    """호출자가 확인한 자료만 주입한다. None은 조회 실패, 빈 목록은 검색 결과 없음.

    deadline은 다음 일정 시작 시각이다. 없으면 이 일정이 끝날 때까지 출발지로 돌아와야 한다.
    """

    def unavailable(message: str) -> dict:
        return {"item_id": item_id, "options": [], "message": message}

    if travel_allowed is not True:
        return unavailable("이동 가능 여부가 확인될 때까지 외출을 보류해 주세요.")
    item = next((i for i in state.items if i.id == item_id), None)
    if not item or not getattr(item, "at", None):
        return unavailable("대상 일정의 시간을 확인할 수 없어요.")
    area = getattr(item, "weather_area", None) or getattr(item, "location", None)
    if not area:
        return unavailable("대상 일정의 지역을 확인해 주세요.")
    check = schedule.edit_item(state, item_id, {"at": item.at}, now)
    if not check.ok:
        return unavailable(check.message)
    if check.conflicts or item_id in check.at_risk:
        return unavailable("기존 일정의 충돌이나 지각 위험을 먼저 확인해 주세요.")
    if records is None:
        return unavailable("실내 장소를 조회하지 못했어요. 변경을 보류할게요.")

    start = parse_aware(item.at).astimezone(ZoneInfo(state.tz))
    end = add_minutes(
        start, getattr(item, "duration_min", None) or schedule.DEFAULT_MIN
    )
    options = {}
    for row in records:
        try:
            place = Place.model_validate(row)
            hours = place.hours.get(start.date().isoformat())
            if (
                not place.indoor
                or place.area != area
                or not hours
                or place.id in options
            ):
                continue
            opens, closes = (local_time(start.date(), t, state.tz) for t in hours)
        except (ValidationError, ValueError):
            continue
        if budget_krw is not None and (
            place.price_krw is None or place.price_krw > budget_krw
        ):
            continue
        arrival = add_minutes(start, place.one_way_min)
        leave = add_minutes(arrival, place.visit_min)
        inbound = place.return_min or place.one_way_min
        back = add_minutes(leave, inbound)
        if (
            as_utc(arrival) < as_utc(opens)
            or as_utc(leave) > as_utc(closes)
            or as_utc(back) > as_utc(deadline or end)
        ):
            continue
        matched = sorted(set(interests).intersection(place.tags))
        limit = deadline or end
        # 다음 일정(없으면 원래 일정 끝)에 늦지 않고 문 닫기 전까지 머물 수 있는 최대 시간
        latest = min(as_utc(add_minutes(limit, -inbound)), as_utc(closes))
        stay = int((latest - as_utc(arrival)).total_seconds() // 60)
        reason = (
            f"갈 때 {place.one_way_min}분 · 올 때 {inbound}분 · "
            f"{'다음 일정' if deadline else '원래 일정 끝'}에 늦지 않게 최대 {stay}분 머물 수 있어요(기본 관람 {place.visit_min}분)."
        )
        if row.get("mode") == "대중교통":  # 더 머물면 탈 차편이 바뀔 수 있다
            reason += (" 대중교통은 막차와 배차를 확인해 주세요." if "막차" in (row.get("basis") or "")
                       else " 대중교통 시간표 기준 추정이에요.")
        if row.get("route_text"):
            reason += " " + row["route_text"]
        if row.get("hours_note"):
            reason += f" {row['hours_note']}."
        if matched:
            reason += f" 관심사({', '.join(matched)})와 맞아요."
        options[place.id] = {
            "place_coords": None if place.example else place_coords(row.get("coords")),
            "id": place.id,
            "name": place.name,
            "price_krw": place.price_krw,
            "source": place.source,
            "example": place.example,
            "reason": reason,
            "arrival": arrival.isoformat(),
            "leave": leave.isoformat(),
            "return_at": back.isoformat(),
            "matched": matched,
            "tags": place.tags,
            "hours_note": row.get("hours_note"),
            "return_min": inbound,
            "one_way_min": place.one_way_min,
            "max_stay_min": stay,
            # 승인 직전 재확인에서 수단·비용 항목별로 비교한다
            "mode": row.get("mode"), "fare": row.get("fare"), "admission": row.get("admission"),
            **({"coords": row["coords"]} if row.get("coords") else {}),
        }
    if not options:
        return unavailable(
            "영업 여부와 이동 조건을 확인한 실내 대안이 없어요. 변경을 보류할게요."
        )
    ranked = sorted(
        options.values(), key=lambda o: (-len(o["matched"]), o["one_way_min"], o["id"])
    )
    return {
        "item_id": item_id,
        "revision": item.revision,
        "options": ranked[:3],
        "message": "",
    }
