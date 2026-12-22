"""실행 기록과 API가 함께 사용하는 화면 표시용 데이터."""

from reroute.tools.flight_booking import booking_card
from reroute.tools.weather_risk import WeatherDecision
from reroute.types import Decision, Event, Proposal, TripState


def shown(state: TripState, event: Event, d: Decision) -> dict:
    """화면·챗봇용 정보만 더한다. 모델 입력과 채점용 로그는 유지한다."""
    result = d.model_dump(mode="json", by_alias=True, include={"impact", "alternatives", "drafts", "weather"})
    rides = {a["id"]: a for a in state.alternatives if a.get("basis")}
    for row in result["alternatives"]:
        if ride := rides.get(row["id"]):  # 조회한 이동편(Gmail 여행·S34)을 화면이 예제 이름과 소요 시간으로 채우지 않게
            row.update(name=ride["name"], travel_min=ride["travel_min"])
    if d.weather:
        # 공통 Decision의 기본형에서 잘리는 기상별 판정 근거도 기록한다.
        result["weather"] = [report.model_dump(mode="json") for report in d.weather]
    if isinstance(d, WeatherDecision):
        result["weather_area"] = d.weather_area
        if d.weather_missing:
            result["weather_missing"] = d.weather_missing
    if d.proposal:
        result["proposal_id"] = d.proposal.proposal_id
    if d.decision == "intervene" and d.proposal:
        for option, data in zip(d.alternatives, result["alternatives"], strict=True):
            if card := booking_card(state, event, option):
                data["booking_card"] = card
    return result


def proposal_options(steps: list[dict], proposal: Proposal) -> list[dict]:
    """질문 뒤에는 답변 단계에, 재계산 뒤에는 원래 단계에 제안이 기록된다."""
    for step in steps:
        data = step["shown"]
        if data.get("proposal_id") == proposal.proposal_id:
            return data["alternatives"]
    return []


def travel_details(state: TripState, steps: list[dict], action: dict) -> dict | None:
    """승인하거나 대신 선택할 이동 수단을 제안 당시 계산 결과에 연결한다."""
    if action["type"] != "user_approved" and not action.get("chosen_instead"):
        return None
    proposal = next((p for p in state.proposals if p.proposal_id == action["proposal_ref"]
                     and p.status == "pending_approval"), None)
    if not proposal or not proposal.source_event_id:
        return None
    selected = action.get("chosen_instead", proposal.alternative_id)
    options = proposal_options(steps, proposal)
    option = next((a for a in options if a["id"] == selected), None)
    if not option or option.get("kind") == "flight":
        return None
    hotels = [i for i in state.items if i.type == "hotel" and i.status != "cancelled"]
    location = getattr(hotels[0], "location", None) if len(hotels) == 1 else None
    destination = location.strip() if isinstance(location, str) else ""
    names = {i.id: i.name for i in state.items if i.status != "cancelled" and getattr(i, "name", None)}
    kept = option.get("kept")
    return {
        "cost": option["cost"], "arrive": option["arrive"], "deadline": option.get("decision_deadline"),
        "kept": [names[k] for k in kept] if kept is not None and all(k in names for k in kept) else None,
        "destination": destination if destination.lower() not in {"", "미정", "숙소", "호텔", "unknown", "tbd", "확인 필요"} else None,
    }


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
