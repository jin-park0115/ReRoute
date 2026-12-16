"""일정 수정·추가 (#33). 사본에 적용 → 검사 → propagate_delay 규칙으로 재계산. 원본은 바꾸지 않는다.

챗봇이 직접 바꾸는 건 사용자가 정한 일정(약속·챗봇으로 추가한 일정)뿐이다.
업체 예약(항공·렌터카·숙소·입장권)은 vendor=True로 돌려주고, 챗봇이 업체 변경 요청으로 넘긴다.
"""

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from reroute.tools import calc
from reroute.tools.timeutil import add_minutes, as_utc, local_time, parse_aware
from reroute.types import Item, TripState

EDITABLE = {"appointment"}  # 사용자가 정한 일정. 나머지는 업체 예약
TIMED = {"appointment", "ticket"}  # 시각이 있어 겹침을 보는 일정
DEFAULT_MIN = 60  # shortcut: 길이를 모르는 일정은 60분으로 본다, 입장권 체류 시간이 데이터에 생기면 그 값을 쓴다


@dataclass
class Result:
    ok: bool
    message: str
    state: TripState | None = None
    vendor: bool = False  # 업체 예약이라 직접 못 바꿈 → 업체 변경 요청 대상
    at_risk: list[str] = field(default_factory=list)


def _local(at: str | datetime, state: TripState) -> datetime:
    return parse_aware(at).astimezone(ZoneInfo(state.tz))


def _span(item: Item, state: TripState) -> tuple[datetime, datetime]:
    start = _local(item.at, state)
    return start, add_minutes(start, getattr(item, "duration_min", None) or DEFAULT_MIN)


def _check(state: TripState, item: Item, now: datetime) -> str | None:
    """바뀐 뒤 일정 하나의 검사. 문제가 있으면 사람이 읽는 이유."""
    start, end = _span(item, state)
    if as_utc(start) < as_utc(now):
        return f"{start:%m/%d %H:%M}은 이미 지난 시각이에요."
    for other in state.items:
        if other.id == item.id or other.type not in TIMED or other.status == "cancelled" or not getattr(other, "at", None):
            continue
        o_start, o_end = _span(other, state)
        if as_utc(start) < as_utc(o_end) and as_utc(o_start) < as_utc(end):
            return f"{getattr(other, 'name', other.id)}({o_start:%m/%d %H:%M})과 시간이 겹쳐서 바꾸지 않았어요."
    opens, closes = getattr(item, "opens", None), getattr(item, "closes", None)
    if opens and closes and not (as_utc(local_time(start.date(), opens, state.tz)) <= as_utc(start)
                                 and as_utc(end) <= as_utc(local_time(start.date(), closes, state.tz))):
        return f"영업시간({opens}~{closes}) 밖이라 바꾸지 않았어요."
    return None


def _plan_flights(state: TripState) -> list[Item]:
    """일정(plan·legs)에 연결된 편. 하나로 정해지지 않으면 모든 편을 본다(위험이 해소됐다고 단정하지 않게)."""
    flights = [i for i in state.items if i.type == "flight" and i.status != "cancelled"]
    linked = [f for f in flights if f.id in state.plan or any(leg.get("from") == f.id for leg in state.legs)]
    return linked if len(linked) == 1 else flights


def _latest_after(state: TripState, flight: Item) -> str:
    """같은 여행·편명·운항일의 가장 최근 도착 변경 알림 시각, 없으면 원래 도착 시각."""
    day = _local(flight.arrive, state).date().isoformat()
    for n in reversed(state.notified):
        key = n.get("key") or {}
        if (key.get("trip_id"), key.get("flight"), key.get("flight_date")) == (state.trip_id, flight.flight, day) \
                and key.get("after"):
            return key["after"]
    return flight.arrive


def _impact(state: TripState):
    """지금 알고 있는 도착 시각으로 다시 계산(propagate_delay 규칙 그대로). 편이 여럿이면 위험을 합친다."""
    impacts = [calc.impact_for_flight(state, flight, _latest_after(state, flight))
               for flight in _plan_flights(state)]
    if len(impacts) <= 1:
        return impacts[0] if impacts else None
    merged = impacts[0].model_copy(deep=True)
    merged.at_risk = list(dict.fromkeys(r for i in impacts for r in i.at_risk))
    exits = [i.new_times["airport_exit"] for i in impacts if "airport_exit" in i.new_times]
    if exits:
        merged.new_times["airport_exit"] = max(exits, key=as_utc)
    return merged


def _risk_note(before: TripState, after: TripState, item_id: str) -> tuple[str, list[str]]:
    old, new = _impact(before), _impact(after)
    if new is None:
        return "", []
    exit_at = new.new_times.get("airport_exit")
    if item_id in new.at_risk:
        when = f" 공항 출발 {_local(exit_at, after):%H:%M}보다 이르러" if exit_at else ""
        return f"{when} 지각 위험이 있어요.", new.at_risk
    if old and item_id in old.at_risk:
        return " 지각 위험이 사라져요.", new.at_risk
    return "", new.at_risk


