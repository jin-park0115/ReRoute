"""시연 전용 수신 어댑터와 가상 발송. 외부 발송 기능이나 실제 연락처를 두지 않는다."""

import re
import threading
from datetime import datetime

from langsmith import tracing_context

from reroute.agent import agent, tools_read, user_events
from reroute.agent.cache import CacheMiss
from reroute.agent.drafts import build_drafts
from reroute.gates.citations import filter_drafts, rental_context
from reroute.gates.recurrence import notice_impact, remember
from reroute.pipeline.state import find_proposal
from reroute.tools import alternatives
from reroute.types import Decision, Event, Proposal, TripState

# 공개 API와 같은 잠금으로 에이전트의 프로세스 전역 원문 저장소를 격리한다.
agent_lock = threading.Lock()
ROUTES = {"vendor_request": ("rental", "email"), "late_notice": ("appointment", "sms"),
          "hotel_notice": ("hotel", "email")}


def analyze(event: Event, state: TripState) -> Decision:
    """녹화 조회에는 시각 구간만 전달한다. 메일 본문은 별도 원문 검증에만 사용한다."""
    if event.source == "kac":
        return user_events.correction(event, state) or _unrecorded(event, state)
    times = re.search(r"\d{1,2}:\d{2}\s*(?:에서|to)\s*\d{1,2}:\d{2}", event.body)
    if not times:
        return Decision(decision="hold", reason="도착 변경 시각 원문 확인 필요")
    notice = event.model_copy(update={"sender": "항공사", "body": times.group()})
    with agent_lock, tracing_context(enabled=False):
        public = tools_read._RECORDS
        tools_read._RECORDS = {}
        try:
            return agent.run(notice, state, mode="cached")
        except CacheMiss:
            # 실제 수신한 새 공지는 녹화에 없다. 같은 계산 도구와 초안 검증을 적용한다.
            return _unrecorded(notice, state)
        finally:
            tools_read._RECORDS = public


def _unrecorded(event: Event, state: TripState) -> Decision:
    impact = notice_impact(state, event)
    options = alternatives.find_alternatives(state, impact, state.traveler, event=event)
    best = next((a for a in options if a.passed), None)
    sources = {event.source_record_id: event.body}
    drafts, checks = filter_drafts(build_drafts(event, state, impact, best, sources), sources,
                                   context=rental_context(state, impact), event_source_id=event.source_record_id)
    if not impact.at_risk or not best or not drafts or not all(c["ok"] for c in checks):
        return Decision(decision="hold", reason="위험 일정과 대안 또는 초안 근거 확인 필요")
    proposal = Proposal(proposal_id=f"PRP-{event.event_id}", alternative_id=best.id, source_event_id=event.event_id,
                        rental_item_ids=[d.item_id for d in drafts if d.kind == "vendor_request" and d.item_id])
    decision = Decision(decision="intervene", reason=" · ".join(impact.calc_steps), impact=impact,
                        alternatives=options, at_risk=impact.at_risk, drafts=drafts, proposal=proposal)
    return remember(state, event, decision)


def dry_run(state: TripState, proposal_id: str, decision: Decision, sources: dict[str, str],
            approved_at: datetime) -> list[dict]:
    """승인된 제안 한 건의 전체 기록을 검증 후 반환한다. 수신자는 여행의 항목 ID로만 표시한다."""
    proposal = find_proposal(state, proposal_id)
    if not proposal or proposal.status != "approved" or not decision.proposal or (
        decision.proposal.proposal_id != proposal_id or not decision.impact
    ):
        raise ValueError("승인된 제안과 초안을 확인해 주세요.")
    record = next(n for n in state.notified if n["event_id"] == proposal_id.removeprefix("PRP-"))
    drafts, checks = filter_drafts(decision.drafts, sources, context=rental_context(state, decision.impact),
                                   event_source_id=record["source_record_id"])
    if not drafts or not all(c["ok"] for c in checks):
        raise ValueError("초안의 원문 인용을 다시 확인해 주세요.")
    rows = []
    for draft in drafts:
        if draft.kind == "schedule_diff":
            continue
        if draft.kind not in ROUTES or any(row["kind"] == draft.kind for row in rows):
            raise ValueError("지원하지 않거나 중복된 초안입니다.")
        kind, channel = ROUTES[draft.kind]
        targets = [i for i in state.items if i.type == kind and i.status != "cancelled"]
        if len(targets) != 1:
            raise ValueError("여행에 등록된 수신 대상 확인 필요")
        target = targets[0]
        if kind == "rental" and getattr(target, "vendor_proposal_id", None) != proposal_id:
            raise ValueError("렌터카 요청이 마감됐거나 이미 처리됐습니다.")
        rows.append({"proposal_id": proposal_id, "kind": draft.kind, "channel": channel,
                     "item": target.id, "recipient": target.name, "at": approved_at.isoformat(),
                     "result": "dry_run"})
    return rows
