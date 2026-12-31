"""#199. 다시 열 수 있는 일정과 표시 전용 대화만 저장한다."""

import re
from datetime import UTC, date, datetime, timedelta
from typing import Annotated, Literal
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from pydantic import AfterValidator, AwareDatetime, BaseModel, Field, field_validator

from reroute.agent.chat import mask
from reroute.gates.recheck import superseded_question
from reroute.pipeline import booking_sync
from reroute.pipeline.airport_taxi import (
    PlaceReceipt,
    Receipt,
    TaxiArrival,
    capture_arrival,
)
from reroute.pipeline.normalize import ChangeKey, normalize
from reroute.pipeline.vendor_replies import Link
from reroute.tools.flight_match import resolve_flight
from reroute.tools.indoor import place_coords as checked_place_coords
from reroute.tools.place_recommendations import is_kakao, kakao_named, saved_label
from reroute.tools.timeutil import parse_aware
from reroute.types import Event, Item, Proposal, TripState

RETENTION = timedelta(days=30)
CITY = {"CJU": "제주", "GMP": "김포", "ICN": "인천", "PUS": "부산"}  # 도착 공항 → 여행 이름(화면 labels.ts와 같은 표)


def airport_code(text: str | None) -> str | None:
    """메일에 적힌 도착지 → 공항 코드. "제주(CJU)"·"CJU 제주"·"제주공항"·"제주"를 같은 곳으로 본다.
    "서울"처럼 어느 공항인지 모르거나 "김포 → 제주"처럼 두 곳이면 None."""
    text = (text or "").strip()
    if code := re.search(r"\(([A-Z]{3})\)$", text.upper()):
        return code[1]
    found = {code for code, city in (*CITY.items(), ("PUS", "김해")) if city in text}
    if code := re.match(r"([A-Z]{3})(?=\s+[가-힣]|$)", text):  # 표로 된 항공권은 코드와 도시가 두 줄로 온다
        found.add(code[1])
    return found.pop() if len(found) == 1 else None


def _instant(value) -> datetime | None:
    """시간대가 있는 ISO 시각만. 빈 값·형식이 다른 글자는 None."""
    try:
        t = datetime.fromisoformat(value) if isinstance(value, str) else None
    except ValueError:
        return None
    return t if t and t.tzinfo else None


UNDATED = "날짜 미정"
_DATE = re.compile(rf" · (?:\d{{4}}\.\d{{2}}\.\d{{2}}|{UNDATED})$")


def _times(items: list[dict]) -> list[tuple[datetime, dict]]:
    """취소하지 않은 일정의 시각. 시간대가 있는 ISO만 본다(빈 값·"미정"은 건너뜀)"""
    return [(t, i) for i in items if i.get("status") != "cancelled"
            for k in ("at", "depart", "arrive", "pickup_at", "checkin_at", "checkin_until") if (t := _instant(i.get(k)))]


def dated(label: str, items: list[dict], tz: str, start: date | None = None) -> str:
    """이름 뒤의 날짜를 떠나는 날로 맞춘다: 고른 여행 기간 → 첫 일정(여행지 시각) → '날짜 미정'. 만든 날은 쓰지 않는다."""
    first = min((t for t, _ in _times(items)), default=None)
    day = start or (first and first.astimezone(ZoneInfo(tz)))
    return f"{_DATE.sub('', label)} · {f'{day:%Y.%m.%d}' if day else UNDATED}"


