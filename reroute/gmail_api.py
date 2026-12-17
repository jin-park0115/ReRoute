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

from reroute import flight_monitor as monitor
from reroute.agent import agent, user_events
from reroute.agent import gmail_trip as gmail_trip_agent
from reroute.gates.prefilter import gate_in
from reroute.kac import KST
from reroute.pipeline import gmail
from reroute.pipeline.gmail_flow import analyze, dry_run
from reroute.pipeline.gmail_test_trip import TestTrip
from reroute.pipeline.state import approve, withdraw
from reroute.tools import calc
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
        self.test_trip = TestTrip() if public_test_only else None
        self.booking: dict | None = None
        if bookings:
            self.state.items = []
            self.state.plan = []
            self.state.legs = []
        self.notice = None
        self.notice_at = None
        self.api_arrival = None
        self.airport_risks = []
        self.others: list[Inbox] = []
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
                if self.test_trip:
                    self.test_trip.receive(mail, self.state.tz)
                if self.bookings or monitor.active:
                    booking = gmail.flight_booking(mail, self.state.tz, read=reader)
                    if booking:
                        if not self.bookings:
                            # 기본 여행에는 실제 예약 메일이 일정과 일치하는 경우만 연결한다.
                            if any(i.type == "flight" and i.flight == booking["flight"] and i.location == booking["location"]
                                   and i.arrive == booking["arrive"] for i in self.state.items):
                                self.booking = booking
                                monitor.track(booking, self.notice, self.notice_at)
                            continue
                        if self.booking is None:
                            template = next(i for i in load_trip_state().items if i.type == "flight")
                            self.state.items = [template.model_copy(update=booking)]
                            self.state.plan = [template.id]
                            self.booking = booking
                        elif monitor.active and self.booking != booking:
                            if not any(other.booking == booking for other in self.others):
                                other = Inbox(bookings=True, public_test_only=self.public_test_only)
                                other.receive([mail])
                                self.others.append(other)
                            continue
                        monitor.track(booking)
                        continue
                    for other in self.others:
                        if other.booking["flight"] in (mail.subject + mail.text):
                            other.receive([mail])
                    if self.bookings and self.booking is None:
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
            if event.type == "flight_cancelled" and self.booking and event.flight == self.booking["flight"]:
                received = mail.received_at.astimezone(KST)
                try:
                    day = gmail._date(mail.subject + "\n" + mail.text, received) or received.date()
                except ValueError:
                    continue
                if (day == datetime.fromisoformat(self.booking["depart"]).date()
                        and (not self.notice_at or self.notice_at < received)):
                    self.notice, self.notice_at = "cancelled", received
                    self._withdraw()
                    monitor.track(self.booking, self.notice, received, urgent=True)
                continue
            if event.type != "flight_arrival_changed" or event.after == event.before:
                continue
            if self.notice_at and event.occurred_at < self.notice_at:
                continue
            if event.after < event.before and not self.latest:
                continue
            if self.booking and event.after <= datetime.fromisoformat(self.booking["depart"]):
                continue
            if event.after - event.before >= timedelta(days=1) or not any(
                word in event.body.lower() for word in ("도착", "arrival", "arrive")
            ):
                continue
            if any(n["source_record_id"] == mail.record_id for n in self.state.notified):
                continue
            if self._change(event) or (self.api_arrival == event.after and self.latest
                                       and self.latest["flight"] == event.flight and self.booking
                                       and event.before.date() == datetime.fromisoformat(self.booking["arrive"]).date()):
                self.api_arrival = None
                self.airport_risks = []
                self.notice, self.notice_at = event.after.isoformat(), event.occurred_at
                monitor.track(self.booking, self.notice, self.notice_at, bool(self.latest["risks"]))
        if self.followup and self.followup["status"] == "waiting":
            now = _now()
            if now >= datetime.fromisoformat(self.followup["deadline"]):
                rid = "timeout-" + self.followup["proposal_id"]
                self._reply(Event(event_id=rid, source_record_id=rid, source="vendor_reply", type="reply_timeout",
                                  item=self.followup["item"], proposal_id=self.followup["proposal_id"],
                                  trip_id=self.state.trip_id, occurred_at=now))

    def current(self):
        # 첫 예약이 지난 뒤에도 다음 운항편을 표시한다. 화면은 한 번에 한 편을 유지한다.
        if not self.others:
            return self
        today = monitor.clock().date()
        ordered = sorted([self, *self.others], key=lambda box: box.booking["depart"])
        return next((box for box in ordered if datetime.fromisoformat(box.booking["depart"]).date() >= today),
                    ordered[-1])

    def _change(self, event, *, correction_only=False):
        # 관문이 날짜와 편명을 검사하고 중복·역순 수신을 제외한다. 실패 시 기록도 반영하지 않는다.
        state = self.state.model_copy(deep=True)
        gate = gate_in(event, state)
        if correction_only:
            # 메일과 다른 공항 정보는 새 제안의 근거로 쓰지 않고, 더는 필요 없는 제안만 철회한다.
            if not gate["pass"] or not (d := user_events.correction(event, state)):
                return False
        elif not gate["pass"]:
            if gate["decision"] != "silent_no_impact" or len(state.notified) == len(self.state.notified):
                return False
            d = Decision(decision=gate["decision"], reason=gate["reason"])
        else:
            d = analyze(event, state)
        if self.followup and self.followup["status"] == "confirmed":
            car = next((i for i in state.items if i.id == self.followup["item"]), None)
            if car and getattr(car, "home_card", None) and car.home_card != self.followup["label"]:
                self.followup.update(label=car.home_card, reason=d.reason)
        if correction_only:
            self.state = state
            self.offer = None
            self.latest.update(card=None, drafts=[], risks=[], decision=d.decision, reason="공항 운항정보 기준 · " + d.reason)
            return True
        for p in state.proposals:
            if p.status == "pending_approval":
                withdraw(state, p.proposal_id)
        if d.proposal:
            state.proposals.append(d.proposal)
        self.latest = _summary(state, event, d)
        if event.source == "kac":
            self.latest["source"] = "kac"
        self.offer = d if d.proposal else None
        self.sources = {event.source_record_id: event.body}
        self.state = state
        return True

    def _withdraw(self):
        for p in self.state.proposals:
            if p.status == "pending_approval":
                withdraw(self.state, p.proposal_id)
        if self.latest:
            self.latest.update(card=None, drafts=[], decision="hold", reason="운항정보가 달라졌어요. 다시 확인해 주세요.")
        self.offer = None

    def reflect(self):
        if not monitor.active or not (f := monitor.Flight.booking(self.booking)):
            return
        job = monitor.active.read(f)
        if not job or not job.report or job.failures or f.depart.date() != monitor.clock().date():
            return
        r = job.report
        if r.status == "cancelled":
            self._withdraw()
            return
        pending_pickup = self.offer and self.offer.proposal and any(
            calc.confirmed_pickup(item) and item.id in self.offer.at_risk for item in self.state.items
        )
        # 오래된 보고서를 처리한 시각으로 기억하면 같은 시각의 새 조회까지 건너뛴다.
        if pending_pickup and (not monitor.fresh(job, monitor.clock())
                               or (self.notice_at and r.checked <= self.notice_at)):
            return
        if not r.arrival or r.arrival == self.api_arrival:
            return
        rid = f"kac-{f.key}-{int(r.checked.timestamp())}"
        event = Event(event_id="EVT-"+rid, source="kac", source_record_id=rid,
                      sender_verified=True, trip_id=self.state.trip_id, flight=f.number,
                      type="flight_arrival_changed", before=f.arrive, after=r.arrival, occurred_at=r.checked,
                      body=f"{f.number}편 공항 도착 시각 {f.arrive:%H:%M}에서 {r.arrival:%H:%M}로 변경")
        if self.notice:
            # 시각이 다른 경우 공항 기준 위험도 따로 계산한다. 메일 기반 제안은 승인 전에 다시 검증한다.
            self.api_arrival = r.arrival
            self.airport_risks = []
            if job.compare(self.notice) == "conflict":
                flight = next(i for i in self.state.items if i.type == "flight" and i.flight == f.number)
                impact = calc.impact_for_flight(self.state, flight, r.arrival)
                self.airport_risks = [getattr(i, "name", i.id) for i in self.state.items if i.id in impact.at_risk]
                if self.airport_risks:
                    monitor.track(self.booking, urgent=True)
                elif pending_pickup and self.notice != "cancelled":
                    self._change(event, correction_only=True)
            return
        self._change(event)
        self.api_arrival = r.arrival
        if self.latest and self.latest["risks"]:
            monitor.track(self.booking, urgent=True)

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
        if body.action == "approve":
            if self.notice == "cancelled":
                raise HTTPException(409, "결항 안내를 확인해 주세요.")
            monitor.approval_check(self.booking, self.latest["after"])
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


