"""항공편 없이, 지금 출발하는 택시 한 구간의 위치와 견적을 순서대로 확인한다."""

import re
from datetime import timedelta

from reroute.agent.taxi_common import _answer, _summary
from reroute.pipeline import airport_taxi as taxi
from reroute.pipeline import routes
from reroute.tools import weather
from reroute.tools.indoor import place_coords
from reroute.tools.place_recommendations import unresolved
from reroute.tools.timeutil import add_minutes, as_utc

STALE = "일정이나 이동 조건이 바뀌었어요. 출발지와 목적지를 다시 알려 주세요."
PROMPT = "지금 출발할 곳과 목적지를 알려 주세요. 예를 들어 ‘서울역에서 경복궁까지’라고 입력해 주세요."
ALIASES = {"숙소": "hotel", "호텔": "hotel", "공항근처숙소": "hotel", "공항근처호텔": "hotel",
           "약속": "appointment", "약속장소": "appointment"}


def _items(state):
    return [i for i in state.items if i.type != "flight" and i.status != "cancelled"]


def _stop(item):
    point = place_coords(getattr(item, "place_coords", None) or routes.point(item))
    query = getattr(item, "location", None)
    if not query or re.fullmatch(r"[A-Z]+-\d+", query):
        query = "장소 미정" if unresolved(item) else item.display_name
    return {"id": item.id, "revision": item.revision, "label": item.display_name,
            "query": query, "point": point}


def _options(state, name):
    key = re.sub(r"\s+", "", name)
    matches = [_stop(i) for i in _items(state) if (i.type == ALIASES.get(key)
               or key == re.sub(r"\s+", "", i.display_name))]
    if matches or key in ALIASES:
        return matches
    if not 2 <= len(name) <= 100 or key in ("현재위치", "여기", "지금", "현위치", "거기", "목적지"):
        return []
    return [{"label": name, "query": name, "point": None}]


def _recent(state, now):
    if not now:
        return []
    previous = []
    for item in _items(state):
        when = getattr(item, "arrive", None) or getattr(item, "at", None)
        if when and timedelta(0) <= as_utc(now) - as_utc(when) <= timedelta(hours=3):
            previous.append((as_utc(when), item))
    latest = max((t for t, _ in previous), default=None)
    return [_stop(i) for t, i in previous if t == latest]


def _terms(state):
    return (state.trip_id, state.tz, state.traveler.copy(),
            [i.model_dump() for i in state.items], list(state.plan), [dict(leg) for leg in state.legs])


def route_names(text):
    """출발지와 목적지를 먼저 나눠 ‘공항 근처 숙소’의 공항을 출발지로 읽지 않는다."""
    match = re.fullmatch(r"\s*(?:지금\s*)?(?:(.{1,100}?)(?:에서|인데|에\s*있어(?:요)?)[,. ]*)?(.{1,100}?)까지.*", text)
    if not match:
        return "", ""
    return (match[1] or "").strip(), match[2].strip()


def start(s, origin, destination, now):
    state = s["state"]
    if not destination:
        return _answer(PROMPT, input_route=True)
    recent = not origin or origin in ("여기", "현재 위치", "현위치")
    starts = _recent(state, now) if recent else _options(state, origin)
    ends = _options(state, destination)
    if not ends:
        return _answer("목적지를 특정할 수 없어요. " + PROMPT, input_route=True)
    if not starts:
        return _answer("현재 위치를 자동으로 읽지 않아요. " + PROMPT, input_route=True)
    return _next({"stops": [starts, ends], "terms": _terms(state), "recent": recent})


def _next(ride):
    for idx, options in enumerate(ride["stops"]):
        role = ("출발지", "목적지")[idx]
        if len(options) > 1:
            return _answer(f"{role} 후보예요. 정확한 장소를 골라 주세요.",
                           choices=[p["label"] for p in options[:21]], ride=ride, idx=idx)
        stop, = options
        if not stop["point"]:
            query = stop["query"]
            if query in (stop.get("id"), "장소 미정", "새 약속"):
                return _answer(f"{role}의 정확한 장소명이 필요해요. " + PROMPT, input_route=True)
            destinations = ride["stops"][1]
            note = f"목적지 ‘{destinations[0]['label']}’까지 가는 경로예요. " if idx == 0 and len(destinations) == 1 else ""
            return _answer(f"{note}{role} ‘{query}’의 위치를 찾을까요? 카카오에 이 검색어만 보내요.",
                           button="장소 검색", ride=ride, idx=idx)
        try:
            taxi.Point.model_validate(stop["point"])
        except ValueError:
            return _answer("국내 위치만 조회할 수 있어요. " + PROMPT, input_route=True)
    a, b = [options[0] for options in ride["stops"]]
    if a["point"] == b["point"]:
        return _answer("출발지와 목적지가 같아요. " + PROMPT, input_route=True)
    note = "최근 일정에서 출발지를 가져왔어요. 지금 계신 곳이 맞는지 확인해 주세요.\n" if ride["recent"] else ""
    return _answer(f"{note}{a['label']} → {b['label']}\n지금 출발하는 편도 견적을 볼까요? "
                   "조회와 저장 시 카카오모빌리티에 두 위치의 좌표를 보내요.", button="예상 요금 조회", ride=ride)