def edit_item(state: TripState, item_id: str, changes: dict[str, Any], now: datetime,
              revision: int | None = None) -> Result:
    """changes: {"at": ISO 시각} 또는 {"shift_min": 분}. 성공하면 Result.state에 바뀐 사본.

    revision: 확인 카드를 만들 때 본 일정 버전. 그새 바뀌었으면 바꾸지 않는다(카드에 보인 시각과 다르게 저장되지 않게).
    """
    item = next((i for i in state.items if i.id == item_id), None)
    if item is None:
        return Result(False, "여행에 없는 일정이에요.")
    if revision is not None and item.revision != revision:
        return Result(False, f"{getattr(item, 'name', item.id)}이(가) 그새 바뀌어서 이 카드로는 바꾸지 않았어요. 다시 말씀해 주시면 새로 보여 드릴게요.")
    name = getattr(item, "name", item.id)
    if item.type not in EDITABLE:
        return Result(False, f"{name}은(는) 업체 예약이라 직접 바꾸지 않아요. 업체에 변경 요청을 보낼 수 있어요.", vendor=True)
    if item.id in state.traveler.get("must_keep", []):
        return Result(False, f"{name}은(는) 꼭 지킬 일정이라 바꾸지 않았어요.")
    if item.status == "cancelled":
        return Result(False, "이미 취소된 일정이에요.")
    old = _local(item.at, state)
    if "at" in changes:
        new_at = _local(changes["at"], state)
    elif changes.get("shift_min"):
        new_at = add_minutes(old, int(changes["shift_min"]))
    else:
        return Result(False, "바꿀 시각을 알려 주세요. 예: '약속 30분 늦춰줘', '약속 21시 30분으로'")
    copy = state.model_copy(deep=True)
    target = next(i for i in copy.items if i.id == item_id)
    target.at, target.revision = new_at.isoformat(), target.revision + 1
    if error := _check(copy, target, now):
        return Result(False, error)
    copy.schedule_log = [*getattr(copy, "schedule_log", []), {"item_id": item_id, "before": item.at, "after": target.at}]
    note, risks = _risk_note(state, copy, item_id)
    day = "%m/%d " if old.date() != new_at.date() else ""
    return Result(True, f"{name}: {old:{day}%H:%M} → {new_at:{day}%H:%M}.{note}", copy, at_risk=risks)


def add_item(state: TripState, fields: dict[str, Any], now: datetime) -> Result:
    """fields: name, at(ISO), duration_min(기본 60), opens·closes(선택). 새 id는 USR-n."""
    if not fields.get("name") or not fields.get("at"):
        return Result(False, "추가할 일정의 이름과 시각을 알려 주세요. 예: '내일 10시 카페 추가해줘'")
    n = 1 + sum(1 for i in state.items if i.id.startswith("USR-"))
    item = Item(id=f"USR-{n}", type="appointment", name=fields["name"], at=_local(fields["at"], state).isoformat(),
                duration_min=fields.get("duration_min") or DEFAULT_MIN, location=fields.get("location"),
                added_by="chat", **{k: fields[k] for k in ("opens", "closes") if fields.get(k)})
    copy = state.model_copy(deep=True)
    copy.items.append(item)
    if error := _check(copy, item, now):
        return Result(False, error)
    copy.schedule_log = [*getattr(copy, "schedule_log", []), {"item_id": item.id, "before": None, "after": item.at}]
    note, risks = _risk_note(state, copy, item.id)
    return Result(True, f"{item.name}: {_local(item.at, state):%m/%d %H:%M} 추가.{note}", copy, at_risk=risks)


def cancel_appointment(state: TripState, item_id: str, revision: int, now: datetime) -> Result:
    """대화에서 취소된 개인 약속도 사용자가 확인한 버전만 반영한다."""
    item = next((i for i in state.items if i.id == item_id), None)
    if (not item or item.type not in EDITABLE or item.id in state.traveler.get("must_keep", [])
            or item.status == "cancelled" or item.revision != revision or as_utc(item.at) <= as_utc(now)):
        return Result(False, "취소할 수 없거나 그새 바뀐 일정이에요.")
    copy = state.model_copy(deep=True)
    target = next(i for i in copy.items if i.id == item_id)
    target.status = "cancelled"
    target.revision += 1
    copy.schedule_log = [*getattr(copy, "schedule_log", []), {"item_id": item_id, "before": item.at, "after": None}]
    return Result(True, f"{getattr(item, 'name', item.id)} {_local(item.at, state):%m/%d %H:%M} 취소", copy)
