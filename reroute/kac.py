"""한국공항공사 실시간 국내선. 공개 운항정보만 다루며 조회에 개인정보를 보내지 않는다."""

import re
from datetime import datetime, timedelta
from urllib.parse import unquote
from zoneinfo import ZoneInfo

from pydantic import AwareDatetime, BaseModel

KST = ZoneInfo("Asia/Seoul")
URL = "https://apis.data.go.kr/B551178/flight-search/info"
MIN = timedelta(minutes=1)


class Flight(BaseModel, frozen=True):
    number: str
    origin: str
    destination: str
    depart: AwareDatetime
    arrive: AwareDatetime

    @property
    def key(self):
        return f"{self.depart:%Y%m%d}-{self.number}-{self.origin}-{self.destination}"

    @classmethod
    def booking(cls, b):
        if not b:
            return None
        f = cls(
            number=b["flight"],
            origin=b["departure_airport"],
            destination=b["location"],
            depart=b["depart"],
            arrive=b["arrive"],
        )
        f = f.model_copy(update={"depart": f.depart.astimezone(KST), "arrive": f.arrive.astimezone(KST)})
        airports = {
            "GMP",
            "CJU",
            "PUS",
            "TAE",
            "CJJ",
            "KWJ",
            "USN",
            "RSU",
            "KPO",
            "HIN",
            "KUV",
            "WJU",
            "YNY",
            "MWX",
        }
        if (
            f.origin in airports
            and f.destination in airports
            and f.origin != f.destination
            and re.fullmatch(r"[A-Z0-9]{2}\d{3,4}", f.number)
            and f.depart.date() == f.arrive.date()
            and f.depart < f.arrive
        ):
            return f


class Report(BaseModel):
    checked: AwareDatetime
    arrival: AwareDatetime | None = None
    status: str = "scheduled"
    departed: bool = False


class LookupFailure(Exception):
    def __init__(self, code="unknown"):
        self.code = str(code)


def parse(payload, flight, now):
    # 응답에 운항일이 없다. 다른 날, 다른 방향 또는 중복 결과는 비교하지 않는다.
    if now.astimezone(KST).date() != flight.depart.date():
        raise LookupFailure("day")
    data = payload["response"]
    code = str(data["header"]["resultCode"])
    if code != "00":
        raise LookupFailure(code)
    items = data["body"]["items"] or {}
    rows = items.get("item", [])
    if isinstance(rows, dict):
        rows = [rows]

    def match(io, airport, city, scheduled):
        matches = [
            row
            for row in rows
            if row.get("airFln") == flight.number
            and row.get("io") == io
            and row.get("airport") == airport
            and row.get("city") == city
            and row.get("std") == scheduled.strftime("%H%M")
        ]
        if len(matches) != 1:
            raise LookupFailure("identity")
        return matches[0]

    inbound = match("I", flight.destination, flight.origin, flight.arrive)
    outbound = match("O", flight.origin, flight.destination, flight.depart)

    def flags(row):
        return {str(row.get(k) or "").strip().lower() for k in ("rmkKor", "rmkEng")}

    arriving, leaving = flags(inbound), flags(outbound)
    cancelled = bool((arriving | leaving) & {"결항", "cancelled", "canceled", "cancel"})
    landed = bool(arriving & {"도착", "착륙", "arrived", "landed"})
    if cancelled:
        if landed or leaving & {"출발", "departed"}:
            raise LookupFailure("contradiction")
        return Report(checked=now, status="cancelled")
    arrival = None
    if raw := inbound.get("etd"):
        if not re.fullmatch(r"\d{4}", raw):
            raise LookupFailure("time")
        arrival = flight.arrive.replace(hour=int(raw[:2]), minute=int(raw[2:]))
        if arrival < flight.arrive - 12 * 60 * MIN:
            arrival += timedelta(days=1)
        if arrival <= flight.depart or abs(arrival - flight.arrive) > 12 * 60 * MIN:
            raise LookupFailure("time")
    if landed:
        status = "arrived"
    elif (arrival and arrival > flight.arrive) or (arriving | leaving) & {"지연", "delayed", "delay"}:
        status = "delayed"
    elif leaving & {"출발", "departed"}:
        status = "departed"
    else:
        status = "scheduled"
    return Report(checked=now, status=status, arrival=arrival, departed=bool(leaving & {"출발", "departed"}))


def lookup(key, flight, now):
    try:
        # URL에 키가 들어가므로 httpx의 요청 로그에도 노출하지 않는다.
        import json
        from urllib.parse import urlencode
        from urllib.request import HTTPRedirectHandler, build_opener

        class NoRedirect(HTTPRedirectHandler):
            def redirect_request(self, *args):
                return None

        params = urlencode({"serviceKey": unquote(key), "schFln": flight.number, "type": "json"})
        with build_opener(NoRedirect).open(URL + "?" + params, timeout=5) as response:
            return parse(json.loads(response.read(256 * 1024)), flight, now)
    except (OSError, KeyError, TypeError, ValueError, AttributeError):
        raise LookupFailure() from None


class Watch(BaseModel):
    flight: Flight
    report: Report | None = None
    attempted: AwareDatetime | None = None
    due: AwareDatetime | None = None
    notice: str | None = None
    notice_at: AwareDatetime | None = None
    urgent: bool = False
    failures: int = 0
    conflict_checks: int = 0

    def compare(self, notice):
        r = self.report
        if not r or self.failures:
            return "unavailable" if self.failures else "pending"
        if notice == "cancelled":
            return "verified" if r.status == "cancelled" else "conflict"
        if not notice:
            return "api_only"
        if r.status == "cancelled":
            return "conflict"
        if not r.arrival:
            return "unconfirmed"
        return "verified" if r.arrival == datetime.fromisoformat(notice) else "conflict"

    def next_check(self, now):
        f, r = self.flight, self.report
        day = f.depart.replace(hour=0, minute=0, second=0, microsecond=0)
        if now < day:
            return day
        if now >= day + timedelta(days=1):
            return None
        if self.failures and self.failures <= 2:
            return now + (1 if self.failures == 1 else 3) * MIN
        if (
            r
            and r.status in ("cancelled", "arrived")
            and not self.failures
            and (self.compare(self.notice) != "conflict" or self.conflict_checks >= 2)
        ):
            return None
        if (
            self.notice
            and self.compare(self.notice) in ("conflict", "unconfirmed")
            and self.conflict_checks < 2
        ):
            return now + 3 * MIN
        # 자정, 출발 -180/-60/-30/-10/0, 도착 -30/0. 늦게 시작해도 과거 슬롯을 재생하지 않는다.
        slots = [f.depart - n * MIN for n in (180, 60, 30, 10, 0)] + [f.arrive - 30 * MIN, f.arrive]
        delayed = self.notice or (r and r.status == "delayed")
        if r and r.departed:
            slots = slots[-2:]
        # 이른 변경 안내는 즉시 검증하되 집중 추적은 출발 3시간 전부터 한다.
        if delayed and now >= f.depart - 180 * MIN and (not (r and r.departed) or now >= f.arrive - 30 * MIN):
            slots.append(now + (5 if self.urgent else 10) * MIN)
        if now >= f.arrive and not delayed and now < f.arrive + 60 * MIN:
            slots.append(now + 10 * MIN)
        return min((t for t in slots if now + 3 * MIN <= t < day + timedelta(days=1)), default=None)