ITEM_FIELDS = {
    "id",
    "type",
    "status",
    "revision",
    "name",
    "location",
    "relocated",
    "at",
    "duration_min",
    "weather_area",
    "outdoor",
    "place_coords",
    "opens",
    "closes",
    "open_24h",
    "place_id",
    "place_category",
    "place_near",
    "place_query",
    "added_by",
    "flight",
    "depart",
    "arrive",
    "departure_airport",
    "arrival_airport",
    "operating_date",
    "airline",
    "origin",
    "destination",
    "baggage_min_checked",
    "baggage_min_none",
    "baggage_assumed",
    "pickup_at",
    "checkin_at",
    "checkin_until",
    "checkout_at",
    "vendor_status",
    "vendor_requested_at",
    "vendor_history",
    "vendor_proposal_id",
    "home_card",
    "reply_deadline",
    "demo_request_id",
}
_SECRET = re.compile(
    r"비밀번호|인증번호|계좌번호|주민등록|비밀키|password|authorization|bearer\s|api[_ -]?key|"
    r"xox[baprs]-|sk-[a-z0-9_-]{8,}|sb_(secret|publishable)_|eyJ[\w-]+\.[\w-]+\.|"
    r"(?:access|refresh)[_-]?token|https?://\S+\?\S+",
    re.IGNORECASE,
)


def clean(text: str) -> str:
    return "(민감 정보 가림)" if _SECRET.search(text) else mask(text)


def _kakao_name(item) -> str | None:
    """저장하지 않을 카카오 이름. 사용자나 메일이 붙인 일정 이름에 들어 있는 말이면 그쪽 글자라 가리지 않는다."""
    name = (getattr(item, "kakao", None) or {}).get("name")
    return name if name and (kakao_named(item) or name not in item.display_name) else None


def _without_kakao(text, items):
    """카카오가 준 이름·주소는 저장하지 않는다. 사용자가 직접 쓴 다른 글자는 그대로 둔다."""
    for item in items:
        if text and (live := getattr(item, "kakao", None)):
            text = text.replace(live["location"], "")
            if name := _kakao_name(item):
                text = text.replace(name, saved_label(getattr(item, "place_category", None)))
    return text or None


class Message(BaseModel, extra="forbid"):
    id: UUID
    role: Literal["user", "assistant"]
    text: str
    at: AwareDatetime
    historical_card: bool = False
    resume: object = Field(default=None, exclude=True, repr=False)  # 잘못된 진행 정보는 대화와 분리해 버린다
    request_id: UUID | None = None


def message(role, text, *, external=False, **extra):
    """실시간 카드와 외부 근거는 현재 세션에서만 쓴다."""
    return {
        "id": str(uuid4()),
        "role": role,
        "text": text,
        "at": datetime.now(UTC).isoformat(),
        **({"external": True} if external else {}),
        **extra,
    }


def transcript(chat: list[dict], items=()) -> list[dict]:
    # JSON 배열 순서가 시간대와 무관한 표시 순서다. 실행할 수 있는 action은 남기지 않는다.
    result = []
    for m in chat:
        text = m["text"]
        if m.get("external") or m.get("citations") or m.get("booking_card"):
            text = "외부 자료를 확인했어요. 자세한 내용은 원본에서 다시 확인해 주세요."
        if m["role"] == "assistant":
            text = _without_kakao(text, items) or ""
        row = Message(
            id=m["id"],
            role=m["role"],
            at=m["at"],
            text=clean(text),
            historical_card=bool(m.get("card") or m.get("historical_card")),
            request_id=m.get("request_id"),
        )
        result.append(row.model_dump(mode="json", exclude_none=True))
    return result


class Delay(BaseModel, extra="forbid"):
    reported_at: AwareDatetime
    minutes: int
    arrival: AwareDatetime
    item_id: str | None = None  # 신고했을 때의 첫 일정


class PlaceBefore(BaseModel, extra="forbid"):
    """장소 복원에 필요한 값만 남긴다. 검색 응답과 이동 경로는 저장하지 않는다."""
    location: str | None
    outdoor: bool
    weather_area: str | None
    coords: dict[Literal["latitude", "longitude"], float] | None
    place_coords: dict[Literal["latitude", "longitude"], float] | None
    duration_min: int | None = Field(default=None, exclude_if=lambda v: v is None)
    picked: dict[str, str] | None = Field(default=None, exclude_if=lambda v: v is None)  # 추천에서 고른 장소의 ID·영업시간

    @field_validator("place_coords", mode="before")
    @classmethod
    def validate_place_coords(cls, value):
        return checked_place_coords(value)


