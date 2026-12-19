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

LEAD = timedelta(minutes=10)  # 출발까지 여유 = 카드 유효 시간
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


def _find(s, now, mode=None, place_id=None, depart=None, allow_over=False):
    """(카드 목록, 안내문). 조회 실패나 검증 실패면 카드 없이 사유만 돌려준다. 값을 만들지 않는다.
    mode='transit'이면 place_id 한 곳만 대중교통 상세(노선·시각)로 다시 계산한다.
    depart: 승인 직전 재확인은 카드에 적은 출발 시각 그대로 다시 조회한다(1분만 지나도 시각이 바뀌어 늘 거절되던 문제).
    예산 안 후보가 하나도 없으면 예산을 넘는 후보를 '참고'로 보여 준다(추천이 아니라 정보, 사용자가 골라야 반영).
    allow_over: 예산 초과를 알고 고른 카드의 승인 직전 재확인."""
    state = s["state"]
    tz = ZoneInfo(state.tz)
    items = _timed(state)
    before = next((i for i in reversed(items) if as_utc(i.at) <= as_utc(now)), None)
    # 카드를 읽고 승인할 시간(카드 유효 10분)을 두고 출발한다
    start = now + LEAD
    if before:  # 진행 중인 일정이 끝난 뒤에 출발한다
        start = max(start, parse_aware(before.at) + timedelta(minutes=getattr(before, "duration_min", None) or schedule.DEFAULT_MIN))
    floor = start.replace(second=0, microsecond=0)
    start = floor if floor == start else floor + timedelta(minutes=1)  # 분 단위로 올림
    if depart is not None:
        if as_utc(depart) < as_utc(now):  # 출발 시각이 지났으면 새로 추천받아야 한다
            return [], "출발 시각이 지났어요."
        start = depart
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
    if place_id:
        records = [r for r in records if r["id"] == place_id]
    for row in records:
        row["one_way_min"] = None  # 지역 중심 기준 차량 시간이 아니라 실제 두 구간 조회값만 쓴다
    # 다음 일정 좌표가 없으면 출발지가 아니라 다음 일정 지역 중심으로 돌아간다고 보고 '추정'이라 밝힌다
    budget = state.traveler.get("max_extra_cost")
    indoor_routes.enrich(records, start_point, start, now, destination or center, mode, budget,
                         parse_aware(after.at))
    copy = state.model_copy(deep=True)
    copy.items.append(gap)
    # 가격을 모르는 곳도 '가격 미확인'으로 보여 준다(예산 안이라고 단정하지 않음). 가격이 확인돼 넘으면 뺀다
    found = indoor.recommend_indoor(
        copy, GAP, now, [r for r in records if r["one_way_min"]], travel_allowed=True,
        budget_krw=None, interests=state.traveler.get("interests") or (),
        deadline=parse_aware(after.at),
    )
    # 합계를 몰라도 확인된 부분(운임·입장료)만으로 예산을 넘으면 뺀다
    known = {r["id"]: r.get("known_fare", 0) + (r.get("admission") or 0) for r in records if r["one_way_min"]}
    within = [p for p in found["options"] if budget is None or known.get(p["id"], 0) <= budget]
    over = not within and not allow_over and bool(found["options"])
    if not allow_over:
        found["options"] = within or found["options"]
    if not found["options"] and mode == "transit":
        reason = indoor_routes.transit_reason(next(iter(records), None), start, parse_aware(after.at), state.tz)
        if reason:
            return [], reason
    if not found["options"]:
        return [], f"{getattr(after, 'name', after.id)} 전까지 다녀올 수 있는 곳을 찾지 못했어요. " + (
            found["message"] or f"확인된 가격이 예산({budget:,}원)을 넘어요.")
    start_label = "직전 일정 위치" if origin else "지역 중심(추정)"
    end_label = f"{getattr(after, 'name', after.id)}" if destination else f"{area} 중심(추정)"
    cards = []
    head = (f"예산({budget:,}원) 안에서 다녀올 수 있는 곳은 없어요. 아래는 확인된 비용만으로도 예산을 넘는 곳이라 참고로 보여 드려요.\n"
            if over else "")
    for p in found["options"]:
        # 같은 장소가 영업 구간별로 여러 줄일 수 있다: 경로를 조회했고 추천 시각이 영업시간 안인 줄을 쓴다
        row = next((r for r in records if r["id"] == p["id"] and r["one_way_min"]
                    and r["hours"][day.isoformat()][0] <= p["arrival"][11:16]
                    and p["leave"][11:16] <= r["hours"][day.isoformat()][1]), None)
        if row is None:
            continue
        floor = known.get(p["id"], 0)  # 확인된 운임·입장료만 더한 하한
        cost = f"{p['price_krw']:,}원" if p["price_krw"] is not None else (
            f"미확인 · 확인된 비용만 최소 {floor:,}원" if over  # 이미 예산을 넘었으니 '예산 안인지 확인'이 아니다
            else f"가격 미확인(예산 {budget:,}원 안인지 확인 필요)" if budget is not None else "가격 미확인")
        fare = "미확인" if row["fare"] is None else f"{row['fare']:,}원"
        opens, closes = row["hours"][day.isoformat()]
        extra = floor - budget if over else 0
        cards.append({
            "text": (
                head
                + f"{p['name']} {p['arrival'][11:16]}~{p['leave'][11:16]} 일정을 추가할까요? 총 {cost}"
                + (f" · 예산보다 {extra:,}원 이상 더 들어요" if over else "") + "\n"
                f"{start_label} → {row['mode']} {row['one_way_min']}분 → {p['name']} → {row['return_min']}분 → {end_label}"
                f" · 운임 {fare}({row['basis']}) · {p['reason']}"
                + (f"\n{indoor_routes.steps_text(row, state.tz)}" if mode == "transit" else "")
                + (f"\n{indoor_routes.compare_text(row)} · ‘대중교통으로’라고 하면 탈 노선과 시각을 확인해요."
                   if mode is None and "transit_min" in row else "")
                + f"\n출처 {p['source']} · 외부 예약은 하지 않아요."
            ),
            "buttons": ["예산 넘어도 추가" if over else "일정에 추가", "취소"],  # 화면은 카드마다 버튼 목록이 있어야 그린다(없으면 루티 화면이 멈춤)
            "action": {"type": "add_item", **({"over_budget": True} if over else {}), "item": {
                "name": p["name"], "at": p["arrival"], "location": area,
                "duration_min": row["visit_min"],
                # 같은 요일로 추정한 영업시간은 확정 제약으로 저장하지 않는다
                **({} if row.get("hours_note") else {"opens": opens, "closes": closes}),
            }},
            "_context": {"nearby": True, "place": p, "pick_mode": mode, "over_budget": over or allow_over, "known": known.get(p["id"], 0), "depart": start.isoformat(),
                         "route": {k: row.get(k) for k in ("mode", "fare", "admission", "one_way_min", "return_min", "steps")},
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
    transit = indoor_chat.TRANSIT.fullmatch(compact)
    if pending and ((m := PICK.fullmatch(compact)) or transit):
        if len(s["chat"]) != pending["length"] or as_utc(now) > as_utc(pending["cards"][0]["_context"]["expires"]):
            return indoor_chat._answer("이전 추천이 만료됐어요. 근처 장소를 다시 물어봐 주세요.")
        n = int((transit or m)[1] or pending.get("selected", 1))
        if n > len(pending["cards"]):
            return indoor_chat._answer("해당 번호의 후보가 없어요. 기존 일정은 그대로예요.")
        s["nearby_pending"] = {**pending, "length": len(s["chat"]) + 2, "selected": n}
        card = pending["cards"][n - 1]
        if transit:
            return _by_transit(s, card, now)
        return indoor_chat._answer(card["text"], dict(card))
    if not ASK.search(compact) or re.search("실내|비와|비오|비가|비내|날씨|공항", compact):
        return None
    cards, message = _find(s, now)
    if not cards:
        return indoor_chat._answer(message)
    first = dict(cards[0])
    s["nearby_pending"] = {"cards": cards, "length": len(s["chat"]) + 2, "selected": 1}  # 번호·대중교통 선택용
    if len(cards) > 1:
        others = ", ".join(f"{n}. {c['_context']['place']['name']}" for n, c in enumerate(cards, 1))
        first["text"] += f"\n다른 후보: {others} ('2번'처럼 말하면 바꿔요)"
    return indoor_chat._answer(first["text"], first)


def _by_transit(s, card, now):
    """고른 후보만 대중교통 상세로 새로 조회한다. 못 맞추거나 노선을 못 찾으면 알리고, 일정은 바꾸지 않는다."""
    place = card["_context"]["place"]
    token = external.FRESH.set(True)
    try:
        cards, message = _find(s, now, "transit", place["id"], parse_aware(card["_context"]["depart"]))
    finally:
        external.FRESH.reset(token)
    if not cards:
        return indoor_chat._answer(
            f"{place['name']}: {message} 기존 추천과 일정은 그대로예요.".replace("  ", " "))
    return indoor_chat._answer(cards[0]["text"], dict(cards[0]))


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
        # 대중교통을 골랐으면 같은 수단·같은 장소로만 다시 확인한다(택시로 대신하지 않는다)
        cards, _ = _find(s, now, ctx.get("pick_mode"), seen["id"] if ctx.get("pick_mode") else None,
                         parse_aware(ctx["depart"]), ctx.get("over_budget", False))
    finally:
        external.FRESH.reset(token)
    # 같은 장소가 같은 도착·출발 시각으로 다시 나오면 된다(새 목록은 예산·시간을 다시 통과한 것).
    # 일정에는 이름·시각만 들어가므로 운임 몇백 원 차이로 승인을 막지 않는다
    same = next((c for c in cards if indoor_chat.same_visit(seen, c["_context"]["place"])), None)
    # 예산 안 카드였는데 다시 보니 예산을 넘으면 막는다(사용자는 초과에 동의하지 않았다)
    if same is None or (same["_context"]["over_budget"] and not ctx.get("over_budget")):
        return stale
    # 예산 초과를 알고 고른 카드엔 '예산 안인지 확인 필요'를 붙이지 않는다
    budget = None if ctx.get("over_budget") else s["state"].traveler.get("max_extra_cost")
    note = indoor_chat.cost_note(seen, same["_context"]["place"], budget)
    old_floor, new_floor = ctx.get("known", 0), same["_context"]["known"]
    if not note and new_floor != old_floor:  # 총액을 몰라도 확인된 비용 하한이 바뀌면 알린다
        note = f" · 다시 조회해 확인된 비용이 바뀌었어요: 최소 {old_floor:,}원 → {new_floor:,}원"
    card["_note"] = note
    return None
