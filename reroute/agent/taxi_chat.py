"""루티에서 공항 직행 구간을 확인하고, 조회와 저장을 각각 승인받는다."""

import re
from datetime import timedelta

from reroute.agent import place_taxi
from reroute.agent.taxi_common import ACTION, _answer, _local, _summary
from reroute.pipeline import airport_taxi as taxi
from reroute.pipeline import routes
from reroute.tools import schedule
from reroute.tools.indoor import place_coords
from reroute.tools.place_recommendations import unresolved

NAMES = {"CJU": "제주", "GMP": "김포", "ICN": "인천"}
STALE = "항공편이나 목적지가 바뀌었어요. 공항 택시 견적을 다시 요청해 주세요."


def dismiss(s):
    """대화가 바뀌면 해당 카드의 미승인 견적만 버린다."""
    pending = s.get("pending_taxi")
    if pending and any((card.get("_context") or {}).get("ref") == pending["id"]
                       for card in s["cards"].values() if card["action"]["type"] == ACTION):
        s.pop("pending_taxi")


def _segments(s):
    """도착일에 바로 갈 숙소·약속을 고른다. 밤 비행 직후 자정을 넘긴 일정도 포함한다."""
    state = s["state"]
    active = [i for i in state.items if i.status != "cancelled"]
    restored = taxi.capture_arrival(s)
    airports = taxi.airports(s)
    for flight in active:
        if not (code := airports.get(flight.id)):
            continue
        original = _local(state, flight.arrive)
        latest = (restored.latest if restored and restored.flight_id == flight.id
                  else schedule._latest_after(state, flight))
        arrival = _local(state, latest)
        for item in active:
            if item.type not in ("appointment", "hotel"):
                continue
            hotel = item.type == "hotel"
            at = getattr(item, "checkin_until" if hotel else "at", None)
            if not at:
                continue
            at = _local(state, at)
            if at < min(original, arrival) or (at.date() > arrival.date() and at - arrival > timedelta(hours=6)):
                continue
            label = (f"{flight.flight} · {arrival:%m/%d %H:%M} {NAMES[code]}공항 → {item.display_name}"
                     f" · {'체크인 마감' if hotel else '약속'} {at:%m/%d %H:%M}")
            yield {"flight_id": flight.id, "destination_id": item.id, "airport": code, "label": label,
                   "revision": item.revision, "location": "장소 미정" if unresolved(item) else getattr(item, "location", None),
                   "point": place_coords(getattr(item, "place_coords", None)), "kind": item.type,
                   "name": item.display_name, "number": flight.flight}


def _route_card(row, place=None):
    point = place[1] if place else row["point"]
    if not point:
        location = row["location"]
        query = location if location and not re.fullmatch(r"[A-Z]+-\d+", location) else row["name"]
        if not query or query in ("새 약속", "장소 미정", row["destination_id"]):
            return _answer(f"{row['label']}\n일정에 정확한 장소명이나 주소를 등록한 뒤 다시 요청해 주세요.")
        return _answer(f"{row['label']}\n카카오에서 ‘{query}’ 위치를 검색할까요? 검색어만 보내요.",
                       button="장소 검색", row=row, query=query)
    label = row["label"] + (f"\n{place[0]}" if place else "")
    return _answer(f"{label}\n편도 시간과 요금을 확인할까요?\n조회와 저장 시 카카오모빌리티에 출발·도착 좌표를 보내고,"
                   " 출발까지 10분 넘게 남으면 출발 예정 시각도 보내요.",
                   button="예상 요금 조회", row=row, destination=point)


def _saved(s):
    e = s.get("airport_taxi")
    if not e:
        return _answer("저장한 공항 택시 견적이 없어요.")
    if notice := taxi.saved_notice(s, e):
        return _answer(notice)
    target = next((i for i in s["state"].items if i.id == e.destination_id
                   and i.revision == e.destination_revision and i.status != "cancelled"), None)
    if not target:
        return _answer("목적지가 바뀌었어요. 공항 택시 견적을 다시 조회해 주세요.")
    return _answer(f"승인 당시의 견적 · {NAMES[e.airport]}공항 → {target.display_name}\n" + _summary(s["state"], e))