def reflect_airport():
    with _lock:
        for inbox in (_inbox, _booking_inbox, _public_flight_inbox):
            if inbox:
                inbox.reflect()
                for other in inbox.others:
                    other.reflect()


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
        if itinerary := _public_flight_inbox.test_trip.snapshot():
            gmail_trip_agent.request(_public_flight_inbox.test_trip.outbound_change(), itinerary)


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
        itinerary = inbox.test_trip.snapshot()
        if itinerary:
            if recommendation := gmail_trip_agent.request(inbox.test_trip.outbound_change(), itinerary):
                itinerary["recommendation"] = recommendation
            return JSONResponse({"booking": itinerary["outbound"], "arrival": itinerary["outbound_arrival"],
                                 "itinerary": itinerary},
                                headers={"Cache-Control": "no-store"})
        inbox = inbox.current()
        inbox.reflect()
        booking = inbox.booking
        return JSONResponse(
            {
                "booking": {k: booking[k] for k in ("flight", "departure_airport", "location", "depart", "arrive")}
                if booking else None,
                **monitor.view(booking, inbox.notice),
                **({"arrival_source": "kac"} if inbox.latest and inbox.latest.get("source") == "kac" else {}),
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
        inbox = inbox.current()
        inbox.reflect()
        if body:
            inbox.answer(body)
        return JSONResponse({"latest": inbox.latest, "deliveries": inbox.deliveries, "followup": inbox.followup,
                             **monitor.view(inbox.booking, inbox.notice),
                             "airport_risks": inbox.airport_risks,
                             **({"booking": inbox.booking} if bookings else {})},
                            headers={"Cache-Control": "no-store"})
