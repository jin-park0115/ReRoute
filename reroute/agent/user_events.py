"""승인·거절·정정은 AI 없이 코드 규칙으로 처리한다 (#9). 같은 입력이면 같은 결과, llm_calls=0."""

from zoneinfo import ZoneInfo

from reroute.agent import tools_read
from reroute.agent.drafts import build_drafts
from reroute.gates.citations import filter_drafts
from reroute.gates.recheck import pending_for_flight, recheck, source_record
from reroute.pipeline import state as st
from reroute.tools import calc, followup, policy
from reroute.tools.alternatives import find_alternatives
from reroute.tools.flight_booking import booking_card
from reroute.tools.flight_match import resolve_flight
from reroute.tools.timeutil import as_utc
from reroute.types import (
    Alternative,
    Citation,
    Decision,
    Event,
    Impact,
    Item,
    Proposal,
    TripState,
)


def handle(event: Event, state: TripState) -> Decision | None:
    """사용자 승인·거절 이벤트면 결정을, 아니면 None. 제안 상태는 state에서 바로 바꾼다."""
    ref = getattr(event, "proposal_ref", "first_proposal")
    if event.type in ("user_approved", "user_rejected"):
        proposal = st.find_proposal(state, ref)
        if proposal and proposal.alternative_id.startswith("ALT-FLIGHT-"):
            return _flight_choice(state, event, proposal)
    if event.type == "user_approved":
        # 일부 차량만 대기 상태로 바뀌지 않도록 승인 전에 모든 요청 대상을 검사한다.
        targets = []
        if proposal and proposal.status == "pending_approval":
            try:
                targets = followup.request_targets(state, proposal, event.occurred_at)
            except ValueError as exc:
                return Decision(decision="hold", reason=str(exc))
        applied, reason = st.approve(state, ref)
        if not applied:
            return Decision(decision="hold", reason=reason)
        if targets is None:
            return Decision(decision="apply_approved", reason=f"{reason}, 업체 요청 등록 안 됨(회신 마감이 지난 요청)")
        for item_id in targets:
            followup.register_followup(state, item_id, proposal.proposal_id, event.occurred_at)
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
        return _ride_after_rejection(state, p, chosen, Decision(
            decision="record_rejection", reason=f"제안 {p.proposal_id} 거절({why}), 기존 일정 유지"))
    if event.type in ("vendor_reply", "reply_timeout"):
        item = next((i for i in state.items if i.id == getattr(event, "item", None)), None)
        if item and item.type == "flight":
            return _airline_reply(state, event, item)
        try:  # #15 업체 회신·마감 처리. 다른 여행·렌터카가 아닌 항목이면 예외 대신 보류
            return followup.handle_followup(state, event)
        except ValueError as e:
            return Decision(decision="hold", reason=str(e))
    return None


def _ride_after_rejection(state: TripState, proposal: Proposal, chosen: str | None, done: Decision) -> Decision:
    """거절하면서 고른 이동편의 도착 시각과 초안을 이어서 보여 준다. 근거 원문이 없거나 조건을 넘으면 기록만 남긴다."""
    base = source_record(proposal, state)
    body = tools_read.sources().get(base["source_record_id"]) if base else None
    if not chosen or not body or not base.get("key"):
        return done
    key = base["key"]
    notice = Event(event_id=base["event_id"], source=base["source"], source_record_id=base["source_record_id"],
                   trip_id=state.trip_id, type="flight_arrival_changed", flight=key["flight"], before=key["before"],
                   after=key["after"], occurred_at=base["occurred_at"], tz=state.tz, body=body)
    impact = calc.propagate_delay(state, notice)
    options = find_alternatives(state, impact, {}, event=notice)
    choice = next((a for a in options if a.id == chosen and a.passed), None)
    if choice is None:
        return done
    name = next((a.get("name") for a in state.alternatives if a["id"] == chosen), None) or chosen
    sources = {notice.source_record_id: body}
    drafts, _ = filter_drafts(build_drafts(notice, state, impact, choice, sources), sources)
    arrive = choice.arrive.astimezone(ZoneInfo(state.tz))
    return done.model_copy(update={
        "reason": f"{done.reason} · {name} 선택({choice.cost:,}원, {arrive:%H:%M} 숙소 도착 예상)",
        "alternatives": options, "impact": impact, "at_risk": impact.at_risk, "drafts": drafts,
        "citations": drafts[0].citations if drafts else [],
    })


