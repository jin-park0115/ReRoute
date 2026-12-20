"""Gmail 소식 한 건을 같은 에이전트로 판단한다(녹화 없으면 같은 계산 도구·초안 검증). 외부 발송은 없다."""

import re
import threading

from reroute.agent import agent, user_events
from reroute.agent.cache import CacheMiss
from reroute.agent.drafts import build_drafts
from reroute.gates.citations import filter_drafts, rental_context
from reroute.gates.recurrence import notice_impact, remember
from reroute.tools import alternatives
from reroute.types import Decision, Event, Proposal, TripState

# 공개 API와 같은 잠금으로 에이전트의 프로세스 전역 원문 저장소를 격리한다.
agent_lock = threading.Lock()


def decide(event: Event, state: TripState, mode: str) -> Decision:
    """같은 에이전트에 메일 소식을 맡긴다. 잠금과 원문 저장소는 부르는 쪽(여행 세션)이 관리한다.
    모델에는 시각 구간만 보낸다(예약번호·연락처 제외). 녹화에 없는 새 공지는 같은 계산 도구와 초안 검증으로."""
    if event.source == "kac":
        return user_events.correction(event, state) or _unrecorded(event, state)
    times = re.search(r"\d{1,2}:\d{2}\s*(?:에서|to)\s*\d{1,2}:\d{2}", event.body)
    if not times:
        return Decision(decision="hold", reason="도착 변경 시각 원문 확인 필요")
    notice = event.model_copy(update={"sender": "항공사", "body": times.group()})
    try:
        return agent.run(notice, state, mode=mode)
    except CacheMiss:
        return _unrecorded(notice, state)


def _unrecorded(event: Event, state: TripState) -> Decision:
    impact = notice_impact(state, event)
    options = alternatives.find_alternatives(state, impact, state.traveler, event=event)
    best = next((a for a in options if a.passed), None)
    sources = {event.source_record_id: event.body}
    drafts, checks = filter_drafts(build_drafts(event, state, impact, best, sources), sources,
                                   context=rental_context(state, impact), event_source_id=event.source_record_id)
    # 근거가 모자라 보류해도 계산한 영향은 남긴다(제안·초안은 막음): 화면이 "예정대로"라고 하지 않게
    held = Decision(decision="hold", reason="위험 일정과 대안 또는 초안 근거 확인 필요", impact=impact, at_risk=impact.at_risk)
    if not impact.at_risk or not drafts or not all(c["ok"] for c in checks):
        return held
    if not best:
        if impact.transfer_time_unknown or not alternatives.no_meeting_route(options):
            return held
        return remember(state, event, Decision(
            decision="intervene", reason="약속과 이동 조건을 모두 충족하는 이동편이 없어요.",
            impact=impact, alternatives=options, at_risk=impact.at_risk, drafts=drafts,
        ))
    proposal = Proposal(proposal_id=f"PRP-{event.event_id}", alternative_id=best.id, source_event_id=event.event_id,
                        rental_item_ids=[d.item_id for d in drafts if d.kind == "vendor_request" and d.item_id])
    decision = Decision(decision="intervene", reason=" · ".join(impact.calc_steps), impact=impact,
                        alternatives=options, at_risk=impact.at_risk, drafts=drafts, proposal=proposal)
    return remember(state, event, decision)
