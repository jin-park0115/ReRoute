"""일정 하나를 바꾸면 뒤 일정까지 이어서 무엇이 어긋나는지 계산한다(모델 호출 없음). docs/schedule-change-llm-rules.md 차트 N.

앞 일정이 끝나는 시각 + 아는 이동 시간 = 다음 일정에 가장 빨리 닿는 시각. 그래도 늦으면 확실히 늦는다.
머무는 시간을 모르는 일정은 60분으로 보되, 그 가정 때문에 늦으면 '늦어요'가 아니라 '늦을 것으로 예상돼요'라고 한다.
이동 시간을 모르면 0분으로 두므로 '늦어요'는 틀리지 않지만 '괜찮아요'는 말할 수 없다: 문제가 있을 때만 말한다.
일정은 바꾸지 않는다. 고치는 일은 사용자가 하나씩 말하고 승인하며, 그때마다 다시 계산한다.
"""

from collections.abc import Collection
from dataclasses import dataclass
from datetime import datetime
from zoneinfo import ZoneInfo

from reroute.tools import schedule
from reroute.tools.timeutil import add_minutes, as_utc, local_time, parse_aware
from reroute.types import Item, TripState

HEAD = "이어지는 일정도 확인해 주세요."
TAIL = "하나씩 바꾸면 남은 일정을 다시 계산해 드려요."
TAIL_LAST_FIRST = "뒤 일정부터 " + TAIL  # 앞 약속을 먼저 미루면 아직 그대로인 뒤 약속과 겹쳐 바꿀 수 없다
SHOWN = 5  # 한 번에 보여 주는 줄 수


@dataclass(frozen=True)
class Problem:
    item_id: str
    minutes: int  # 늦는 정도. 바꾸기 전보다 나빠졌는지 비교한다
    text: str
    shut: bool = False  # 영업 종료 전에 받지 못하는 렌터카
    sure: bool = True  # 앞 일정에 머무는 시간을 0분으로 봐도 늦는다. 아니면 60분 가정일 때만 늦는다


def _when(item: Item, state: TripState) -> datetime | None:
    """순서를 정하는 시각. 항공은 출발(없으면 도착), 숙소는 체크인 마감."""
    names = {"flight": ("depart", "arrive"), "rental": ("pickup_at",), "hotel": ("checkin_until",)}.get(item.type, ("at",))
    at = next((value for name in names if (value := getattr(item, name, None))), None)
    return schedule._local(at, state) if at else None


def _ordered(state: TripState, before: TripState, edited: Collection[str]) -> list[Item]:
    """시각 순서. 항공편은 늦어져도 제자리에 둔다: 그 뒤 일정은 여전히 도착한 다음 일정이다.
    방금 바뀐 항공편은 바뀌기 전 시각에, 전에 늦어진 첫 항공편은 변경 기록의 원래 도착 시각에 둔다."""
    keys = {i.id: (as_utc(at), {"flight": 0, "rental": 1, "hotel": 3}.get(i.type, 2))
            for i in state.items if i.status != "cancelled" and (at := _when(i, state)) is not None}
    flights = {i.id: i for i in state.items if i.type == "flight" and i.id in keys}
    if flights:
        # 돌아오는 편은 그 사이에 넣은 일정이 출발 전일 수 있어 지금 시각을 쓴다
        first = min(flights, key=keys.get)
        booked = next((c["before"] for c in getattr(state, "schedule_log", []) if c["item_id"] == first and c["before"]), None)
        if booked:
            keys[first] = min(keys[first], (as_utc(parse_aware(booked)), 0))
    for old in before.items:
        if old.id in flights and old.id in edited and (at := _when(old, before)) is not None:
            keys[old.id] = (as_utc(at), 0)
    base = dict(keys)
    for hotel in (i for i in state.items if i.type == "hotel" and i.id in keys and i.id in state.plan):
        # 체크인한 뒤 다시 나가는 일정이면 숙소가 먼저다. 방금 옮긴 일정도 숙소 앞 일정보다 일러지지 않았으면 그대로다
        at = state.plan.index(hotel.id)
        start = max((base[p] for p in state.plan[:at] if p in base and p not in edited), default=None)
        later = [base[p] for p in state.plan[at + 1:]
                 if p in base and (p not in edited or start is None or base[p] >= start)]
        keys[hotel.id] = min([keys[hotel.id], *((at, -1) for at, _ in later)])
    return sorted((i for i in state.items if i.id in keys), key=lambda i: keys[i.id])


def _length(minutes: int) -> str:
    hours, rest = divmod(minutes, 60)
    return " ".join(p for p in (f"{hours}시간" if hours else "", f"{rest}분" if rest or not hours else "") if p)


def _hm(at: datetime, base: datetime) -> str:
    return f"{at:%H:%M}" if at.date() == base.date() else f"{at:%m/%d %H:%M}"


