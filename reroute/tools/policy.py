"""여행별 선호 기록. 로그는 TripState에만 보관하고 전역 상태를 두지 않는다."""

from copy import deepcopy
from datetime import datetime
from typing import Any, Literal, get_args

from reroute.tools.timeutil import as_utc
from reroute.types import TripState

Reason = Literal["cost_over", "transfer_inconvenient", "time_mismatch", "custom"]


def get_user_policy(state: TripState) -> dict[str, Any]:
    """기존 traveler 필드를 유지하고 읽기 도구에는 복사본만 노출한다."""
    return deepcopy({**state.traveler, "preferences_log": state.preferences_log})


def preferred_choice(log: list[dict]) -> str | None:
    """같은 사유가 반복된 경우 가장 최근에 직접 선택한 대안을 우선한다."""
    return next((entry["chosen"] for entry in reversed(log)
                 if entry.get("count", 0) >= 2 and entry.get("chosen")), None)


def record_rejection(
    state: TripState, proposal_id: str, reason: Reason, chosen: str | None, at: datetime,
) -> dict | None:
    """대기 중 제안을 거절한다. 같은 제안의 재전송은 추가 기록 없이 종료한다."""
    proposal = next((p for p in state.proposals if p.proposal_id == proposal_id), None)
    if proposal is None:
        raise ValueError("이 여행에 없는 제안")
    if proposal.status == "rejected":
        return None
    if proposal.status != "pending_approval":
        raise ValueError("승인 대기 중인 제안만 거절할 수 있습니다")
    if reason not in get_args(Reason):
        raise ValueError("알 수 없는 거절 사유")
    if chosen is not None and (
        chosen == proposal.alternative_id or not any(a["id"] == chosen for a in state.alternatives)
    ):
        raise ValueError("거절한 제안과 다른 유효한 대안이 필요합니다")

    entry = {
        "proposal_id": proposal_id, "reason": reason, "chosen": chosen,
        "count": 1 + sum(row["reason"] == reason for row in state.preferences_log),
        "at": as_utc(at).isoformat(),
    }
    proposal.status = "rejected"
    state.preferences_log.append(entry)
    return {"preferences_log_added": entry.copy()}


def clear_memory(trip_id: str, *, state: TripState) -> int:
    """선호만 지운다. 이미 거절한 제안은 다시 승인 대기로 바꾸지 않는다."""
    if trip_id != state.trip_id:
        raise ValueError("다른 여행의 기억은 지울 수 없습니다")
    count = len(state.preferences_log)
    state.preferences_log.clear()
    return count
