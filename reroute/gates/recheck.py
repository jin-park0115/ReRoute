"""승인 직전 재확인 (#20): 제안의 근거 원문·제안 ID·현재 상태를 다시 본다."""

from typing import Any

from reroute.types import Proposal, TripState


def recheck(proposal: Proposal, state: TripState) -> dict[str, Any]:
    """ok=승인해도 됨, changed=정정 등으로 근거가 바뀜(대기 제안은 철회 대상)."""
    # ponytail: 근거 이벤트는 에이전트의 제안 ID 규칙(PRP-{event_id})으로 찾는다. Proposal에 근거 필드가 생기면 그걸로.
    base_id = proposal.proposal_id.removeprefix("PRP-")
    base = next((r for r in state.notified if r["event_id"] == base_id), None)
    if base is None:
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
