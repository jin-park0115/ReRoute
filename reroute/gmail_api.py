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
from reroute.pipeline.gmail_flow import analyze, dry_run
from reroute.pipeline.state import approve, withdraw
from reroute.tools.loader import load_trip_state
from reroute.types import Decision, Event, TripState

router = APIRouter(prefix="/gmail")
_lock = threading.Lock()
_PUBLIC_SUBJECT = "[ReRoute 테스트]"
_PUBLIC_BODY = "[ReRoute 연동 테스트]"


def _now():
    return datetime.now(UTC)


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
            "drafts": [{"kind": draft.kind, "text": draft.text} for draft in d.drafts] if card else [],
            "risks": [names[i] for i in d.at_risk], "card": card, "decision": d.decision, "reason": d.reason}


class Inbox:
    """한 시연 계정, 한 여행. 최신 소식만 표시하고 이전 버튼은 무효화한다."""

    def __init__(self, *, bookings: bool = False, public_test_only: bool = False):
        self.state = load_trip_state()
        self.bookings = bookings
        self.public_test_only = public_test_only
        self.booking: dict | None = None
        if bookings:
            self.state.items = []
            self.state.plan = []
            self.state.legs = []
        self.latest = None
        self.checked = float("-inf")
        self.seen: set[str] = set()
        self.sources: dict[str, str] = {}
        self.offer: Decision | None = None
        self.deliveries: list[dict] = []
        self.followup: dict | None = None

    def sync(self, *, force=False):
        if not force and monotonic() - self.checked < 25:
            return
        seen = self.seen.copy()
        if os.getenv("GMAIL_PUSH_ENABLED") == "1":
            mails = []  # 푸시 수신기가 받은 메일을 반영한다.
        else:
            try:
                query = "in:inbox newer_than:7d"
                if self.public_test_only:
                    query += ' subject:"ReRoute 테스트"'
                    self.checked = monotonic()
                mails = gmail.read_gmail(query, interactive=False, seen=seen)
            except (GoogleAuthError, GmailError, HttpLib2Error, OSError, RuntimeError, ValueError, KeyError, TypeError):
                raise HTTPException(502, "Gmail 연결과 읽기 권한을 확인해 주세요.") from None
        self.receive(mails)
        self.seen = seen
        self.checked = monotonic()

    def receive(self, mails: list[gmail.Mail]):
        if self.public_test_only:
            mails = [mail for mail in mails if not mail.item and mail.subject.startswith(_PUBLIC_SUBJECT)
                     and mail.text.lstrip().startswith(_PUBLIC_BODY)]
        reader = None if self.public_test_only else _read
        for mail in sorted((m for m in mails if m.verified and m.received_at.tzinfo),
                           key=lambda m: m.received_at):
            try:
                if self.bookings:
                    booking = gmail.flight_booking(mail, self.state.tz, read=reader)
                    if booking:
                        if self.booking is None:
                            template = next(i for i in load_trip_state().items if i.type == "flight")
                            self.state.items = [template.model_copy(update=booking)]
                            self.state.plan = [template.id]
                            self.booking = booking
                        continue
                    if self.booking is None:
                        continue
                if mail.item:
                    mail = mail.model_copy(update={"text": gmail.reply_text(mail.text)})
                event, _ = gmail.to_event(mail, self.state, read=reader)
            except (ValueError, OverflowError):
                continue
            if not event:
                continue
            if mail.item:
                if event.type == "vendor_reply":
                    self._reply(event)
                continue
            if event.type != "flight_arrival_changed" or event.after <= event.before:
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
                d = analyze(event, state)
            if self.followup and self.followup["status"] == "confirmed":
                car = next((i for i in state.items if i.id == self.followup["item"]), None)
                if car and getattr(car, "home_card", None) and car.home_card != self.followup["label"]:
                    self.followup.update(label=car.home_card, reason=d.reason)
            for p in state.proposals:
                if p.status == "pending_approval":
                    withdraw(state, p.proposal_id)
            if d.proposal:
                state.proposals.append(d.proposal)
            self.latest = _summary(state, event, d)
            self.offer = d if d.proposal else None
            self.sources = {event.source_record_id: event.body}
            self.state = state
        if self.followup and self.followup["status"] == "waiting":
            now = _now()
            if now >= datetime.fromisoformat(self.followup["deadline"]):
                rid = "timeout-" + self.followup["proposal_id"]
                self._reply(Event(event_id=rid, source_record_id=rid, source="vendor_reply", type="reply_timeout",
                                  item=self.followup["item"], proposal_id=self.followup["proposal_id"],
                                  trip_id=self.state.trip_id, occurred_at=now))

    def _reply(self, event: Event):
        request = self.followup
        if (not request or request["status"] != "waiting" or request["item"] != event.item
                or event.occurred_at > _now()):
            return
        state = self.state.model_copy(deep=True)
        # 재요청 뒤에는 이전 업체 회신을 새 제안의 회신으로 간주하지 않는다.
        car = next(i for i in state.items if i.id == event.item)
        if getattr(event, "proposal_id", None) is None and not getattr(car, "vendor_history", None):
            event = event.model_copy(update={"proposal_id": request["proposal_id"]})
        if not gate_in(event, state)["pass"]:
            return
        result = agent.run(event, state, mode="cached")
        if car.vendor_status == "waiting":
            return
        request.update(status=car.vendor_status, label=car.home_card, reason=result.reason,
                       pickup=car.pickup_at if car.vendor_status == "confirmed" else None)
        self.state = state

    def answer(self, body: Answer):
        card = self.latest and self.latest["card"]
        if not card or card["id"] != body.proposal_id:
            raise HTTPException(409, "제안이 변경됐거나 이미 처리됐습니다.")
        event = Event(event_id="ANSWER-" + body.proposal_id, source="user", source_record_id=body.proposal_id,
                      type="user_approved" if body.action == "approve" else "user_rejected",
                      proposal_ref=body.proposal_id, trip_id=self.state.trip_id, tz=self.state.tz,
                      occurred_at=_now())
        # 승인과 가상 발송은 함께 반영한다. 원문 검증 실패 시 승인·회신 대기도 남기지 않는다.
        state = self.state.model_copy(deep=True)
        vendor = self.offer and any(d.kind == "vendor_request" for d in self.offer.drafts)
        if body.action == "approve" and not vendor:
            ok, reason = approve(state, body.proposal_id)
            d = Decision(decision="apply_approved" if ok else "hold", reason=reason)
        else:
            d = agent.run(event, state, mode="cached")
        if d.decision == "hold":
            if not any(p.status == "pending_approval" for p in state.proposals):
                self.latest.update(card=None, decision="hold", reason=d.reason)
                self.state = state
            raise HTTPException(409, d.reason)
        if d.decision == "apply_approved":
            if not self.offer or any(row["proposal_id"] == body.proposal_id for row in self.deliveries):
                raise HTTPException(409, "이미 처리했거나 유효하지 않은 제안입니다.")
            try:
                rows = dry_run(state, body.proposal_id, self.offer, self.sources, event.occurred_at)
            except ValueError as exc:
                raise HTTPException(409, str(exc)) from None
            if vendor:
                car = next(i for i in state.items if i.type == "rental")
                self.followup = {"item": car.id, "proposal_id": body.proposal_id, "status": "waiting",
                                 "label": car.home_card, "deadline": car.reply_deadline}
            self.deliveries.extend(rows)
        self.state = state
        self.latest.update(card=None, decision=d.decision, reason=d.reason, selection=card["label"])