class Change(BaseModel, extra="forbid"):
    undo: bool = Field(default=False, exclude_if=lambda v: not v)
    batch: int | None = Field(default=None, exclude_if=lambda v: v is None)  # 한 번에 함께 옮긴 일정 수
    item_id: str
    before: AwareDatetime | None
    after: AwareDatetime | None
    before_name: str | None = Field(default=None, exclude_if=lambda v: v is None)
    after_name: str | None = Field(default=None, exclude_if=lambda v: v is None)
    before_place: PlaceBefore | None = Field(default=None, exclude_if=lambda v: v is None)


class ApprovedRide(BaseModel, extra="forbid"):
    """재진입 화면용 승인 결과. 명령·원문·후보 목록은 저장하지 않는다."""

    proposal_id: str
    alternative_id: str
    hotel_id: str
    flight_id: str
    airport_arrive: AwareDatetime
    depart: AwareDatetime
    arrive: AwareDatetime
    cost: int
    transfers: int
    meeting_ids: list[str] = []
    pickup: dict[str, AwareDatetime] = {}
    name: str | None = Field(default=None, exclude_if=lambda v: v is None)


def approved_ride(session) -> ApprovedRide | None:
    state = session["state"]
    hotels = [i for i in state.items if i.type == "hotel" and i.status != "cancelled"]
    if len(hotels) != 1:
        return None
    for p in reversed(state.proposals):
        if p.status != "approved":
            continue
        saved = session.get("saved_ride")
        if saved and (saved.proposal_id, saved.alternative_id, saved.hotel_id) == (
            p.proposal_id, p.alternative_id, hotels[0].id
        ) and any(i.id == saved.flight_id and i.type == "flight" and i.status != "cancelled" for i in state.items):
            return saved
        shown = next((s["shown"] for s in reversed(session.get("steps", []))
                      if s["shown"].get("proposal_id") == p.proposal_id), None)
        if not shown:
            continue
        ride = next((a for a in shown["alternatives"] if a["id"] == p.alternative_id
                     and a["pass"] and a.get("kind") != "flight"), None)
        times = (shown.get("impact") or {}).get("new_times", {})
        flights = [i for i in state.items if i.type == "flight" and i.status != "cancelled" and i.id in times]
        if ride and len(flights) == 1 and times.get("airport_exit"):
            return ApprovedRide(
                proposal_id=p.proposal_id, alternative_id=p.alternative_id, hotel_id=hotels[0].id,
                flight_id=flights[0].id, airport_arrive=times[flights[0].id], depart=times["airport_exit"],
                arrive=ride["arrive"], cost=ride["cost"], transfers=ride["transfers"],
                meeting_ids=ride.get("kept") or [], name=ride.get("name"),
                pickup={i.id: times[i.id] for i in state.items if i.type == "rental" and i.id in times
                        and getattr(i, "vendor_proposal_id", None) == p.proposal_id},
            )
    return None


class RequestRecord(BaseModel, extra="forbid"):
    item_id: str
    at: AwareDatetime


class BaggageQuestion(BaseModel, extra="forbid"):
    """예제 원문 대신 대기 질문이 가리키는 예약과 도착 변경만 저장한다."""

    event_id: str
    flight_id: str
    occurred_at: AwareDatetime
    change: ChangeKey

    @classmethod
    def reference(cls, state: TripState, event: Event):
        key = normalize(event, state).key
        flight = resolve_flight(state, event)
        if key and flight:
            return cls(event_id=event.event_id, flight_id=flight.id, occurred_at=event.occurred_at, change=key)
        return None


