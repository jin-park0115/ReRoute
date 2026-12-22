"""비행기가 늦어 지킬 수 없는 약속들의 새 시각을 한 번에 찾는다. 모델 호출 없음, 실행은 확인 카드 승인 뒤.

앞 약속을 옮겨 뒤 약속이 밀리면 그 약속까지 이어서 옮긴다. 업체 예약과 꼭 지킬 일정은 옮기지 않고,
그날 안에 끝나지 않거나 숙소 체크인 마감을 넘기게 되면 억지로 옮기지 않고 이유를 알린다.
"""

import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from reroute.agent import chat
from reroute.pipeline import routes
from reroute.pipeline.airport_taxi import AIRPORTS, arrival_code
from reroute.tools import calc, schedule, weather
from reroute.tools.schedule import _local, _span
from reroute.tools.timeutil import add_minutes, as_utc, local_time, parse_aware
from reroute.types import Item, TripState

ACTION = "move_items"
HEAD = "비행기가 늦어 지킬 수 없는 약속이 있어요."
STEP_MIN = 10  # 새 시각은 10분 단위로 올린다


@dataclass
class Plan:
    leave: datetime  # 공항에서 나올 예정 시각
    moves: list[tuple[Item, datetime, bool]] = field(default_factory=list)  # 일정, 새 시각, 이동 시간을 아는지
    stuck: list[tuple[Item, str, datetime | None]] = field(default_factory=list)  # 일정, 이유, 그래도 가능한 가장 이른 시각
    late: set[str] = field(default_factory=set)
    unknown: bool = False  # 공항에서 약속 장소까지 걸리는 시간을 모르는 약속이 있다


def _round_up(at: datetime) -> datetime:
    over = (at.minute % STEP_MIN) * 60 + at.second
    return (at + timedelta(seconds=STEP_MIN * 60 - over)).replace(microsecond=0) if over else at.replace(microsecond=0)


def _minutes(state: TripState, origin, target: Item, depart: datetime, lookup: bool) -> int | None:
    """(일정 id, 좌표)에서 다음 일정까지 걸리는 시간. 기록된 값, 없으면 택시 조회. 모르면 None(만들지 않는다)."""
    from_id, at = origin
    leg = next((x for x in state.legs if x.get("from") == from_id and x.get("to") == target.id), {})
    if leg.get("travel_min") is not None:
        return leg["travel_min"]
    to = routes.point(target)
    if not lookup or not at or not to or as_utc(depart) < (now := routes.clock()):
        return None
    ride = routes.leg_for_mode(at, to, depart, now, "taxi")
    return ride["minutes"] if ride else None


def find(state: TripState, lookup: bool = False) -> Plan | None:
    """늦는 약속이 없으면 None. lookup은 실제 지도 조회(개인 여행만): 예제는 조회하지 않는다."""
    for flight in schedule._plan_flights(state):
        times = calc.impact_for_flight(state, flight, schedule._latest_after(state, flight)).new_times
        if not (leave := times.get("airport_exit") or times.get("if_bag.airport_exit")):
            continue
        leave = _local(leave, state)
        start_of = as_utc(getattr(flight, "depart", None) or flight.arrive)
        timed = sorted((i for i in state.items if i.type in schedule.TIMED and i.status != "cancelled" and getattr(i, "at", None)
                        and as_utc(i.at) >= start_of), key=lambda i: as_utc(i.at))
        late = [i for i in timed if as_utc(i.at) < as_utc(leave)]
        if not late:
            continue
        day = _local(late[0].at, state).date()
        return _arrange(state, flight, leave, [i for i in timed if _local(i.at, state).date() == day],
                        {i.id for i in late}, lookup)
    return None


