"""날씨와 무관한 빈 시간 근처 장소 추천. 카드는 기존 add_item 승인 경로를 쓰고 승인 직전 다시 조회한다."""

import re
from datetime import timedelta
from zoneinfo import ZoneInfo

from reroute import external
from reroute.agent import indoor_chat
from reroute.pipeline import indoor_routes, indoor_search, routes
from reroute.tools import indoor, schedule, weather
from reroute.tools.timeutil import as_utc, parse_aware
from reroute.types import Item

ASK = re.compile(r"(근처|주변).*(어디|갈|추천|가볼|뭐하)")
PICK = re.compile(r"(?:장소)?([1-3])번(?:으로|걸로|추가)?(?:해줘|할게)?")
GAP = "NEARBY-GAP"
AIRPORT_ASK = re.compile(r"공항.*(?:버스|대중교통).*택시|공항.*택시.*(?:버스|대중교통)|(?:버스|대중교통).*택시.*공항|택시.*(?:버스|대중교통).*공항")
# shortcut: 국내 공항 4곳만 둔다, 다른 공항 여행이 생기면 표에 추가한다
AIRPORTS = {
    "CJU": ("제주공항", {"latitude": 33.5113, "longitude": 126.4930}),
    "GMP": ("김포공항", {"latitude": 37.5583, "longitude": 126.7906}),
    "ICN": ("인천공항", {"latitude": 37.4602, "longitude": 126.4407}),
    "PUS": ("김해공항", {"latitude": 35.1795, "longitude": 128.9382}),
}


def _timed(state):
    return sorted(
        (i for i in state.items if i.status != "cancelled" and getattr(i, "at", None)),
        key=lambda i: as_utc(i.at),
    )


