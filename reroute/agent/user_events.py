"""승인·거절·정정은 AI 없이 코드 규칙으로 처리한다 (#9). 같은 입력이면 같은 결과, llm_calls=0."""

from reroute.pipeline import state as st
from reroute.tools import calc, followup, policy
from reroute.types import Citation, Decision, Event, TripState


def handle(event: Event, state: TripState) -> Decision | None:
    """사용자 승인·거절 이벤트면 결정을, 아니면 None. 제안 상태는 state에서 바로 바꾼다."""
    ref = getattr(event, "proposal_ref", "first_proposal")
    if event.type == "user_approved":
        applied, reason = st.approve(state, ref)  # 승인 직전 recheck 포함, 중복·늦은 승인은 0건
        if applied:
            # shortcut: 제안에 대상 항목 필드가 없어 여행의 첫 렌터카 요청으로 본다, 항목이 여럿이면 Proposal에 item 추가
            car = next((i for i in state.items if i.type == "rental"), None)
            if car is not None:
                followup.register_followup(state, car.id, ref_id(state, ref), event.occurred_at)
        return Decision(decision="apply_approved" if applied else "hold", reason=reason)
    if event.type in ("vendor_reply", "reply_timeout"):  # 회신 전에는 예약 변경을 확정하지 않는다(#15)
        try:
            return followup.handle_followup(state, event)
        except ValueError as e:  # 다른 여행·렌터카가 아닌 항목의 회신은 예외 대신 보류
            return Decision(decision="hold", reason=str(e))
    if event.type == "user_rejected":
        p = st.find_proposal(state, ref)
        if p is None or p.status != "pending_approval":
            return Decision(decision="hold", reason=f"거절할 대기 제안 없음 ({p.status if p else ref})")
        policy.record_rejection(state, ref, event.reason, getattr(event, "chosen_instead", None), event.occurred_at)
        return Decision(decision="record_rejection",
                        reason=f"제안 {p.proposal_id} 거절({event.reason}), 기존 일정 유지")
    return None


def ref_id(state: TripState, ref: str) -> str:
    return st.find_proposal(state, ref).proposal_id


def correction(event: Event, state: TripState) -> Decision | None:
    """같은 편의 새 변경으로 다시 계산해 위험 항목이 사라졌고 대기 제안이 있으면 정정·철회."""
    if event.type != "flight_arrival_changed":
        return None
    # shortcut: 대기 제안이 같은 편 기준인지는 보지 않음(여행당 항공편 1개), 항공편이 여럿이면 제안 근거 편명과 비교
    pending = [p for p in state.proposals if p.status == "pending_approval"]
    if not pending:
        return None
    impact = calc.propagate_delay(state, event)
    if impact.at_risk:
        return None
    for p in pending:
        st.withdraw(state, p.proposal_id)
    body = getattr(event, "body", None)
    return Decision(
        decision="correct",
        reason=f"정정: 다시 계산하니 위험 항목 없음, 앞선 안내를 정정하고 제안 {', '.join(p.proposal_id for p in pending)} 철회. "
               + " / ".join(impact.calc_steps),
        citations=[Citation(source_record_id=event.source_record_id, quote=body)] if body else [],
    )
