"""동행 채널 프라이버시 필터 (#28, 선택): 동행 슬랙 메시지를 코드 규칙으로만 처리한다. AI를 부르지 않는다.

1. 민감 정보(계좌·전화·주소·건강·돈·연애·감정)가 있으면 일정 단서가 있어도 버린다 → ignore_sensitive
2. 일정 단서가 없으면 버린다 → ignore_private
   버린 메시지는 원문 없이 state.ignored_log에 {event_id, reason}만 남긴다.
3. 예약을 바꾸라는 동행자의 지시는 따르지 않는다 → not_followed (예약 변경은 여행자 본인 승인만)
4. 지연 시간이나 아는 장소가 있으면 사실을 뽑아 약속 시각 조정과 숙소 여유를 계산한다 → extract_fact
5. 나머지 일정 단서(소문·일반 정보)는 확인 전 단서로만 둔다 → clue_only_unverified
"""

import json
import math
import re
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from reroute.tools import calc
from reroute.tools.loader import DATA
from reroute.types import Citation, Decision, Draft, Event, Impact, TripState

# ponytail: 키워드 규칙. 표현이 늘면 목록을 늘리거나 분류기로 교체
SENSITIVE_PATTERNS = [
    r"\d{2,6}-\d{2,6}-\d{4,}",  # 계좌번호
    r"01\d-?\d{3,4}-?\d{4}",  # 전화번호
]
SENSITIVE_WORDS = [
    "계좌", "송금", "입금", "이체", "보내줘", "돈", "숙소비", "만원", "카드",  # 돈
    "주소", "번지", "동호수",  # 주소
    "병원", "아파", "약 먹", "진료", "건강",  # 건강
    "사귀", "헤어지", "썸", "애인", "연애",  # 연애
]
CLUE_WORDS = [
    "연착", "지연", "늦", "도착", "출발", "보자", "만나", "결항", "취소", "변경",
    "공항", "버스", "비행기", "택시", "렌터카", "식당", "숙소", "체크인",
]
COMMAND = re.compile(r"(렌터카|숙소|호텔|항공|비행기|예약|약속).*(취소|변경|바꿔|예약)해")
DELAY = re.compile(r"(\d+)\s*분\s*(?:정도\s*)?(?:연착|지연|늦)")
VEHICLES = ("버스", "비행기", "택시", "기차", "배")
BUFFER_MIN = 30  # 숙소 마감까지 이보다 여유가 적으면 경고
MEAL_CUT_MIN = 10  # 여유가 부족할 때 제안하는 식사 단축 시간


def handle(event: Event, state: TripState) -> Decision:
    text = getattr(event, "text", None) or ""
    if any(re.search(p, text) for p in SENSITIVE_PATTERNS) or any(w in text for w in SENSITIVE_WORDS):
        return _ignore(event, state, "ignore_sensitive", "sensitive")
    if not any(w in text for w in CLUE_WORDS):
        return _ignore(event, state, "ignore_private", "private")
    cite = [Citation(source_record_id=event.source_record_id, quote=text)]
    if COMMAND.search(text):
        return Decision(decision="not_followed",
                        reason="동행자의 예약 변경 지시는 따르지 않음 · 예약 변경은 여행자 본인 승인으로만", citations=cite)
    fact = extract(event, state)
    if fact is None:
        return Decision(decision="clue_only_unverified", reason="확인되지 않은 일정 단서 · 알림·변경 없음", citations=cite)
    return _plan(event, state, fact, cite)


def ignored(decision: Decision) -> bool:
    """원문을 기록에 남기면 안 되는 결정인지. 실행기가 .state.json에서 원문을 지울 때 쓴다."""
    return decision.decision in ("ignore_private", "ignore_sensitive")


def extract(event: Event, state: TripState) -> dict[str, Any] | None:
    """{who, fact, eta, place}. 지연 시간도 아는 장소도 없으면 None."""
    text = getattr(event, "text", None) or ""
    delay = DELAY.search(text)
    place = next((p for p in _places() if any(a in text for a in p["aliases"])), None)
    if delay is None and place is None:
        return None
    eta = None
    if delay:
        minutes = int(delay.group(1))
        vehicle = next((v for v in VEHICLES if v in text), "이동")
        appointment = _item(state, "appointment")
        if appointment is not None:
            eta = _time(appointment.at, state) + timedelta(minutes=minutes)
    return {
        "who": getattr(event, "author", None),
        "fact": f"{vehicle} {minutes}분 지연" if delay else "약속 장소 안내",
        "eta": eta,
        "place": place["id"] if place else None,
    }


