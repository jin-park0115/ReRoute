"""홈 화면 알림 기록. 이벤트를 처리할 때마다 사용자에게 알릴 일을 열고, 사용자가 대안을 고르거나 답하면 닫는다.

알림은 세션(s["alerts"])에만 둔다. TripState에 넣으면 AI가 보는 상태와 녹화 입력이 달라진다.
화면(frontend/src/services/alerts.ts)은 같은 규칙으로 기록에서 알림을 만든다. 규칙을 바꾸면 둘 다 고친다.
"""

from datetime import datetime, timedelta
from typing import Any, Literal
from zoneinfo import ZoneInfo

from reroute.tools.first_pick import _span
from reroute.tools.timeutil import parse_aware
from reroute.types import Decision, Event, TripState

Kind = Literal["risk", "question", "unresolved"]
USER_CHOICE = ("user_approved", "user_rejected")


def _names(state: TripState, ids: list[str]) -> str:
    names = [i.display_name for i in state.items if i.id in ids]
    return ", ".join(names)


def _detail(event: Event, state: TripState) -> str:
    if event.type == "flight_arrival_changed" and event.before and event.after:
        tz = ZoneInfo(state.tz)
        before, after = (parse_aware(t).astimezone(tz) for t in (event.before, event.after))
        # 바로 앞 소식이 아니라 예약한 도착과 비교한다: 22:30 지연이 20:40으로 줄어도 10:40 예약보다는 늦은 것이다
        booked = next((at for i in state.items if i.type == "flight" and i.flight == event.flight and i.arrive
                       and abs((at := parse_aware(i.arrive).astimezone(tz)) - before) < timedelta(days=1)), before)
        before = booked if booked != after else before
        minutes = round((after - before).total_seconds() / 60)
        change = f"{_span(abs(minutes))} {'지연' if minutes > 0 else '당겨짐'}" if minutes else "시각 변경"
        return f"{event.flight or '항공편'} {change} · 도착 {before:%H:%M} → {after:%H:%M}"
    return ""


def _open(alerts: list[dict], kind: Kind, at: datetime, **fields: Any) -> None:
    alerts.append({"id": f"ALR-{len(alerts) + 1}", "kind": kind, "status": "open",
                   "opened_at": at.isoformat(), "cleared_at": None, "cleared_by": None, **fields})


def _clear(alert: dict, at: datetime, by: str) -> None:
    alert.update(status="cleared", cleared_at=at.isoformat(), cleared_by=by)


def update(alerts: list[dict], state: TripState, event: Event, d: Decision, *,
           recalculated_at: datetime | None = None) -> None:
    """일정이나 설정을 바꿔 다시 계산할 때는 그 운항 소식의 알림만 교체한다."""
    at = recalculated_at or event.occurred_at
    proposals = {p.proposal_id: p for p in state.proposals}
    for alert in alerts:
        if alert["status"] != "open" or (recalculated_at and alert["event_id"] != event.event_id):
            continue
        pid = alert.get("proposal_id")
        if pid and pid in proposals and proposals[pid].status != "pending_approval":
            _clear(alert, at, proposals[pid].status)  # 승인·거절(대안 선택) 또는 철회·만료
        elif pid and recalculated_at and pid not in proposals:
            _clear(alert, at, "withdrawn")  # 설정을 바꿔 다시 계산하면 이전 제안은 목록에서 빠진다
        elif alert["kind"] == "question" and event.type == "user_answer" and getattr(event, "field", None) == alert.get("field"):
            _clear(alert, at, "answered")
        elif not pid and event.type == "flight_arrival_changed" and d.decision != "silent_duplicate":
            _clear(alert, at, "superseded")  # 새 운항 통지로 다시 계산했다. 위험이 남으면 아래에서 새로 연다
        elif alert["kind"] == "unresolved" and event.type in USER_CHOICE and d.decision != "hold":
            _clear(alert, at, "chosen")

    if d.decision == "intervene" and d.proposal and d.proposal.status == "pending_approval":
        if any(a.get("proposal_id") == d.proposal.proposal_id for a in alerts):
            return
        _open(alerts, "risk", at, event_id=event.event_id, proposal_id=d.proposal.proposal_id,
              item_ids=list(d.at_risk), title=f"일정 {len(d.at_risk)}건을 조정해야 해요", item_names=_names(state, d.at_risk),
              detail=_detail(event, state) or d.reason, cta="alternatives")
    elif d.decision == "intervene" and d.at_risk and event.type == "flight_arrival_changed":
        # 통과한 대안이 없어 고를 제안이 없다: 연락 초안을 보고 직접 조정해야 한다
        _open(alerts, "risk", at, event_id=event.event_id, proposal_id=None, item_ids=list(d.at_risk),
              title=f"일정 {len(d.at_risk)}건을 직접 조정해야 해요", item_names=_names(state, d.at_risk),
              detail=_detail(event, state) or d.reason, cta="messages" if d.drafts else "chat")
    elif d.decision == "intervene" and d.at_risk and event.type in ("vendor_reply", "reply_timeout"):
        _open(alerts, "unresolved", at, event_id=event.event_id, proposal_id=None, item_ids=list(d.at_risk),
              title="업체 변경이 확정되지 않았어요", item_names=_names(state, d.at_risk), detail=d.reason, cta="alternatives")
    elif d.decision == "hold" and d.reason.startswith("질문:"):
        asked = next((n for n in reversed(state.notified) if n.get("question")), None)
        _open(alerts, "question", at, event_id=event.event_id, proposal_id=None, item_ids=[],
              field=asked and asked["question"], title="확인할 정보가 하나 있어요", item_names="",
              detail=d.reason.removeprefix("질문:").strip(), cta="home")


def opened(alerts: list[dict]) -> list[dict]:
    """홈 캐러셀에 띄울 열린 알림. 최근 것부터."""
    return [a for a in reversed(alerts) if a["status"] == "open"]