def _arrange(state, flight, leave, chain, late, lookup) -> Plan:
    keep, buffer = set(state.traveler.get("must_keep") or []), state.traveler.get("buffer_min") or 0
    airport = AIRPORTS.get(arrival_code(flight) or "")
    start = (flight.id, {"latitude": airport[0], "longitude": airport[1]} if airport else None)
    fixed = {i.id for i in chain if i.type not in schedule.EDITABLE or i.id in keep}
    hotel = next((h for h in state.items if h.type == "hotel" and h.status != "cancelled" and getattr(h, "checkin_until", None)
                  and timedelta() < as_utc(h.checkin_until) - as_utc(leave) <= timedelta(days=1)), None)
    deadline = _local(hotel.checkin_until, state) if hotel else None
    if hotel:  # 지연 추천이 이미 조회한 숙소행 택시 시간을 다시 쓴다
        direct = next((a["travel_min"] for a in state.alternatives
                       if a.get("flight_id") == flight.id and a.get("mode") == "taxi"), None)
        direct = _minutes(state, start, hotel, leave, lookup) if direct is None else direct
    if hotel and as_utc(add_minutes(leave, direct or 0)) > as_utc(deadline):
        deadline = None  # 바로 가도 마감을 넘긴다: 약속 때문에 늦는 것이 아니다

    while True:
        plan, cursor, origin, again = Plan(leave, late=late), leave, start, False
        blocks = [_span(i, state) for i in chain if i.id in fixed and i.id not in late]
        for item in chain:
            begin, end = _span(item, state)
            if item.id in fixed:
                if item.id in late:
                    why = ("꼭 지킬 일정이라 옮기지 않았어요. 늦는다고 먼저 알려 주세요" if item.id in keep
                           else "예약이라 앱에서 옮길 수 없어요. 예약한 곳에 변경을 문의해 주세요")
                    plan.stuck.append((item, why, None))
                continue
            ride = _minutes(state, origin, item, cursor, lookup)
            ready = add_minutes(cursor, (ride or 0) + buffer)
            # 비행기 때문에 밀린 것이 없으면 원래 약속끼리의 간격은 건드리지 않는다
            if as_utc(begin) >= as_utc(ready) or (origin is not start and not plan.moves):
                cursor, origin = max(cursor, end, key=as_utc), (item.id, routes.point(item))
                continue
            new = _round_up(ready)
            for b, e in blocks:
                if as_utc(new) < as_utc(e) and as_utc(b) < as_utc(new + (end - begin)):
                    new = _round_up(add_minutes(e, buffer))
            done, why = new + (end - begin), None
            opens, closes = getattr(item, "opens", None), getattr(item, "closes", None)
            if new.date() != begin.date():
                why = "그날 안에는 갈 수 있는 시각이 없어요"
            elif ride is None and origin is start:
                # 공항에서 나오는 시각을 그대로 권하면 실제로는 갈 수 없다
                why, plan.unknown = f"공항에서 약속 장소까지 걸리는 시간을 몰라요. 빨라도 {new:%H:%M} 이후예요", True
            elif opens and closes and not (local_time(new.date(), opens, state.tz) <= new
                                           and done <= local_time(new.date(), closes, state.tz)):
                why = f"영업시간({opens}~{closes})에 맞는 시각이 없어요"
            elif deadline:
                home = _minutes(state, (item.id, routes.point(item)), hotel, done, lookup) or 0
                if as_utc(add_minutes(done, home)) > as_utc(deadline):
                    why = (f"가장 빨라도 {new:%H:%M}인데, 끝나고 숙소에 가면 체크인 마감({deadline:%H:%M})을 넘겨요")
            if why is None:
                plan.moves.append((item, new, ride is not None))
                cursor, origin = done, (item.id, routes.point(item))
            elif item.id in late:
                plan.stuck.append((item, why, new if ride is not None and new.date() == begin.date() else None))
            else:
                # 갈 수 있던 뒤 약속을 옮길 자리가 없으면, 그 약속은 제자리에 두고 앞 약속을 다시 맞춘다
                fixed.add(item.id)
                again = True
                break
        if not again:
            return plan


def offer(state: TripState, now: datetime, lookup: bool = False, named: str | None = None) -> dict | None:
    """늦는 약속을 옮기는 확인 카드. 옮길 수 없으면 카드 없이 이유와 다음 선택을 알린다. named: 사용자가 짚은 일정."""
    if not (plan := find(state, lookup)) or named and named not in plan.late | {i.id for i, _, _ in plan.moves}:
        return None
    moves = [{"item_id": i.id, "at": at.isoformat(), "revision": i.revision} for i, at, _ in plan.moves]
    trial = apply(state, moves, now)
    if not trial.ok:
        return {"reply": trial.message, "card": None, "action": None, "blocked": True}
    lines = [f"{HEAD} 공항에서 {plan.leave:%H:%M}에 나올 예정이에요."]
    for (item, _, known), line in zip(plan.moves, trial.message.splitlines(), strict=False):
        note = "" if item.id in plan.late else " 앞 약속이 밀려 함께 옮겨요."
        if not known:
            note += " 이동 시간을 몰라 넣지 못했어요. 확인이 필요해요."
        lines.append(line + note)
    lines += [f"{item.display_name}({_local(item.at, state):%H:%M}): 옮기지 못했어요. {why}." for item, why, _ in plan.stuck]
    card = None
    if moves:
        lines.append("이렇게 바꿀까요?")
        card = {"text": "\n".join(lines), "action": {"type": ACTION, "moves": moves}, "buttons": ["앱 일정에 반영", "취소"]}
    else:
        lines.append("약속 장소까지 걸리는 시간을 더해 몇 시로 옮길지 말씀해 주세요." if plan.unknown
                     else "다른 날로 옮기거나 취소할지 정해 주세요.")
        if early := next(((i, at) for i, _, at in plan.stuck if at), None):
            lines.append(f"그래도 그날 옮기려면 ‘{early[0].display_name} {early[1].hour}시"
                         f"{f' {early[1].minute}분으' if early[1].minute else ''}로 바꿔줘’라고 말씀해 주세요.")
    return {"reply": "\n".join(lines), "card": card, "action": None}