_reader = None


def _read(mail: gmail.Mail):
    """규칙이 못 읽은 확인된 메일만 모델로(#157). 공개 서버는 녹화만 재생하고, 녹화에 없으면 보류된다."""
    global _reader
    if _reader is None:
        from reroute.agent import agent
        from reroute.agent.local_mail import observe
        from reroute.agent.mail_read import Reader
        _reader = Reader(agent.make_model("cached"), observer=observe)
    return _reader(mail)


def receive_push(mails: list[gmail.Mail]):
    global _inbox, _booking_inbox, _public_flight_inbox
    with _lock:
        if _inbox is None:
            _inbox = Inbox()
        if _booking_inbox is None:
            _booking_inbox = Inbox(bookings=True)
        if _public_flight_inbox is None:
            _public_flight_inbox = Inbox(bookings=True, public_test_only=True)
        _inbox.receive(mails)
        _booking_inbox.receive(mails)
        _public_flight_inbox.receive(mails)


_inbox: Inbox | None = None
_booking_inbox: Inbox | None = None
_public_flight_inbox: Inbox | None = None


@router.get("/public-flight")
def public_flight() -> JSONResponse:
    """명시적으로 표시된 테스트 메일에서 읽은 항공편만 공개한다."""
    global _public_flight_inbox
    with _lock:
        if _public_flight_inbox is None:
            _public_flight_inbox = Inbox(bookings=True, public_test_only=True)
        inbox = _public_flight_inbox
        inbox.sync()
        booking = inbox.booking
        return JSONResponse(
            {
                "booking": {k: booking[k] for k in ("flight", "departure_airport", "location", "depart", "arrive")}
                if booking else None,
                "arrival": inbox.latest["after"] if inbox.latest else None,
            },
            headers={"Cache-Control": "no-store"},
        )


@router.post("/sync")
def sync(body: Answer | None = None, x_gmail_key: str | None = Header(None), refresh: bool = False,
         bookings: bool = False) -> JSONResponse:
    global _inbox, _booking_inbox
    _authorize(x_gmail_key)
    if os.getenv("GMAIL_PUSH_ENABLED") == "1" and (refresh or body is not None):
        from reroute.gmail_push import _sync
        try:
            _sync(renew=True)
        except (GoogleAuthError, GmailError, HttpLib2Error, OSError, RuntimeError, ValueError, KeyError, TypeError):
            raise HTTPException(502, "Gmail 푸시 연결을 확인해 주세요.") from None
    # Gmail 네트워크 대기는 공개 API의 잠금을 점유하지 않는다.
    with _lock:
        if bookings and _booking_inbox is None:
            _booking_inbox = Inbox(bookings=True)
        if not bookings and _inbox is None:
            _inbox = Inbox()
        inbox = _booking_inbox if bookings else _inbox
        inbox.sync(force=refresh or body is not None)
        if body:
            inbox.answer(body)
        return JSONResponse({"latest": inbox.latest, "deliveries": inbox.deliveries, "followup": inbox.followup,
                             **({"booking": inbox.booking} if bookings else {})},
                            headers={"Cache-Control": "no-store"})
