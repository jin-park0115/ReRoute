"""결과물 초안 3종(+숙소 안내)과 근거 인용 (#7). 순수 함수, LLM 호출 없음.

인용 형식 (#19가 대조): Citation{source_record_id, quote}
- quote는 sources[source_record_id] 본문의 부분 문자열 그대로(가공 없음).
- 초안마다 인용 1개 이상. 인용할 원문이 없으면 그 초안은 만들지 않는다.
시각·금액은 event/state/impact/alternative 값에서만 가져오고 문장은 템플릿으로 만든다.
"""

import re
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from reroute.types import Alternative, Citation, Draft, Event, Impact, TripState

_RESERVATION = re.compile(r"예약\s*[A-Z]+-\d+")


def build_drafts(event: Event, state: TripState, impact: Impact,
                 alternative: Alternative | None, sources: dict[str, str]) -> list[Draft]:
    tz = ZoneInfo(event.tz or state.tz)
    base = event.after.astimezone(tz).date() if event.after else None
    if any(f"confirmed_pickup.{key}" in impact.new_times for key in impact.at_risk):
        # 추가 지연으로 도착일이 바뀌면 '오늘'과 '내일'의 기준이 모호하다.
        base = event.occurred_at.astimezone(tz).date()
    # 도착 당일에 받은 소식만 '오늘·내일'로 쓴다. 여행 며칠 전에 받은 소식은 언제 읽어도 맞게 날짜로 쓴다
    same_day = base == event.occurred_at.astimezone(tz).date()
    event_cite = _event_citation(event, sources, tz)
    if event_cite is None:  # 변경을 알린 원문을 인용할 수 없으면 어떤 초안도 근거가 없다
        return []

    def hm(dt: datetime) -> str:
        local = dt.astimezone(tz)
        date = f"{local:%m/%d} "
        day = ({0: "오늘 ", 1: "내일 "}.get((local.date() - base).days, date) if same_day else date) if base else ""
        return f"{day}{local:%H:%M}"

    if alternative and alternative.kind == "flight":
        a = alternative
        if not (a.flight and a.depart and a.airport_arrive):
            return []
        route = f"{a.flight} {hm(a.depart)} 출발 → {hm(a.airport_arrive)} 공항 도착"
        price = f"예상 항공편 변경 비용 {a.cost:,}원 · 도착 후 이동비 별도"
        names = {i.id: i.display_name for i in state.items}
        required = set(state.traveler.get("must_keep", []))
        lines = [f"[변경 일정안] {event.flight} 대신 {route}", price,
                 f"공항에서 택시로 직행 시 {hm(a.arrive)} 숙소 도착 예상"]
        for label, ids in (("유지 가능", a.kept), ("위험", a.at_risk),
                           ("필수 일정 확인 필요", [k for k in a.unconfirmed or [] if k in required]),
                           ("확인 필요", [k for k in a.unconfirmed or [] if k not in required])):
            if ids:
                lines.append(label + " · " + ", ".join(names[k] for k in ids))
        lines.append("항공권은 직접 변경해야 하며 항공사 확인 전입니다.")
        request = (f"안녕하세요. {event.flight} 도착이 {hm(event.after)}으로 지연되어 문의드립니다.\n"
                   f"{route} 편으로 변경할 수 있을까요?\n{price}\n좌석과 실제 변경 요금을 확인 부탁드립니다.")
        return [
            Draft(kind="flight_change_request", text=request, needs_vendor_confirmation=True, citations=[event_cite]),
            Draft(kind="schedule_diff", text="\n".join(lines), citations=[event_cite]),
        ]

    cars = [i for i in state.items if i.type == "rental" and i.id in impact.at_risk]
    apts = sorted((i for i in state.items if i.type == "appointment" and i.id in impact.at_risk), key=lambda i: _dt(i.at))
    hotel = next((i for i in state.items if i.type == "hotel"), None)
    after = hm(event.after)
    alt_name = _alt_name(state, alternative)
    def pickup_text(car):
        candidate = impact.new_times.get(car.id)
        if candidate:
            return hm(candidate)
        next_day = "내일" if same_day or not base else f"{base + timedelta(days=1):%m/%d}"
        return f"{next_day} 영업 시작({car.opens}) 이후"

    def needs_time(car):
        return f"confirmed_pickup.{car.id}" in impact.new_times and car.id not in impact.new_times

    # 1) 변경 일정표
    source_label = "공항 운항정보" if event.source == "kac" else "항공사 안내"
    lines = [f"- 항공 {event.flight} 도착: {hm(event.before) + ' → ' if event.before else ''}{after} ({source_label})"]
    for flight in state.items:
        if flight.type == "flight" and flight.id in impact.at_risk:
            ready = impact.new_times.get(f"transfer_ready.{flight.id}")
            if ready:
                lines.append(f"- {flight.flight} 환승 준비 {hm(ready)} · 출발 {hm(_dt(flight.depart))} 이후라 대체편 확인 필요")
    for car in cars:
        if needs_time(car):
            lines.append(f"- 렌터카 {car.name} 픽업: {hm(_dt(car.pickup_at))} 이후 가능한 시각을 업체에 확인해야 합니다.")
            continue
        lines.append(f"- 렌터카 {car.name} 픽업: {hm(_dt(car.pickup_at))} → {pickup_text(car)} 요청 예정 (업체 확인 전)")
    if alternative:
        lines.append(f"- 숙소 이동: {'렌터카 → ' if cars else ''}{alt_name}, {hm(alternative.arrive)} 도착 예상"
                     f" (약 {alternative.cost:,}원)")
    for apt in apts:
        lines.append(f"- {apt.name} {hm(_dt(apt.at))}: 늦을 가능성 높음")
    drafts = [Draft(kind="schedule_diff", text="[변경 일정표]\n" + "\n".join(lines), citations=[event_cite])]

    # 2) 렌터카 픽업 변경 요청 — 업체 회신 전이므로 확정 표현 없이 요청만
    multiple = sum(i.type == "rental" for i in state.items) > 1
    for car in cars:
        if needs_time(car):
            continue
        # 여러 예약 중 번호를 알 수 없는 건에 다른 업체의 원문을 붙이지 않는다.
        ref_id = getattr(car, "reservation_id", "") if multiple else None
        reservation = _reservation_citation(sources, ref_id)
        ref = reservation.quote if reservation else "예약(번호는 원문에서 확인되지 않음, 보내기 전에 확인 필요)"
        text = (f"[{car.name} 픽업 변경 요청]\n안녕하세요. {ref} 건으로 연락드립니다.\n"
                f"항공편 {event.flight} 도착이 {after}으로 늦어져 {hm(_dt(car.pickup_at))} 픽업이 어렵습니다"
                f"(영업 마감 {car.closes}).\n픽업을 {pickup_text(car)}로 바꿀 수 있는지 확인 부탁드립니다.")
        drafts.append(Draft(kind="vendor_request", item_id=car.id, text=text, needs_vendor_confirmation=True,
                            citations=[event_cite] + ([reservation] if reservation else [])))

    # 3) 약속 지각 안내
    for apt in apts:  # 늦는 약속이 여럿이면 상대가 다를 수 있어 약속마다 이름을 넣어 따로 쓴다
        several = len(apts) > 1
        text = (f"미안해, 비행기 도착이 {after}으로 늦어져서 {hm(_dt(apt.at))} {apt.name if several else '약속'}에 늦을 것 같아. "
                + (f"{alt_name}로 가면 숙소에 {hm(alternative.arrive)}쯤 도착해. 약속 시간을 다시 맞출 수 있을까?"
                   if alternative and hotel else "공항에서 나오면 바로 다시 연락할게."))
        drafts.append(Draft(kind="late_notice", item_id=apt.id if several else None, text=text, citations=[event_cite]))

    # 4) 숙소 안내 — 도착 예상이 체크인 마감을 넘길 때만
    if hotel and alternative and alternative.arrive > _dt(hotel.checkin_until):
        text = (f"[{hotel.name} 늦은 체크인 문의]\n항공편 지연으로 {hm(alternative.arrive)}쯤 도착할 것 같습니다. "
                f"체크인 마감({hm(_dt(hotel.checkin_until))}) 이후에도 체크인이 가능한지 확인 부탁드립니다.")
        drafts.append(Draft(kind="hotel_notice", text=text, needs_vendor_confirmation=True,
                            citations=[event_cite]))
    return drafts


