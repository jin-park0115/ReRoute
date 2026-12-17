"""제주 2박 3일 공개 연동 테스트 메일에서 예약 일정을 만든다."""

import re
from datetime import datetime, timedelta

from reroute.pipeline import gmail
from reroute.types import Event, TripState

SUBJECT = "[ReRoute 테스트] "
MARKER = "[ReRoute 연동 테스트]"
REFS = {
    "flight": ("TEST-FLY-901", "TEST-FLY-902"),
    "rental": ("TEST-CAR-015",),
    "hotel": ("TEST-STAY-015",),
    "restaurant": ("TEST-DINE-016",),
}
REF = re.compile(r"^(?:렌터카 |식당 )?예약번호: (TEST-[A-Z]+-\d{3})$", re.MULTILINE)


def _time(fields, label, mail, tz):
    text = fields.get(label, "")
    match = re.fullmatch(r"(\d{4}년 \d{1,2}월 \d{1,2}일) (\d{2}:\d{2})", text)
    if match is None:
        raise ValueError(label)
    return gmail.local_time(gmail._date(match[1], mail.received_at), match[2], tz)


class TestTrip:
    def __init__(self):
        self.reservations = {}
        self.notices = {}
        self.changes: dict[str, dict[str, Event]] = {}

    def _arrival(self, ref, flight):
        scheduled = datetime.fromisoformat(flight["arrive"])
        depart = datetime.fromisoformat(flight["depart"])
        current = scheduled
        latest = None
        for event in sorted(self.changes.get(ref, {}).values(), key=lambda event: event.occurred_at):
            if event.flight == flight["flight"] and event.before in (scheduled, current) and event.after > depart:
                current = event.after
                latest = event
        return current, latest

    def outbound_change(self):
        ref = REFS["flight"][0]
        if flight := self.reservations.get(ref):
            arrival, latest = self._arrival(ref, flight)
            if arrival != datetime.fromisoformat(flight["arrive"]):
                return latest
        return None

    def _flight_change(self, ref, mail, tz):
        state = TripState(trip_id="gmail-test-trip", tz=tz, traveler={}, items=[])
        event, _ = gmail.to_event(mail, state)
        if (
            not event
            or event.type != "flight_arrival_changed"
            or not re.search(r"도착|arrival", event.body, re.IGNORECASE)
            or not gmail._date(event.body, mail.received_at)
            or abs(event.after - event.before) >= timedelta(days=1)
        ):
            return
        changes = self.changes.setdefault(ref, {})
        changes.setdefault(mail.record_id, event)
        if len(changes) > 32:
            del changes[min(changes, key=lambda key: changes[key].occurred_at)]

    def receive(self, mail, tz):
        lines = mail.text.strip().splitlines()
        if not (mail.verified and mail.subject.startswith(SUBJECT) and lines and lines[0] == MARKER):
            return
        match = REF.search(mail.text)
        if not match:
            return
        ref = match[1]
        if "예약이 확정되었습니다." not in lines:
            if ref in REFS["flight"]:
                try:
                    self._flight_change(ref, mail, tz)
                except (ValueError, OverflowError):
                    return
            elif ref in (*REFS["rental"], *REFS["restaurant"]) and mail.subject.endswith("안내"):
                self.notices[ref] = [
                    line
                    for line in lines[2:]
                    if line.endswith(("주세요.", "소요됩니다.")) and len(line) < 160
                ]
            return
        fields = dict(line.split(": ", 1) for line in lines if ": " in line)
        try:
            if ref in REFS["flight"]:
                if flight := gmail.flight_booking(mail, tz):
                    self.reservations[ref] = flight
                return
            specs = {
                REFS["rental"][0]: ("rental", "지점", "인수", "반납"),
                REFS["hotel"][0]: ("hotel", "숙소", "체크인", "체크아웃"),
                REFS["restaurant"][0]: ("restaurant", "매장", "방문", None),
            }
            kind, name_field, start, end = specs[ref]
            at = _time(fields, start, mail, tz)
            until = _time(fields, end, mail, tz) if end else None
            name = fields[name_field]
            if not 0 < len(name) <= 80 or (until and until <= at):
                return
            details = {
                "restaurant": [fields.get("예약 경로", "").split(" (")[0], fields.get("인원", "")],
                "hotel": [
                    fields.get("객실", ""),
                    "체크인 마감 " + fields["입실 수속 마감"] if "입실 수속 마감" in fields else "",
                ],
                "rental": [fields.get("차량", "")],
            }
            detail = " · ".join(part for part in details[kind] if 0 < len(part) <= 80)
            self.reservations[ref] = {
                "kind": kind,
                "name": name,
                "detail": detail,
                "at": at.isoformat(),
                "end": until.isoformat() if until else None,
            }
            if kind == "hotel" and re.fullmatch(
                r"(?:[01]\d|2[0-3]):[0-5]\d", fields.get("입실 수속 마감", "")
            ):
                self.reservations[ref]["deadline"] = gmail.local_time(at.date(), fields["입실 수속 마감"], tz)
        except (KeyError, ValueError, OverflowError):
            return

    def snapshot(self):
        outbound, inbound = (self.reservations.get(ref) for ref in REFS["flight"])
        if not outbound or not inbound:
            return None
        first = datetime.fromisoformat(outbound["arrive"])
        last = datetime.fromisoformat(inbound["depart"])
        if (
            (outbound["departure_airport"], outbound["location"]) != ("GMP", "CJU")
            or (inbound["departure_airport"], inbound["location"]) != ("CJU", "GMP")
            or last.date() - first.date() != timedelta(days=2)
        ):
            return None
        items = []
        outbound_arrival, _ = self._arrival(REFS["flight"][0], outbound)
        inbound_arrival, _ = self._arrival(REFS["flight"][1], inbound)
        for kind in ("rental", "hotel", "restaurant"):
            ref = REFS[kind][0]
            row = self.reservations.get(ref)
            if not row or not first <= datetime.fromisoformat(row["at"]) < last:
                return None
            if row["end"] and datetime.fromisoformat(row["end"]) > last:
                return None
            notices = self.notices.get(ref, [])
            item = {key: value for key, value in row.items() if key != "deadline"}
            item["notices"] = notices
            if outbound_arrival > first:
                item["impact"] = reservation_impact(row, notices, outbound_arrival)
            items.append(item)
        return {
            "outbound": outbound,
            "inbound": inbound,
            "items": items,
            "outbound_arrival": outbound_arrival.isoformat() if outbound_arrival != first else None,
            "inbound_arrival": inbound_arrival.isoformat()
            if inbound_arrival != datetime.fromisoformat(inbound["arrive"])
            else None,
        }