def _pick(s, ctx, index):
    if "ride" in ctx:
        return place_taxi.pick(s, ctx, index)
    if "bag_question" in ctx and index in (0, 1):
        label = "있음" if index == 0 else "없음"
        return _answer(f"이번 여행의 위탁 수하물을 ‘{label}’으로 설정하고 견적을 계속 확인할까요?",
                       button="이번 여행에 적용", bag=index == 0, resume=ctx["bag_question"])
    options = ctx.get("rows") or ctx.get("places", [])
    if not 0 <= index < len(options):
        return _answer("선택할 수 없는 번호예요. 공항 택시 견적을 다시 요청해 주세요.")
    row = ctx.get("row") or options[index]
    if row not in _segments(s):
        return _answer(STALE)
    return _route_card(row, options[index] if "places" in ctx else None)


def _arrival_rows(s, origin, destination):
    """입력한 공항과 목적지가 모두 맞는 도착편 구간만 반환한다."""
    airport = re.sub(r"\s+", "", origin).replace("국제공항", "공항")
    target = re.sub(r"\s+", "", destination)
    kind = place_taxi.ALIASES.get(target)
    return [row for row in _segments(s)
            if airport.lower() in ("공항", NAMES[row["airport"]] + "공항", row["number"].lower() + "공항")
            and (row["kind"] == kind or re.sub(r"\s+", "", row["name"]) == target)]


def reply(s, text, button=None, *, now=None):
    compact = re.sub(r"\s+", "", text).rstrip(".?!")
    last = (s["chat"][-1].get("card") or {}) if s["chat"] else {}
    current = s["cards"].get(last.get("card_id"), {})
    if current.get("action", {}).get("type") == ACTION:
        ctx = current["_context"]
        if button:
            if (not taxi.available(s) or button[0] != last["card_id"]
                    or not 0 <= button[1] < len(current["choices"])):
                return _answer(STALE)
            return _pick(s, ctx, button[1])
        if re.fullmatch(r"(?:취소|거절|보류|싫어|아니)(?:해줘|할게|요)?", compact):
            return _answer("택시 견적 확인을 취소했어요. 기존 일정은 그대로예요.")
        if current["choices"] and (m := re.fullmatch(r"(\d{1,2})(?:번)?", compact)):
            return _pick(s, ctx, int(m[1]) - 1) if taxi.available(s) else _answer(STALE)
        if "bag_question" in ctx and (m := re.fullmatch(r"(?:위탁)?(?:수하물|짐)(?:이)?(있|없)어(?:요)?", compact)):
            return _pick(s, ctx, int(m[1] == "없"))
        if "airport_destination" in ctx and re.fullmatch(r"[가-힣A-Za-z]{2,15}공항", compact):
            if not taxi.available(s):
                return _answer(STALE)
            return place_taxi.start(s, compact, ctx["airport_destination"], now)
    entering = (current.get("_context") or {}).get("input_route")
    if button or re.search("버스|대중교통|리무진|말고|거절|취소|승인", compact):
        return None
    if "택시" not in compact and not (entering and "까지" in compact):
        return None
    # '얼마까지'와 '3시까지'는 목적지가 아니다. 대기 카드보다 예산·일정 요청을 우선한다.
    if re.search(r"예산(?!군|역)|한도|얼마까지|택시비설정", compact):
        return None
    if entering and re.search(r"(?:\d{1,2}:\d{2}|(?:\d+|한|두|세|네|다섯|여섯|일곱|여덟|아홉|열)시(?:반|\d+분)?"
                              r"|\d+분|오늘|내일|모레)까지|(?:약속|일정).*(?:추가|변경|수정|삭제|미뤄|늦춰|당겨)", compact):
        return None
    if "저장" in compact and "택시" in compact and "견적" in compact and s["scenario_id"] == "custom":
        saved = s.get("place_taxi")
        if "장소간" in compact or (saved and "공항" not in compact and
                               (not s.get("airport_taxi") or saved.checked_at >= s["airport_taxi"].checked_at)):
            return place_taxi.saved(s, saved)
        return _saved(s)
    if not taxi.available(s) or not (entering or re.search(r"공항(?:에서|택시)|택시(?:비|요금|견적|로얼마)", compact)):
        return None
    if re.search(r"택시(?:비|요금)?(?:가|는)?(?:비싸|싫)|부르|불러|예약해|호출해", compact):
        return None
    origin, destination = place_taxi.route_names(text)
    matched = None
    if origin:
        matched = _arrival_rows(s, origin, destination) if origin.endswith("공항") else []
        if not matched and origin != "공항":
            return place_taxi.start(s, origin, destination, now)
        if not matched and re.sub(r"\s+", "", destination) not in place_taxi.ALIASES:
            airports = set(taxi.airports(s).values())
            if len(airports) == 1:
                return place_taxi.start(s, NAMES[airports.pop()] + "공항", destination, now)
            return _answer(f"목적지는 ‘{destination}’이에요. 출발 공항 이름만 알려 주세요.",
                           input_route=True, airport_destination=destination)
    if not origin and re.search(r"공항(?:으로|까지|가는|갈)", compact):
        return None
    if "공항" not in compact:
        if "장소간" in compact or "까지" in compact or not taxi.airports(s):
            return place_taxi.start(s, origin, destination, now)
        if "택시견적" not in compact and not re.fullmatch(r"택시(?:비|요금)(?:얼마.*|알려.*|보여.*)?", compact):
            return None
    if not taxi.airports(s):
        if "공항" not in compact:
            return None
        return _answer("일정에서 도착 항공편을 확인해 주세요. 편명과 도착 시각, 도착 공항(제주·김포·인천)이 필요해요.")
    rows = matched if matched is not None else list(_segments(s))
    if matched is None and ("숙소" in compact or "호텔" in compact) and "약속" not in compact:
        rows = [r for r in rows if r["kind"] == "hotel"]
    elif matched is None and "약속" in compact:
        rows = [r for r in rows if r["kind"] == "appointment"]
    for key in ("number", "name"):
        matches = [r for r in rows if re.sub(r"\s+", "", r[key]).lower() in compact.lower()]
        if matches:
            rows = matches
    if not rows:
        return _answer("공항에서 바로 갈 일정을 찾지 못했어요. 도착편과 도착일의 숙소 또는 약속 시각을 확인해 주세요.")
    if not isinstance(s["state"].traveler.get("checked_bag"), bool):
        return _answer("공항 출발 시각을 계산할게요. 위탁 수하물이 있나요?",
                       choices=["위탁 수하물 있음", "위탁 수하물 없음"], bag_question=text)
    if len(rows) == 1:
        return _route_card(rows[0])
    return _answer("공항에서 어디로 이동할까요? 편명과 목적지를 골라 주세요.",
                   choices=[r["label"] for r in rows[:21]], rows=rows[:21])