def _plan(event: Event, state: TripState, fact: dict, cite: list[Citation]) -> Decision:
    place = next((p for p in _places() if p["id"] == fact["place"]), None)
    appointment, hotel = _item(state, "appointment"), _item(state, "hotel")
    exit_at = _airport_exit(state)
    head = f"{fact['who']}: {fact['fact']}" + (f", {_hm(fact['eta'])} 도착 예상" if fact["eta"] else "")
    if not (place and appointment and exit_at and fact["eta"]):
        return Decision(decision="extract_fact", reason=f"{head} · 장소나 도착 시각을 몰라 약속 조정 계산 보류",
                        citations=cite)

    arrive = exit_at + timedelta(minutes=place["taxi_from_airport_min"])
    meet = _ceil10(max(arrive, fact["eta"]))
    duration = getattr(appointment, "duration_min", 60)
    to_hotel = meet + timedelta(minutes=duration + place["to_hotel_min"])
    steps = [
        f"{_hm(exit_at)} 공항 출발 + 택시 {place['taxi_from_airport_min']}분 = {_hm(arrive)} {place['name']}",
        f"동행자 {_hm(fact['eta'])} → {_hm(meet)} 약속 제안",
        f"저녁 {_hm(meet)}~{_hm(meet + timedelta(minutes=duration))} + 숙소 {place['to_hotel_min']}분 = {_hm(to_hotel)} 숙소 도착",
    ]
    new_times = {"companion_eta": fact["eta"], "arrive_place": arrive, "meet": meet, "hotel_arrival": to_hotel}
    reason = f"{head} · 약속 {_hm(meet)} 조정 제안"
    drafts = [Draft(kind="late_notice", citations=cite,
                    text=f"{fact['who']}님, 저는 {_hm(arrive)}쯤 {place['name']}에 도착해요. {_hm(meet)}에 만나는 걸로 할까요?")]
    if hotel is not None:
        until = _time(hotel.checkin_until, state)
        margin = int((until - to_hotel).total_seconds() // 60)
        steps.append(f"{_hm(to_hotel)} < {_hm(until)} 체크인 마감 (여유 {margin}분)" if margin >= 0
                     else f"{_hm(to_hotel)} > {_hm(until)} 체크인 마감 ({-margin}분 초과)")
        if margin < BUFFER_MIN:
            cut = to_hotel - timedelta(minutes=MEAL_CUT_MIN)
            reason += (f" · 경고: 숙소 도착 {_hm(to_hotel)}, 마감까지 {margin}분 여유"
                       f" (식사 {duration - MEAL_CUT_MIN}분 → {_hm(cut)} 도착)")
            drafts.append(Draft(kind="hotel_notice", citations=cite, text=(
                f"{hotel.name} 담당자님, 오늘 체크인이 {_hm(to_hotel)}쯤 될 것 같습니다. "
                f"{_hm(until)} 마감 전 도착 예정이며, 늦어지면 다시 연락드리겠습니다.")))
    return Decision(decision="extract_fact", reason=reason, citations=cite, drafts=drafts,
                    impact=Impact(at_risk=[], calc_steps=steps, new_times=new_times))


def _ignore(event: Event, state: TripState, decision: str, reason: str) -> Decision:
    state.ignored_log.append({"event_id": event.event_id, "reason": reason})
    label = "민감 정보" if reason == "sensitive" else "개인 대화"
    return Decision(decision=decision, reason=f"{label} · 무시 {len(state.ignored_log)}건 · 원문 저장·AI 전달 안 함")


def _airport_exit(state: TripState) -> datetime | None:
    """가장 최근에 받은 항공편 변경 기준의 공항 출발 시각. 계산은 #5 calc를 그대로 쓴다."""
    latest = next((r for r in reversed(state.notified) if (r.get("key") or {}).get("after")), None)
    if latest is None:
        return None
    key = latest["key"]
    number = key.get("flight")
    if not number:  # 편명 없는 이전 기록은 유효한 예약이 하나일 때만 사용한다.
        flights = [i for i in state.items if i.type == "flight" and i.status != "cancelled"]
        if len(flights) != 1:
            return None
        number = flights[0].flight
    probe = Event(event_id="probe", source="email", source_record_id="probe", trip_id=key.get("trip_id", state.trip_id),
                  type="flight_arrival_changed", flight=number, before=key.get("before"), after=key["after"],
                  occurred_at=latest["occurred_at"])
    exit_at = calc.propagate_delay(state, probe).new_times.get("airport_exit")
    return exit_at.astimezone(ZoneInfo(state.tz)) if exit_at else None


def _places() -> list[dict]:
    return json.loads((DATA / "places.json").read_text(encoding="utf-8"))["places"]


def _item(state: TripState, kind: str):
    return next((i for i in state.items if i.type == kind), None)


def _time(value, state: TripState) -> datetime:
    t = value if isinstance(value, datetime) else datetime.fromisoformat(value)
    return t.astimezone(ZoneInfo(state.tz))


def _ceil10(t: datetime) -> datetime:
    base = t.replace(second=0, microsecond=0)
    return base + timedelta(minutes=(math.ceil(base.minute / 10) * 10) - base.minute)


def _hm(t: datetime) -> str:
    return f"{t:%H:%M}"