def _find(s, now):
    """(카드 목록, 안내문). 조회 실패나 검증 실패면 카드 없이 사유만 돌려준다. 값을 만들지 않는다."""
    state = s["state"]
    tz = ZoneInfo(state.tz)
    items = _timed(state)
    before = next((i for i in reversed(items) if as_utc(i.at) <= as_utc(now)), None)
    start = now
    if before:  # 진행 중인 일정이 끝난 뒤에 출발한다
        start = max(now, parse_aware(before.at) + timedelta(minutes=getattr(before, "duration_min", None) or schedule.DEFAULT_MIN))
    floor = start.replace(second=0, microsecond=0)
    start = floor if floor == start else floor + timedelta(minutes=1)  # 분 단위로 올림
    after = next((i for i in items if as_utc(i.at) > as_utc(now)), None)
    if not after:
        return [], "다음 일정이 없어 빈 시간을 계산할 수 없어요."
    if as_utc(after.at) <= as_utc(start):  # 진행 중 일정이 끝나기 전에 다음 일정이 시작한다
        return [], f"{getattr(after, 'name', after.id)}까지 빈 시간이 없어요."
    if parse_aware(after.at).astimezone(tz).date() != start.astimezone(tz).date():
        return [], "오늘 남은 일정이 없어요. 다음 일정 날짜에 다시 물어봐 주세요."
    area = getattr(after, "weather_area", None) or getattr(after, "location", None)
    if area not in indoor_search.AREAS:
        return [], f"다음 일정 지역({area or '미확인'})은 장소 검색을 지원하지 않아요."
    minutes = int((as_utc(after.at) - as_utc(start)).total_seconds() // 60)
    gap = Item(id=GAP, type="appointment", at=start.isoformat(), duration_min=minutes, location=area, outdoor=True)
    # 실시간 예보는 다음 일정 ID로 저장되므로 그 일정을 빈 시간대로 옮겨 본 사본으로 검사한다
    probe = after.model_copy(update={"at": start.isoformat(), "duration_min": minutes, "outdoor": True})
    note, blocked = weather.option_check(state, probe, start, now)
    if blocked:  # 태풍 등 이동 제한 중에는 외출을 권하지 않는다
        return [], f"{note or '이동 위험이 커서'}. 근처 장소 추천은 보류해요."
    origin = routes.point(before) if before else None
    lat, lon = indoor_search.AREAS[area]
    center = {"latitude": lat, "longitude": lon}
    start_point = origin or center
    destination = routes.point(after)
    day = parse_aware(after.at).astimezone(tz).date()
    records = indoor_search.search(area, day, start_point, indoor_search.radius_for(minutes))
    if records is None:
        return [], "실제 장소를 조회하지 못했어요. 추천 없이 기존 일정을 유지할게요."
    for row in records:
        row["one_way_min"] = None  # 지역 중심 기준 차량 시간이 아니라 실제 두 구간 조회값만 쓴다
    # 다음 일정 좌표가 없으면 출발지가 아니라 다음 일정 지역 중심으로 돌아간다고 보고 '추정'이라 밝힌다
    indoor_routes.enrich(records, start_point, start, now, destination or center)
    copy = state.model_copy(deep=True)
    copy.items.append(gap)
    budget = state.traveler.get("max_extra_cost")
    # 가격을 모르는 곳도 '가격 미확인'으로 보여 준다(예산 안이라고 단정하지 않음). 가격이 확인돼 넘으면 뺀다
    found = indoor.recommend_indoor(
        copy, GAP, now, [r for r in records if r["one_way_min"]], travel_allowed=True,
        budget_krw=None, interests=state.traveler.get("interests") or (),
        deadline=parse_aware(after.at),
    )
    # 합계를 몰라도 확인된 부분(운임·입장료)만으로 예산을 넘으면 뺀다
    known = {r["id"]: r.get("known_fare", 0) + (r.get("admission") or 0) for r in records if r["one_way_min"]}
    found["options"] = [p for p in found["options"] if budget is None or known.get(p["id"], 0) <= budget]
    if not found["options"]:
        return [], f"{getattr(after, 'name', after.id)} 전까지 다녀올 수 있는 곳을 찾지 못했어요. " + (
            found["message"] or f"확인된 가격이 예산({budget:,}원)을 넘어요.")
    start_label = "직전 일정 위치" if origin else "지역 중심(추정)"
    end_label = f"{getattr(after, 'name', after.id)}" if destination else f"{area} 중심(추정)"
    cards = []
    for p in found["options"]:
        # 같은 장소가 영업 구간별로 여러 줄일 수 있다: 경로를 조회했고 추천 시각이 영업시간 안인 줄을 쓴다
        row = next((r for r in records if r["id"] == p["id"] and r["one_way_min"]
                    and r["hours"][day.isoformat()][0] <= p["arrival"][11:16]
                    and p["leave"][11:16] <= r["hours"][day.isoformat()][1]), None)
        if row is None:
            continue
        cost = f"{p['price_krw']:,}원" if p["price_krw"] is not None else (
            f"가격 미확인(예산 {budget:,}원 안인지 확인 필요)" if budget is not None else "가격 미확인")
        fare = "미확인" if row["fare"] is None else f"{row['fare']:,}원"
        opens, closes = row["hours"][day.isoformat()]
        cards.append({
            "text": (
                f"{p['name']} {p['arrival'][11:16]}~{p['leave'][11:16]} 일정을 추가할까요? 총 {cost}\n"
                f"{start_label} → {row['mode']} {row['one_way_min']}분 → {p['name']} → {row['return_min']}분 → {end_label}"
                f" · 운임 {fare}({row['basis']}) · {p['reason']}\n출처 {p['source']} · 외부 예약은 하지 않아요."
            ),
            "buttons": ["일정에 추가", "보류"],  # 화면 카드는 버튼 목록이 있어야 그린다
            "action": {"type": "add_item", "item": {
                "name": p["name"], "at": p["arrival"], "location": area,
                "duration_min": row["visit_min"],
                # 같은 요일로 추정한 영업시간은 확정 제약으로 저장하지 않는다
                **({} if row.get("hours_note") else {"opens": opens, "closes": closes}),
            }},
            "_context": {"nearby": True, "place": p,
                         "route": {k: row[k] for k in ("mode", "fare", "admission", "one_way_min", "return_min")},
                         "schedule": indoor_chat._schedule_snapshot(state),
                         "expires": (now + timedelta(minutes=10)).isoformat()},
        })
    if not cards:
        return [], "추천 후보의 경로·영업시간을 확인하지 못했어요. 기존 일정은 그대로예요."
    return cards, ""


def airport(s, now):
    """버스(대중교통)와 택시를 각각 조회한다. 한쪽이 실패해도 다른 쪽은 보여 주고 일정은 바꾸지 않는다."""
    state = s["state"]
    codes = {getattr(i, "location", None) for i in state.items if i.type == "flight" and i.status != "cancelled"}
    codes &= AIRPORTS.keys()
    if len(codes) != 1:
        return "어느 공항인지 일정에서 확인할 수 없어요. 공항 이름과 함께 다시 물어봐 주세요."
    name, target = AIRPORTS[codes.pop()]
    timed = _timed(state)
    before = next((i for i in reversed(timed) if as_utc(i.at) <= as_utc(now)), None)
    # 첫 일정 전이면 다음 일정 장소를 출발점으로 추정한다(현재 위치는 모른다)
    ref = before or next((i for i in timed if as_utc(i.at) > as_utc(now)), None)
    origin, label = (routes.point(ref), "직전 일정 위치" if before else "다음 일정 위치(추정)") if ref else (None, "")
    area = getattr(ref, "location", None) if ref else None
    if not origin and area in indoor_search.AREAS:
        lat, lon = indoor_search.AREAS[area]
        origin, label = {"latitude": lat, "longitude": lon}, f"{area} 중심(추정)"
    if not origin:
        return "출발 위치 좌표가 없어 공항 이동을 비교할 수 없어요. 일정의 장소를 먼저 확인해 주세요."
    slot = routes.slot(now)
    found = (  # 지도 API 하루 상한·캐시를 거친다
        ("대중교통", external.cached(("airport-transit", *origin.values(), *target.values(), *slot),
                                  lambda: routes.transit(origin, target, now), spend_once=False)),
        ("택시", external.cached(("airport-taxi", *origin.values(), *target.values(), *slot),
                               lambda: routes.taxi(origin, target, now, now), spend_once=False)),
    ) if routes.allowed() else (("대중교통", None), ("택시", None))
    lines = [f"{label} → {name} ({now.astimezone(ZoneInfo(state.tz)):%H:%M} 출발 기준)"]
    for mode, r in found:
        if r is None:
            lines.append(f"{mode}: 조회 실패")
        else:
            fare = "미확인" if r["fare"] is None else f"{r['fare']:,}원"
            lines.append(f"{mode}: {r['minutes']}분 · 운임 {fare} ({r['provider']}, {r['basis']})")
    if all(r is None for _, r in found):
        lines.append("두 경로 모두 조회하지 못해 비교를 보류해요.")
    lines.append("대중교통 운임은 1인 기준, 택시비는 통행료 포함 예상치예요. 일정은 바꾸지 않았어요.")
    return "\n".join(lines)


def reply(s, text, now):
    compact = re.sub(r"\s+", "", text).rstrip(".?!")
    if AIRPORT_ASK.search(compact):
        s.pop("nearby_pending", None)
        return indoor_chat._answer(airport(s, now))
    pending = s.pop("nearby_pending", None)
    if pending and (m := PICK.fullmatch(compact)):
        n = int(m.group(1))
        if len(s["chat"]) != pending["length"] or as_utc(now) > as_utc(pending["cards"][0]["_context"]["expires"]):
            return indoor_chat._answer("이전 추천이 만료됐어요. 근처 장소를 다시 물어봐 주세요.")
        if n > len(pending["cards"]):
            return indoor_chat._answer("해당 번호의 후보가 없어요. 기존 일정은 그대로예요.")
        return indoor_chat._answer(pending["cards"][n - 1]["text"], dict(pending["cards"][n - 1]))
    if not ASK.search(compact) or re.search("실내|비와|비오|비가|비내|날씨|공항", compact):
        return None
    cards, message = _find(s, now)
    if not cards:
        return indoor_chat._answer(message)
    first = dict(cards[0])
    if len(cards) > 1:
        s["nearby_pending"] = {"cards": cards, "length": len(s["chat"]) + 2}
        others = ", ".join(f"{n}. {c['_context']['place']['name']}" for n, c in enumerate(cards, 1))
        first["text"] += f"\n다른 후보: {others} ('2번'처럼 말하면 바꿔요)"
    return indoor_chat._answer(first["text"], first)


def recheck(s, card, now):
    """승인 직전: 일정이 그대로이고 같은 장소의 시간·가격이 그대로일 때만 None. 아니면 사유."""
    ctx = card["_context"]
    stale = "일정이나 장소 경로·가격이 달라졌어요. 근처 장소를 다시 물어봐 주세요."
    if as_utc(now) > as_utc(ctx["expires"]) or ctx["schedule"] != indoor_chat._schedule_snapshot(s["state"]):
        return stale
    seen = ctx["place"]
    if as_utc(seen["arrival"]) <= as_utc(now):
        return stale
    token = external.FRESH.set(True)  # 캐시가 아니라 지금 다시 조회한다
    try:
        cards, _ = _find(s, now)
    finally:
        external.FRESH.reset(token)
    # 같은 장소·총비용·도착/출발 시각·경로(수단·운임·입장료·이동 시간)여야 한다
    keys = ("id", "price_krw", "arrival", "leave")
    if not any(all(c["_context"]["place"].get(k) == seen.get(k) for k in keys)
               and c["_context"]["route"] == ctx.get("route") for c in cards):
        return stale
    return None