def _object(name: str) -> str:
    code = ord(name[-1]) - 0xAC00
    return f"{name}을(를)" if not 0 <= code < 11172 else name + ("을" if code % 28 else "를")


def _late(item: Item, limit: datetime, label: str, reach: datetime | None, low: datetime | None, prev: Item | None,
          untimed: bool, closed: str | None = None) -> list[Problem]:
    """reach(가장 빨리 닿는 시각)가 limit을 넘으면 문제 한 건. untimed: 바로 앞 구간의 이동 시간을 모름.
    low: 머무는 시간을 모르는 앞 일정을 0분으로 봤을 때 닿는 시각. reach와 다르면 60분 가정이 들어간 값이다.
    closed: 그때 가면 이미 닫는 렌터카의 영업 종료 시각."""
    if reach is None or as_utc(reach) <= as_utc(limit):
        return []
    minutes = schedule._mins(reach, limit)
    cause = "공항에서 나오면" if prev.type == "flight" else f"{_object(prev.display_name)} 마치면"
    note = ("(이동 시간 제외)" if untimed else "") + ("이라" if reach.minute else "라")
    extra = f" 영업 종료({closed}) 전에 받기 어려워요." if closed else ""
    if as_utc(low) != as_utc(reach):
        sure = as_utc(low) > as_utc(limit)
        extra = " 바로 떠나도 늦어요." if sure else ""
        return [Problem(item.id, minutes, shut=bool(closed), sure=sure, text=(
            f"{item.display_name}({label} {limit:%H:%M}): 앞 일정에 {schedule.DEFAULT_MIN}분 머문다고 보면 "
            f"{_hm(reach, limit)}{note} {_length(minutes)} 늦을 것으로 예상돼요.{extra}"
            + (f" 영업 종료({closed}) 전에 받기 어려울 수 있어요." if closed else "")))]
    return [Problem(item.id, minutes, shut=bool(closed), text=f"{item.display_name}({label} {limit:%H:%M}): {cause} 빨라야 "
                                      f"{_hm(reach, limit)}{note} {_length(minutes)} 늦어요.{extra}")]


def problems(state: TripState, order: list[Item]) -> list[Problem]:
    """순서대로 따라가며 제때 닿을 수 없는 일정을 모은다. 늦으면 그만큼 뒤도 밀린다."""
    zone, found = ZoneInfo(state.tz), []
    ready = landed = prev = None  # 다음 일정으로 떠날 수 있는 시각, 마지막 항공편 도착, 앞 일정
    sure = None  # 머무는 시간을 모르는 일정을 0분으로 봤을 때의 ready
    for item in order:
        # 환승은 짐 찾는 시간 없이 도착 시각부터 센다
        transfer = item.type == "flight" and prev is not None and prev.type == "flight"
        reach, low = (landed, landed) if transfer else (ready, sure)
        travel = None
        if reach is not None:
            travel = next((leg.get("travel_min") for leg in state.legs
                           if leg.get("from") == prev.id and leg.get("to") == item.id), None)
            reach, low = (add_minutes(at, travel or 0).astimezone(zone) for at in (reach, low))
        come = (reach, low, prev, travel is None)

        if item.type == "flight":
            if getattr(item, "depart", None):
                found += _late(item, schedule._local(item.depart, state), "출발", *come)
            if not getattr(item, "arrive", None):
                ready = sure = landed = None
                continue
            landed = schedule._local(schedule._latest_after(state, item), state)
            bag = "baggage_min_checked" if state.traveler.get("checked_bag") else "baggage_min_none"
            ready = sure = add_minutes(landed, getattr(item, bag, None) or 0)
        elif item.type == "rental":
            pickup = schedule._local(item.pickup_at, state)
            done, done_low = (add_minutes(pickup if at is None else max(at, pickup, key=as_utc),
                                          getattr(item, "duration_min", None) or 0) for at in (reach, low))
            closes = None if getattr(item, "open_24h", False) else getattr(item, "closes", None)
            shut = bool(closes) and as_utc(done) > as_utc(local_time(pickup.date(), closes, state.tz))
            late = _late(item, pickup, "픽업", *come, closes if shut else None)
            found += late
            if late and shut:
                continue  # 그날 받지 못한 차는 기다리지 않는다: 뒤 일정은 앞 일정에서 바로 간다
            ready, sure = done, done_low
        elif item.type == "hotel":
            found += _late(item, schedule._local(item.checkin_until, state), "체크인 마감", *come)
            if reach is None:
                continue
            ready, sure = reach, low
        else:
            start, _ = schedule._span(item, state)
            found += _late(item, start, "시작", *come)
            begin, begin_low = (start if at is None else max(at, start, key=as_utc) for at in (reach, low))
            stay = getattr(item, "duration_min", None) or schedule.DEFAULT_MIN
            ready = add_minutes(begin, stay)
            sure = add_minutes(begin_low, 0 if schedule.assumed_stay(item) else stay)
        prev = item
    return found


