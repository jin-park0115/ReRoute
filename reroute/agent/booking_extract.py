"""예약 메일 → 예약 카드 (#113). 읽기는 AI, 값 검사·시각 해석·분류는 코드.

AI는 메일에 적힌 글자를 그대로 옮기고 그 값이 있는 원문 한 줄을 인용한다. 코드가 인용을 원문과 대조(#19)해
틀린 값은 비우고, 날짜·시각을 해석하고(parse는 코드만), 여행 기간으로 확실/확인 필요/제외를 나눈다.

python -m reroute.agent.booking_extract --mode cached --out frontend/public/records/bookings.json
"""

import argparse
import json
import re
import sys
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo

from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import BaseModel, Field

from reroute.gates.citations import verify_citations
from reroute.pipeline.gmail import Mail, read_folder, to_event
from reroute.pipeline.gmail import _date as mail_date
from reroute.tools import clock
from reroute.tools.loader import load_trip_state
from reroute.tools.timeutil import local_time
from reroute.types import TripState

PROMPT_VERSION = "booking-v1"
Kind = Literal["flight", "rental", "hotel", "ticket", "event", "other"]


class Value(BaseModel):
    value: str = Field(description="메일에 적힌 글자 그대로. 계산·변환·번역하지 않는다")
    quote: str = Field(description="value가 들어 있는 원문 한 줄 그대로")


class Reading(BaseModel):
    """예약 메일 한 통에서 읽은 값. 메일에 없는 값은 비운다(null)."""
    kind: Kind = Field(description="flight 항공권, rental 렌터카, hotel 숙소, ticket 입장권, event 공연·전시·식당 등 시각이 정해진 예약, other")
    title: Value | None = Field(None, description="예약 이름(업체·장소·편명)")
    date: Value | None = Field(None, description="이용 날짜(예: 5월 24일). 항공편은 도착 날짜")
    time: Value | None = Field(None, description="이용 시작 시각 HH:MM. 항공편은 도착, 렌터카는 픽업, 입장권은 관람 시각")
    deadline: Value | None = Field(None, description="마감 시각 HH:MM(영업 종료, 체크인 마감 등)")
    reservation_id: Value | None = Field(None, description="예약번호·예매번호")
    location: Value | None = Field(None, description="장소·지점·주소·도착 공항")
    flight: Value | None = Field(None, description="편명(항공권만)")


SYSTEM = (
    "너는 예약 확인 메일에서 값을 옮겨 적는다. 값은 메일 글자 그대로 적고 시각을 계산하거나 형식을 바꾸지 않는다. "
    "각 값의 quote에는 그 값이 들어 있는 원문 한 줄을 그대로 적는다. 메일에 없는 값은 비운다. "
    "광고·서명·안내 문구는 무시한다."
)


class Card(BaseModel):
    id: str  # 메일 ID(해시)
    kind: Kind
    title: str
    summary: str  # 화면 한 줄(코드가 만든 문장)
    status: Literal["sure", "check", "excluded"]
    reason: str | None = None
    at: str | None = None  # 이용 시각(ISO, 여행 tz)
    deadline: str | None = None
    values: dict[str, Value]  # 인용이 원문과 맞은 값만
    dropped: list[str] = []  # 인용이 원문에 없어 비운 값
    revisions: int = 1  # 같은 예약번호 메일 수(최신 기준)


def booking_mails(mails: list[Mail], state: TripState) -> list[Mail]:
    """#112 어댑터가 '예약 메일'로 남긴 것만."""
    return [m for m in mails if to_event(m, state)[1].startswith("예약 메일")]


def _shown(mail: Mail) -> str:
    """AI가 보는 글 그대로. 인용 대조도 이 글로 한다(제목 줄 인용 포함)."""
    return f"제목: {mail.subject}\n\n{mail.text}"


def read_mail(mail: Mail, structured) -> Reading:
    messages = [SystemMessage(SYSTEM), HumanMessage(_shown(mail))]
    return Reading.model_validate(structured.invoke(messages))


def _checked(reading: Reading, mail: Mail) -> tuple[dict[str, Value], list[str]]:
    """인용이 원문에 있고 값이 인용 안에 있을 때만 남긴다(지어낸 값·바꾼 값 차단)."""
    kept, dropped = {}, []
    source = {mail.record_id: _shown(mail)}
    for name in ("title", "date", "time", "deadline", "reservation_id", "location", "flight"):
        v = getattr(reading, name)
        if v is None:
            continue
        found = verify_citations({"citations": [{"source_record_id": mail.record_id, "quote": v.quote}]}, source)["ok"]
        if found and v.value.strip() and v.value.strip() in v.quote:
            kept[name] = v
        else:
            dropped.append(name)
    return kept, dropped


def _period(state: TripState) -> tuple[date, date]:
    days = []
    for item in state.items:
        for value in item.model_dump().values():
            if isinstance(value, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}T.*[+-]\d{2}:\d{2}", value):
                days.append(datetime.fromisoformat(value).date())
    return min(days), max(days)


def hhmm(text: str | None) -> str | None:
    """읽어낸 시각 글("2027년 1월 17일 17:40", "오후 5시 40분" 등)에서 HH:MM만 뽑는다."""
    m = re.search(r"\b(\d{1,2}):(\d{2})\b", clock.hhmm(text)) if text else None
    return f"{int(m[1]):02d}:{m[2]}" if m else None