def pick(s, ctx, index):
    ride, idx = ctx["ride"], ctx["idx"]
    choices = ride["stops"][idx]
    if ride["terms"] != _terms(s["state"]) or not 0 <= index < min(len(choices), 21):
        return _answer(STALE)
    ride["stops"][idx] = [choices[index]]
    return _next(ride)


def _blocked(state, target, estimate):
    budget = state.traveler.get("max_extra_cost")
    if budget is not None and estimate.cost > budget:
        return (f"기존 이동 비용을 몰라 편도 총액을 추가 비용 예산({budget:,}원)과 비교했어요. "
                "총액이 한도를 넘어요.")
    if target:
        limit = getattr(target, "checkin_until" if target.type == "hotel" else "at", None)
        if limit and as_utc(estimate.arrive) > as_utc(limit):
            return "체크인 마감을 넘겨요." if target.type == "hotel" else "일정 시작 시각을 넘겨요."
    return ""


def confirm(s, ctx, now):
    ride, state = ctx["ride"], s["state"]
    if ride["terms"] != _terms(state):
        return _answer(STALE), 409
    by_id = {item.id: item for item in _items(state)}
    for options in ride["stops"]:
        if item := by_id.get(options[0].get("id")):
            reason, blocked = weather.option_check(state, item, now, now)
            if blocked:
                return _answer(reason), 409
    if "idx" in ctx:
        idx = ctx["idx"]
        stop, = ride["stops"][idx]
        found = routes.taxi_places(stop["query"])
        if not found:
            return _answer("정확한 위치를 찾지 못했어요. " + PROMPT, input_route=True), 409
        ride["stops"][idx] = [dict(stop, label=label, point=point) for label, point in found]
        return _next(ride), 200

    a, b = [options[0] for options in ride["stops"]]
    previous = ctx.get("estimate")
    try:
        minutes, fare, toll = taxi.fare_between(taxi.Point(**a["point"]), taxi.Point(**b["point"]))
    except taxi.Unavailable as exc:
        return _answer(str(exc)), 409
    if ride["terms"] != _terms(s["state"]):
        return _answer(STALE), 409
    depart = now
    e = taxi.PlaceReceipt(origin_id=a.get("id"), destination_id=b.get("id"),
                          origin_revision=a.get("revision"), destination_revision=b.get("revision"),
                          checked_at=now, depart=depart, arrive=add_minutes(depart, minutes),
                          minutes=minutes, taxi=fare, toll=toll, cost=fare + toll)
    text = f"{a['label']} → {b['label']}\n" + _summary(state, e)
    if reason := _blocked(state, by_id.get(e.destination_id), e):
        return _answer(f"{text}\n{reason} 견적은 저장하지 않았어요."), 409
    if previous:
        if (timedelta(0) <= now - previous.checked_at < taxi.VALID_FOR
                and (minutes, fare, toll) == (previous.minutes, previous.taxi, previous.toll)):
            s["place_taxi"] = e
            return _answer(f"{text}\n편도 견적을 저장했어요. 일정 변경·택시 호출·결제는 하지 않았어요."), 200
        text = "견적이 만료되거나 요금·소요 시간이 바뀌었어요. 다시 확인해 주세요.\n" + text
    return _answer(text + "\n저장 전 다시 조회해요. 직접 입력한 위치와 좌표는 저장하지 않아요.",
                   button="다시 확인하고 저장", ride=ride, estimate=e), 409 if previous else 200


def saved(s, receipt):
    if not receipt:
        return _answer("저장한 장소 간 택시 견적이 없어요.")
    labels = []
    for key, revision, fallback in [(receipt.origin_id, receipt.origin_revision, "직접 지정한 출발지"),
                                    (receipt.destination_id, receipt.destination_revision, "직접 지정한 목적지")]:
        if not key:
            labels.append(fallback)
        elif item := next((i for i in _items(s["state"]) if i.id == key and i.revision == revision), None):
            labels.append(item.display_name)
        else:
            return _answer(STALE)
    return _answer(f"승인 당시의 견적 · {' → '.join(labels)}\n" + _summary(s["state"], receipt))
