"""여행별 선호 기록. 로그는 TripState에만 보관하고 전역 상태를 두지 않는다."""

from copy import deepcopy
from datetime import datetime
from typing import Any, Literal, get_args

from reroute.pipeline.state import find_proposal, reject
from reroute.tools.timeutil import as_utc
from reroute.types import Proposal, TripState

Reason = Literal["cost_over", "transfer_inconvenient", "time_mismatch", "custom"]


def get_user_policy(state: TripState) -> dict[str, Any]:
    """기존 traveler 필드를 유지하고 읽기 도구에는 복사본만 노출한다."""
    return deepcopy({**state.traveler, "preferences_log": state.preferences_log})


def preferred_choice(log: list[dict]) -> str | None:
    """같은 사유가 반복된 경우 가장 최근에 직접 선택한 대안을 우선한다."""
    return next((entry["chosen"] for entry in reversed(log)
                 if entry.get("count", 0) >= 2 and entry.get("chosen")), None)


def _validate_rejection(
    state: TripState, proposal: Proposal, reason: Reason, chosen: str | None, at: datetime | None,
) -> str:
    """거절을 적용하기 전에 입력을 검사하고 이벤트 시각을 UTC로 정규화한다."""
    if reason not in get_args(Reason):
        raise ValueError("알 수 없는 거절 사유")
    if chosen is not None and (
        chosen == proposal.alternative_id or not any(a["id"] == chosen for a in state.alternatives)
    ):
        raise ValueError("거절한 제안과 다른 유효한 대안이 필요합니다")

    if at is None:
        raise ValueError("거절 이벤트 시각이 필요합니다")
    return as_utc(at).isoformat()


def log_rejection(
    state: TripState, proposal_id: str, reason: Reason, chosen: str | None = None, at: datetime | None = None,
) -> dict | None:
    """이미 거절 처리된 제안의 선호를 여행별로 한 번만 기록한다."""
    proposal = find_proposal(state, proposal_id)
    if proposal is None or proposal.status != "rejected":
        raise ValueError("이 여행에서 거절된 제안만 기록할 수 있습니다")
    proposal_id = proposal.proposal_id
    if proposal_id in getattr(state, "cleared_preference_ids", []):
        return None
    if any(row.get("proposal_id") == proposal_id for row in state.preferences_log):
        return None

    entry = {
        "proposal_id": proposal_id, "reason": reason, "chosen": chosen,
        "count": 1 + sum(row["reason"] == reason for row in state.preferences_log),
        "at": _validate_rejection(state, proposal, reason, chosen, at),
    }
    state.preferences_log.append(entry)
    return {"preferences_log_added": entry.copy()}


def record_rejection(
    state: TripState, proposal_id: str, reason: Reason, chosen: str | None, at: datetime,
) -> dict | None:
    """기존 호출자는 대기 중인 제안의 거절과 선호 기록을 함께 요청할 수 있다."""
    proposal = find_proposal(state, proposal_id)
    if proposal is not None and proposal.status == "pending_approval":
        _validate_rejection(state, proposal, reason, chosen, at)
        reject(state, proposal_id)
    return log_rejection(state, proposal_id, reason, chosen, at)


def clear_memory(trip_id: str, *, state: TripState) -> int:
    """선호만 지운다. 이미 거절한 제안은 다시 승인 대기로 바꾸지 않는다."""
    if trip_id != state.trip_id:
        raise ValueError("다른 여행의 기억은 지울 수 없습니다")
    count = len(state.preferences_log)
    # 재전송으로 지운 선호가 복원되지 않도록 이미 처리한 제안 ID만 남긴다.
    if count:
        state.cleared_preference_ids = [
            *getattr(state, "cleared_preference_ids", []),
            *(row["proposal_id"] for row in state.preferences_log if "proposal_id" in row),
        ]
    state.preferences_log.clear()
    return count