def _flight_terms(state: TripState, choice: Alternative, revised: Impact, notice: Event) -> dict:
    """문구가 바뀌어도 실제 조건과 인수 예정 시각이 같으면 제안을 유지한다."""
    card = booking_card(state, notice, choice)
    pickups = {k: v.isoformat() for k, v in revised.new_times.items() if k.startswith("pickup_done.")}
    return {
        **choice.model_dump(mode="json", exclude={"reason"}),
        **pickups,
        "booking": {k: card[k] for k in ("passengers", "checked_bag", "seat_preference")} if card else None,
        "pickup_done": revised.new_times["pickup_done"].isoformat() if "pickup_done" in revised.new_times else None,
        "must_keep": sorted(state.traveler.get("must_keep", [])),
    }


def remember_flight(state: TripState, event: Event, choice: Alternative) -> bool:
    """승인 전에는 예약을 건드리지 않고 원래 알림에 검증용 후보를 보관한다."""
    base = next((n for n in state.notified if n["event_id"] == event.event_id), None)
    if base is None:
        return False
    revised = calc.propagate_delay(state, event.model_copy(update={"after": choice.airport_arrive}))
    terms = _flight_terms(state, choice, revised, event)
    if not terms["booking"]:
        return False
    base["flight_offer"] = {
        "event": event.model_dump(mode="json", include=set(Event.model_fields) | {"body"}),
        "choice": terms,
    }
    return True


def _flight_choice(state: TripState, event: Event, proposal: Proposal) -> Decision:
    """사용자가 본 조건과 승인 시점의 항공편을 비교한다."""
    if event.trip_id != state.trip_id or event.source != "user" or proposal.status != "pending_approval":
        return Decision(decision="hold", reason="사용자 또는 대기 중인 제안 확인 필요")
    ref = proposal.proposal_id
    check = recheck(proposal, state)
    if not check["ok"]:
        if check["changed"]:
            st.withdraw(state, ref)
        return Decision(decision="hold", reason=check["reason"])
    saved = (source_record(proposal, state) or {}).get("flight_offer")
    if not saved:
        return Decision(decision="hold", reason="항공편 제안 근거 없음")
    notice = Event.model_validate(saved["event"])
    if as_utc(event.occurred_at) < as_utc(notice.occurred_at):
        return Decision(decision="hold", reason="제안 이전에 도착한 응답")
    impact = calc.propagate_delay(state, notice)
    if event.type == "user_rejected":
        ground = find_alternatives(state, impact, state.traveler)
        selected = getattr(event, "chosen_instead", None)
        choice = next((a for a in ground if a.passed and a.id == selected), None)
        if selected is not None and choice is None:
            return Decision(decision="hold", reason="선택한 지상 이동 수단을 이용할 수 없음")
        why = getattr(event, "reason", "custom")
        try:
            policy.record_rejection(state, ref, why, selected, event.occurred_at)
        except ValueError as exc:
            return Decision(decision="hold", reason=str(exc))
        sources = {notice.source_record_id: notice.body}
        drafts, _ = filter_drafts(build_drafts(notice, state, impact, choice, sources), sources)
        return Decision(decision="record_rejection", reason=f"항공편 변경 거절({why}) · 기존 편 유지"
                        + (f" · {choice.reason}" if choice else ""), alternatives=ground,
                        at_risk=impact.at_risk, impact=impact, drafts=drafts,
                        citations=drafts[0].citations if drafts else [])

    # 공지 시각이 아니라 실제 승인 시각부터 출발까지 남은 시간으로 다시 검사한다.
    now = notice.model_copy(update={"occurred_at": event.occurred_at})
    options = find_alternatives(state, impact, state.traveler, event=now)
    chosen = next((a for a in options if a.id == proposal.alternative_id and a.passed), None)
    revised = calc.propagate_delay(state, notice.model_copy(update={"after": chosen.airport_arrive})) if chosen else None
    flight = resolve_flight(state, notice)
    if flight is None or not chosen or _flight_terms(state, chosen, revised, notice) != saved["choice"]:
        st.withdraw(state, ref)
        return Decision(decision="hold", reason="항공편 조건이 바뀌어 제안 철회 · 다시 비교 필요")
    if getattr(flight, "vendor_status", "not_requested") not in ("not_requested", "confirmed", "declined", "timeout"):
        return Decision(decision="hold", reason="이미 항공사 확인 대기 중")
    applied, reason = st.approve(state, ref)
    if not applied:
        return Decision(decision="hold", reason=reason)
    flight.flight = chosen.flight
    flight.depart = chosen.depart.isoformat()
    flight.arrive = chosen.airport_arrive.isoformat()
    flight.revision += 1
    # 앱 일정과 실제 발권은 별개다. 항공사 회신은 해당 편 출발 전까지만 받는다.
    if getattr(flight, "vendor_status", None) in ("confirmed", "declined", "timeout"):
        # 이전 편의 회신은 이전 요청에만 해당한다.
        flight.vendor_status = "not_requested"
    st.move(flight, "vendor_status", "waiting")
    flight.vendor_proposal_id = ref
    flight.vendor_requested_at = event.occurred_at.isoformat()
    flight.reply_deadline = flight.depart
    return Decision(decision="apply_approved", impact=revised, at_risk=revised.at_risk,
                    reason=f"앱 일정에만 반영 · 항공권 직접 변경 필요 · {chosen.reason}")