def confirm(s, card, now):
    """검색·조회·저장은 현재 카드의 버튼으로만 진행한다. 저장 직전에는 기존 견적 검증을 다시 거친다."""
    ctx = card["_context"]
    if not taxi.available(s):
        return _answer(STALE), 409
    if "ride" in ctx:
        return place_taxi.confirm(s, ctx, now)
    if "ref" in ctx:
        result = taxi.review(s, now, ref=ctx["ref"])
    else:
        row = ctx["row"]
        if row not in _segments(s):
            return _answer(STALE), 409
        if "query" in ctx:
            places = routes.taxi_places(ctx["query"])
            if not places:
                return _answer("정확한 위치를 찾지 못했어요. 일정의 장소명이나 주소를 확인해 주세요."), 409
            if len(places) == 1:
                return _route_card(row, places[0]), 200
            return _answer("카카오에서 찾은 장소예요. 주소를 확인하고 골라 주세요.",
                           choices=[label for label, _ in places], places=places, row=row), 200
        route = taxi.Route(trip_id=s["state"].trip_id, flight_id=row["flight_id"], airport=row["airport"],
                           destination_id=row["destination_id"], destination=ctx["destination"], confirmed=True)
        result = taxi.review(s, now, route=route)

    status = result["status"]
    if status == "hold":
        return _answer(result["message"]), 409
    if status == "approved":
        return _answer("이 여행에 이동 계획을 저장했어요. 택시 호출이나 결제는 하지 않았어요."), 200
    estimate = taxi.Receipt.model_validate(result["estimate"])
    target = next(i for i in s["state"].items if i.id == estimate.destination_id)
    lines = [result.get("message"), f"{NAMES[estimate.airport]}공항 → {target.display_name}",
             _summary(s["state"], estimate), result["reason"], result.get("note")]
    if status == "pending":
        lines.append("저장 전에 같은 경로를 다시 조회해요. 실제 요금은 달라질 수 있어요.")
        return _answer("\n".join(filter(None, lines)), button="다시 확인하고 저장", ref=result["quote_id"]), (
            409 if "ref" in ctx else 200)
    return _answer("\n".join(filter(None, lines))), 409