def times(day: date | None, start: str | None, end: str | None, tz: str) -> tuple[datetime | None, datetime | None]:
    """예약일과 HH:MM 둘 → (시각, 마감). 마감이 새벽이면("15:00~01:00") 그날 밤이 지난 다음 날이다."""
    at = local_time(day, start, tz) if day and start else None
    late = bool(end and end < "06:00" and (not start or end <= start))
    return at, local_time(day + timedelta(days=late), end, tz) if day and end else None


def classify(mail: Mail, reading: Reading, state: TripState, period: tuple[date, date] | None = None) -> Card:
    """period: 사용자가 정한 여행 기간(첫날, 마지막 날). 없으면 state 일정의 날짜 범위."""
    values, dropped = _checked(reading, mail)
    received = mail.received_at.astimezone(ZoneInfo(state.tz))
    day = mail_date(values["date"].value, received) if "date" in values else None
    start, end = (hhmm(values[k].value) if k in values else None for k in ("time", "deadline"))
    at, deadline = times(day, start, end, state.tz)

    first, last = period or _period(state)
    if day is None:
        status, reason = "check", "날짜를 못 읽었어요"
    elif not first <= day <= last:
        status, reason = "excluded", "여행 기간 밖이에요"
    elif not (at or deadline):
        status, reason = "check", "시각을 못 읽었어요"
    else:
        status, reason = "sure", None

    title = values["title"].value if "title" in values else values["flight"].value if "flight" in values else "이름 없는 예약"
    parts = [values["flight"].value] if "flight" in values and values["flight"].value not in title else []
    if day:
        parts.append(f"{day.month}/{day.day}" + (f" {start}" if start else ""))
    if end:
        parts.append(f"마감 {end}")
    if reading.kind == "flight" and "location" in values:
        parts.append(f"{values['location'].value} 도착")
    return Card(id=mail.record_id, kind=reading.kind, title=title, summary=" · ".join(parts) or "읽은 값 없음",
                status=status, reason=reason, at=at.isoformat() if at else None,
                deadline=deadline.isoformat() if deadline else None, values=values, dropped=dropped)


def latest_only(cards: list[Card], mails: dict[str, Mail]) -> list[Card]:
    """같은 예약번호는 가장 늦게 받은 메일 기준(#16 revision과 같은 원칙)."""
    by_ref: dict[str, list[Card]] = {}
    for card in cards:
        ref = card.values.get("reservation_id")
        by_ref.setdefault(ref.value if ref else card.id, []).append(card)
    out = []
    for group in by_ref.values():
        newest = max(group, key=lambda c: mails[c.id].received_at)
        out.append(newest.model_copy(update={"revisions": len(group)}))
    order = {"sure": 0, "check": 1, "excluded": 2}
    return sorted(out, key=lambda c: (order[c.status], c.at or c.deadline or "9"))


def structured(model):
    return model.with_structured_output(Reading, method="function_calling")


def cards_for(targets: list[Mail], readings: dict[str, Reading], state: TripState,
              period: tuple[date, date] | None = None) -> list[Card]:
    """읽은 메일만 카드로. 같은 예약번호는 최신 한 장."""
    read = [m for m in targets if m.record_id in readings]
    cards = [classify(m, readings[m.record_id], state, period) for m in read]
    return latest_only(cards, {m.record_id: m for m in read})


def flight_period(cards: list[Card]) -> tuple[date, date] | None:
    """사용자가 기간을 정하지 않았을 때만: 받은 항공권의 도착 시각으로 여행 기간을 짐작한다."""
    flights = sorted((c for c in cards if c.kind == "flight" and c.at and "location" in c.values), key=lambda c: c.at)
    if not flights:
        return None
    # 항공권을 2주 넘게 벌어진 곳에서 여행별로 나누고, 예약 카드가 가장 많이 들어가는 여행을 고른다
    trips: list[list[Card]] = []
    for c in flights:
        if not trips or datetime.fromisoformat(c.at) - datetime.fromisoformat(trips[-1][-1].at) > timedelta(days=14):
            trips.append([])
        trips[-1].append(c)

    def inside(group):
        first, last = (datetime.fromisoformat(group[i].at).date() for i in (0, -1))
        return sum(first <= datetime.fromisoformat(c.at or c.deadline).date() <= last for c in cards if c.at or c.deadline)

    best = max(trips, key=inside)
    return datetime.fromisoformat(best[0].at).date(), datetime.fromisoformat(best[-1].at).date()


def extract(mails: list[Mail], state: TripState, model) -> list[Card]:
    reader = structured(model)
    targets = booking_mails(mails, state)
    return cards_for(targets, {m.record_id: read_mail(m, reader) for m in targets}, state)


def main(argv: list[str] | None = None) -> int:
    from dotenv import load_dotenv

    from reroute.agent import agent
    from reroute.tools.loader import ROOT

    p = argparse.ArgumentParser(description="예약 메일 → 예약 카드")
    p.add_argument("--mode", choices=["cached", "replay"], default="cached", help="cached: 녹화만(비용 0)")
    p.add_argument("--out", type=Path, help="카드 JSON을 쓸 곳(화면 기록용)")
    args = p.parse_args(argv)
    load_dotenv(ROOT / ".env")
    state = load_trip_state()
    cards = extract(read_folder(), state, agent.make_model(args.mode))
    data = {"prompt_version": PROMPT_VERSION, "trip_id": state.trip_id, "tz": state.tz,
            "cards": [c.model_dump(mode="json") for c in cards]}
    if args.out:
        args.out.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    for c in cards:
        print(f"{c.status}\t{c.title}\t{c.summary}\t{c.reason or ''}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
