"""#133 시연 전용 받은편지함. 공개 여행과 원문 저장소를 사용하지 않는다."""

import hmac
import os
import threading
from datetime import UTC, datetime, timedelta
from time import monotonic
from typing import Literal

from dotenv import load_dotenv
from fastapi import APIRouter, Header, HTTPException
from fastapi.responses import JSONResponse
from google.auth.exceptions import GoogleAuthError
from googleapiclient.errors import Error as GmailError
from httplib2 import HttpLib2Error
from pydantic import BaseModel

from reroute.agent import agent
from reroute.gates.prefilter import gate_in
from reroute.pipeline import gmail
from reroute.pipeline.state import withdraw
from reroute.tools.loader import load_trip_state
from reroute.types import Decision, Event, TripState

router = APIRouter(prefix="/gmail")
_lock = threading.Lock()


class Answer(BaseModel):
    proposal_id: str
    action: Literal["approve", "reject"]


def _authorize(key: str | None):
    load_dotenv()
    secret = os.getenv("REROUTE_GMAIL_KEY", "")
    if not secret:
        raise HTTPException(503, "Gmail 시연이 설정되지 않았습니다.")
    if not key or not hmac.compare_digest(secret.encode(), key.encode()):
        raise HTTPException(403, "Gmail 시연 키를 확인해 주세요.")


def _summary(state: TripState, event: Event, d: Decision) -> dict:
    names = {i.id: getattr(i, "name", None) or i.id for i in state.items}
    card = None
    if d.proposal:
        choice = next(a for a in d.alternatives if a.id == d.proposal.alternative_id)
        label = choice.flight or next(a["name"] for a in state.alternatives if a["id"] == choice.id)
        card = {"id": d.proposal.proposal_id, "label": label, "cost": choice.cost, "detail": choice.reason}
    return {"flight": event.flight, "before": event.before.isoformat(), "after": event.after.isoformat(),
            "risks": [names[i] for i in d.at_risk], "card": card, "decision": d.decision, "reason": d.reason}


class Inbox:
    """한 시연 계정, 한 여행. 최신 소식만 표시하고 이전 버튼은 무효화한다."""

    def __init__(self):
        self.state = load_trip_state()
        self.latest = None
        self.checked = float("-inf")
        self.seen: set[str] = set()

    def sync(self, *, force=False):
        if not force and monotonic() - self.checked < 25:
            return
        seen = self.seen.copy()
        try:
            mails = gmail.read_gmail("in:inbox newer_than:7d", interactive=False, seen=seen)
        except (GoogleAuthError, GmailError, HttpLib2Error, OSError, RuntimeError, ValueError, KeyError, TypeError):
            raise HTTPException(502, "Gmail 연결과 읽기 권한을 확인해 주세요.") from None
        for mail in sorted((m for m in mails if m.verified and m.received_at.tzinfo and not m.item),
                           key=lambda m: m.received_at):
            try:
                event, _ = gmail.to_event(mail, self.state)
            except (ValueError, OverflowError):
                continue
            if not event or event.type != "flight_arrival_changed" or event.after <= event.before:
                continue
            if event.after - event.before >= timedelta(days=1) or not any(
                word in event.body.lower() for word in ("도착", "arrival", "arrive")
            ):
                continue
            if any(n["source_record_id"] == mail.record_id for n in self.state.notified):
                continue
            # 관문이 날짜와 편명을 검사하고 중복·역순 수신을 제외한다. 실패 시 기록도 반영하지 않는다.
            state = self.state.model_copy(deep=True)
            gate = gate_in(event, state)
            if not gate["pass"]:
                if gate["decision"] != "silent_no_impact" or len(state.notified) == len(self.state.notified):
                    continue
                d = Decision(decision=gate["decision"], reason=gate["reason"])
            else:
                d = agent.run(event, state, mode="cached", rules_only=True)
            for p in state.proposals:
                if p.status == "pending_approval":
                    withdraw(state, p.proposal_id)
            if d.proposal:
                state.proposals.append(d.proposal)
            self.latest = _summary(state, event, d)
            self.state = state
        self.seen = seen
        self.checked = monotonic()

    def answer(self, body: Answer):
        card = self.latest and self.latest["card"]
        if not card or card["id"] != body.proposal_id:
            raise HTTPException(409, "제안이 변경됐거나 이미 처리됐습니다.")
        event = Event(event_id="ANSWER-" + body.proposal_id, source="user", source_record_id=body.proposal_id,
                      type="user_approved" if body.action == "approve" else "user_rejected",
                      proposal_ref=body.proposal_id, trip_id=self.state.trip_id, tz=self.state.tz,
                      occurred_at=datetime.now(UTC))
        d = agent.run(event, self.state, mode="cached", rules_only=True)
        if d.decision == "hold":
            if not any(p.status == "pending_approval" for p in self.state.proposals):
                self.latest.update(card=None, decision="hold", reason=d.reason)
            raise HTTPException(409, d.reason)
        self.latest.update(card=None, decision=d.decision, reason=d.reason, selection=card["label"])


_inbox: Inbox | None = None


@router.post("/sync")
def sync(body: Answer | None = None, x_gmail_key: str | None = Header(None), refresh: bool = False) -> JSONResponse:
    global _inbox
    _authorize(x_gmail_key)
    # Gmail 네트워크 대기는 공개 API의 잠금을 점유하지 않는다.
    with _lock:
        if _inbox is None:
            _inbox = Inbox()
        _inbox.sync(force=refresh or body is not None)
        if body:
            _inbox.answer(body)
        return JSONResponse({"latest": _inbox.latest}, headers={"Cache-Control": "no-store"})
