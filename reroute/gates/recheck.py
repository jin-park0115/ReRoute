"""승인 직전 재확인 (#20): 제안의 근거 원문·제안 ID·현재 상태를 다시 본다."""

from typing import Any
from zoneinfo import ZoneInfo

from reroute.pipeline.normalize import normalize
from reroute.tools.flight_match import resolve_flight
from reroute.types import Event, Proposal, TripState


def source_record(proposal: Proposal, state: TripState) -> dict | None:
    """저장된 근거를 우선한다. 필드가 없던 과거 기록만 기존 ID 규칙으로 복구한다."""
    event_id = proposal.source_event_id
    if event_id is None and proposal.proposal_id.startswith("PRP-"):
        event_id = proposal.proposal_id.removeprefix("PRP-")
    return next((r for r in state.notified if r["event_id"] == event_id), None)


def pending_for_flight(event: Event, state: TripState) -> list[Proposal]:
    """정정·결항·무영향 판단 모두 원문과 동일한 여행·편명·현지 운항일만 비교한다."""
    pending = [p for p in state.proposals if p.status == "pending_approval"]
    if not pending:
        return []
    if event.type == "flight_cancelled":
        # 결항은 시각 변경 키가 없다. 확인된 원문으로 예약이 하나로 정해진 경우만 철회한다.
        if (event.source not in ("email", "kac") or not event.sender_verified or not event.before
                or not resolve_flight(state, event)):
            return []
        flight = (event.trip_id, event.flight, event.before.astimezone(ZoneInfo(state.tz)).date().isoformat())
    else:
        key = normalize(event, state).key
        if key is None:
            return []
        flight = (key.trip_id, key.flight, key.flight_date.isoformat())
    return [p for p in pending if (base := source_record(p, state)) and base.get("key")
            and _flight(base) == flight]


def expire_cancelled_questions(event: Event, state: TripState) -> None:
    """결항은 변경 키가 없으므로 확인된 같은 예약의 질문만 별도로 만료한다."""
    if event.source not in ("email", "kac") or not event.sender_verified or not event.before:
        return
    flight = resolve_flight(state, event)
    if not flight:
        return
    for row in state.notified:
        if row.get("question") and row.get("event") and not row.get("answered"):
            original = Event.model_validate(row["event"])
            if event.occurred_at >= original.occurred_at and resolve_flight(state, original) is flight:
                row["expired"] = True


def superseded_question(original: Event, question: dict, state: TripState) -> bool:
    """질문 이후에 같은 편·현지 운항일의 새 통지가 접수됐으면 과거 입력을 재실행하지 않는다."""
    key = normalize(original, state).key
    if not key or question.get("expired"):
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
