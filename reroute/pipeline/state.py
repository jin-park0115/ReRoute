"""제안·항목·업체 회신의 상태 전환 (#20). 표에 없는 전환은 예외로 막는다."""

from pydantic import BaseModel

from reroute.gates.recheck import recheck
from reroute.types import Proposal, TripState

PROPOSAL = {"pending_approval": {"approved", "rejected", "expired", "withdrawn"}}
ITEM = {"booked": {"at_risk"}, "at_risk": {"rescheduled", "cancelled", "unresolved"}}
VENDOR = {"not_requested": {"waiting"}, "waiting": {"confirmed", "declined", "timeout"}}


class InvalidTransition(ValueError):
    pass


def move(obj: BaseModel, field: str, to: str) -> None:
    """obj.field를 to로 바꾼다. 제안은 status, 항목은 status·vendor_status."""
    table = VENDOR if field == "vendor_status" else PROPOSAL if isinstance(obj, Proposal) else ITEM
    now = getattr(obj, field, "not_requested")
    if to not in table.get(now, set()):
        raise InvalidTransition(f"{getattr(obj, 'id', getattr(obj, 'proposal_id', '?'))}.{field}: {now} → {to}")
    setattr(obj, field, to)


def find_proposal(state: TripState, ref: str) -> Proposal | None:
    """사용자 이벤트의 proposal_ref. "first_proposal"은 이 여행의 첫 제안."""
    if ref == "first_proposal":
        return state.proposals[0] if state.proposals else None
    return next((p for p in state.proposals if p.proposal_id == ref), None)


def approve(state: TripState, ref: str) -> tuple[bool, str]:
    """승인 직전 재확인 후 적용. (적용했는지, 이유). 같은 제안은 한 번만 적용한다."""
    p = find_proposal(state, ref)
    if p is None:
        return False, "승인할 제안 없음"
    if p.status == "approved":
        return False, "이미 적용된 승인"
    if p.status != "pending_approval":
        return False, f"{p.status} 제안에 늦게 온 승인"
    check = recheck(p, state)
    if check["changed"]:
        move(p, "status", "withdrawn")
        return False, check["reason"]
    if not check["ok"]:
        return False, check["reason"]  # 원문 확인 불가 → 보류
    move(p, "status", "approved")
    return True, "승인 적용"


def reject(state: TripState, ref: str) -> Proposal:
    return _set(state, ref, "rejected")


def withdraw(state: TripState, ref: str) -> Proposal:
    return _set(state, ref, "withdrawn")


def _set(state: TripState, ref: str, to: str) -> Proposal:
    p = find_proposal(state, ref)
    if p is None:
        raise InvalidTransition(f"제안 없음: {ref}")
    move(p, "status", to)
    return p
