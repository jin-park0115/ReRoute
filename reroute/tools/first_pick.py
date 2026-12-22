"""추천한 이동편과 사용자가 직접 고른 취향의 관계를 말로 옮긴다. 순위와 계산은 바꾸지 않고, 모델도 부르지 않는다."""

from collections.abc import Collection
from zoneinfo import ZoneInfo

from reroute.tools.alternatives import MODE_LABEL, no_last_ride
from reroute.tools.policy import get_option, preferred_choice
from reroute.tools.timeutil import as_utc, parse_aware
from reroute.types import Alternative, Decision, TripState

LIKED = {"taxi": "택시가 편하다고", "limousine": "리무진이 좋다고", "public": "대중교통이 좋다고"}  # 온보딩 카드 문구


def _josa(word: str, pair: str) -> str:
    """pair는 '을를'처럼 받침 있음·없음 순서."""
    closed = "가" <= word[-1] <= "힣" and (ord(word[-1]) - 0xAC00) % 28 > 0
    return word + pair[0 if closed else 1]


def _won(value: int) -> str:
    return f"{value // 10000}만 원" if value and value % 10000 == 0 else f"{value:,}원"


def _span(minutes: int) -> str:
    hours, rest = divmod(minutes, 60)
    return " ".join(([f"{hours}시간"] if hours else []) + ([f"{rest}분"] if rest or not hours else []))


def _minutes(later, earlier) -> int:
    return int((as_utc(later) - as_utc(earlier)).total_seconds() // 60)


def explain(state: TripState, d: Decision, explicit: Collection[str]) -> dict[str, str] | None:
    """explicit은 사용자가 직접 정한 옵션 이름이다. 기본값을 '고르셨다'고 말하지 않으려고 따로 받는다."""
    chosen = next((a for a in d.alternatives if d.proposal and a.id == d.proposal.alternative_id and a.passed), None)
    if not chosen or chosen.kind == "flight":
        return None
    info = {a["id"]: a for a in state.alternatives}
    if not (name := info.get(chosen.id, {}).get("name")):
        return None
    ground = [a for a in d.alternatives if a.kind != "flight" and a.id in info]
    budget, limit = state.traveler.get("max_extra_cost"), state.traveler.get("max_transfers")
    hotel = next((i for i in state.items if i.type == "hotel" and i.status != "cancelled"), None)
    deadline = getattr(hotel, "checkin_until", None)
    times = d.impact.new_times if d.impact else {}
    depart = times.get("airport_exit") or times.get("if_bag.airport_exit")

    def blocked(a: Alternative) -> dict[str, tuple[str, str]]:
        """탈락 이유별 (이어지는 말, 끝맺는 말). find_alternatives의 조건과 같다."""
        out = {}
        if a.cost is None:
            out["fare"] = ("요금을 확인할 수 없고", "요금을 확인할 수 없어서")
        elif budget is not None and a.cost > budget:
            out["budget"] = (f"{_won(budget)} 한도를 넘고", f"{_won(budget)} 한도를 넘어서")
        if limit is not None and a.transfers > limit:
            out["transfers"] = (f"환승이 {a.transfers}번이고", f"환승이 {a.transfers}번이라")
        if state.traveler.get("heavy_luggage") and info[a.id].get("mode") == "public":
            out["luggage"] = ("짐이 무거울 때 타기 어렵고", "짐이 무거울 때 타기 어려워서")
        if depart and no_last_ride(info[a.id], parse_aware(depart), state.tz):
            out["night"] = ("밤늦은 출발이라 막차를 확인해야 하고", "밤늦은 출발이라 막차를 확인해야 해서")
        if deadline and as_utc(a.arrive) > as_utc(deadline):
            out["checkin"] = ("체크인 마감을 넘기고", "체크인 마감을 넘겨서")
        if a.at_risk:
            out["late"] = ("약속에 늦고", "약속에 늦어서")
        if a.unconfirmed:
            out["unknown"] = ("약속에 맞는지 알 수 없고", "약속에 맞는지 알 수 없어서")
        return out

    def only_over_budget(options: list[Alternative]) -> Alternative | None:
        return min((a for a in options if not a.passed and set(blocked(a)) == {"budget"}), key=lambda a: a.cost, default=None)

    pick = _josa(name, "을를")
    want = get_option(state, "preferred_transport") if "preferred_transport" in explicit else "any"
    title = rival = None
    if want in LIKED and info[chosen.id].get("mode") == want:
        title = f"{LIKED[want]} 하셔서 {pick} 추천해요."
    elif want in LIKED and all(info[a.id].get("mode") for a in ground):  # 종류를 모르는 후보가 있으면 단정하지 않는다
        wanted = [a for a in ground if info[a.id]["mode"] == want]
        if not wanted:
            title = f"{LIKED[want]} 하셨지만, 지금 비교할 {MODE_LABEL[want]} 편이 없어서 {pick} 추천해요."
        elif not any(a.passed for a in wanted):
            reasons = [blocked(a) for a in wanted]
            shared = [r for key, r in reasons[0].items() if all(other.get(key) == r for other in reasons)]
            why = ", ".join([r[0] for r in shared[:-1]] + [shared[-1][1]]) if shared else "조건에 맞는 편이 없어서"
            subject = _josa(info[wanted[0].id]["name"], "은는") + " " if shared and len(wanted) == 1 else ""
            title = f"{LIKED[want]} 하셨지만, {subject}{why} {pick} 추천해요."
            rival = only_over_budget(wanted)
    if title is None and preferred_choice(state.preferences_log) == chosen.id:
        title = f"앞에서 {pick} 고르셔서 이번에도 추천해요."
    if title is None and want not in LIKED and "max_extra_cost" in explicit and budget is not None:
        title = f"정하신 {_won(budget)} 안에서 {pick} 추천해요."
        rival = only_over_budget(ground)
    if title is None:
        return None

    zone = ZoneInfo(state.tz)
    arrive = chosen.arrive.astimezone(zone)
    start = d.impact.new_times.get("airport_exit") if d.impact else None
    days = (arrive.date() - parse_aware(start).astimezone(zone).date()).days if start else 0
    detail = [f"{'다음 날 ' if days == 1 else ''}{arrive:%H:%M} 도착, {chosen.cost:,}원."]
    if deadline:
        left = _minutes(deadline, chosen.arrive)
        detail.append(f"체크인 마감까지 {_span(left)} 남아요." if left else "체크인 마감 시각에 도착해요.")
    if rival:
        faster = _minutes(chosen.arrive, rival.arrive)
        cost = f"{_josa(info[rival.id]['name'], '은는')} {rival.cost:,}원"
        detail.append(f"{cost}으로 {_span(faster)} 빨라요." if faster > 0 else f"{cost}이에요.")
    if info[chosen.id].get("no_timetable"):
        detail.append("막차와 배차는 확인이 필요해요.")
    return {"title": title, "detail": " ".join(detail)}