def reservation_impact(row, notices, arrival):
    at = datetime.fromisoformat(row["at"])
    kind = row["kind"]
    if kind == "rental":
        match = re.search(r"셔틀 이동은 약 (\d{1,2})분", " ".join(notices))
        earliest = arrival + timedelta(minutes=int(match[1])) if match else arrival
        if earliest >= at:
            return {
                "status": "conflict",
                "reason": (
                    f"변경 도착 {arrival:%H:%M} · 메일의 셔틀 {match[1]}분만 더해도 {earliest:%H:%M}이에요."
                    if match
                    else f"변경 도착이 {arrival:%H:%M}이라 예약한 인수 시각에 맞추기 어려워요."
                ),
                "proposal": "수하물 수령과 셔틀 대기 시간을 더해 렌터카 업체에 늦은 인수 가능 여부를 문의해 보세요.",
            }
    if kind == "restaurant" and arrival >= at:
        return {
            "status": "conflict",
            "reason": "제주 도착 예정 시각이 식당 예약 시각보다 늦거나 같아요.",
            "proposal": "캐치테이블에서 변경 가능한 시간이나 취소 조건을 확인해 보세요.",
        }
    if kind == "hotel":
        deadline = row.get("deadline")
        if deadline and arrival >= deadline:
            return {
                "status": "conflict",
                "reason": f"제주 도착 예정이 숙소 입실 마감 {deadline:%H:%M} 이후이거나 같은 시각이에요.",
                "proposal": "숙소에 늦은 체크인이나 셀프 체크인이 가능한지 문의해 보세요.",
            }
        if arrival.date() >= at.date():
            return {
                "status": "review",
                "reason": (
                    f"입실 마감은 {deadline:%H:%M}이에요. 차량 인수와 숙소까지 이동 시간을 다시 확인해 주세요."
                    if deadline
                    else "차량 인수와 숙소까지 이동 시간을 확인해 주세요."
                ),
            }
    return None
