"""날씨 대안은 마지막 카드의 서버 측 후보만 선택한다."""

import json
import math
import re
from copy import deepcopy
from datetime import timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from reroute import external
from reroute.pipeline import indoor_search, routes
from reroute.tools import indoor, schedule, weather
from reroute.tools.timeutil import as_utc, parse_aware

SAMPLE = Path(__file__).resolve().parents[2] / "sample-data" / "indoor.json"
ACTION = "weather_choice"
ROOMY = timedelta(hours=3)
ORDER = {"첫": 0, "두": 1, "세": 2, "네": 3, "다섯": 4}
TRANSIT = re.compile(r"(?:([1-5])번(?:은|는|을|를)?)?대중교통(?:으로|으론|이면|타고)?(?:가면|가볼게|갈게|갈래|갈게요|바꿔줘|해줘|보여줘|알려줘|어때)?")
BLOCK = re.compile("태풍|대피|강풍|폭설|홍수|이동금지|외출금지")
# 이동 보류 중에도 허용하는 안전 쪽 요청: 일정 정리와 숙소 복귀. 새 외출·장소 변경은 계속 막는다.
SAFE = re.compile("빼|제외|지워|숙소|돌아가|돌아갈|그만|철수")
OUTSIDE_TIP = (
    "이미 밖이라면 가장 가까운 실내나 숙소로 짧게 이동하고 재난문자·기상청 안내를 따라 주세요. "
    "이동 경로는 추천하지 않아요."
)


def _answer(text, card=None):
    return {"reply": text, "card": card, "action": None, "llm_calls": 0, "options": []}


def _notice(state, item):
    area = getattr(item, "weather_area", None) or getattr(item, "location", None)
    watch = item.id if getattr(item, "weather_area", None) else None
    return next(
        (
            r
            for r in reversed(state.notified)
            if r.get("weather_area") == area and r.get("weather_item") == watch
        ),
        None,
    )


def _records(s, area, day, center=None, radius=3000.0, cafe=False, timeout=3):
    if s["scenario_id"] == "S25":
        return json.loads(SAMPLE.read_text(encoding="utf8"))
    return indoor_search.search(area, day, center, radius, indoor_search.CAFE if cafe else indoor_search.TYPES, timeout)


def _neighbors(state, item):
    """직전 일정(날짜 무관)과 같은 날 다음 일정. 취소·시간 없는 일정은 뺀다."""
    start = as_utc(item.at)
    end = start + timedelta(minutes=getattr(item, "duration_min", None) or schedule.DEFAULT_MIN)
    day = parse_aware(item.at).astimezone(ZoneInfo(state.tz)).date()
    others = sorted(
        (
            i
            for i in state.items
            if i.id != item.id and i.status != "cancelled" and getattr(i, "at", None)
        ),
        key=lambda i: as_utc(i.at),
    )
    before = [i for i in others if as_utc(i.at) < start]
    after = [
        i
        for i in others
        if as_utc(i.at) >= end
        and parse_aware(i.at).astimezone(ZoneInfo(state.tz)).date() == day
    ]
    return (before[-1] if before else None), (after[0] if after else None)


def _known_cost(row) -> int:
    """확인된 비용 하한: 총액이 있으면 총액, 없으면 확인된 운임(한쪽만이라도)+입장료. 미확인은 0으로 더하지만 총액으로 쓰지 않는다."""
    known = (row.get("known_fare") or row.get("fare") or 0) + (row.get("admission") or 0)
    return max(row.get("price_krw") or 0, known)


