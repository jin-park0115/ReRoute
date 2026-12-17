"""제주 2박 3일 공개 연동 테스트 메일에서 예약 일정을 만든다."""

import re
from datetime import datetime, timedelta

from reroute.pipeline import gmail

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

    def receive(self, mail, tz):
        lines = mail.text.strip().splitlines()
        if not (mail.verified and mail.subject.startswith(SUBJECT) and lines and lines[0] == MARKER):
            return
        match = REF.search(mail.text)
        if not match:
            return
        ref = match[1]
        if "예약이 확정되었습니다." not in lines:
            if ref in (*REFS["rental"], *REFS["restaurant"]) and mail.subject.endswith("안내"):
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
        for kind in ("rental", "hotel", "restaurant"):
            ref = REFS[kind][0]
            row = self.reservations.get(ref)
            if not row or not first <= datetime.fromisoformat(row["at"]) < last:
                return None
            if row["end"] and datetime.fromisoformat(row["end"]) > last:
                return None
            items.append({**row, "notices": self.notices.get(ref, [])})
        return {"outbound": outbound, "inbound": inbound, "items": items}
