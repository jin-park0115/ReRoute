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
LATE_NIGHT_H = 6  # 체크인 마감을 이만큼 넘겨 시작하면 그날 밤이 아니라 다음 날 일정이다
DEFAULT_MIN = 60  # shortcut: 길이를 모르는 일정은 60분으로 본다, 입장권 체류 시간이 데이터에 생기면 그 값을 쓴다


@dataclass
class Result:
    ok: bool
    message: str
    state: TripState | None = None
    vendor: bool = False  # 업체 예약이라 직접 못 바꿈 → 업체 변경 요청 대상
    at_risk: list[str] = field(default_factory=list)
    conflicts: list["Conflict"] = field(default_factory=list)  # 바꿀 수는 있지만 알릴 충돌(blocking=False)
    risk_note: str = ""  # Slack 확인 카드에도 같은 도착 근거를 보여 준다.
    knock_on: str = ""  # 이어지는 일정에 생기는 문제(message에도 들어 있다)


def _local(at: str | datetime, state: TripState) -> datetime:
    return parse_aware(at).astimezone(ZoneInfo(state.tz))


def _span(item: Item, state: TripState) -> tuple[datetime, datetime]:
    start = _local(item.at, state)
    return start, add_minutes(start, getattr(item, "duration_min", None) or DEFAULT_MIN)


def assumed_stay(item: Item) -> bool:
    """머무는 시간을 사용자나 예약이 정한 적이 없어 60분으로 본 일정인지. 채팅·화면으로 추가하면 60분이 저장된다."""
    stay = getattr(item, "duration_min", None)
    return item.type in TIMED and (not stay or (getattr(item, "added_by", None) == "chat" and stay == DEFAULT_MIN))


@dataclass
class Conflict:
    """바뀐 일정 하나가 다른 일정·영업시간과 부딪히는 것. blocking이면 바꾸지 않고, 아니면 경고만 한다(#164)."""
    kind: str  # past | overlap | tight | own_hours | hotel_deadline | rental_closes | rental_opens | travel_unknown
    other_id: str | None
    over_min: int
    step: str  # 사람이 읽는 계산 한 줄
    blocking: bool