def _places(s, item, now, details=None, mode=None, place_id=None, allow_over=False,
            cafe=False, roomy=False, allow_unknown=False):
    """mode='transit'이면 place_id 한 곳만 대중교통 상세로 다시 계산한다.
    예산 안 후보가 없으면 확인된 비용만으로 예산을 넘는 곳을 '참고'(over_budget)로 돌려준다(추가 조회 없음).
    allow_over: 예산 초과를 알고 고른 옵션의 승인 직전 재확인.
    cafe: 카페만 찾는다. roomy: 뒤 일정이 없으면 시작 뒤 3시간까지 쓴다.
    allow_unknown: 예산이 있어도 입장료 미확인 장소를 남긴다(확인된 운임이 예산을 넘으면 그대로 뺀다)."""
    state = s["state"]
    area = getattr(item, "weather_area", None) or getattr(item, "location", None)
    day = parse_aware(item.at).astimezone(ZoneInfo(state.tz)).date()
    before, after = _neighbors(state, item)
    origin = routes.point(before) if before else None
    start = parse_aware(item.at)
    limit = parse_aware(after.at) if after else start + timedelta(minutes=getattr(item, "duration_min", None) or schedule.DEFAULT_MIN)
    if roomy and not after:
        limit = max(limit, start + ROOMY)
    radius = indoor_search.radius_for(int((as_utc(limit) - as_utc(start)).total_seconds() // 60))
    records = _records(s, area, day, origin, radius, cafe,
                       # 추천은 여행 잠금 밖이라 더 기다리고, 잠금 안의 승인 재확인은 짧게 끝낸다
                       8 if roomy and not external.FRESH.get() else 3)
    failed = records is None
    if mode == "transit" and (s["scenario_id"] == "S25" or area not in indoor_search.AREAS):
        records = []  # 예제 데이터·지원하지 않는 지역은 대중교통을 조회하지 않는다(값을 만들지 않게)
    deadline = None
    if records and s["scenario_id"] != "S25" and area in indoor_search.AREAS:
        from reroute.pipeline import indoor_fees, indoor_routes

        lat, lon = indoor_search.AREAS[area]
        if details:
            records = [r for r in records if r["id"] == details["id"]]
        if place_id:
            records = [r for r in records if r["id"] == place_id]
        center = origin or {"latitude": lat, "longitude": lon}
        records.sort(key=lambda r: indoor_routes._km(center, r["coords"]) if r.get("coords") else float("inf"))
        records = indoor_search.drop_closed(records)
        indoor_fees.enrich(records, day)
        records.sort(key=lambda row: not row.get("fee_date"))
        destination = routes.point(after) if after else None
        deadline = parse_aware(after.at) if after else None  # 다음 일정 좌표가 없어도 시작 시각 제약은 지킨다
        if roomy and not after:
            deadline = limit
        start_label = "직전 일정 위치" if origin else "지역 중심(추정)"
        end_label = (
            f"다음 일정({getattr(after, 'name', after.id)})" if destination else start_label
        )
        indoor_routes.enrich(
            records,
            origin or {"latitude": lat, "longitude": lon},
            parse_aware(item.at),
            now,
            destination,
            mode,
            state.traveler.get("max_extra_cost"),
            deadline or limit,
        )
        for row in records:
            if row.get("mode"):
                fare = "미확인" if row["fare"] is None else f"{row['fare']:,}원"
                admission = (
                    "미확인" if row["admission"] is None else f"{row['admission']:,}원"
                )
                row["route_text"] = (
                    f"{start_label} → 후보 {row['mode']} {row['one_way_min']}분, 후보 → {end_label} {row['return_min']}분 · 예상 운임 {fare}({row['basis']}) · 입장료 {admission}"
                )
            if row.get("steps") is not None:
                row["route_text"] = row.get("route_text", "") + "\n" + indoor_routes.steps_text(row, state.tz)
            if row.get("fee_date"):
                row["route_text"] = (
                    row.get("route_text", f"입장료 {row['admission']:,}원")
                    + f" · 공공데이터포털 성인 1인 기본요금 ({row['fee_date']} 기준, 특별전 별도 가능)"
                )
    if details and records:
        records = [
            {
                **row,
                "one_way_min": max(row["one_way_min"] or 0, details["minutes"]),
                "return_min": max(row["return_min"], details["minutes"])
                if row.get("return_min")
                else details["minutes"] or None,
                "price_krw": max(
                    _known_cost(row),  # 확인된 운임(한쪽만이라도)보다 낮게 입력해도 하한은 지킨다
                    details["cost"]
                    + ((row.get("fare") or 0) if details.get("admission_only") else 0),
                ),
            }
            for row in records
            if row["id"] == details["id"]
            and row["name"] == details["name"]
            and (not details.get("admission_only") or row.get("fare") is not None)
            and (details["minutes"] or row.get("one_way_min"))
        ]
    result = indoor.recommend_indoor(
        state,
        item.id,
        now,
        records,
        travel_allowed=True,
        budget_krw=state.traveler.get("max_extra_cost"),
        interests=state.traveler.get("interests") or (),
        deadline=deadline,
    )

    result["failed"] = failed  # '찾지 못함'과 '조회 실패'를 구분해 말하게
    if allow_unknown and state.traveler.get("max_extra_cost") is not None:
        budget = state.traveler["max_extra_cost"]
        unknown = [r for r in records or [] if r.get("one_way_min") and r.get("price_krw") is None and _known_cost(r) <= budget]
        if unknown:
            result["options"] += indoor.recommend_indoor(
                state, item.id, now, unknown, travel_allowed=True,
                interests=state.traveler.get("interests") or (), deadline=deadline)["options"]

    if roomy:  # 원래 일정 시간만이 아니라 돌아올 때까지 이동해도 되는 날씨여야 한다
        result["options"] = [p for p in result["options"] if not weather.option_check(
            state, item.model_copy(update={"duration_min": _minutes_until(item, p["return_at"])}), start, now)[1]]

    if mode == "transit" and not result["options"]:
        end = deadline or start + timedelta(minutes=getattr(item, "duration_min", None) or schedule.DEFAULT_MIN)
        from reroute.pipeline import indoor_routes

        result["transit_reason"] = (
            "예제 장소나 지원하지 않는 지역이라 대중교통 경로는 조회하지 않아요."
            if s["scenario_id"] == "S25" or area not in indoor_search.AREAS
            else indoor_routes.transit_reason(next(iter(records or []), None), start, end, state.tz,
                                              "다음 일정" if deadline else "원래 일정 끝"))
    for p in result["options"]:  # 장소마다 차·대중교통 편도 비교(조회한 경우만)
        row = next((r for r in records or [] if r["id"] == p["id"] and "transit_min" in r), None)
        if row:
            from reroute.pipeline import indoor_routes
            p["compare"] = indoor_routes.compare_text(row)
    if records and not details and not result["options"] and s["scenario_id"] != "S25":
        start = parse_aware(item.at).astimezone(ZoneInfo(state.tz))
        rows = []
        for row in records:
            if row.get("one_way_min") is not None and row.get("price_krw") is not None:
                continue
            opens, closes = row["hours"][day.isoformat()]
            if closes <= start.strftime("%H:%M") or opens >= (
                start
                + timedelta(
                    minutes=getattr(item, "duration_min", None) or schedule.DEFAULT_MIN
                )
            ).strftime("%H:%M"):
                continue
            if row.get("one_way_min"):
                budget = state.traveler.get("max_extra_cost")
                if budget is not None and (row.get("fare") or 0) > budget:
                    continue
                if not indoor.recommend_indoor(
                    state, item.id, now, [row], travel_allowed=True, deadline=deadline
                )["options"]:
                    continue
            rows.append(row)
        rows.sort(key=lambda r: not r.get("one_way_min"))
        result["pending"] = rows  # 참고 후보를 뺀 뒤 3곳으로 자른다
    budget = state.traveler.get("max_extra_cost")
    if budget is not None and records and (allow_over or not result["options"]):
        # 방문 시간을 확인한 곳 중 확인된 비용만으로도 예산을 넘는 곳. 먼저 거른 뒤 계산해야 상위 3곳에서 빠지지 않는다
        over_rows = [r for r in records if r.get("one_way_min") is not None and _known_cost(r) > budget]
        extra = indoor.recommend_indoor(
            state, item.id, now, over_rows, travel_allowed=True, budget_krw=None,
            interests=state.traveler.get("interests") or (), deadline=deadline,
        )["options"] if over_rows else []
        seen = {p["id"] for p in result["options"]}
        for p in extra:
            row = next(r for r in over_rows if r["id"] == p["id"])
            p.update(over_budget=True, known_cost=_known_cost(row))
            if "transit_min" in row:
                from reroute.pipeline import indoor_routes
                p["compare"] = indoor_routes.compare_text(row)
        extra = [p for p in extra if p["id"] not in seen]
        if extra:
            result["options"] += extra
            result["over"] = not seen
            if result.get("pending"):  # 참고로 올린 곳은 직접 입력 목록에서 뺀다
                result["pending"] = [r for r in result["pending"] if r["id"] not in {p["id"] for p in extra}]
    if result.get("pending"):
        result["pending"] = result["pending"][:3]
    if not records and s["scenario_id"] != "S25" and external.limited():
        result["message"] = f"오늘 지도 조회 한도({external.daily_limit()}회)에 닿아 실제 장소를 찾지 않았어요. 내일 다시 시도해 주세요."
    return result


def _card(context, index):
    options = context["options"]
    # index None: 후보만 보여 주고 다시 고르기 전에는 승인할 수 없는 카드
    lines = [context["title"]]
    for n, opt in enumerate(options):
        lines.append(f"{n + 1}. {opt['label']} · {'선택' if n == index else '보류'}")
        if compare := (opt.get("place") or {}).get("compare"):
            lines.append(f"   {compare}")
    if any(o["kind"] == "place" and not o.get("mode") for o in options) and not context.get("details"):
        lines.append("‘1번 대중교통으로’처럼 말하면 그 출발 시각 기준 탈 노선을 다시 확인해요.")
    lines += [
        options[index]["reason"] if index is not None else "반영할 대안을 번호로 다시 골라 주세요.",
        "번호로 다른 대안을 고르거나 보류할 수 있어요. 외부 예약은 변경되지 않아요.",
    ]
    text = "\n".join(lines)
    return _answer(
        text,
        {
            "text": text,
            "buttons": ["예산 넘어도 반영" if index is not None and options[index].get("over_budget") else "앱 일정에 반영", "보류"],
            "action": {"type": ACTION, "index": index, **({"over_budget": True} if index is not None and options[index].get("over_budget") else {})},
            "choices": [o["label"] for o in options],
            "_context": context,
        },
    )


def _schedule_snapshot(state):
    # 예약과 항공 도착 정보가 바뀌면 승인 전에 새 제안을 받아야 한다.
    return (
        # 날씨 질문에 답한 것은 일정 변경이 아니다. 그 일정의 예보가 달라졌는지는 _same_forecast가 본다
        [item.model_dump(mode="json", exclude={"weather_area", "outdoor"}) for item in state.items],
        [
            (flight.id, schedule._latest_after(state, flight))
            for flight in schedule._plan_flights(state)
            if getattr(flight, "arrive", None)
        ],
        deepcopy(state.legs),
        list(state.plan),
    )


def _blocked(notice):
    if not notice:
        return False
    if notice.get("hazard") in ("typhoon", "evacuation"):
        return True
    if "travel_allowed" in notice:
        return notice["travel_allowed"] is not True
    return bool(notice.get("hazard"))


def _restricted(state, item, start, now):
    """#224의 일정별 판단: 이동 위험, 예보 누락이면 참이다."""
    return weather.option_check(state, item, start, now)[1]


def _end(item):
    return parse_aware(item.at) + timedelta(
        minutes=getattr(item, "duration_min", None) or schedule.DEFAULT_MIN
    )


def _same_forecast(notice):
    # 같은 예보를 다시 조회하면 조회 시각만 바뀐다. 그것만으로 카드를 버리지 않는다
    return {k: v for k, v in (notice or {}).items() if k != "issued_at"}


def _valid(s, ctx, now):
    """safe 카드(일정 제외만)는 이동 보류 중이거나 진행 중인 일정이어도 통과한다."""
    state = s["state"]
    item = next((i for i in state.items if i.id == ctx["item_id"]), None)
    safe = ctx.get("safe")
    if (
        not item
        or ctx["schedule"] != _schedule_snapshot(state)
        or as_utc(_end(item) if safe else item.at) <= as_utc(now)
        or item.revision != ctx["revision"]
        or item.at != ctx["at"]
        or item.status == "cancelled"
    ):
        return None
    notice = _notice(state, item)
    if _same_forecast(notice) != _same_forecast(ctx["notice"]) or as_utc(now) > as_utc(ctx["expires"]):
        return None
    if safe:
        return item
    if _restricted(state, item, parse_aware(item.at), now):
        return None
    if notice and (
        _blocked(notice)
        or (
            notice.get("weather_item")
            and (
                not notice.get("issued_at")
                or as_utc(now) - as_utc(notice["issued_at"]) > timedelta(hours=1)
            )
        )
    ):
        return None
    return item


def _lodging_tip(state, item, now):
    """정보만 보여 준다: 숙소까지 평소 교통 기준 이동시간. 좌표가 없거나 조회에 실패하면 숫자를 만들지 않는다."""
    hotels = [h for h in state.items if h.type == "hotel" and h.status != "cancelled"]
    if hotels and not routes.allowed():
        return "이 서버에서는 숙소까지 이동시간 조회가 꺼져 있어요."
    if hotels and external.limited():
        return f"오늘 지도 조회 한도({external.daily_limit()}회)에 닿아 숙소까지 이동시간은 조회하지 않았어요."
    found = [(h, routes.point(h) or routes.geocode(getattr(h, "location", None))) for h in hotels]
    found = [(h, p) for h, p in found if p]
    if not found:
        return "숙소 주소로 위치를 찾지 못해 이동시간은 조회하지 않았어요." if hotels else ""
    if len(found) > 1:
        return "숙소가 여러 곳이라 이동시간은 조회하지 않았어요."
    hotel, destination = found[0]
    name = getattr(hotel, "name", hotel.id)
    origin, label = routes.point(item), "현재 일정 위치"
    area = getattr(item, "weather_area", None) or getattr(item, "location", None)
    if not origin and area in indoor_search.AREAS:
        lat, lon = indoor_search.AREAS[area]
        origin, label = {"latitude": lat, "longitude": lon}, f"{area} 중심(추정)"
    if not origin:
        return "현재 위치 좌표가 없어 숙소까지 이동시간은 조회하지 않았어요."
    found = routes.leg(origin, destination, now, now)
    if not found:
        return f"숙소({name})까지 이동시간을 조회하지 못했어요."
    return (
        f"참고: {label} → 숙소({name}) {found['mode']} 약 {found['minutes']}분 "
        f"({found['provider']} {found['basis']} 기준, 태풍 등 기상 영향 미반영). 안전한 경로를 보장하지 않아요."
    )


def _safe_card(s, item, now, note=""):
    """이동 보류 시 외출 추천 대신 '앱 일정에서 제외'만 제안한다. 승인 전에는 바꾸지 않는다."""
    state = s["state"]
    notice = _notice(state, item)
    ongoing = as_utc(item.at) <= as_utc(now)
    ctx = {
        "schedule": _schedule_snapshot(state),
        "item_id": item.id,
        "revision": item.revision,
        "at": item.at,
        "notice": deepcopy(notice),
        "expires": (now + timedelta(minutes=10)).isoformat(),
        "safe": True,
        "options": [
            {
                "kind": "skip",
                "label": "앱 일정에서 제외",
                "reason": "이 일정만 앱에서 제외해요. 외부 예약은 취소하지 않아요.",
            }
        ],
        "title": ("[모의] " if notice and notice.get("simulated") else "")
        + f"{getattr(item, 'name', item.id)} · {item.at[11:16]}"
        + (f"\n{note}." if note else "")
        + "\n외출과 장소 변경 추천은 보류해요. 대신 이 일정을 앱에서 정리할 수 있어요."
        + ("\n" + OUTSIDE_TIP if ongoing else "")
        + ("\n" + tip if ongoing and (tip := _lodging_tip(state, item, now)) else ""),
    }
    return _card(ctx, 0)


def _safe_reply(s, compact, now):
    """보류 중인 야외 일정에 대한 정리·복귀 요청만 받는다. 보류가 아니면 다른 흐름으로 넘긴다."""
    state = s["state"]
    held = []
    for i in state.items:
        if (
            i.type in schedule.EDITABLE
            and i.status != "cancelled"
            and getattr(i, "at", None)
            and (getattr(i, "outdoor", False) or getattr(i, "weather_area", None))
            and as_utc(_end(i)) > as_utc(now)
        ):
            note, restricted = weather.option_check(state, i, parse_aware(i.at), now)
            if restricted or _blocked(_notice(state, i)):
                held.append((i, note))
    named = [
        (i, note)
        for i, note in held
        if getattr(i, "name", "") and re.sub(r"\s+", "", i.name) in compact
    ]
    held = named or held
    if not held:
        return None
    if len(held) > 1:
        return _answer(
            "어떤 일정을 정리할까요? " + ", ".join(getattr(i, "name", i.id) for i, _ in held)
        )
    item, note = held[0]
    return _safe_card(s, item, now, note)


def reply(s, text, now, button=None):
    compact = re.sub(r"\s+", "", text).rstrip(".?!")
    pending = s.pop("indoor_pending", None)
    details = None
    if re.fullmatch(
        r"장소[1-3]번?(?:편도[0-9]{1,4}분)?(?:비용|입장료)[0-9]{1,9}원", compact
    ):
        if (
            not pending
            or len(s["chat"]) != pending["length"]
            or not _valid(s, pending, now)
        ):
            return _answer("이전 조회가 만료됐어요. 실내 대안을 다시 요청해 주세요.")
        number, *times, cost = map(int, re.findall("[0-9]+", compact))
        minutes = times[0] if times else 0
        if (
            number > len(pending["rows"])
            or minutes > 1440
            or (
                not minutes
                and (times or not pending["rows"][number - 1].get("one_way_min"))
            )
        ):
            return _answer("장소 번호나 이동시간을 확인한 뒤 다시 조회해 주세요.")
        row = pending["rows"][number - 1]
        if "입장료" in compact and row.get("fare") is None:
            return _answer(
                "운임을 확인하지 못했어요. 대안을 다시 조회해 총비용을 알려주세요."
            )
        details = {
            "id": row["id"],
            "name": row["name"],
            "minutes": minutes,
            "cost": cost,
            "admission_only": "입장료" in compact,
        }
        compact = "실내대안"
    last = (s["chat"][-1].get("card") or {}) if s["chat"] else {}
    saved = s["cards"].get(last.get("card_id"), {})
    ctx = (
        saved.get("_context") if saved.get("action", {}).get("type") == ACTION else None
    )
    if ctx:
        if re.fullmatch(
            r"(?:일단)?(?:보류|취소|거절|그대로)(?:할게|해줘|유지)?", compact
        ):
            return _answer("변경을 보류했어요. 기존 일정은 그대로예요.")
        if transit := TRANSIT.fullmatch(compact):
            item = _valid(s, ctx, now)
            if not item:
                return _answer("일정이나 예보가 바뀌었어요. 다시 조회해 주세요.")
            idx = int(transit[1]) - 1 if transit[1] else saved["action"]["index"]
            if idx is None or not 0 <= idx < len(ctx["options"]) or ctx["options"][idx]["kind"] != "place":
                return _answer("어느 장소를 대중교통으로 갈지 번호와 함께 말해 주세요. 예: ‘1번 대중교통으로’")
            if ctx["options"][idx]["place"].get("example"):
                return _answer("예제 데이터 장소라 대중교통 시간표는 조회하지 않아요. 기존 일정은 그대로예요.")
            if ctx.get("details"):
                return _answer("직접 입력한 이동시간·비용으로 고른 후보는 대중교통으로 다시 계산하지 않아요. 기존 일정은 그대로예요.")
            if pending and ctx.get("place_rows"):  # 직접 입력 대기 목록은 그대로 둔다
                s["indoor_pending"] = {**pending, "length": len(s["chat"]) + 2}
            return _by_transit(s, ctx, idx, item, now)
        match = re.fullmatch(
            # ‘네’ 같은 대답을 4번으로 읽지 않도록 서수 낱말은 번/번째가 있어야 한다.
            r"(?:(첫|두|세|네|다섯)(?:번째|번)|([1-5])(?:번째|번)?)(?:걸로|으로|로|거)?(?:해줘|바꿔줘|보여줘)?",
            compact,
        )
        # 카드 버튼은 (card_id, index)로 화면의 그 항목을 고른다. 채팅 번호와 달리 모호하지 않다.
        pick = None
        if button:
            if button[0] != last.get("card_id") or not 0 <= button[1] < len(ctx["options"]):
                return _answer("최신 카드에서 다시 선택해 주세요.")
            pick = button[1]
        if pick is not None or match or compact in (
            "다른대안",
            "다른데는없어",
            "다른곳은",
            "시간만늦춰줘",
            "일정에서제외해줘",
        ):
            if not _valid(s, ctx, now):
                return _answer("일정이나 예보가 바뀌었어요. 다시 조회해 주세요.")
            choices = ctx["options"]
            if pending and ctx.get("place_rows"):
                s["indoor_pending"] = {**pending, "length": len(s["chat"]) + 2}
            if pick is not None:
                return _card(ctx, pick)
            if match and ctx.get("place_rows") and pending:
                # 장소 번호와 카드 번호가 둘 다 화면에 있어 ‘N번’만으로는 어느 쪽인지 알 수 없다.
                # 선택을 비워 다시 고르기 전에는 승인할 수 없게 한다.
                out = _card(ctx, None)
                out["reply"] = out["card"]["text"] = (
                    "‘장소 N’과 카드 항목 번호가 겹쳐요. 장소는 ‘장소 N 비용 3000원’처럼, "
                    "카드 항목은 아래 버튼으로 골라 주세요.\n\n" + out["reply"]
                )
                return out
            if match:
                key = match[1] or match[2]
                idx = int(key) - 1 if key.isdigit() else ORDER[key]
            elif compact in ("시간만늦춰줘", "일정에서제외해줘"):
                kind = "time" if compact.startswith("시간") else "skip"
                idx = next(
                    (
                        n
                        for n, o in enumerate(choices)
                        if o["kind"] == kind
                        and (kind == "skip" or as_utc(o["at"]) > as_utc(ctx["at"]))
                    ),
                    len(choices),
                )
                if idx >= len(choices) and kind == "time":
                    earlier = [o for o in choices if o["kind"] == "time"]
                    # 카드 없이 답하면 기존 카드가 정리되므로 같은 카드를 안내와 함께 다시 보여 준다.
                    out = _card(ctx, None)
                    out["reply"] = out["card"]["text"] = (
                        "더 늦은 시간 대안이 없어요. 기존 일정은 유지했어요."
                        + (
                            f" 앞당기려면 카드에서 ‘{earlier[0]['label']}’ 항목을 직접 선택해 주세요."
                            if earlier
                            else ""
                        )
                        + "\n\n"
                        + out["reply"]
                    )
                    return out
            else:
                alternatives = [  # 예산 초과 참고 장소는 번호·버튼으로 직접 골라야 한다
                    n for n, o in enumerate(choices) if o["kind"] == "place" and not o.get("over_budget")
                ]
                current = saved["action"]["index"]
                current = -1 if current is None else current
                idx = next(
                    (n for n in alternatives if n > current),
                    next((n for n in alternatives if n != current), len(choices)),
                )
            if idx >= len(choices):
                return _answer("해당 대안은 없어요. 기존 일정은 유지했어요.")
            return _card(ctx, idx)
    if SAFE.search(compact) and (out := _safe_reply(s, compact, now)):
        return out
    if BLOCK.search(compact) and re.search("실내|대안|일정", compact):
        return _answer(
            "이동 안전을 확인할 수 없어 외출 추천을 보류할게요. 기존 일정은 그대로예요."
        )
    if not re.search(
        "실내.*(?:대안|추천|찾|갈|바꿔|보여|어디|장소)|날씨대안|비대안|비오는데.*일정|날씨.*일정",
        compact,
    ):
        return None
    if re.search("말고|말아|하지마|싫|취소|보류|안해|필요없", compact):
        return _answer("기존 일정을 그대로 유지했어요.")
    state = s["state"]
    items = [
        i
        for i in state.items
        if i.type in schedule.EDITABLE
        and i.status != "cancelled"
        and getattr(i, "at", None)
        and as_utc(i.at) > as_utc(now)
        and (getattr(i, "outdoor", False) or getattr(i, "weather_area", None))
    ]
    def _key(i):
        return re.sub(r"\s+", "", getattr(i, "name", "") or "")

    mentioned = [i for i in state.items if _key(i) and _key(i) in compact]
    # 이름이 겹치면 가장 길게 일치한 일정만 본다(‘해안 산책 입장권’ > ‘해안 산책’).
    mentioned = [
        i for i in mentioned if not any(_key(i) in _key(o) != _key(i) for o in mentioned)
    ]
    named = [i for i in mentioned if i in items]
    if mentioned and not named and not details:
        # 사용자가 지정한 일정이 대상이 아니면 다른 일정 카드로 넘어가지 않는다.
        i = mentioned[0]
        why = (
            "이미 취소된 일정이에요"
            if i.status == "cancelled"
            else "예약·입장권 일정이라 앱에서 바꿀 수 없어요"
            if i.type not in schedule.EDITABLE
            else "이미 시작했거나 지난 일정이에요"
            if not getattr(i, "at", None) or as_utc(i.at) <= as_utc(now)
            else "야외 일정이 아니라 날씨 대안 대상이 아니에요"
        )
        return _answer(f"{i.name}: {why}. 기존 일정은 그대로예요.")
    affected = [
        i for i in items if i.id in (_notice(state, i) or {}).get("weather_items", [])
    ]
    items = (
        [i for i in items if i.id == pending["item_id"]]
        if details
        else named or affected or items
    )
    if len(items) != 1:
        return _answer(
            "야외 일정을 먼저 지정해 주세요."
            if not items
            else "어떤 일정인가요? 일정 이름과 함께 실내 대안을 요청해 주세요. "
            + ", ".join(
                f"{getattr(i, 'name', i.id)}({str(i.at)[5:10]} {str(i.at)[11:16]})"
                for i in items
            )
        )
    item = items[0]
    notice = _notice(state, item)
    if (
        notice
        and notice.get("hazard")
        and item.id not in notice.get("weather_items", [])
    ):
        return _answer("해당 일정은 이번 예보의 영향 대상이 아니에요.")
    note, restricted = weather.option_check(state, item, parse_aware(item.at), now)
    if _blocked(notice) or restricted:
        return _safe_card(s, item, now, note if restricted else "")
    if (
        notice
        and notice.get("weather_item")
        and item.id not in notice.get("weather_items", [])
    ):
        return _answer(
            "현재 이 일정에 영향을 주는 예보가 확인되지 않아요. 일정은 그대로예요."
        )
    ctx = {
        "schedule": _schedule_snapshot(state),
        "item_id": item.id,
        "revision": item.revision,
        "at": item.at,
        "notice": deepcopy(notice),
        "expires": (now + timedelta(minutes=10)).isoformat(),
    }
    if not _valid(s, ctx, now) or (getattr(item, "weather_area", None) and not notice):
        return _answer("최신 예보와 이동 가능 여부를 확인한 뒤 다시 시도해 주세요.")
    check = schedule.edit_item(state, item.id, {"at": item.at}, now)
    if not check.ok:
        return _answer(check.message)
    for flight in schedule._plan_flights(state):
        if getattr(flight, "arrive", None) and as_utc(flight.arrive) <= as_utc(
            item.at
        ) <= as_utc(schedule._latest_after(state, flight)):
            return _answer(
                "변경된 항공 도착 시각과 겹쳐 대안을 보류했어요. 일정 시간을 다시 확인해 주세요."
            )
    result = _places(s, item, now, details)
    if details:
        ctx["details"] = details
    if rows := result.get("pending"):
        s["indoor_pending"] = {**ctx, "length": len(s["chat"]) + 2, "rows": rows}
        ctx["place_rows"] = len(rows)
        lines = [
            "Google Maps 검색 결과 · 이동시간이나 비용이 확인되지 않아 장소 교체는 보류했어요."
        ]
        for n, row in enumerate(rows, 1):
            hours = next(iter(row["hours"].values()))
            route = row.get("route_text", "")
            if row.get("fare") is not None:
                route += f" · 입장료만 알려주세요 (예시 ‘장소 {n} 입장료 0원’)"
            elif row.get("one_way_min"):
                route += f" · 총비용만 입력 가능 (장소 {n} 비용 3000원 예시)"
            else:
                route += f" · 편도 시간과 총비용을 알려주세요 (예시 ‘장소 {n} 편도 10분 비용 3000원’)"
            note = f" ({row['hours_note']})" if row.get("hours_note") else ""
            lines.append(
                f"장소 {n} · {row['name']} · {'~'.join(hours)}{note} · {route} · {row['source']}"
            )
        lines.append(
            "지도에서 확인한 값으로 입력해 주세요. 예시 금액은 실제 요금과 다를 수 있어요."
        )
        result["message"] = "\n".join(lines)
    budget = state.traveler.get("max_extra_cost")
    if result.get("over"):
        head = ((f"현재 비용까지 확인된 장소 중 예산({budget:,}원) 안에 드는 곳은 없어요."
                 if result.get("pending") else f"예산({budget:,}원) 안에서 다녀올 수 있는 실내 장소는 없어요.")
                + " ‘예산 초과’ 장소는 참고로 보여 드려요. 고르기 전에는 바꾸지 않아요.")
        ctx["over_head"] = head
        result["message"] = head + ("\n" + result["message"] if result.get("pending") else "")
    options = []
    for p in result["options"]:
        over = p.get("over_budget")
        cost = (f"{p['price_krw']:,}원" if p["price_krw"] is not None
                else f"총비용 미확인 · 확인된 비용만 최소 {p['known_cost']:,}원" if over else "가격 미확인")
        if over:
            cost += f" · 예산 초과({p['known_cost'] - budget:,}원 이상)"
        source = (
            "예제 데이터"
            if p["example"]
            else "Google Maps · 사용자 확인 비용 반영"
            if details
            else "Google Maps · 경로 조회 추정"
        )
        options.append(
            {
                "kind": "place",
                "place": p,
                **({"over_budget": True} if over else {}),
                "label": f"{p['name']} · {p['arrival'][11:16]}~{p['leave'][11:16]} · {cost}",
                "reason": f"{p['reason']}\n{source} · {p['source']}",
            }
        )
    if later := _time_option(s, item, now, notice):
        options.append(later)
    if not options:
        return _answer(result["message"])
    options.append(
        {
            "kind": "skip",
            "label": "앱 일정에서 제외",
            "reason": "이 일정만 앱에서 제외해요.",
        }
    )
    ctx.update(
        options=options,
        title=("[모의] " if notice and notice.get("simulated") else "")
        + f"{getattr(item, 'name', item.id)} · {item.at[11:16]} 대안"
        + ("\n" + result["message"] if result["message"] else ""),
    )
    if "시간만늦춰" in compact:
        later = next(
            (n for n, o in enumerate(options)
             if o["kind"] == "time" and as_utc(o["at"]) > as_utc(item.at)),
            None,
        )
        if later is not None:
            return _card(ctx, later)
        out = _card(ctx, None)
        out["reply"] = out["card"]["text"] = (
            "더 늦은 시간 대안이 없어요. 기존 일정은 유지했어요.\n\n" + out["reply"]
        )
        return out
    return _card(ctx, None if options[0].get("over_budget") else 0)  # 예산 초과 참고 장소는 미리 고르지 않는다


def _time_option(s, item, now, notice):
    """같은 예보에서 계산한 시간 제안을 지금 일정에 다시 대 보고 후보로 만든다. 안 되면 None."""
    state = s["state"]
    advice = s.get("rain_advice", {}).get(item.id)
    if (
        advice
        and notice
        and not notice.get("hazard")
        and advice["source_record_id"] == notice["source_record_id"]
        and as_utc(advice["start"]) == as_utc(item.at)
        and advice.get("suggested_start")
    ):
        at = advice["suggested_start"]
        moved = schedule.edit_item(state, item.id, {"at": at}, now)
        later_note, later_blocked = weather.option_check(state, item, parse_aware(at), now)
        if (
            moved.ok
            and not moved.conflicts
            and item.id not in moved.at_risk
            and not later_blocked
        ):
            now_basis = ", ".join(advice.get("evidence") or []) or (
                f"강수 확률 최대 {advice['peak_pct']}%"
            )
            return {
                "kind": "time",
                "at": at,
                "label": f"{at[11:16]}로 "
                + ("늦추기" if as_utc(at) > as_utc(item.at) else "앞당기기"),
                "reason": f"현재 {item.at[11:16]}: {now_basis} → {at[11:16]}: "
                + (later_note or f"강수 확률 최대 {advice['suggested_pct']}%"),
            }
    return None


def _by_transit(s, ctx, idx, item, now):
    """고른 장소만 대중교통 상세로 새로 조회해 다시 계산한다. 일정은 바꾸지 않고 새 카드만 만든다."""
    place = ctx["options"][idx]["place"]
    token = external.FRESH.set(True)
    try:
        picked = _places(s, item, now, mode="transit", place_id=place["id"])
        found = next((p for p in picked["options"] if p["id"] == place["id"]), None)
        reason = picked.get("transit_reason")
    finally:
        external.FRESH.reset(token)
    options = list(ctx["options"])
    budget = s["state"].traveler.get("max_extra_cost")
    others = [o for n, o in enumerate(options) if n != idx and o["kind"] == "place"]
    if found and found.get("over_budget") and any(not o.get("over_budget") for o in others):
        # 예산 안 후보가 남아 있으면 초과 후보는 보여 주지 않는다
        reason = f"대중교통으로 가면 확인된 비용이 예산보다 {found['known_cost'] - budget:,}원 이상 더 들어요."
        found = None
    if not found:
        options.pop(idx)
        out = _card({**ctx, "options": options}, None)
        out["reply"] = out["card"]["text"] = (
            f"{place['name']}: {reason or '대중교통으로는 영업시간·예산 조건을 맞추지 못했어요.'} 후보에서 뺐어요. 기존 일정은 그대로예요.\n\n"
            + out["reply"])
        return out
    over = found.get("over_budget")
    budget = s["state"].traveler.get("max_extra_cost")
    cost = (f"{found['price_krw']:,}원" if found["price_krw"] is not None
            else f"총비용 미확인 · 확인된 비용만 최소 {found['known_cost']:,}원" if over else "가격 미확인")
    if over:
        cost += f" · 예산 초과({found['known_cost'] - budget:,}원 이상)"
    options[idx] = {
        "kind": "place",
        "mode": "transit",
        "place": found,
        **({"over_budget": True} if over else {}),
        "label": f"{found['name']} · 대중교통 · {found['arrival'][11:16]}~{found['leave'][11:16]} · {cost}",
        "reason": f"{found['reason']}\nGoogle Maps · 대중교통 경로 조회 · {found['source']}",
    }
    title = ctx["title"]
    if not over and ctx.get("over_head"):
        # 이제 예산 안 후보가 생겼으니 참고(초과) 후보와 머리말을 걷어 낸다
        chosen = options[idx]
        options = [o for o in options if not o.get("over_budget")]
        idx = options.index(chosen)
        title = title.replace("\n" + ctx.get("over_head", ""), "").replace(ctx.get("over_head", ""), "")
    # 수단을 바꿔 달라는 말은 늘어난 비용에 대한 동의가 아니다: 예산을 넘으면 다시 고르게 한다
    return _card({**ctx, "options": options, "title": title}, None if over else idx)


def same_visit(old, new) -> bool:
    """같은 장소·같은 방문 시각·같은 이동 수단이어야 같은 제안이다."""
    return all(old.get(k) == new.get(k) for k in ("id", "arrival", "leave", "mode"))


def _minutes_until(item, at) -> int:
    return max(getattr(item, "duration_min", None) or schedule.DEFAULT_MIN,
               math.ceil((as_utc(at) - as_utc(item.at)).total_seconds() / 60))


def near_visit(old, new) -> bool:
    """날씨 추천은 교통 예측이 몇 분 달라진 것까지 같은 제안으로 본다. 늦지 않는지는 새 값으로 이미 다시 계산했다."""
    gap = abs((as_utc(old["arrival"]) - as_utc(new["arrival"])).total_seconds())
    return all(old.get(k) == new.get(k) for k in ("id", "mode")) and gap <= 600


def cost_note(old, new, budget=None) -> str:
    """다시 조회해 총비용·운임·입장료 중 하나라도 바뀌면 항목별로 알린다. 모르는 값은 '미확인'."""
    keys = ("price_krw", "fare", "admission")
    if all(old.get(k) == new.get(k) for k in keys):
        return ""
    # 값이 생기거나 사라진 경우는 '바뀌었다'고 단정하지 않는다
    lead = ("비용이 바뀌었어요" if all((old.get(k) is None) == (new.get(k) is None) for k in keys)
            else "비용 정보가 달라졌어요")
    won = lambda v: f"{v:,}원" if v is not None else "미확인"
    check = f"(예산 {budget:,}원 안인지 확인 필요)" if new.get("price_krw") is None and budget is not None else ""
    return (f" · 다시 조회해 {lead}: 총 {won(new.get('price_krw'))}{check}"
            f" · 운임 {won(new.get('fare'))} · 입장료 {won(new.get('admission'))}")


def apply(s, card, now):
    ctx = card["_context"]
    item = _valid(s, ctx, now)
    stale = schedule.Result(
        False, "예보나 일정, 장소 조건이 달라졌어요. 다시 조회해 주세요."
    )
    if not item or card["action"]["index"] is None:
        return stale
    selected = ctx["options"][card["action"]["index"]]
    state = s["state"]
    if selected["kind"] == "skip":
        return schedule.remove_item(state, item.id)
    if selected["kind"] == "place":
        place = selected["place"]
        token = external.FRESH.set(True)  # 승인 직전 재확인은 캐시 대신 새로 조회한다
        try:
            # 대중교통을 골랐으면 같은 수단으로만 다시 확인한다(택시로 대신하지 않는다)
            allow = bool(selected.get("over_budget"))  # 서버에 저장된 선택이 근거(화면 값이 아니라)
            current = (_places(s, item, now, mode="transit", place_id=place["id"], allow_over=allow) if selected.get("mode")
                       else _places(s, item, now, ctx.get("details"), allow_over=allow, **selected.get("search", {})))["options"]
        finally:
            external.FRESH.reset(token)
        # 같은 장소가 새 목록에 있으면(예산·시간을 다시 통과) 새로 조회한 값으로 넣는다. 운임 몇백 원 차이로 막지 않는다
        same = near_visit if selected.get("search") else same_visit
        fresh = next((p for p in current if same(place, p)), None)
        # 예산 안 옵션이었는데 다시 보니 예산을 넘으면 막는다(초과에 동의하지 않았다)
        if fresh is None or (fresh.get("over_budget") and not allow):
            return stale
        note = cost_note(place, fresh, None if allow else state.traveler.get("max_extra_cost"))
        if allow and not note and fresh.get("known_cost") != place.get("known_cost"):
            note = f" · 다시 조회해 확인된 비용이 바뀌었어요: 최소 {place.get('known_cost') or 0:,}원 → {fresh.get('known_cost') or 0:,}원"
        place = fresh
    if selected["kind"] == "time" and _restricted(
        state, item, parse_aware(selected["at"]), now
    ):
        return stale
    result = schedule.edit_item(
        state, item.id, {"at": selected.get("at", item.at)}, now, item.revision
    )
    if not result.ok or result.conflicts or item.id in result.at_risk:
        return stale
    if selected["kind"] == "place":
        target = next(i for i in result.state.items if i.id == item.id)
        target.name, target.location, target.outdoor = (
            place["name"],
            place["name"],
            False,
        )
        target.indoor_visit = place
        if selected.get("search"):  # 뒤 일정이 없어 더 길게 잡은 방문은 돌아오는 시각까지를 일정 길이로 둔다
            target.duration_min = _minutes_until(item, place["return_at"])
        # 지도와 경로 계산이 같은 지점을 쓰도록 하고, 이전 좌표로 돌아가는 경로를 없앤다.
        target.coords = target.place_coords = place.get("place_coords")
        for key in ("lat", "lng"):
            if hasattr(target, key):
                delattr(target, key)
        target.weather_area = None
        # 다른 장소가 됐으니 추천에서 고른 장소의 ID·영업시간을 남기지 않는다. 되돌리면 다시 붙인다
        picked = {k: getattr(item, k) for k in ("place_id", "opens", "closes")
                  if getattr(item, "place_id", None) and getattr(item, k, None)}
        for key in picked:
            delattr(target, key)
        result.state.schedule_log[-1].update(
            before_name=getattr(item, "name", item.id), after_name=place["name"],
            before_place={
                "location": getattr(item, "location", None),
                "outdoor": getattr(item, "outdoor", False),
                "weather_area": getattr(item, "weather_area", None),
                "coords": routes.point(item),
                "place_coords": getattr(item, "place_coords", None),
                "duration_min": getattr(item, "duration_min", None),
                **({"picked": picked} if picked else {}),
            },
        )
        span = "왕복 이동 포함, 기존 시간 유지"
        if selected.get("search"):
            end = _end(target).astimezone(ZoneInfo(state.tz))
            span = f"이동 포함 {parse_aware(item.at).astimezone(ZoneInfo(state.tz)):%H:%M}~{end:%H:%M}"
        result.message = f"{getattr(item, 'name', item.id)} → {place['name']} ({span})"
        result.message += note
    return result
