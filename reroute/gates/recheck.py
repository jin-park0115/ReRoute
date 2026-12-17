"""승인 직전 재확인 (#20): 제안의 근거 원문·제안 ID·현재 상태를 다시 본다."""

from typing import Any
from zoneinfo import ZoneInfo

from reroute.pipeline.normalize import normalize
from reroute.tools.timeutil import parse_aware
from reroute.types import Event, Proposal, TripState


def source_record(proposal: Proposal, state: TripState) -> dict | None:
    """저장된 근거를 우선한다. 필드가 없던 과거 기록만 기존 ID 규칙으로 복구한다."""
    event_id = proposal.source_event_id
    if event_id is None and proposal.proposal_id.startswith("PRP-"):
        event_id = proposal.proposal_id.removeprefix("PRP-")
    return next((r for r in state.notified if r["event_id"] == event_id), None)


def pending_for_flight(event: Event, state: TripState) -> list[Proposal]:
    """정정과 무영향 판단 모두 원문과 동일한 여행·편명·현지 운항일만 비교한다."""
    pending = [p for p in state.proposals if p.status == "pending_approval"]
    if not pending:
        return []
    key = normalize(event, state).key
    if key is None:
        return []
    flight = (key.trip_id, key.flight, key.flight_date.isoformat())
    return [p for p in pending if (base := source_record(p, state)) and base.get("key")
            and _flight(base) == flight]


def pending_for_cancel(event: Event, state: TripState) -> list[Proposal]:
    """결항 소식과 같은 여행·편명의 예약에서 나온 대기 제안. 운항일이 적혀 있으면 그날 예약 것만.

    날짜는 출발일·도착일 어느 쪽으로 적혀도 등록 항공편의 현지 도착일(제안 근거의 flight_date)로 맞춘다.
    날짜가 없으면 그 편명의 제안은 모두 거둔다(결항일 수 있는 항공편에 기댄 제안을 남기지 않게)."""
    if event.trip_id != state.trip_id or not event.flight:
        return []
    days = None
    if stated := getattr(event, "flight_date", None):
        zone = ZoneInfo(state.tz)
        days = {str(stated)}
        for item in state.items:
            if item.type == "flight" and getattr(item, "flight", None) == event.flight and getattr(item, "arrive", None):
                ends = [parse_aware(t).astimezone(zone).date().isoformat()
                        for t in (getattr(item, "depart", None), item.arrive) if t]
                if str(stated) in ends:
                    days.add(ends[-1])
    return [p for p in state.proposals if p.status == "pending_approval"
            and (base := source_record(p, state)) and base.get("key")
            and base["key"]["trip_id"] == state.trip_id and base["key"]["flight"] == event.flight
            and (days is None or base["key"]["flight_date"] in days)]


def superseded_question(original: Event, question: dict, state: TripState) -> bool:
    """질문 이후에 같은 편·현지 운항일의 새 통지가 접수됐으면 과거 입력을 재실행하지 않는다."""
    key = normalize(original, state).key
    if not key:
        return True
    flight = (key.trip_id, key.flight, key.flight_date.isoformat())
    for record in reversed(state.notified):
        if record is question:
            return False
        if record.get("key") and _flight(record) == flight:
            return True
    return True


def recheck(proposal: Proposal, state: TripState) -> dict[str, Any]:
    """ok=승인해도 됨, changed=정정 등으로 근거가 바뀜(대기 제안은 철회 대상)."""
    base = source_record(proposal, state)
    if base is None or (proposal.source_event_id is not None and not base.get("key")):
        return {"ok": False, "changed": False, "reason": "제안 근거 원문 확인 불가"}
    if proposal.status != "pending_approval":
        return {"ok": False, "changed": False, "reason": f"제안 상태가 {proposal.status}"}
    if base.get("key"):
        later = [r for r in state.notified
                 if r.get("key") and _flight(r) == _flight(base) and r["revision"] > base["revision"]]
        if later:
            return {"ok": False, "changed": True, "reason": f"{later[-1]['event_id']}로 근거 변경(정정)"}
    return {"ok": True, "changed": False, "reason": "원문·제안·상태 확인"}


def _flight(record: dict) -> tuple:
    k = record["key"]
    return k["trip_id"], k["flight"], k["flight_date"]
