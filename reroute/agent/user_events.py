"""승인·거절·정정은 AI 없이 코드 규칙으로 처리한다 (#9). 같은 입력이면 같은 결과, llm_calls=0."""

from reroute.pipeline import state as st
from reroute.tools import calc, followup, policy
from reroute.types import Citation, Decision, Event, TripState


def handle(event: Event, state: TripState) -> Decision | None:
    """사용자 승인·거절 이벤트면 결정을, 아니면 None. 제안 상태는 state에서 바로 바꾼다."""
    ref = getattr(event, "proposal_ref", "first_proposal")
    if event.type == "user_approved":
        applied, reason = st.approve(state, ref)  # 승인 직전 recheck 포함, 중복·늦은 승인은 0건
        if not applied:
            return Decision(decision="hold", reason=reason)
        # shortcut: 업체 요청 대상은 여행의 렌터카 1건으로 둔다, 업체 요청이 여러 항목이면 제안에 대상 항목을 담아 고른다
        car = next((i.id for i in state.items if i.type == "rental"), None)
        if car:
            try:  # #15: 업체 회신 waiting, 마감 22:00. 반환되는 마감 이벤트 예약은 실행기 몫
                followup.register_followup(state, car, st.find_proposal(state, ref).proposal_id, event.occurred_at)
            except ValueError as e:
                reason += f", 업체 요청 등록 안 됨({e})"
        return Decision(decision="apply_approved", reason=reason)
    if event.type == "user_rejected":
        p = st.find_proposal(state, ref)
        if p is None or p.status != "pending_approval":
            return Decision(decision="hold", reason=f"거절할 대기 제안 없음 ({p.status if p else ref})")
        why, chosen = getattr(event, "reason", "custom"), getattr(event, "chosen_instead", None)
        try:  # #14: 거절 + 여행별 선호 기록. 입력이 틀리면 제안을 바꾸지 않고 보류
            policy.record_rejection(state, p.proposal_id, why, chosen, event.occurred_at)
        except ValueError as e:
            return Decision(decision="hold", reason=f"거절 기록 실패: {e}")
        return Decision(decision="record_rejection", reason=f"제안 {p.proposal_id} 거절({why}), 기존 일정 유지")
    if event.type in ("vendor_reply", "reply_timeout"):
        try:  # #15 업체 회신·마감 처리. 다른 여행·렌터카가 아닌 항목이면 예외 대신 보류
            return followup.handle_followup(state, event)
        except ValueError as e:
            return Decision(decision="hold", reason=str(e))
    return None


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
        impact=impact,  # 화면(#32)이 정정 전후 시각을 비교
    )