def _airline_reply(state: TripState, event: Event, flight: Item) -> Decision:
    """해당 제안·편명과 일치하는 예제 회신만 처리하며 실제 발권은 하지 않는다."""
    if event.trip_id != state.trip_id:
        return Decision(decision="hold", reason="다른 여행의 항공사 회신")
    if getattr(flight, "vendor_status", None) != "waiting":
        return Decision(decision="silent_duplicate", reason="확인 대기 중인 항공편 없음")
    proposal = st.find_proposal(state, flight.vendor_proposal_id)
    if (not proposal or proposal.status != "approved" or proposal.alternative_id != f"ALT-FLIGHT-{flight.flight}"
            or getattr(event, "proposal_id", None) != proposal.proposal_id
            or as_utc(event.occurred_at) < as_utc(flight.vendor_requested_at)):
        return Decision(decision="hold", reason="항공사 회신 대상 또는 시각 확인 필요")
    due = as_utc(event.occurred_at) >= as_utc(flight.reply_deadline)
    if event.type == "reply_timeout":
        if not due or event.source != "vendor_reply":
            return Decision(decision="hold", reason="아직 회신 마감 전이거나 출처 확인 필요")
        st.move(flight, "vendor_status", "timeout")
        return Decision(decision="intervene", reason="출발 전 항공사 회신 없음 · 실제 예약 확인 필요",
                        at_risk=[flight.id])
    text = (getattr(event, "body", None) or "").strip()
    if (due or event.source not in ("email", "vendor_reply") or not event.sender_verified
            or event.flight not in (None, flight.flight)):
        return Decision(decision="hold", reason="항공사 발신자·편명·회신 시각 확인 필요")
    # shortcut: 예제 회신 두 문장만 지원한다. 실제 메일은 #113처럼 내용을 추출한 뒤 코드로 검증한다.
    replies = {f"{flight.flight}편으로 변경되었습니다": "confirmed",
               f"{flight.flight}편으로 변경이 불가합니다": "declined"}
    outcome = replies.get(text.removesuffix("."))
    if not outcome:
        return Decision(decision="hold", reason="편명과 항공권 변경 결과 확인 필요")
    st.move(flight, "vendor_status", outcome)
    ok = outcome == "confirmed"
    return Decision(decision="resume_resolved" if ok else "intervene",
                    reason=f"{flight.flight} 항공사 변경 확인" if ok else "항공사 변경 거절 · 실제 예약 재확인 필요",
                    at_risk=[] if ok else [flight.id],
                    citations=[Citation(source_record_id=event.source_record_id, quote=text)])


def correction(event: Event, state: TripState) -> Decision | None:
    """같은 편의 새 변경으로 다시 계산해 위험 항목이 사라졌고 대기 제안이 있으면 정정·철회."""
    if event.type != "flight_arrival_changed":
        return None
    pending = pending_for_flight(event, state)
    if not pending:
        return None
    impact = calc.propagate_delay(state, event)
    if impact.at_risk or impact.transfer_time_unknown:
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
