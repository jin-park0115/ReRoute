"""충돌 해결 후보 (#170). #164가 찾은 충돌마다 풀 방법을 코드로 만들고 순위를 정한다. 모델 호출 없음.

후보는 기존 확인 카드 형식(edit_item·vendor_request)으로 만든다: 실행은 /chat/confirm이 그대로 한다.
사용자가 [바꾸기]를 누르기 전에는 아무것도 바뀌지 않고, 업체 문의는 시연용 모의 발송만 기록한다.
"""

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from reroute.tools import schedule, weather
from reroute.tools.timeutil import add_minutes, as_utc, local_time, parse_aware
from reroute.types import Item, TripState

NEXT_DAY_PICKUP = "09:00"  # 다음 날 픽업 문의는 영업 시작과 9시 중 늦은 쪽(calc._pickup과 같은 규칙)


@dataclass
class Option:
    id: str
    label: str
    passed: bool
    reason: str = ""  # 탈락 사유
    shift_min: int = 0  # 사용자가 말한 시각에서 얼마나 옮기는지(작을수록 원래 뜻에 가깝다)
    vendor: bool = False  # 업체 확인이 필요한 후보
    card: dict[str, Any] | None = field(default=None)  # {"text", "action"}: 통과한 후보만
    at: datetime | None = None  # 이 후보가 일정을 놓는 시각(없으면 시각과 무관한 문의). 도착 전 후보를 거를 때 쓴다
    no_car: bool = False  # 렌터카를 쓰지 않는 후보(택시·대중교통). 렌터카를 쓰는 후보 뒤에 둔다(#170, 동현 님 제안)

    def as_dict(self) -> dict[str, Any]:
        return {"id": self.id, "label": self.label, "passed": self.passed, "reason": self.reason, "card": self.card}


def _local(at: str | datetime, state: TripState) -> datetime:
    return parse_aware(at).astimezone(ZoneInfo(state.tz))


def _hm(at: datetime, base: datetime) -> str:
    return f"{at:%H:%M}" if at.date() == base.date() else f"{at:%m/%d %H:%M}"