def apply(state: TripState, moves: list[dict], now: datetime) -> schedule.Result:
    """승인한 변경을 모두 적용하거나, 하나라도 안 되면 아무것도 바꾸지 않는다. 뒤 약속부터 비워 겹치지 않게 한다."""
    out, reasons = state, {}
    for move in reversed(moves):
        r = schedule.edit_item(out, move["item_id"], {"at": move["at"]}, now, move["revision"])
        if not r.ok:
            return r
        item = next(i for i in r.state.items if i.id == move["item_id"])
        reason, blocked = weather.option_check(out, item, parse_aware(item.at), now)
        if blocked:
            return schedule.Result(False, f"{item.display_name}: {reason}. 바꾸지 않았어요.")
        reasons[item.id] = f" {reason}." if reason else ""
        out = r.state
    old, new = {i.id: i for i in state.items}, {i.id: i for i in out.items}
    ids = [move["item_id"] for move in moves]
    # 경고는 모두 옮긴 뒤의 일정으로 본다: 옮기는 도중의 간격은 실제로 생기지 않는다
    lines = [f"{new[k].display_name}: {_local(old[k].at, state):%H:%M} → {_local(new[k].at, state):%H:%M}."
             f"{reasons[k]}{schedule.warning_text(schedule.conflicts(out, new[k], now))}" for k in ids]
    if len(moves) > 1:
        for entry in out.schedule_log[-len(moves):]:
            entry["batch"] = len(moves)  # 되돌리기도 한 번에 한다
    return schedule.Result(True, "\n".join(lines), out)


_ASK = re.compile(r"옮겨|옮길|옮기|미뤄|미룰|미루|바꿔|바꿀|조정|다시\s*잡")
_OTHER = re.compile(rf"\d|(?:한|두|세|네|다섯|여섯|일곱|여덟|아홉|열)\s*시|반\s*시간|당겨|내일|모레|다음|{chat.STOP}|{chat.COND}")


def reply(s: dict, text: str, now: datetime) -> dict | None:
    """새 시각을 말하지 않은 '늦는 약속 옮겨줘'·'저녁 약속 언제로 옮기면 돼?'."""
    state = s["state"]
    if not _ASK.search(text) or _OTHER.search(text):
        return None
    named = chat._item_by_words(text, state)
    if not named and not re.search(r"약속|일정", text):
        return None
    return offer(state, now, bool(s.get("gmail")), named)


def announce(s: dict, now: datetime) -> dict | None:
    """새 도착 시각이 오면 이전 제안을 닫고, 그 시각으로 다시 계산한 제안을 돌려준다. 이미 보여 준 내용은 되풀이하지 않는다."""
    s["cards"] = {k: v for k, v in s["cards"].items() if v["action"]["type"] != ACTION}
    chat_log = s["chat"]
    if chat_log and chat_log[-1]["role"] == "assistant" and chat_log[-1]["text"].startswith(HEAD):
        if len(chat_log) > 1 and chat_log[-2]["role"] == "user":
            chat_log[-1].pop("card", None)  # 사용자가 물어서 한 답은 남기고 버튼만 닫는다
        else:
            chat_log.pop()  # 이전 시각으로 먼저 알린 안내
    out = offer(s["state"], now, lookup=True)
    if not out or out.get("blocked"):
        return None
    if chat_log and chat_log[-1].get("card") or any(m["text"] == out["reply"] for m in chat_log):
        return None
    return out