def _baggage_question(session):
    if session.get("clock", "demo") != "demo" or session.get("finish") or session.get("finished_at"):
        return None
    state = session["state"]
    asked = next((n for n in reversed(state.notified) if n.get("question") == "traveler.checked_bag"), None)
    if not asked:
        return session.get("saved_question")
    original = Event.model_validate(asked["event"])
    if superseded_question(original, asked, state):
        return "expired"
    if asked.get("answered") or state.traveler.get("checked_bag") is not None:
        return None
    return BaggageQuestion.reference(state, original) or "expired"


def _stamp(value: str) -> str:
    parse_aware(value)
    return value


Stamp = Annotated[str, AfterValidator(_stamp)]  # 글자 그대로 둔다: 다시 열어도 같은 글자로 비교하게


class SaidValue(BaseModel, extra="forbid"):
    value: Stamp
    at: Stamp


class BookingSource(BaseModel, extra="forbid"):
    """예약 값 하나를 누가 언제 말했는지. 메일은 해시 ID로만, 예약번호는 해시로만 가리킨다."""
    source: str | None = None
    observed_at: Stamp | None = None
    event_id: str | None = None
    ref: str | None = None
    old_refs: list[str] | None = None
    status: str | None = None
    status_by: str | None = None
    status_at: Stamp | None = None
    claimed: SaidValue | None = None
    also: list[str] | None = None


class BookingMemory(BaseModel, extra="forbid"):
    """일정 맞추기 기록(#209 4단계). 서버를 다시 켠 뒤 같은 메일을 또 읽어도 옛 값이나 거절한 내용을 다시 묻지 않게 한다.
    떠 있던 카드는 저장하지 않는다: 최근 메일을 다시 읽으면 다시 뜬다."""
    sources: dict[str, BookingSource] = {}
    declined: list[str] = []  # 거절한 카드의 열쇠(해시)
    told: list[str] = []  # 못 읽었다고 알린 메일(해시 ID)

    @classmethod
    def capture(cls, session) -> "BookingMemory | None":
        if session.get("finish") or session.get("finished_at"):
            return None
        items = {i.id for i in session["state"].items}
        sources = {}
        for item_id, row in session.get("provenance", {}).items():
            if item_id in items and row:
                kept = {k: v for k, v in row.items() if v is not None}
                if "ref" in kept:
                    kept["ref"] = booking_sync.ref_id(kept["ref"])
                if "old_refs" in kept:
                    kept["old_refs"] = [booking_sync.ref_id(ref) for ref in kept["old_refs"]]
                sources[item_id] = kept
        declined, told = (list(session.get(k, ()))[-100:] for k in ("booking_declined", "booking_told"))
        return cls(sources=sources, declined=declined, told=told) if sources or declined or told else None

    def restore(self, session) -> None:
        session["provenance"] = {k: v.model_dump(exclude_none=True) for k, v in self.sources.items()}
        session["booking_declined"] = dict.fromkeys(self.declined)
        session["booking_told"] = dict.fromkeys(self.told)