def _mins(a: datetime, b: datetime) -> int:
    return int((as_utc(a) - as_utc(b)).total_seconds() // 60)


def _item(state: TripState, item_id: str | None) -> Item | None:
    return next((i for i in state.items if i.id == item_id), None)


def _name(item: Item) -> str:
    return item.display_name


def _edit_option(oid: str, orig: TripState, item_id: str, new_at: datetime, wanted: datetime, now: datetime,
                 kind: str, label: str) -> Option:
    """원래 상태에서 일정을 new_at으로 옮기는 후보. 다시 검사해 막히거나 같은 충돌이 남으면 탈락."""
    shift = abs(_mins(new_at, wanted))
    r = schedule.edit_item(orig, item_id, {"at": new_at.isoformat()}, now)
    if not r.ok:
        return Option(oid, label, False, r.message, shift, at=new_at)
    if any(c.kind == kind for c in r.conflicts):
        return Option(oid, label, False, "옮겨도 충돌이 남아요.", shift, at=new_at)
    item = _item(orig, item_id)
    note, blocked = weather.option_check(orig, item, new_at, now)
    if blocked:
        return Option(oid, label, False, note, shift, at=new_at)
    message = r.message
    if note:
        label += f" · {note}"
        message += f" {note}."
    card = {"text": f"{message} {schedule.confirm_ask(r, item_id)}",
            "action": {"type": "edit_item", "item_id": item_id, "changes": {"at": new_at.isoformat()},
                       "revision": item.revision}}
    return Option(oid, label, True, "", shift, card=card, at=new_at)


def _vendor_option(oid: str, item: Item, label: str, draft: str, shift: int, at: datetime | None = None) -> Option:
    text = (f"{_name(item)}은(는) 업체 예약이라 업체에 아래 문자를 보낼게요"
            f"(시연용 모의 발송, 실제로 보내지 않아요).\n\"{draft}\"")
    return Option(oid, label, True, "", shift, vendor=True, at=at,
                  card={"text": text, "action": {"type": "vendor_request", "item_id": item.id, "text": draft}})


def _hotel_deadline(orig: TripState, moved: TripState, item: Item, c: schedule.Conflict, now: datetime) -> list[Option]:
    hotel = _item(moved, c.other_id)
    start, end = schedule._span(item, moved)
    deadline = _local(hotel.checkin_until, moved)
    leg = next((leg for leg in moved.legs if leg.get("from") == item.id and leg.get("to") == hotel.id), None)
    travel = leg.get("travel_min") if leg else None
    out = []
    if travel is None:
        out.append(Option("A", f"{_name(item)}을(를) 일찍 끝나게 당기기", False,
                          f"{_name(hotel)}까지 이동 시간을 몰라 몇 시로 당길지 정할 수 없어요(이동 시간 확인 필요).", 0))
    else:
        new_at = add_minutes(deadline, -(travel + _mins(end, start)))
        out.append(_edit_option("A", orig, item.id, new_at, start, now, "hotel_deadline",
                                f"{_name(item)}을(를) {_hm(new_at, start)}(으)로 당기기"))
    arrive = add_minutes(end, travel) if travel is not None else end
    when = f"{_hm(arrive, deadline)}쯤" if travel is not None else f"{_hm(end, deadline)} 이후에"
    draft = (f"[{_name(hotel)} 늦은 체크인 문의] 일정이 바뀌어 {when} 도착할 것 같습니다. "
             f"체크인 마감({deadline:%H:%M}) 이후에도 체크인이 가능한지 확인 부탁드립니다.")
    out.append(_vendor_option("B", hotel, f"{_name(hotel)}에 늦은 체크인 문의", draft, 0))
    return out


def _rental_request(old: datetime, car: Item, new: datetime) -> str:
    return (f"[{_name(car)}] 예약 변경 요청드립니다. {old:%m/%d %H:%M} → {new:%m/%d %H:%M}(으)로 "
            "변경 가능할까요? 가능 여부 회신 부탁드립니다.")


def _no_car(car: Item, old: datetime) -> Option:
    """렌터카 없이 택시·대중교통으로 다니는 후보. 렌터카 예약이 있어도 술자리·주차 등으로 안 쓸 수 있어 빼지 않고 맨 뒤에 둔다."""
    draft = (f"[{_name(car)}] 예약 취소 문의드립니다. {old:%m/%d %H:%M} 픽업 예약을 취소할 수 있을까요? "
             "취소 가능 여부와 수수료 회신 부탁드립니다.")
    opt = _vendor_option("C", car, "렌터카 취소 문의하고 택시·대중교통으로 이동", draft, 0)
    opt.no_car = True
    return opt


def _rental_hours(orig: TripState, moved: TripState, car: Item, c: schedule.Conflict, now: datetime) -> list[Option]:
    old = _local(_item(orig, car.id).pickup_at, orig)
    wanted = _local(car.pickup_at, moved)
    dur = getattr(car, "duration_min", None) or 0
    out = []
    if c.kind == "rental_closes":
        last = add_minutes(local_time(wanted.date(), car.closes, moved.tz), -dur)
        label = f"픽업 {last:%H:%M}(으)로 문의"
        if as_utc(last) < as_utc(now):
            out.append(Option("A", label, False, "이미 지난 시각이에요.", abs(_mins(last, wanted)), at=last))
        elif schedule.conflicts(moved, car.model_copy(update={"pickup_at": last.isoformat()}), now):
            out.append(Option("A", label, False, "영업시간 안에 들지 않아요.", abs(_mins(last, wanted)), at=last))
        else:
            out.append(_vendor_option("A", car, label, _rental_request(old, car, last), abs(_mins(last, wanted)), last))
        day = wanted.date() + timedelta(days=1)
        nxt = max(local_time(day, car.opens, moved.tz), local_time(day, NEXT_DAY_PICKUP, moved.tz), key=as_utc)
        out.append(_vendor_option("B", car, f"다음 날 {nxt:%H:%M} 픽업 문의", _rental_request(old, car, nxt),
                                  abs(_mins(nxt, wanted)), nxt))
    else:  # rental_opens: 영업 시작 시각으로
        first = local_time(wanted.date(), car.opens, moved.tz)
        out.append(_vendor_option("A", car, f"픽업 {first:%H:%M}(영업 시작)(으)로 문의", _rental_request(old, car, first),
                                  abs(_mins(first, wanted)), first))
    out.append(_no_car(car, old))
    return out


def _overlap(orig: TripState, moved: TripState, item: Item, c: schedule.Conflict, now: datetime) -> list[Option]:
    """겹치면 바꾼 일정을 상대 일정이 끝난 뒤로. 상대를 옮기는 후보는 원래 변경과 함께 실행할 카드가 없어 만들지 않는다."""
    other = _item(moved, c.other_id)
    start, _ = schedule._span(item, moved)
    _, o_end = schedule._span(other, moved)
    return [_edit_option("A", orig, item.id, o_end, start, now, "overlap",
                         f"{_name(item)}을(를) {_name(other)} 끝난 뒤 {_hm(o_end, start)}(으)로")]


_BUILD = {"hotel_deadline": _hotel_deadline, "rental_closes": _rental_hours, "rental_opens": _rental_hours,
          "overlap": _overlap}


def for_change(state: TripState, item_id: str, new_at: datetime, now: datetime,
               not_before: datetime | None = None) -> tuple[schedule.Conflict | None, list[Option]]:
    """사용자가 말한 변경(item_id를 new_at으로)의 첫 충돌과 해결 후보(순위순). 충돌이 없으면 (None, []).
    not_before: 사람이 그 일정에 도착하는 시각(늦는다는 신고, #178). 이보다 이른 시각의 후보는 탈락시킨다."""
    moved = state.model_copy(deep=True)
    item = _item(moved, item_id)
    if item is None:
        return None, []
    setattr(item, "pickup_at" if item.type == "rental" else "at", new_at.isoformat())
    conflict = next((c for c in schedule.conflicts(moved, item, now) if c.kind in _BUILD), None)
    if conflict is None:
        return None, []
    found = _BUILD[conflict.kind](state, moved, item, conflict, now)
    if not_before is not None:
        arrive = _local(not_before, state)
        for o in found:
            if o.passed and o.at is not None and as_utc(o.at) < as_utc(arrive):
                o.passed, o.card = False, None
                o.reason = f"도착({_hm(arrive, _local(o.at, state))})보다 이른 시각이에요."
    # 통과한 것 → 렌터카를 쓰는 것(택시·대중교통 후보는 빼지 않고 뒤로) → 업체 확인이 없는 것 → 덜 옮기는 것 → id
    return conflict, sorted(found, key=lambda o: (not o.passed, o.no_car, o.vendor, o.shift_min, o.id))


def vendor_inquiry(state: TripState, item: Item, wanted: datetime, now: datetime) -> dict | None:
    """동행자 합의는 예약 변경 권한이 아니다. 같은 업체에 보낼 문의 초안만 만든다."""
    if item.type == "rental" and getattr(item, "pickup_at", None):
        conflict, options = for_change(state, item.id, wanted, now)
        if conflict:
            option = next((o for o in options if o.passed and o.vendor and o.card
                           and o.card["action"]["item_id"] == item.id), None)
            if not option:
                return None
            return {**option.card, "text": f"합의한 시각은 영업시간과 맞지 않아요. 대안으로 {option.label} · "
                                           + option.card["text"]}
        draft = _rental_request(_local(item.pickup_at, state), item, wanted)
    else:
        name = _name(item)
        target = {"flight": "항공편", "hotel": "체크인", "rental": "픽업"}[item.type]
        draft = f"[{name}] {target} 시각을 {wanted:%m/%d %H:%M}으로 변경할 수 있는지 확인 부탁드립니다."
    return _vendor_option("A", item, "변경 가능 여부 문의", draft, 0).card


def text(found: list[Option]) -> str:
    """카드 아래에 붙이는 후보 목록. 추천 1개에 표시하고, 탈락한 것은 사유를 붙인다."""
    if not any(o.passed for o in found):
        return ""
    lines = [f"{'①②③'[n]} {o.label}" + (" (추천)" if n == 0 else "" if o.passed else f" — {o.reason}")
             for n, o in enumerate(found[:3])]
    return ("\n이렇게 풀 수도 있어요:\n" + "\n".join(lines)
            + "\n'첫 번째 걸로'처럼 말씀하시면 그 카드를 띄워 드릴게요.")