def _lost(before: TripState, after: TripState, edited: Collection[str]) -> list[Problem]:
    """앞 단계가 사라지거나 뒤로 간 경우: 취소된 항공편에 이어지던 일정, 렌터카를 받기 전이 된 일정, 장소가 바뀐 일정."""
    old = {i.id: i for i in before.items}
    now = {i.id: i for i in after.items if i.status != "cancelled"}
    order, out = _ordered(before, before, ()), []
    for item_id in edited:
        was = old.get(item_id)
        if was is None or was.status == "cancelled":
            continue
        new, start = now.get(item_id), _when(was, before)
        following = []
        if any(i.id == item_id for i in order):
            for item in order[[i.id for i in order].index(item_id) + 1:]:
                if item.type == "flight":
                    break
                if item.id in now and item.id not in edited:
                    following.append(now[item.id])
        if new is not None and getattr(was, "location", None) != getattr(new, "location", None):
            out.append(Problem(item_id, 0, f"{new.display_name}: 장소가 바뀌어 앞뒤 이동 시간을 다시 확인해야 해요."))
        if was.type == "flight" and new is None and following:
            names = ", ".join(i.display_name for i in following[:SHOWN])
            out.append(Problem(item_id, 0, f"취소한 항공편 다음 일정이 그대로 남아 있어요: {names}. 그대로 갈 수 있는지 확인해 주세요."))
        elif was.type == "rental" and start is not None:
            until = _when(new, after) if new else None
            for item in following:
                at = _when(item, after)
                if item.type == "hotel" or at is None or not (as_utc(at) < as_utc(until) if until else at.date() == start.date()):
                    continue
                why = "렌터카를 받기 전이에요" if new else "렌터카가 없어요"
                out.append(Problem(item.id, 0, f"{item.display_name}(시작 {_hm(at, start)}): {why}. 이동 방법을 확인해 주세요."))
    return out


def find(before: TripState, after: TripState, edited: Collection[str], skip: Collection[str] = ()) -> list[Problem]:
    """바꾼 일정과 그 뒤 일정의 문제는 남아 있는 것까지, 그 앞 일정은 새로 생기거나 나빠진 것만.
    skip: 이미 다른 문장으로 알린 일정."""
    order = _ordered(after, before, edited)
    first = next((n for n, i in enumerate(order) if i.id in edited), len(order))
    downstream = {i.id for i in order[first:]}
    was = {p.item_id: p.minutes for p in problems(before, _ordered(before, before, ()))}
    late = [p for p in problems(after, order)
            if p.item_id in downstream or p.item_id not in was or p.minutes > was[p.item_id]]
    told = {p.item_id for p in late}
    return [p for p in [*late, *(p for p in _lost(before, after, edited) if p.item_id not in told)] if p.item_id not in skip]


def after_arrival(state: TripState, flight: Item, arrival: datetime, bag: bool) -> list[Problem]:
    """이 편이 arrival에 도착하면 새로 늦는 뒤 일정(다음 항공편 앞까지). 예약한 도착 때도 있던 문제는 뺀다.
    렌터카도 넣지만, 픽업에 늦어도 영업 중이면 받을 수 있으므로 위험인지는 부르는 쪽(calc)이 마감까지 보고 정한다."""
    def at(when: str) -> tuple[list[Item], list[Problem]]:
        trial = state.model_copy(update={
            "items": [i.model_copy(update={"arrive": when}) if i.id == flight.id else i for i in state.items],
            "notified": [], "traveler": {**state.traveler, "checked_bag": bag}})
        order = _ordered(trial, state, {flight.id})
        return order, problems(trial, order)

    order, late = at(arrival.isoformat())
    was = {p.item_id: p.minutes for p in at(flight.arrive)[1]}
    following = set()
    for item in order[[i.id for i in order].index(flight.id) + 1:]:
        if item.type == "flight":
            break
        following.add(item.id)
    return [p for p in late if p.item_id in following and p.minutes > was.get(p.item_id, 0)]


def text(before: TripState, after: TripState, edited: Collection[str], skip: Collection[str] = ()) -> str:
    """채팅·카드에 붙이는 문장. 문제가 없으면 빈 문자열(이동 시간을 모르므로 '괜찮다'고 하지 않는다)."""
    found = find(before, after, edited, skip)
    if not found:
        return ""
    more = [f"• 그 밖에 {len(found) - SHOWN}건"] if len(found) > SHOWN else []
    movable = {i.id for i in after.items if i.type in schedule.TIMED}
    tail = TAIL_LAST_FIRST if sum(p.minutes > 0 and p.item_id in movable for p in found) > 1 else TAIL
    return "\n".join(["", HEAD, *(f"• {p.text}" for p in found[:SHOWN]), *more, tail])
