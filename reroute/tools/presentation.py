"""실행 기록과 API가 함께 사용하는 화면 표시용 데이터."""

from reroute.tools.flight_booking import booking_card
from reroute.types import Decision, Event, TripState


def shown(state: TripState, event: Event, d: Decision) -> dict:
    """화면·챗봇용 정보만 더한다. 모델 입력과 채점용 로그는 유지한다."""
    result = d.model_dump(mode="json", by_alias=True, include={"impact", "alternatives", "drafts", "weather"})
    if event.source == "weather" and d.decision in ("intervene", "silent_no_impact"):
        result["weather_area"] = event.forecast["area"]
    if d.decision == "intervene" and d.proposal:
        for option, data in zip(d.alternatives, result["alternatives"], strict=True):
            if card := booking_card(state, event, option):
                data["booking_card"] = card
    return result


def active_booking_cards(state: TripState, steps: list[dict]) -> list[dict]:
    """제안의 근거 이벤트와 선택한 대안이 모두 일치하는 카드만 읽는다."""
    cards = []
    for proposal in state.proposals:
        if proposal.status not in ("pending_approval", "approved"):
            continue
        if proposal.status == "approved" and not any(
            getattr(item, "vendor_proposal_id", None) == proposal.proposal_id
            and getattr(item, "vendor_status", None) == "waiting" for item in state.items
        ):
            continue
        for step in steps:
            if step["after_event"] == proposal.source_event_id:
                cards.extend(a["booking_card"] for a in step["shown"]["alternatives"]
                             if a["id"] == proposal.alternative_id and "booking_card" in a)
    return cards