class Itinerary(BaseModel, extra="forbid"):
    trip_id: str
    tz: str
    items: list[dict]
    plan: list[str]
    legs: list[dict]
    scenario_time: AwareDatetime
    label: str
    start: date | None = Field(default=None, exclude_if=lambda v: v is None)  # 온보딩에서 고른 여행 시작일
    named: bool = Field(default=False, exclude_if=lambda v: not v)  # 사용자가 직접 붙인 이름
    hidden: bool = Field(default=False, exclude_if=lambda v: not v)  # 사용자가 삭제함: 행은 남기고 목록과 조회에서만 뺀다
    approved: bool = False  # 초기 버전은 승인 여부만 저장했다.
    ride: ApprovedRide | None = Field(default=None, exclude_if=lambda v: v is None)
    schedule_log: list[Change] = []
    slack_approval: UUID | None = Field(default=None, exclude_if=lambda v: v is None)
    slack_applied: list[Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]] = Field(
        default_factory=list, max_length=300, exclude_if=lambda v: not v)
    vendor_requests: list[RequestRecord] = []
    vendor_links: dict[str, Link] = Field(default_factory=dict, exclude_if=lambda v: not v)
    delay: Delay | None = None
    airport_taxi: Receipt | None = Field(default=None, exclude_if=lambda v: v is None)
    place_taxi: PlaceReceipt | None = Field(default=None, exclude_if=lambda v: v is None)
    taxi_arrival: TaxiArrival | None = Field(default=None, exclude_if=lambda v: v is None)
    baggage_question: BaggageQuestion | Literal["expired"] | None = Field(default=None, exclude_if=lambda v: v is None)
    settled: list[Proposal] | None = None
    bookings: BookingMemory | None = Field(default=None, exclude_if=lambda v: v is None)
    clock: Literal["live", "demo", "gmail"] | None = None

    @classmethod
    def capture(cls, session):
        state = session["state"]
        items = []
        for item in state.items:
            row = item.model_dump(mode="json", include=ITEM_FIELDS)
            if session.get("finish") or session.get("finished_at") or item.status == "cancelled":
                row.pop("weather_area", None)
            if is_kakao(item):
                for key in ("place_coords", "opens", "closes"):
                    row.pop(key, None)
                # 카카오가 준 값만 뺀다. 같은 말이 들어 있어도 사용자나 메일이 쓴 글자는 둔다
                if kakao_named(item):
                    row["name"] = saved_label(getattr(item, "place_category", None))
                if (live := getattr(item, "kakao", None)) and row.get("location") == live["location"]:
                    row["location"] = None
            for key in ("name", "location"):
                if isinstance(row.get(key), str):
                    row[key] = clean(row[key])
            items.append(row)
        # 여행 이름: "제주 여행 · 2027.01.15". 메일 제목·편명은 이름으로 쓰지 않는다(내 일정 제목과 같은 규칙)
        outbound = min(((t, i) for t, i in _times(items) if i.get("type") == "flight"), key=lambda x: x[0], default=None)
        code = outbound and (outbound[1].get("arrival_airport") or outbound[1].get("destination")
                             or outbound[1].get("location"))  # 가장 먼저 뜨는 편(가는 편)의 도착지
        name = f"{CITY[code]} 여행" if code in CITY else "내 여행"
        changes = []
        log = getattr(state, "schedule_log", [])
        for entry in log:
            own = next((i for i in state.items if i.id == entry.get("item_id")), None)
            live = _kakao_name(own)
            row = {k: clean(saved_label(getattr(own, "place_category", None)) if v == live else v)
                   if k in ("before_name", "after_name") and v else v
                   for k, v in entry.items() if k != "before_place"}
            # 마지막 변경만 복원 가능하다. 종료한 여행에는 이전 위치를 남기지 않는다.
            if (entry is log[-1] and entry.get("before_place")
                    and not (entry["before_place"].get("picked") or {}).get("place_id", "").startswith("KAKAO-")
                    and not session.get("finish") and not session.get("finished_at")):
                place = dict(entry["before_place"])
                for key in ("location", "weather_area"):
                    if place.get(key):
                        place[key] = clean(place[key])
                row["before_place"] = place
            changes.append(row)
        return cls(
            schedule_log=changes,
            slack_approval=session.get("slack_approval"),
            slack_applied=[] if session.get("finish") or session.get("finished_at") else session.get("slack_applied", []),
            vendor_links={} if session.get("finish") or session.get("finished_at") else session.get("vendor_links", {}),
            ride=approved_ride(session),
            vendor_requests=[{"item_id": r["item_id"], "at": r["at"]} for r in getattr(state, "vendor_requests", [])],
            delay=session.get("active_delay"),
            airport_taxi=session.get("airport_taxi"),
            place_taxi=session.get("place_taxi"),
            taxi_arrival=capture_arrival(session),
            baggage_question=_baggage_question(session),
            bookings=BookingMemory.capture(session),
            trip_id=state.trip_id,
            tz=state.tz,
            items=items,
            plan=state.plan,
            legs=[
                {k: leg[k] for k in ("from", "to", "travel_min") if k in leg}
                for leg in state.legs
            ],
            scenario_time=session.get("scenario_time") or session["created_at"],
            clock=session.get("clock", "demo"),
            # 완료된 판단의 근거 ID만 연결한다. 실행 대기 제안·원문·카드 명령은 저장하지 않는다.
            settled=None if session.get("legacy_rejection") and not state.proposals else [
                p for p in state.proposals if p.status != "pending_approval"
            ],
            # 사용자가 붙인 이름만 그대로 둔다. 자동 이름은 저장할 때마다 새 규칙으로 다시 만든다
            label=dated(session["label"] if session.get("named") and session.get("label") else name,
                        items, state.tz, session.get("trip_start")),
            start=session.get("trip_start"),
            named=bool(session.get("named")),
            hidden=bool(session.get("hidden")),
            approved=session.get("approved", False)
            or any(p.status == "approved" for p in state.proposals),
        )

    def restore(self, state: TripState):
        ZoneInfo(self.tz)
        for row in self.items:
            for field in ("at", "arrive", "depart", "pickup_at", "checkin_at", "checkin_until",
                          "vendor_requested_at", "reply_deadline"):
                if row.get(field) is not None:
                    if not isinstance(row[field], str):
                        raise ValueError("저장된 일정 시각 오류")
                    parse_aware(row[field])
        state.trip_id, state.tz = self.trip_id, self.tz
        state.proposals = [p.model_copy(deep=True) for p in self.settled or [] if p.status != "pending_approval"]
        state.items = [
            Item.model_validate({k: v for k, v in row.items() if k in ITEM_FIELDS})
            for row in self.items
        ]
        for item in state.items:
            if getattr(item, "place_coords", None) is not None:
                # 좌표가 깨져도 나머지 일정은 열 수 있게 한다.
                item.coords = item.place_coords = checked_place_coords(item.place_coords)
            if item.type == "flight" and (code := airport_code(getattr(item, "location", None))) and code != item.location:
                item.location = code  # "CJU 제주"처럼 글자로 저장한 예전 여행도 공항을 알아보게
                item.arrival_airport = getattr(item, "arrival_airport", None) or code
        if self.schedule_log:
            state.schedule_log = [change.model_dump(mode="json") for change in self.schedule_log]
        if self.vendor_requests:
            state.vendor_requests = [dict(r.model_dump(mode="json"), simulated=True, text="업체 변경 요청 (원문 미저장)")
                                     for r in self.vendor_requests]
        state.plan, state.legs = self.plan.copy(), [dict(leg) for leg in self.legs]
        if self.clock in ("gmail", "live") or not any(i.type == "flight" for i in state.items):
            state.alternatives = []


def with_told(saved: Itinerary, session) -> Itinerary | None:
    """저장된 일정에 '못 읽었다고 알린 메일'만 더한 사본. 저장된 기록은 지우지 않는다. 더할 것이 없으면 None."""
    now, old = BookingMemory.capture(session), saved.bookings or BookingMemory()
    if now is None or set(now.told) <= set(old.told):
        return None
    told = list(dict.fromkeys([*old.told, *now.told]))[-100:]
    return saved.model_copy(update={"bookings": old.model_copy(update={"told": told})})


def keep_told(itinerary: dict, saved: Itinerary | None) -> dict:
    """저장할 일정(JSON)에, 그새 다른 서버가 남긴 '알린 메일' 기록을 더한다. 나머지는 저장하려던 그대로 둔다."""
    theirs = saved.bookings.told if saved and saved.bookings and saved.trip_id == itinerary["trip_id"] else []
    mine = itinerary.get("bookings") or BookingMemory().model_dump(mode="json")
    if set(theirs) <= set(mine["told"]):
        return itinerary
    return {**itinerary, "bookings": {**mine, "told": list(dict.fromkeys([*theirs, *mine["told"]]))[-100:]}}