def _dt(value: object) -> datetime:
    return value if isinstance(value, datetime) else datetime.fromisoformat(str(value))


def _event_citation(event: Event, sources: dict[str, str], tz: ZoneInfo) -> Citation | None:
    """이벤트 원문에서 '전 시각 … 후 시각' 구간을 그대로 잘라 인용. 못 찾으면 None."""
    body = sources.get(event.source_record_id)
    if not body or not event.after:
        return None
    end_text = f"{event.after.astimezone(tz):%H:%M}"
    end = body.find(end_text)
    if end < 0:
        return None
    start = body.find(f"{event.before.astimezone(tz):%H:%M}") if event.before else -1
    start = start if 0 <= start < end else end
    return Citation(source_record_id=event.source_record_id, quote=body[start:end + len(end_text)])


def _reservation_citation(sources: dict[str, str], ref_id: str | None = None) -> Citation | None:
    # shortcut: 메일 한 통에 예약번호가 여러 개면 첫 번호만 읽는다. 업체·지점·날짜는 filter_drafts에서 검증한다.
    for record_id, body in sources.items():
        m = _RESERVATION.search(body)
        if m and (ref_id is None or m.group(0).removeprefix("예약").strip() == ref_id):
            return Citation(source_record_id=record_id, quote=m.group(0))
    return None


def _alt_name(state: TripState, alternative: Alternative | None) -> str:
    if alternative is None:
        return ""
    return next((a.get("name", alternative.id) for a in state.alternatives if a.get("id") == alternative.id),
                alternative.id)