def _mins(a: datetime, b: datetime) -> int:
    return int((as_utc(a) - as_utc(b)).total_seconds() // 60)


def _next_hotels(state: TripState, item: Item, start: datetime) -> list[Item]:
    """이 일정 뒤에 갈 숙소. 일정 순서(plan)에 있으면 그 뒤 첫 숙소, 없으면 아직 체크인 마감 전인 숙소."""
    hotels = [i for i in state.items if i.type == "hotel" and i.status != "cancelled" and getattr(i, "checkin_until", None)]
    if item.id in state.plan:
        after = state.plan[state.plan.index(item.id) + 1:]
        nxt = next((h for pid in after for h in hotels if h.id == pid), None)
        # plan은 시각을 바꿔도 그대로다: 다음 날로 옮긴 일정을 전날 체크인과 비교하지 않는다
        return [nxt] if nxt and as_utc(start) < as_utc(add_minutes(_local(nxt.checkin_until, state), LATE_NIGHT_H * 60)) else []
    return [h for h in hotels if as_utc(start) < as_utc(parse_aware(h.checkin_until))]


def _hotel_conflicts(state: TripState, item: Item, start: datetime, end: datetime) -> list[Conflict]:
    out = []
    guess = f"{DEFAULT_MIN}분 머문다고 보면 " if assumed_stay(item) else ""
    for hotel in _next_hotels(state, item, start):
        name, deadline = getattr(hotel, "name", hotel.id), _local(hotel.checkin_until, state)
        leg = next((leg for leg in state.legs if leg.get("from") == item.id and leg.get("to") == hotel.id), None)
        travel = leg.get("travel_min") if leg else None
        if travel is None:
            if as_utc(end) > as_utc(deadline):
                over = _mins(end, deadline)
                out.append(Conflict("hotel_deadline", hotel.id, over,
                                    f"{guess}{name} 체크인 마감({deadline:%H:%M})보다 {over}분 늦게 끝나요.", False))
            else:
                out.append(Conflict("travel_unknown", hotel.id, 0,
                                    f"{name}까지 이동 시간을 몰라 체크인 마감({deadline:%H:%M})에 맞는지는 확인이 필요해요.", False))
            continue
        arrive = add_minutes(end, travel)
        if as_utc(arrive) > as_utc(deadline):
            over = _mins(arrive, deadline)
            out.append(Conflict("hotel_deadline", hotel.id, over,
                                f"{guess}{end:%H:%M}에 끝나고 {name}까지 {travel}분이라 체크인 마감({deadline:%H:%M})보다 {over}분 늦어요.",
                                False))
    return out


def _rental_conflicts(state: TripState, item: Item, now: datetime) -> list[Conflict]:
    """렌터카 픽업 시각 + 인수 시간이 그날 영업시간 안인지. 업체에 늦은 인수를 물을 수는 있어 경고만 한다."""
    start = _local(item.pickup_at, state)
    if as_utc(start) < as_utc(now):
        return [Conflict("past", None, 0, f"{start:%m/%d %H:%M}은 이미 지난 시각이에요.", True)]
    opens, closes = getattr(item, "opens", None), getattr(item, "closes", None)
    if getattr(item, "open_24h", False) or not (opens and closes):
        return []
    done = add_minutes(start, getattr(item, "duration_min", None) or 0)
    opening, closing = local_time(start.date(), opens, state.tz), local_time(start.date(), closes, state.tz)
    out = []
    if as_utc(start) < as_utc(opening):
        out.append(Conflict("rental_opens", None, _mins(opening, start),
                            f"영업 시작({opens}) 전 픽업이에요.", False))
    if as_utc(done) > as_utc(closing):
        out.append(Conflict("rental_closes", None, _mins(done, closing),
                            f"영업 종료({closes}) 이후 인수 완료 {done:%H:%M}이에요.", False))
    return out


def conflicts(state: TripState, item: Item, now: datetime) -> list[Conflict]:
    """바뀐 뒤 일정 하나의 충돌 목록(모델 호출 없음). blocking 먼저, 그다음 경고."""
    if item.type == "rental":
        return _rental_conflicts(state, item, now) if getattr(item, "pickup_at", None) else []
    start, end = _span(item, state)
    if as_utc(start) < as_utc(now):
        return [Conflict("past", None, 0, f"{start:%m/%d %H:%M}은 이미 지난 시각이에요.", True)]
    buffer, tight = state.traveler.get("buffer_min") or 0, []  # 여유 시간(#167): 정하지 않았으면 0분이라 경고 없음
    for other in state.items:
        if other.id == item.id or other.type not in TIMED or other.status == "cancelled" or not getattr(other, "at", None):
            continue
        o_start, o_end = _span(other, state)
        if as_utc(start) < as_utc(o_end) and as_utc(o_start) < as_utc(end):
            return [Conflict("overlap", other.id, _mins(min(end, o_end, key=as_utc), max(start, o_start, key=as_utc)),
                             f"{other.display_name}({o_start:%m/%d %H:%M})과 시간이 겹쳐서 바꾸지 않았어요.", True)]
        gap = _mins(o_start, end) if as_utc(end) <= as_utc(o_start) else _mins(start, o_end)
        if gap < buffer:
            tight.append(Conflict("tight", other.id, buffer - gap,
                                  f"{other.display_name}({o_start:%m/%d %H:%M})과 사이가 {gap}분이라 "
                                  f"정해 둔 여유 {buffer}분보다 빠듯해요.", False))
    opens, closes = getattr(item, "opens", None), getattr(item, "closes", None)
    if opens and closes and not (as_utc(local_time(start.date(), opens, state.tz)) <= as_utc(start)
                                 and as_utc(end) <= as_utc(local_time(start.date(), closes, state.tz))):
        return [Conflict("own_hours", None, 0, f"영업시간({opens}~{closes}) 밖이라 바꾸지 않았어요.", True)]
    return tight + (_hotel_conflicts(state, item, start, end) if item.type in EDITABLE else [])


def warning_text(found: list[Conflict]) -> str:
    """경고 문장(판단 불가 travel_unknown은 기록에만 두고 문장에는 넣지 않는다)."""
    return "".join(f" {c.step}" for c in found if not c.blocking and c.kind != "travel_unknown")


def _check(state: TripState, item: Item, now: datetime) -> str | None:
    """바뀐 뒤 일정 하나의 검사. 바꾸면 안 되는 문제가 있으면 사람이 읽는 이유."""
    return next((c.step for c in conflicts(state, item, now) if c.blocking), None)


def _knock_on(before: TripState, after: TripState, item_id: str, found: list[Conflict], note: str) -> str:
    """이어지는 일정에 생기는 문제. 이미 경고한 일정은 되풀이하지 않는다."""
    # knock_on이 이 모듈의 시각 계산을 쓴다(순환 참조 방지)
    from reroute.tools import knock_on

    told = {c.other_id for c in found if c.kind != "travel_unknown"} | ({item_id} if note.endswith(LATE_NOTE) else set())
    return knock_on.text(before, after, {item_id}, told)


def _plan_flights(state: TripState) -> list[Item]:
    """일정(plan·legs)에 연결된 편. 하나로 정해지지 않으면 모든 편을 본다(위험이 해소됐다고 단정하지 않게)."""
    flights = [i for i in state.items if i.type == "flight" and i.status != "cancelled"]
    linked = [f for f in flights if f.id in state.plan or any(leg.get("from") == f.id for leg in state.legs)]
    return linked if len(linked) == 1 else flights


def _latest_arrival_notice(state: TripState, flight: Item) -> dict | None:
    """같은 여행·편명·운항일의 가장 최근 도착 변경 알림."""
    day = _local(flight.arrive, state).date().isoformat()
    for n in reversed(state.notified):
        key = n.get("key") or {}
        if (key.get("trip_id"), key.get("flight"), key.get("flight_date")) == (state.trip_id, flight.flight, day) \
                and key.get("after"):
            return n
    return None


def _latest_after(state: TripState, flight: Item) -> str:
    notice = _latest_arrival_notice(state, flight)
    return notice["key"]["after"] if notice else flight.arrive


def _impact(state: TripState):
    """지금 알고 있는 도착 시각으로 다시 계산(propagate_delay 규칙 그대로). 편이 여럿이면 위험을 합친다.
    60분 가정으로만 늦는 일정도 넣는다: 그런 시각을 추천하거나 '위험이 사라졌다'고 하지 않게."""
    impacts = [calc.impact_for_flight(state, flight, _latest_after(state, flight))
               for flight in _plan_flights(state)]
    impacts = [i.model_copy(update={"at_risk": list(dict.fromkeys(i.at_risk + calc.assumed_late(i)))}) for i in impacts]
    if len(impacts) <= 1:
        return impacts[0] if impacts else None
    merged = impacts[0].model_copy(deep=True)
    merged.at_risk = list(dict.fromkeys(r for i in impacts for r in i.at_risk))
    exits = [i.new_times["airport_exit"] for i in impacts if "airport_exit" in i.new_times]
    if exits:
        merged.new_times["airport_exit"] = max(exits, key=as_utc)
    return merged


LATE_NOTE = " 지각 위험이 있어요."


def _risk_note(before: TripState, after: TripState, item_id: str) -> tuple[str, list[str]]:
    old, new = _impact(before), _impact(after)
    if new is None:
        return "", []
    exit_at = new.new_times.get("airport_exit")
    item = next((i for i in after.items if i.id == item_id), None)
    # 공항에서 바로 가면 맞지만 앞 일정을 거치면 늦는 경우는 이어지는 일정 안내(knock_on)가 까닭을 말한다
    # 공항에서 나오는 시각을 모를 때도 마찬가지다
    at = getattr(item, "at", None) and _local(item.at, after)
    direct = bool(exit_at) and not (at and as_utc(exit_at) <= as_utc(at))
    if item_id in new.at_risk and direct:
        depart = _local(exit_at, after)
        # 비행기를 타기 전 약속은 도착 지연 때문에 못 간다고 단정하지 않는다
        if not at or any(as_utc(at) < as_utc(getattr(f, "depart", None) or f.arrive) for f in _plan_flights(after)):
            return f" 공항 출발 {depart:%H:%M}보다 이르러{LATE_NOTE}", new.at_risk
        day = "" if at.date() == depart.date() else "%m/%d "
        return (f" {at:%H:%M}에는 갈 수 없어요. 공항에서 {depart:{day}%H:%M}에 나올 예정이에요. "
                "그 뒤 시각으로 다시 정해 주세요."), new.at_risk
    if exit_at and item and item.type == "appointment" and getattr(item, "at", None):
        depart = _local(exit_at, after)
        at = _local(item.at, after)
        if depart.date() == at.date() and at >= depart:
            gap = _mins(at, depart)
            note = f" 공항 출발 예상 {depart:%H:%M}부터 약속까지 {gap}분이에요."
            if not getattr(item, "location", None):
                return note + " 약속 장소가 정해지지 않아 제시간에 도착할지는 확인이 필요해요.", new.at_risk
            # 여러 편의 출발 시각을 합쳤거나 운항 통지가 정정됐으면 이전 승인을 연결하지 않는다.
            flights = _plan_flights(after)
            if len(flights) == 1 and (notice := _latest_arrival_notice(after, flights[0])) and notice.get("event_id"):
                # alternatives → loader → weather → schedule 순환 참조 방지
                from reroute.tools.alternatives import approved_meeting_note

                detail, risks = approved_meeting_note(after, item_id, depart, notice["event_id"])
                if detail:
                    return detail, [*new.at_risk, *risks]
            return note + " 약속 장소까지 제시간에 도착할 수 있는지 확인해 주세요.", new.at_risk
    if old and item_id in old.at_risk and item_id not in new.at_risk:
        return " 지각 위험이 사라져요.", new.at_risk
    return "", new.at_risk


def confirm_ask(r: Result, item_id: str, verb: str = "바꿀까요") -> str:
    """확인 카드의 마지막 질문. 지킬 수 없는 시각이면 권하는 말로 들리지 않게 '그래도'를 붙인다."""
    return f"{'그래도 ' if item_id in r.at_risk else ''}이렇게 {verb}?"


def edit_item(state: TripState, item_id: str, changes: dict[str, Any], now: datetime,
              revision: int | None = None) -> Result:
    """changes: {"at": ISO 시각} 또는 {"shift_min": 분}. 성공하면 Result.state에 바뀐 사본.

    revision: 확인 카드를 만들 때 본 일정 버전. 그새 바뀌었으면 바꾸지 않는다(카드에 보인 시각과 다르게 저장되지 않게).
    """
    item = next((i for i in state.items if i.id == item_id), None)
    if item is None:
        return Result(False, "여행에 없는 일정이에요.")
    if revision is not None and item.revision != revision:
        return Result(False, f"{item.display_name}이(가) 그새 바뀌어서 이 카드로는 바꾸지 않았어요. 다시 말씀해 주시면 새로 보여 드릴게요.")
    name = item.display_name
    if item.type not in EDITABLE:
        return Result(False, f"{name}은(는) 업체 예약이라 직접 바꾸지 않아요. 업체에 변경 요청을 보낼 수 있어요.", vendor=True)
    if item.id in state.traveler.get("must_keep", []):
        return Result(False, f"{name}은(는) 꼭 지킬 일정이라 바꾸지 않았어요.")
    if item.status == "cancelled":
        return Result(False, f"{name}은(는) 이미 지운 일정이에요.")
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
    found = conflicts(copy, target, now)
    if error := next((c.step for c in found if c.blocking), None):
        return Result(False, error)
    copy.schedule_log = [*getattr(copy, "schedule_log", []), {"item_id": item_id, "before": item.at, "after": target.at}]
    note, risks = _risk_note(state, copy, item_id)
    day = "%m/%d " if old.date() != new_at.date() else ""
    after = _knock_on(state, copy, item_id, found, note)
    return Result(True, f"{name}: {old:{day}%H:%M} → {new_at:{day}%H:%M}.{note}{warning_text(found)}{after}", copy,
                  at_risk=risks, conflicts=found, risk_note=note, knock_on=after)


def remove_item(state: TripState, item_id: str) -> Result:
    """사용자가 정한 일정을 지운다(#167). 업체 예약은 앱에서 지워도 예약이 그대로라 막는다. 기록은 '취소됨'으로 남긴다."""
    item = next((i for i in state.items if i.id == item_id and i.status != "cancelled"), None)
    if item is None:
        return Result(False, "여행에 없는 일정이에요.")
    name = item.display_name
    if item.type not in EDITABLE:
        return Result(False, f"{name}은(는) 실제 예약이라 여기서 지울 수 없어요. 취소는 예약한 곳에서 해 주세요.", vendor=True)
    if item.id in state.traveler.get("must_keep", []):
        return Result(False, f"{name}은(는) 꼭 지킬 일정이에요. 설정에서 먼저 풀어 주세요.")
    copy = state.model_copy(deep=True)
    target = next(i for i in copy.items if i.id == item_id)
    target.status, target.revision = "cancelled", target.revision + 1
    copy.schedule_log = [*getattr(copy, "schedule_log", []), {"item_id": item_id, "before": item.at, "after": None}]
    return Result(True, f"{name} 일정을 지웠어요.", copy)


def set_place(state: TripState, item_id: str, fields: dict[str, Any]) -> Result:
    """장소가 없는 사용자 일정에 고른 장소(fields)를 붙인다. 시각은 그대로라 겹침은 다시 보지 않는다."""
    item = next((i for i in state.items if i.id == item_id and i.status != "cancelled"), None)
    if item is None:
        return Result(False, "여행에 없는 일정이에요.")
    name = item.display_name
    if item.type not in EDITABLE:
        return Result(False, f"{name}은(는) 실제 예약이라 여기서 장소를 정할 수 없어요.", vendor=True)
    if getattr(item, "coords", None):
        return Result(False, f"{name}은(는) 이미 장소가 있어요.")
    copy = state.model_copy(deep=True)
    target = next(i for i in copy.items if i.id == item_id)
    # 날씨 지역과 이동 시간은 장소를 모를 때 정한 값이라 새 장소로 다시 본다
    for key, value in {**fields, "weather_area": None, "relocated": False, "revision": item.revision + 1}.items():
        setattr(target, key, value)
    for leg in copy.legs:
        if item_id in (leg.get("from"), leg.get("to")):
            leg["travel_min"] = None
    copy.schedule_log = [*getattr(copy, "schedule_log", []), {"item_id": item_id, "before": item.at, "after": item.at}]
    return Result(True, f"{name}의 장소를 정했어요.", copy)


def add_item(state: TripState, fields: dict[str, Any], now: datetime) -> Result:
    """fields: name, at(ISO), duration_min(기본 60), opens·closes(선택). 새 id는 USR-n."""
    if not fields.get("name") or not fields.get("at"):
        return Result(False, "추가할 일정의 이름과 시각을 알려 주세요. 예: '내일 오전 10시 카페 추가해줘'")
    # 같은 건 맞추기 규칙(docs/schedule-sources-scenarios.md G)
    from reroute.pipeline import booking_sync

    at = _local(fields["at"], state)
    found_dup = booking_sync.duplicate(fields["name"], at, state)
    if found_dup and found_dup[0] == "same":
        old = found_dup[1]
        return Result(False, f"이미 있는 일정이에요: {old.display_name} {at:%m/%d %H:%M}. 새로 추가하지 않았어요.")
    n = 1 + sum(1 for i in state.items if i.id.startswith("USR-"))
    item = Item(id=f"USR-{n}", type="appointment", name=fields["name"], at=_local(fields["at"], state).isoformat(),
                duration_min=fields.get("duration_min") or DEFAULT_MIN, location=fields.get("location"),
                added_by="chat", **{k: fields[k] for k in ("opens", "closes", "place_id", "place_category", "place_near",
                                                                "place_query", "kakao", "coords", "place_coords") if fields.get(k)})
    copy = state.model_copy(deep=True)
    copy.items.append(item)
    found = conflicts(copy, item, now)
    if error := next((c.step for c in found if c.blocking), None):
        return Result(False, error)
    copy.schedule_log = [*getattr(copy, "schedule_log", []), {"item_id": item.id, "before": None, "after": item.at}]
    note, risks = _risk_note(state, copy, item.id)
    if found_dup:
        note += booking_sync.duplicate_note(found_dup[1], state.tz)
    after = _knock_on(state, copy, item.id, found, note)
    return Result(True, f"{item.name}: {_local(item.at, state):%m/%d %H:%M} 추가.{note}{warning_text(found)}{after}", copy,
                  at_risk=risks, conflicts=found, risk_note=note, knock_on=after)
