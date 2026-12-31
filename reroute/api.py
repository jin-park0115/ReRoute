"""여행 API. 로컬 단일 여행과 Supabase 사용자별 여행을 지원한다.

실행: uvicorn reroute.api:app --port 8000   (localhost 전용, 배포 #36·#37 범위 밖)
응답 형식은 frontend/src/types/records.ts의 Snapshot·Step과 같은 이름을 쓴다.
"""

import hmac
import json
import logging
import os
import re
import uuid
from contextlib import ExitStack, contextmanager
from copy import deepcopy
from datetime import UTC, date, datetime, timedelta
from functools import lru_cache
from hashlib import sha256
from itertools import chain, pairwise
from threading import Lock, Timer
from time import monotonic
from typing import Annotated, Any, Literal
from zoneinfo import ZoneInfo

from dotenv import load_dotenv
from fastapi import FastAPI, Header, HTTPException, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from langsmith import tracing_context
from pydantic import AfterValidator, BaseModel, Field, StringConstraints

from reroute import (
    alerts,
    chat_resume,
    external,
    flight_check,
    flight_monitor,
    gmail_api,
    gmail_push,
    gmail_session,
    gmail_watch,
    personal_gmail,
    trip_history,
    trip_memory,
    weather_monitor,
)
from reroute import travel_preferences as prefs
from reroute.agent import (
    agent,
    booking_extract,
    booking_news,
    change_response,
    chat,
    chat_sequence,
    chat_undo,
    gmail_priority,
    indoor_chat,
    mail_read,
    nearby_chat,
    routie,
    taxi_chat,
    tools_read,
    travel_choices,
    user_events,
    weather_pick,
)
from reroute.agent.cache import CacheMiss
from reroute.config import resolve_mode
from reroute.gates import channel_filter
from reroute.gates.prefilter import _impacts, gate_in, is_new, no_impact
from reroute.gates.recheck import pending_for_flight, recheck, superseded_question
from reroute.pipeline import (
    airport_taxi,
    booking_sync,
    gmail,
    ground_rides,
    map_places,
    notice_chain,
    place_search,
    reschedule,
    routes,
    slack_cards,
    slack_events,
    slack_evidence,
    slack_guide,
    slack_oauth,
    slack_recovery,
    slack_source,
    slack_watch,
    vendor_replies,
)
from reroute.pipeline.gmail import read_folder
from reroute.pipeline.gmail_flow import _unrecorded, decide
from reroute.pipeline.gmail_flow import agent_lock as _LOCK
from reroute.pipeline.runner import snapshot
from reroute.pipeline.state import find_proposal, move, withdraw
from reroute.tools import (
    calc,
    first_pick,
    followup,
    place_recommendations,
    policy,
    schedule,
    weather,
)
from reroute.tools.alternatives import find_alternatives, no_meeting_route
from reroute.tools.booking_trip import build_trip
from reroute.tools.flight_match import resolve_flight
from reroute.tools.loader import ROOT, load_scenario_inputs, load_trip_state
from reroute.tools.policy import Reason
from reroute.tools.presentation import active_booking_cards, shown
from reroute.tools.timeutil import as_utc, parse_aware
from reroute.types import Decision, Event, TripState

DEFAULT_SCENARIO = "S1"
app = FastAPI(title="ReRoute (localhost)")
app.include_router(gmail_push.router)
app.include_router(flight_monitor.router)


@app.on_event("startup")
def start_gmail_push():
    global _weather
    load_dotenv()
    flight_monitor.start()
    gmail_push.start()
    gmail_watch.start(_background_gmail)
    if weather_monitor.enabled() and _weather is None:
        _weather = weather_monitor.Monitor(_LOCK, _weather_sessions, _process)
        _weather.thread.start()


@app.on_event("shutdown")
def stop_gmail_push():
    global _weather
    # 한 작업이 종료에 실패해도 나머지 작업을 정리한다. 외부 작업 대기는 잠금 밖에서 한다.
    with ExitStack() as cleanup:
        cleanup.callback(_stop_slack)
        cleanup.callback(flight_monitor.shutdown)
        if _weather:
            cleanup.callback(_weather.shutdown)
            _weather = None
        cleanup.callback(gmail_watch.stop)
        gmail_push.stop()


def _stop_slack():
    with _LOCK:
        _expire_slack()
        trip_memory.stop_watches()


# 서버가 저장한 버전을 화면이 다음 변경 요청에 돌려보낸다.
@app.middleware("http")
async def trip_revision(request: Request, call_next):
    gmail = request.url.path in ("/gmail/session", "/gmail/watch") or gmail_session.COOKIE in request.cookies
    # Gmail 세션 쿠키가 실린 변경 요청은 우리 화면에서 온 것만 받는다(SameSite=Strict와 함께 CSRF 방지)
    origin = request.headers.get("origin")
    if gmail and request.method not in ("GET", "HEAD", "OPTIONS") and origin and origin not in _ORIGINS:
        return JSONResponse({"detail": "허용되지 않은 출처예요."}, status_code=403)
    response = await call_next(request)
    if request.url.path in ("/bookings", "/gmail/watch") or gmail:
        response.headers["Cache-Control"] = "no-store"
    if hasattr(request.state, "trip_revision"):
        response.headers["X-Trip-Revision"] = str(request.state.trip_revision)
        response.headers["Cache-Control"] = "no-store"
    return response


_ORIGINS = ("http://localhost:5173", "http://127.0.0.1:5173", *slack_source.PRODUCTION)
app.add_middleware(CORSMiddleware, allow_origins=list(_ORIGINS),
                   allow_methods=["*"], allow_headers=["*"], expose_headers=["X-Trip-Revision"])
DEMO_REPLY_SCENARIOS = ("S1", "S5", "S34")  # 렌터카 회신을 시연 기록으로 재생하는 예제
_S: dict[str, Any] = {}  # scenario_id, mode, state, steps, seq, scenario_time, started
_weather: weather_monitor.Monitor | None = None


def _weather_sessions():
    if _S.get("weather_watches"):
        yield _S
    yield from trip_memory.weather_sessions()


# 공개 서버 보호(#40): 공개 서버면 시연 암호(REROUTE_DEMO_KEY)가 맞을 때만 실제 모델. 하루 상한은 어디서나
DAILY_LLM_CALLS = 100
_USED: dict[str, Any] = {"day": None, "calls": 0}  # 실제 모델 호출 수(UTC 날짜별). shortcut: 프로세스 메모리라 서버 재시작 때 0으로, 여러 대로 늘리면 공유 저장소로


def _used_today() -> int:
    today = datetime.now(UTC).date()
    if _USED["day"] != today:
        _USED.update(day=today, calls=0)
    return _USED["calls"]


def _mode(demo_key: str | None) -> str:
    """이 요청이 쓸 모드. 유료(replay)는 공개 서버면 암호가 맞을 때만. 요청마다 다시 정한다."""
    mode = resolve_mode().mode
    return "cached" if mode != "cached" and external.public() and not _key_ok(demo_key) else mode


def _key_ok(demo_key: str | None) -> bool:
    secret = os.getenv("REROUTE_DEMO_KEY") or ""
    return bool(secret and demo_key and hmac.compare_digest(secret.encode(), demo_key.encode()))


def _gmail_mode(demo_key: str | None) -> str:
    """Gmail로 만든 여행: 녹화가 있을 수 없는 실제 메일이라, REROUTE_GMAIL_LIVE=1이면 공개 서버도 실제 모델(하루 상한 안에서)."""
    mode = _mode(demo_key)
    return resolve_mode().mode if mode == "cached" and os.getenv("REROUTE_GMAIL_LIVE") == "1" else mode


# 워커는 메일함 잠금 안에서 실행된다. 여행 잠금을 기다리지 않고 호출 한도만 선점한다.
_budget_lock = Lock()


def _gmail_priority(context):
    if os.getenv("REROUTE_GMAIL_LIVE") != "1" or _gmail_mode(None) == "cached":
        return None
    if check := gmail_priority.verification(context):
        return check
    with _budget_lock:
        limit = max(0, min(gmail_priority.MAX_CALLS, DAILY_LLM_CALLS - _used_today()))
        day = _USED["day"]
        _USED["calls"] += limit
    plan = None
    try:
        plan = gmail_priority.run(context, limit)
        return plan
    finally:
        with _budget_lock:
            if plan and day == _USED["day"]:
                _USED["calls"] -= limit - plan["calls"]


_NOTICES: dict[str, Any] = {}  # ponytail: 프로세스 메모리(사용자 해시가 든 메일 ID별). 재시작하면 다시 읽음
_NOTICE_FAILS: dict[str, int] = {}
_AIRLINE = re.compile(r"항공|탑승|결항|flight|airline", re.IGNORECASE)
NOTICE_READS = 3  # 여행 조회 한 번에 모델로 읽는 메일 수. 나머지는 다음 조회에서 읽는다


class _ReadLater(Exception):
    """이번에는 못 읽었다: 메일을 넘기지 않아 다음 조회에서 다시 온다."""


def _my_flight(got, flights, received, tz):
    """편명 없는 항공사 메일을 내 항공편과 잇는다. 바뀌기 전 도착 시각(결항은 날짜)이 맞는 편이 하나일 때만."""
    notice, v = got
    if notice.flight or notice.kind not in ("time_change", "cancelled"):
        return None
    try:
        day = gmail._date(v["date"].value, received.astimezone(ZoneInfo(tz))) if "date" in v else None
    except ValueError:
        return None
    before = gmail._clock(v.get("before"))
    if not (before if notice.kind == "time_change" else day) or notice.date and not day:
        return None

    def fits(i):
        times = [parse_aware(t).astimezone(ZoneInfo(tz)) for t in (i.arrive, getattr(i, "depart", None)) if t]
        return (not day or day in {t.date() for t in times}) and (
            notice.kind == "cancelled" or f"{times[0]:%H:%M}" == before)

    found = [i for i in flights if fits(i)]
    if len(found) != 1:
        return None
    return notice, {**v, "flight": mail_read.Value(value=found[0].flight, quote=next(iter(v.values())).quote)}


def _read_notices(mails, trip):
    """규칙이 못 읽은 개인 메일을 모델로 읽어 mail.notice(항공편)·mail.booking(예약 변경·회신)에 단다. 여행 잠금 밖에서 부른다.

    읽은 값은 묻거나 확인 카드로만 쓴다. 등록 안 된 발신자의 항공편 소식은 묻기만 한다(flight_check).
    아직 못 읽은 메일(모델 오류·이번 차례 넘침)은 빼고 돌려준다. 처리 기록이 남지 않아 다음 조회에서 다시 온다."""
    if not trip or (mode := _gmail_mode(None)) == "cached":
        return mails
    state, since = trip["state"], trip.get("since")
    flights = [i for i in state.items if i.type == "flight" and i.flight and i.status != "cancelled"]
    mine = re.compile("|".join(rf"(?<![A-Z0-9]){re.escape(i.flight[:2])}[\s-]?{re.escape(i.flight[2:])}(?!\d)" for i in flights) or r"(?!)")
    template, model, reads, ready = load_trip_state(), None, 0, []

    def ai(key, limit, read):
        nonlocal model, reads
        if key not in _NOTICES:
            if reads >= NOTICE_READS:
                raise _ReadLater
            with _budget_lock:
                if _used_today() >= limit:
                    return None  # 상한을 넘으면 규칙으로만 읽는다
                _USED["calls"] += 1
            reads += 1
            try:
                with tracing_context(enabled=False):  # 개인 메일은 실행 추적·모델 응답 캐시에 남기지 않는다
                    model = model or agent.make_model(mode, cache=False, timeout=8, max_retries=0)
                    _NOTICES[key] = read(model)
            except agent.provider_errors():
                _NOTICE_FAILS[key] = _NOTICE_FAILS.get(key, 0) + 1
                if _NOTICE_FAILS[key] < 3:
                    raise _ReadLater from None
                _NOTICES[key] = None
        return _NOTICES[key]

    def attach(mail):
        body = gmail.new_text(mail.text)
        text = f"{mail.subject}\n{body}"
        named, fresh = mine.search(text), not since or mail.received_at > since
        if mail.item or booking_news.SECRET.search(text) or not (named or fresh):
            return
        try:
            event, why = gmail.to_event(mail, template)
        except (ValueError, OverflowError):
            event, why = None, ""
        if event or why.startswith("예약 메일"):
            return
        plain = mail.model_copy(update={"text": body})
        if not mail.reply_only and (named or flights and _AIRLINE.search(text) and mail_read._SIGNAL.search(mail_read.shown(plain))):
            got = ai(mail.record_id, DAILY_LLM_CALLS if named else DAILY_LLM_CALLS // 2,
                     lambda model: mail_read.Reader(model)(plain))
            if got and not named:
                got = _my_flight(got, flights, mail.received_at, state.tz)
            mail.notice = got
            if got and got[0].kind not in ("unrelated", "booking_cancelled"):
                return
        if not fresh or not booking_news.items(state):
            return
        # 규칙이 읽는 회신·변경 메일은 모델을 부르지 않는다
        if (vendor_replies.consume(deepcopy(trip), mail)
                or booking_sync.update_notice(text, state, trip.get("provenance", {}), mail.received_at, "")):
            return
        # ponytail: 하루 상한의 절반까지만. 모든 사용자가 상한을 나눠 써서, 메일이 많은 계정이 루티 대화까지 막지 않게
        mail.booking = ai(f"{state.trip_id}:{mail.record_id}", DAILY_LLM_CALLS // 2,
                          lambda model: booking_news.read(model, mail, state))

    for mail in mails:
        try:
            attach(mail)
        except _ReadLater:
            continue
        ready.append(mail)
    return ready


def _background_gmail(row, data, known):
    """닫힌 여행은 저장된 일정으로 관문만 복원한다. 변경·승인·외부 작업을 실행하지 않는다."""
    if os.getenv("REROUTE_GMAIL_LIVE") != "1":
        return
    archive = trip_history.Itinerary.model_validate(row["itinerary"])
    if archive.clock != "gmail" or archive.trip_id != data["state"]["trip_id"]:
        return
    state = TripState(trip_id=archive.trip_id, tz=archive.tz, traveler={}, items=[])
    archive.restore(state)
    memory = trip_memory.Memory.model_validate(row["memory"])
    memory.restore(state)
    prefs.apply_preferences(state, prefs.defaults("custom"), row["shared"], memory.explicit_keys())
    closed = {p.source_event_id for p in state.proposals}
    latest, cancelled, chains = {}, set(), notice_chain.Chains()
    records = [Event.model_validate(record) for record in data["events"]]
    # 이번에 새로 읽은 메일을 뒤에 두어, 이미 판단한 공지와 이번에 바뀐 공지를 구분한다
    for event in sorted(records, key=lambda e: e.source_record_id not in known):
        flight = resolve_flight(state, event)
        if not flight or flight.id in cancelled:
            continue
        fresh = event.source_record_id not in known
        if notice_chain.linkable(event):
            event = chains.add(flight.id, parse_aware(flight.arrive), event)
            if event is None:
                if flight.id in chains.unclear:
                    latest.pop(flight.id, None)
                continue
        gate = gate_in(event, state)
        if event.type == "flight_cancelled" and event.before:
            cancelled.add(flight.id)
        if gate["decision"] == "silent_duplicate":
            continue
        latest.pop(flight.id, None)
        if not fresh or event.event_id in closed:
            continue
        if context := gmail_priority.inputs(event, state, gate):
            latest[flight.id] = event.source_record_id, context
    for rid, context in latest.values():
        if plan := _gmail_priority(context):
            data.setdefault("plans", {})[rid] = plan


def _news(state: TripState, event: Event, d: Decision) -> dict | None:
    """챗봇 상태 답용 도착 변경 요약. 관문에서 막힌 소식·질문 대기(계산 없는 보류)·다른 여행 소식은 남기지 않는다.
    '영향 없음'은 관문이 계산만 하고 impact를 넘기지 않아 같은 계산(_impacts)으로 다시 센다(AI 호출 0회).
    확인된 결항 소식은 앞선 지연 소식을 덮는다(결항 뒤에 "도착이 바뀌었어요"라고 하지 않게)."""
    if event.type == "flight_cancelled":
        flight = event.sender_verified and d.decision != "silent_duplicate" and resolve_flight(state, event)
        return {"flight": event.flight, "flight_id": flight.id, "cancelled": True} if flight else None
    if event.type == "flight_change_unclear":  # 확인된 같은 편의 새 변경인데 시각을 못 읽음: 이전 소식으로 안심시키지 않는다
        flight = event.sender_verified and resolve_flight(state, event)
        if not flight:
            return None
        notice = {"flight": event.flight, "unclear": True}
        # 같은 편명이 여럿일 때만 예약을 구분한다. 단일 편명은 기존 응답을 유지한다.
        if sum(getattr(i, "flight", None) == event.flight for i in state.items) > 1:
            notice["flight_id"] = flight.id
        return notice
    if (event.type != "flight_arrival_changed" or not (event.before and event.after) or d.decision == "silent_duplicate"
            or not (flight := resolve_flight(state, event))):
        return None
    if d.decision == "hold" and not d.impact:
        # 확인된 최신 변경인데 영향 판단을 못 했으면 '확인 중'으로 남긴다: 이전 소식의 '다 지킬 수 있어요'로 안심시키지 않게.
        # 확인 안 된 발신자는 관문에서 막힌 소식이라 남기지 않는다
        return ({"flight": event.flight, "flight_id": flight.id,
                 "before": event.before.isoformat(), "after": event.after.isoformat(),
                 "at_risk": [], "unknown": True} if event.sender_verified else None)
    impacts = [d.impact] if d.impact else _impacts(event, state)
    common = set.intersection(*(set(i.at_risk) for i in impacts))  # 수하물을 모르면 두 갈래 모두 위험한 것만
    unknown = (len({frozenset(i.at_risk) for i in impacts}) > 1
               or any(i.transfer_time_unknown or calc.exit_unknown(i) for i in impacts))
    return {"flight": event.flight, "flight_id": flight.id,
            "before": event.before.isoformat(), "after": event.after.isoformat(),
            "at_risk": [i for i in impacts[0].at_risk if i in common], "unknown": unknown,
            # 앞 일정에 60분 머문다고 볼 때만 늦는 일정
            "maybe": [i.id for i in state.items if any(i.id in calc.assumed_late(x) for x in impacts)],
            # 계산에 쓴 일정의 판. 채팅으로 옮긴 일정도 그 뒤에 다시 계산했으면 위험으로 답한다
            "revisions": {i.id: i.revision for i in state.items if i.id in common}}


def _assess_weather(s: dict, event: Event) -> Decision:
    """알림·실행 기록과 별개로 이동 제한과 시간 대안의 근거를 갱신한다."""
    decision = weather.handle(event, s["state"])
    if decision.decision in ("intervene", "silent_duplicate") and decision.weather:
        for advice in decision.weather:
            s.setdefault("rain_advice", {})[advice.item_id] = advice.model_dump(mode="json")
    return decision


def _certain_risk(impact) -> Decision:
    """공항에서 나오는 시간을 몰라 이동편은 고르지 못하지만, 바로 나와도 늦는 일정은 알린다."""
    return Decision(decision="intervene", reason=" · ".join(impact.calc_steps[1:]), impact=impact, at_risk=impact.at_risk)


def _decide(s: dict, event: Event, state: TripState, gate: dict) -> Decision:
    """관문 뒤 판정: 규칙 또는 에이전트(모델). 모델 오류는 _process가 이 이벤트의 보류로 바꾼다."""
    if not gate["pass"]:
        if gate.get("impact"):
            # 일정을 바꾸면 남은 위험을 다시 본다(_recalculate)
            s.setdefault("unavailable", set()).add(event.event_id)
            s.setdefault("events", {})[event.event_id] = event
            if gate["impact"].at_risk:
                return _certain_risk(gate["impact"])
        return Decision(decision=gate["decision"], reason=gate["reason"])
    if event.type == "user_answer" and s["mode"] == "cached":
        return agent.run(event, state, "cached", fallback_ground=True)
    if s.get("restoring"):
        d = agent.ask_if_needed(event, state) if isinstance(s.get("saved_question"), trip_history.BaggageQuestion) else None
        if not d:
            tools_read.register_event(event)
            d = agent.personalized_ground(event, state) or Decision(decision="hold", reason="최신 항공편 확인 필요")
            if not d.proposal:
                s.setdefault("unavailable", set()).add(event.event_id)
        return d
    if s.get("gmail") and event.type == "flight_arrival_changed" and event.source in ("email", "kac"):
        return decide(event, state, s["mode"])
    if s.get("personalized") and s["mode"] == "cached" and event.type == "flight_arrival_changed":
        d = agent.run(event, state, "cached", personalize_ground=True)
        if d.decision == "hold" and d.alternatives and not any(a.passed for a in d.alternatives):
            s.setdefault("unavailable", set()).add(event.event_id)
        return d
    return agent.run(event, state, s["mode"])


def _expired_ride(s: dict, event: Event) -> Decision | None:
    """출발 시각이 지난 이동편을 승인하거나 대신 고르면 제안을 만료하고 보류한다. 버튼과 채팅 승인이 모두 지난다."""
    if not s.get("gmail") or not (event.type == "user_approved" or getattr(event, "chosen_instead", None)):
        return None
    proposal = find_proposal(s["state"], event.proposal_ref)
    if not proposal or proposal.alternative_id.startswith("ALT-FLIGHT-"):
        return None
    if proposal.status == "expired":  # 다시 눌러도 같은 이유로 답한다
        return Decision(decision="hold", reason=ground_rides.DEPARTED)
    if proposal.status != "pending_approval":
        return None
    notice = s["events"].get(proposal.source_event_id)
    if not notice or not ground_rides.departed(calc.propagate_delay(s["state"], notice)):
        return None
    move(proposal, "status", "expired")
    return Decision(decision="hold", reason=ground_rides.DEPARTED)


def _judged_steps(s: dict) -> list[tuple[dict, str]]:
    """판단 단계와 그 근거 소식의 id. 답을 듣고 다시 판단했으면 질문 단계 대신 답 단계를 원래 소식에 잇는다."""
    resumed = s.get("resumed", {})
    return [(step, resumed.get(step["after_event"], step["after_event"])) for step in s["steps"]
            if step["after_event"] not in resumed.values()]


def _process(s: dict, event: Event, *, personal=False, saved_plan=None) -> Decision:
    """runner.replay의 이벤트 한 건 처리와 같은 순서: 동행 채널 필터 / 관문 → 에이전트."""
    # shortcut: runner.replay 루프 안의 분기를 옮겨 둠, runner에 '이벤트 한 건 처리' 함수가 생기면 그걸 부른다
    state = s["state"]
    context = plan = None
    paid = s["mode"] != "cached" and event.source not in ("weather", "slack")  # 날씨·Slack은 유료 모델을 부르지 않는다(X4c)
    if paid and _used_today() >= DAILY_LLM_CALLS:  # 이벤트마다 호출 전에 본다: 넘쳐도 이벤트 하나(최대 12회)까지
        raise HTTPException(429, f"오늘 실제 모델 호출 상한({DAILY_LLM_CALLS}회)에 닿았습니다. 시연 암호 없이 부르면 녹화 재생으로 동작합니다.")
    if event.source == "weather":
        d = _assess_weather(s, event)
        if getattr(event, "weather_item", None):
            # 실시간 예보는 시연 녹화의 단계 번호와 승인 순서를 바꾸지 않는다.
            if d.decision == "silent_duplicate":
                # 감시 카드는 최신 수치로 갱신하되 같은 알림을 다시 쌓지 않는다.
                return d
            history = s.setdefault("weather_log", [])
            last = next((row for row in reversed(history) if row["item_id"] == event.weather_item), None)
            if (last and last["source_record_id"] == event.source_record_id
                    and last["reason"] == d.reason and last["decision"] == d.decision):
                # 다른 일정으로 충돌을 재검사했어도 같은 예보·같은 추천을 다시 알리지 않는다.
                return d
            history.append({"event_id": event.event_id, "item_id": event.weather_item,
                            "source_record_id": event.source_record_id, "source": "Open-Meteo",
                            "checked": event.forecast["issued_at"], "at": event.occurred_at.isoformat(),
                            "decision": d.decision, "reason": d.reason, "tool_calls": d.tool_calls,
                            "llm_calls": d.llm_calls, "body": event.body, "shown": shown(state, event, d)})
            del history[:-24]
        # 실시간 예보는 추천 카드가 대신한다. 같은 내용을 대화 글로 또 남기지 않는다
        if (d.decision == "intervene" and d.weather and "chat" in s and not s.get("restoring") and not getattr(event, "weather_item", None)
                and not (s["chat"] and s["chat"][-1].get("card"))):
            items = {i.id: i for i in state.items}
            open_names = [a.name for a in d.weather if a.item_id in items
                          and not indoor_chat._restricted(state, items[a.item_id], a.start, event.occurred_at)]
            hint = ""
            if open_names:
                # 이동이 보류된 일정에는 실내 장소를 권하지 않는다. 일부만 가능하면 그 일정을 짚는다.
                hint = "".join(f"\n‘{name} 실내 대안 보여줘’라고 요청하면 대안을 확인할 수 있어요." for name in open_names)
            _say(s, "assistant", d.reason + hint)
        if getattr(event, "weather_item", None):
            return d
    elif event.source == "slack":
        d = channel_filter.handle(event, state)
        if channel_filter.changes(state) and getattr(event, "channel", None):
            replay = s.setdefault("slack_replay", {"channel": event.channel, "proofs": {}})
            if event.channel == replay["channel"]:
                replay["proofs"][event.event_id] = slack_evidence.evidence(event, d, channel_filter.changes(state))
    else:
        if s.get("gmail") and is_new(event, state):  # 미확인 발신자·중복·과거 소식으로 조회하거나 후보를 바꾸지 않는다
            ground_rides.refresh(state, event)  # 관문의 체크인 위험 계산에도 실제 이동 시간이 필요하다
        gate = gate_in(event, state)
        if personal:
            context = gmail_priority.inputs(event, state, gate)
        if (event.type == "flight_cancelled" and (s.get("gmail") or airport_taxi.available(s))
                and event.source in ("email", "kac") and event.sender_verified and event.before
                and (flight := resolve_flight(state, event))):
            s.setdefault("cancelled_arrivals", set()).add(flight.id)
        if s.get("gmail") and event.type == "flight_cancelled":
            for p in pending_for_flight(event, state):
                withdraw(state, p.proposal_id)
        try:
            d = _expired_ride(s, event) or _decide(s, event, state, gate)
        except CacheMiss:  # 녹화 재생인데 이 이벤트의 녹화가 없다(X3d): 요청 전체를 실패시키지 않고 이 이벤트만 보류
            d = Decision(decision="hold", reason="녹화된 모델 응답이 없어 보류해요(유료 호출 없음)")
        except agent.provider_errors():  # 모델 제공자 오류·시간 초과(X8): 이 이벤트만 보류
            d = Decision(decision="hold", reason="모델 호출이 실패해 보류해요. 같은 편의 다음 소식이 오면 다시 판정해요")
    if paid:
        # 기본 판단만 여기서 집계한다. 우선 판단은 _gmail_priority에서 남은 한도를 선점·정산한다.
        with _budget_lock:
            _used_today()
            _USED["calls"] += d.llm_calls
    if context and not d.proposal:
        # 같은 소식에 승인 카드가 있으면 별도 조치를 권하지 않는다. 늦은 워커 결과도 연결하지 않는다.
        plan = saved_plan
        if not plan and s.get("gmail_watch", {}).get("status") not in ("active", "retry", "unavailable"):
            plan = _gmail_priority(context)
        # 원문은 세션에 남기지 않는다. 탭의 조회가 Push 처리보다 앞서면 저장 결과만 나중에 연결한다.
        summary = event.model_copy(update={"body": context["notice"]["evidence"], "sender": "항공사"})
        s.setdefault("gmail_priorities", {})[event.source_record_id] = (summary, plan)
    if plan:
        # 모델은 우선 조치만 정한다. 결항·시간 미확인 보류와 승인 상태를 바꾸지 않는다.
        guidance = gmail_priority.advice(context, plan)
        d.reason += " · " + guidance
        if not saved_plan:
            d.llm_calls += plan["calls"]
            d.tool_calls.extend(plan["tools"])
    source = event  # 제안의 근거 소식. 질문에 답해 다시 판단했으면 답이 아니라 원래 지연 소식이다
    if event.type == "user_answer":
        asked = next((n for n in reversed(state.notified) if n.get("question") == getattr(event, "field", None)), {})
        if asked.get("event") and d.decision == "intervene":
            source = Event.model_validate(asked["event"])
            s.setdefault("resumed", {})[event.event_id] = source.event_id
    if d.decision == "intervene" and not d.proposal and no_meeting_route(d.alternatives):
        s.setdefault("unavailable", set()).add(source.event_id)
        s.setdefault("events", {})[source.event_id] = source
    if d.proposal:
        if "records" in s:
            # 같은 예제의 같은 이벤트라도 새 제안은 이전 승인·거절 요청과 구분한다.
            d.proposal.proposal_id = f"PRP-{uuid.uuid4().hex}"
            s["events"][source.event_id] = source
        for old in state.proposals:  # 같은 편의 새 소식으로 다시 추천했다: 승인할 수 없게 된 이전 제안은 내린다
            if old.status == "pending_approval" and recheck(old, state)["changed"]:
                withdraw(state, old.proposal_id)
        state.proposals.append(d.proposal)
    s["steps"].append({
        "after_event": event.event_id, "decision": d.decision, "reason": d.reason,
        "proposal_status": d.proposal.status if d.proposal else None, "llm_calls": d.llm_calls,
        "shown": _shown(s, state, event, d),
        **({"personalized": _taste(state)} if s.get("gmail") and d.proposal else {}),
        **({"gmail_priority": {"status": plan["status"], "choice": plan["choice"],
                               "calls": plan["calls"], "tools": plan["tools"],
                               **({"error": plan["error"]} if "error" in plan else {}),
                               "origin": "watch" if saved_plan else "tab"}} if plan else {}),
        # 챗봇 상태 답용 도착 변경 요약: 지연이 와도 예약 상태는 그대로라 이것으로 알린다
        **({"news": {**news, **({"user_confirmed": True} if getattr(event, "user_confirmed", False) else {})}}
           if (news := _news(state, event, d)) else {}),
        # Gmail로 만든 여행은 녹화 기록이 없어, 화면이 이 소식을 그릴 수 있게 이벤트 요약을 함께 둔다(원문 제외)
        **({"event": event.model_dump(mode="json", include={"event_id", "source", "source_record_id", "trip_id", "type",
                                                             "flight", "before", "after", "tz", "occurred_at", "item"})}
           if s.get("gmail") and event.source != "user" else {}),
    })
    if d.decision == "silent_no_impact" and news and news.get("after"):
        # 지금은 늦는 일정이 없어도, 나중에 추가하거나 옮긴 일정은 늦을 수 있다(_recalculate_after_chat_edit)
        s.setdefault("quiet", set()).add(event.event_id)
        s.setdefault("events", {})[event.event_id] = event
    alerts.update(s.setdefault("alerts", []), state, event, d)
    if (s.get("gmail") and "chat" in s and event.type == "flight_arrival_changed" and event.sender_verified
            and d.decision != "silent_duplicate"
            and (moves := reschedule.announce(s, _now(s)))):
        # 지킬 수 없게 된 약속은 묻기 전에 새 시각을 먼저 제안한다. 일정은 카드를 승인할 때만 바뀐다
        _save_chat_card(s, moves["card"], None)
        _say(s, "assistant", moves["reply"], **({"card": moves["card"]} if moves["card"] else {}))
    return d


def _period(start: date | None, end: date | None) -> tuple[date, date] | None:
    """사용자가 정한 여행 기간. 둘 다 있어야 쓰고, 순서가 틀리거나 너무 길면 거절한다."""
    if start is None and end is None:
        return None
    if start is None or end is None or end < start or (end - start).days > 60:
        raise HTTPException(422, "여행 기간을 확인해 주세요. 시작일과 종료일을 60일 이내로 골라 주세요.")
    return start, end


def _bookings(demo_key: str | None, period: tuple[date, date] | None = None) -> tuple[list[dict], list]:
    """Gmail 메일함의 예약 카드와 그 메일. 예제 메일로 대신하지 않는다: Gmail이 연결되지 않았으면 503.
    period: 사용자가 정한 여행 기간."""
    if not gmail_api.trip_enabled():
        raise HTTPException(503, "Gmail이 연결되지 않아 예약 메일을 읽을 수 없어요.")
    return gmail_api.booking_cards(_gmail_mode(demo_key), period)


_CHECK = "-CHECK"  # 이어지지 않은 공지의 확인 요청. 뒤에 이어지면 화면에서 내린다


def _gmail_news(s: dict, demo_key: str | None, mails=None, *, detected=(), plans=None) -> None:
    """Gmail로 만든 여행의 미처리 소식을 관문으로 보낸다."""
    if not s.get("gmail") or s.get("finished_at"):
        return
    seen = s.setdefault("gmail_seen", set())
    closed = {p.source_event_id for p in s["state"].proposals if p.status != "pending_approval"}
    events = gmail_api.news(s) if mails is None else gmail_api.news(s, mails=mails)
    chains = s.setdefault("gmail_chains", notice_chain.Chains())
    waiting = set(chains.unclear)
    for event in chain(detected, events):
        plan = (plans or {}).get(event.source_record_id)
        if plan and (saved := s.get("gmail_priorities", {}).get(event.source_record_id)) and not saved[1]:
            s["gmail_priorities"][event.source_record_id] = (saved[0], plan)
        # 끝난 제안의 공지도 이어 보기에는 넣는다. 빼면 뒤 공지가 끊겨 지금 추천까지 사라진다
        if event.source_record_id in seen or event.event_id in closed and not notice_chain.linkable(event):
            seen.add(event.source_record_id)
            continue
        if mails is not None and event.source == "email" and not event.sender_verified:
            # 서버 감지가 넘긴 등록 안 된 발신자의 소식: 관문에 보내지 않고 묻는다
            seen.add(event.source_record_id)
            flight = resolve_flight(s["state"], event)
            if not flight or not (event := flight_check.ask_event(s, flight, event)):
                continue
        if mails is not None and event.source == "email" and (flight := resolve_flight(s["state"], event)):
            flight_check.official(s, flight.id, event)
        if (mails is not None and event.type in ("flight_arrival_changed", "flight_cancelled") and event.before
                and (flight := resolve_flight(s["state"], event))
                and flight.id in s.get("cancelled_arrivals", set())):
            seen.add(event.source_record_id)
            continue
        mail, flight = event, resolve_flight(s["state"], event) if notice_chain.linkable(event) else None
        if flight:
            old = chains.adopted.get(flight.id)
            event = chains.add(flight.id, parse_aware(flight.arrive), mail)
            if event is None or event.event_id in closed:
                seen.add(mail.source_record_id)
                continue
            plan = (plans or {}).get(event.source_record_id)
        s["mode"] = "cached" if mails is not None else _gmail_mode(demo_key)
        try:
            _process(s, event, personal=mails is not None, saved_plan=plan)
        except HTTPException:  # 하루 호출 상한: 메일은 남겨 두고 다음 요청에서 다시 처리한다
            if flight:
                chains.undo(flight.id, mail, old)
            return
        seen.add(mail.source_record_id)
        if event.type == "vendor_reply" and event.item and event.body:
            # 업체 회신의 확정 시각·대안 시각·취소는 일정 맞추기로도 본다(문의 카드 판단은 위에서 그대로)
            notice = booking_sync.update_notice(event.body, s["state"], s.setdefault("provenance", {}), event.occurred_at,
                                                event.event_id, item_id=event.item, source="vendor_reply")
            if notice is not None and not (notice.kind in ("time_change", "place_change")
                                           and vendor_replies.change_request(event.body)):
                s.setdefault("booking_notices", []).append(notice)
    # 재시작하면 처리 기록이 비어, 철회된 추천의 공지도 위에서 건너뛴다. 그 공지가 아직 최신 도착 시각이면 다시 처리한다
    decided = {p.source_event_id for p in s["state"].proposals if p.status != "withdrawn"}
    handled = {n.get("event_id") for n in s["state"].notified} | decided
    for flight_id, event in list(chains.adopted.items()):
        if (event.event_id in closed - handled
                and flight_id not in chains.unclear | s.get("cancelled_arrivals", set())):
            s["mode"] = "cached" if mails is not None else _gmail_mode(demo_key)
            try:
                _process(s, event, personal=mails is not None, saved_plan=(plans or {}).get(event.source_record_id))
            except HTTPException:  # 하루 호출 상한: 다음 요청에서 다시 처리한다
                return
    for flight_id in sorted(chains.unclear - waiting - s.get("cancelled_arrivals", set())):
        # 이번에 읽은 메일을 모두 이어 봐도 시각을 정하지 못했다: 이전 시각으로 안심시키지 않고 확인을 요청한다
        last = max(chains.notices[flight_id].values(), key=lambda e: e.occurred_at)
        _process(s, last.model_copy(update={"type": "flight_change_unclear", "event_id": last.event_id + _CHECK}))
    _booking_sync(s, gmail_api.booking_notices(s, _gmail_mode(demo_key)))
    if unread := s.pop("booking_unread", None):
        names = ", ".join(f"'{trip_history.clean(subject)[:40]}'" for subject in unread)
        _say(s, "assistant", f"메일 {len(unread)}통을 자동으로 읽지 못했어요: {names}. "
             "메일을 직접 확인하고, 예약이 새로 생겼거나 바뀌었으면 일정에 반영해 주세요.", external=True)


def _booking_card(suggestion: booking_sync.Suggestion) -> dict:
    buttons = (["같은 예약이에요", "다른 예약이에요"] if suggestion.action == "same_item"
               else ["앱 일정에 반영", "취소"])
    return {"text": suggestion.text, "action": {"type": "booking_sync", "kind": suggestion.action},
            "buttons": buttons}


def _booking_flight_note(s, suggestion):
    """제안된 시각을 이 일정에 앞선 항공편의 최신 도착 시각과 비교한다."""
    if suggestion.action == "bulk":
        return "".join(dict.fromkeys(_booking_flight_note(s, p) for p in suggestion.extra["parts"]))
    if suggestion.action not in ("update", "restore", "offer") or not suggestion.value:
        return ""
    state, chains = s["state"], s.get("gmail_chains")
    zone = ZoneInfo(state.tz)
    when = parse_aware(suggestion.value).astimezone(zone)
    # 승인 전에는 원본을 건드리지 않고, 제안한 날짜·시각으로 연결되는 항공편을 찾는다.
    item = next((i for i in state.items if i.id == suggestion.item_id), None)
    if not item or item.type == "flight":
        return ""
    changes = {booking_sync.field_of(item): suggestion.value}
    if suggestion.action == "restore":
        changes["status"] = "booked"
    proposed = item.model_copy(update=changes)
    preview = state.model_copy(update={"items": [proposed if i is item else i for i in state.items]})
    for flight in state.items:
        if flight.type != "flight" or not getattr(flight, "arrive", None) or not getattr(flight, "flight", None):
            continue
        adopted = chains and chains.adopted.get(flight.id)
        after = adopted.after if adopted else parse_aware(schedule._latest_after(state, flight))
        news = {"flight_id": flight.id, "after": after.isoformat()}
        if not gmail_priority.related(preview, news, suggestion.item_id, overnight_hotel=True):
            continue
        if flight.id in s.get("cancelled_arrivals", ()) or flight.status == "cancelled":
            return f"\n{flight.flight} 결항으로 변경한 일정에 갈 수 있는지 다시 확인해 주세요."
        if chains and flight.id in chains.unclear:
            return f"\n{flight.flight} 도착 시각이 불확실해요. 항공사 안내를 먼저 확인해 주세요."
        if after == parse_aware(flight.arrive):
            continue
        arrival = after.astimezone(zone)
        label = f"\n{flight.flight} 도착 예정 {arrival:%m/%d %H:%M}."
        if arrival >= when:
            return f"{label} {when:%m/%d %H:%M}까지 가기 어려워요. 업체에 다시 확인해 주세요."
        return f"{label} 수하물과 이동 시간을 확인해 주세요."
    return ""


def _show_booking(s, suggestion, note):
    card = _booking_card(suggestion)
    card["text"] += note
    card["text"] += booking_sync.preview(s["state"], s["provenance"], suggestion, _now(s))
    _save_chat_card(s, card, None)
    cid = card["card_id"]
    s["cards"][cid]["_flight_note"] = note
    s["booking_suggestions"][cid] = suggestion
    _say(s, "assistant", card["text"], card=card, external=True)


def _refresh_booking(s, cid, suggestion):
    """여행 버전이 그대로여도 도착 정보가 달라지면 이전 승인 버튼을 폐기한다."""
    card = s["cards"].get(cid)
    if not card:
        return False
    note = _booking_flight_note(s, suggestion)
    if card.get("_flight_note", "") == note:
        return False
    s["cards"].pop(cid)
    s["booking_suggestions"].pop(cid)
    for msg in s["chat"]:
        if (msg.get("card") or {}).get("card_id") == cid:
            msg.pop("card")
            msg["text"] = "항공편 소식이 바뀌어 이전 제안을 닫았어요. 새 카드를 확인해 주세요."
    _show_booking(s, suggestion, note)
    return True


def _booking_sync(s: dict, notices: list) -> None:
    """예약 소식 → 판정 → 확인 카드(docs/schedule-sources-scenarios.md). 앱 일정은 승인할 때만 바뀐다.
    같은 예약에 새 소식이 오면 그 예약의 이전 카드는 닫는다(H1: 예전 카드를 승인해 옛 값이 들어가지 않게)."""
    provenance = s.setdefault("provenance", {})
    seen = s.setdefault("booking_seen", set())
    declined = s.setdefault("booking_declined", {})
    pending = s.setdefault("booking_suggestions", {})
    state = s["state"]

    def close(card_id: str) -> booking_sync.Suggestion:
        s["cards"].pop(card_id, None)
        return pending.pop(card_id)

    existing = list(pending.items())
    for cid, old in existing:
        if vendor_replies.invalidated(s, old):
            close(cid)
            for msg in s["chat"]:
                if (msg.get("card") or {}).get("card_id") == cid:
                    msg.pop("card")
                    msg["text"] = "업체가 해당 시각은 불가능하다고 알려와 변경 제안을 닫았어요. 일정은 그대로예요."

    for notice in notices:
        if notice.event_id in seen:
            continue
        seen.add(notice.event_id)
        suggestion = booking_sync.plan(notice, state, provenance, _now(s))
        if vendor_replies.invalidated(s, suggestion):
            continue
        if not notice.verified:
            # 등록 안 된 발신자: 출처로 남기거나 등록 업체의 카드를 밀어내지 않고, 카드로 묻기만 한다
            if not suggestion.needs_card or any(old.item_id == suggestion.item_id and old.notice and old.notice.verified
                                                or old.action == "bulk" for old in pending.values()):
                continue
            suggestion.text += " 등록되지 않은 발신자의 메일이에요. 업체에 확인한 뒤 승인해 주세요."
        if suggestion.action == "merge":
            booking_sync.settle(provenance, suggestion)
            continue
        if suggestion.needs_card and booking_sync.key(suggestion) in declined:
            continue  # 거절한 카드와 같은 내용(H9)
        if suggestion.needs_card and suggestion.item_id:
            for old_id in [cid for cid, old in pending.items() if old.item_id == suggestion.item_id]:
                verdict, suggestion = booking_sync.pair(pending[old_id], suggestion, state.tz)
                if verdict == "keep":  # 이전 카드에 안내만 덧붙였다(H2)
                    s["cards"][old_id]["text"] = suggestion.text
                    break
                close(old_id)
            else:
                verdict = "replace"
            if verdict == "keep":
                continue
        if (days := booking_sync.shift_days(suggestion, state)) is not None:
            # 다른 예약도 같은 날 수만큼 옮겨졌다고 떠 있으면 한 번에 묻는다(H12)
            same = [cid for cid, old in pending.items()
                    if old.item_id != suggestion.item_id and booking_sync.shift_days(old, state) == days]
            same += [cid for cid, old in pending.items() if old.action == "bulk" and old.extra["days"] == days]
            if same:
                parts = []
                for cid in same:
                    old = close(cid)
                    parts += old.extra["parts"] if old.action == "bulk" else [old]
                suggestion = booking_sync.bulk([*parts, suggestion], days, state)
        if suggestion.action == "notify":
            _say(s, "assistant", suggestion.text, external=True)
            continue
        if not suggestion.needs_card:
            continue
        _show_booking(s, suggestion, _booking_flight_note(s, suggestion))
    for cid, suggestion in existing:
        _refresh_booking(s, cid, suggestion)


def _touch(s: dict, before, source: str = "user") -> None:
    """사용자가 직접 바꾼 일정의 출처(누가·언제)를 남긴다. 나중에 온 예약 메일은 이 기록과 비교한다."""
    provenance, now = s.setdefault("provenance", {}), _now(s)
    old = {i.id: i for i in before.items}
    for item in s["state"].items:
        prev = old.get(item.id)
        if prev is not None and prev.revision == item.revision:
            continue
        cancelled = item.status == "cancelled" and (prev is None or prev.status != "cancelled")
        booking_sync.remember(provenance, item.id, source, now, f"{source}:{item.id}@r{item.revision}",
                              status_by=source if cancelled else None, status="cancelled" if cancelled else None)


@lru_cache(maxsize=1)
def _booking_records() -> tuple[list[dict], list, str | None]:
    """시연 시나리오(?demo) 여행의 챗봇 근거: 예제 예약 메일과 그 분류 결과(#113). 예약 가져오기(/bookings)에는 쓰지 않는다."""
    path = ROOT / "frontend" / "public" / "records" / "bookings.json"
    if not path.exists():
        return [], [], None
    data = json.loads(path.read_text(encoding="utf-8"))
    return data["cards"], read_folder(), data.get("trip_id")


def _initialize(s: dict, scenario_id: str, demo_key: str | None, memory: trip_memory.Memory | None = None,
                archive: trip_history.Itinerary | None = None):
    if scenario_id == "custom":
        if archive is None:
            raise HTTPException(422, "새 여행은 여행 목록에서 만들어 주세요.")
        state, events = load_trip_state(), []
        state.traveler.pop("food_taste", None)
    else:
        state, events = load_scenario_inputs(scenario_id)
        # 승인 뒤의 Slack 대화는 여기서 처리하지 않고, 화면에서 예제 채널 감지를 시작하면 차례로 들려준다(S34)
        answered = next((i for i, e in enumerate(events) if e.source == "user"), len(events))
        s["slack_talk"] = tuple(e for e in events[answered:] if e.source == "slack")
    if archive:
        try:
            archive.restore(state)
        except (ValueError, KeyError, TypeError):
            raise HTTPException(503, "저장된 일정 형식을 확인해 주세요.") from None
        if archive.bookings and not s.get("finished_at"):
            archive.bookings.restore(s)
        if archive.place_taxi:
            s["place_taxi"] = archive.place_taxi
        if archive.airport_taxi:
            s["airport_taxi"] = archive.airport_taxi
            if archive.taxi_arrival and archive.taxi_arrival.flight_id == archive.airport_taxi.flight_id:
                s["taxi_arrival"] = archive.taxi_arrival
                if archive.taxi_arrival.cancelled:
                    s.setdefault("cancelled_arrivals", set()).add(archive.taxi_arrival.flight_id)
        clock = archive.clock or ("live" if scenario_id == "custom" else "demo")
        s.update(label=archive.label, named=archive.named, trip_start=archive.start, scenario_time=archive.scenario_time, approved=archive.approved, clock=clock,
                 saved_ride=archive.ride)
        if clock == "demo" and archive.baggage_question:
            question = archive.baggage_question
            if (question == "expired" or not events or events[0].occurred_at > archive.scenario_time
                    or trip_history.BaggageQuestion.reference(state, events[0]) != question):
                # 정정·결항·예약 교체 후에는 첫 지연을 다시 계산해 제안을 되살리지 않는다.
                s["saved_question"], events = "expired", []
            else:
                s["saved_question"] = question
        if clock == "gmail" and not s["finished_at"]:
            s["gmail"] = True
            s["vendor_links"] = archive.vendor_links
            # 복원 중에는 공용 수신함을 열지 않는다. 저장한 항공편으로 공항 감시를 이어간다.
            s["gmail_booking"] = personal_gmail.restored_booking(state)
        if not s.get("restoring") and scenario_id != "custom" and not archive.approved:
            # 사용자가 명시적으로 시연을 다시 시작한 경우에만 새 요청으로 본다.
            state.proposals.clear()
    forecasts = []
    if archive or s.get("restoring"):
        reopening = s.get("restoring")
        s["restoring"] = True
        if not archive and events:
            s["scenario_time"] = events[0].occurred_at
        # 예제 여행은 저장 시점까지 본 예보만 다시 판정한다. 실시간 감시는 재조회 전까지 보류한다.
        if not s["finished_at"] and s.get("clock", "demo") == "demo":
            for event in events:
                if event.source == "user" or event.occurred_at > s["scenario_time"]:
                    break
                if event.source == "weather" and not getattr(event, "weather_item", None):
                    forecasts.append(event)
        # 과거 승인·명령을 실행하지 않는다. 예제의 첫 지연에 한해서만 지상 이동을 새로 계산한다.
        if s.get("approved") or s["finished_at"] or not events or events[0].type != "flight_arrival_changed":
            events = []
        else:
            events = events[:1]
            legacy = not archive or archive.settled is None
            if any(p.source_event_id in (None, events[0].event_id) for p in state.proposals):
                events = []
            elif reopening and legacy and memory and (memory.rejections or memory.cleared):
                # 예전 거절은 원래 사건을 식별할 수 없어 자동으로 다시 제안하지 않는다.
                s["legacy_rejection"] = True
                events = []
    if memory is not None:
        initial = trip_memory.Memory.capture(state)
        # 과거 Gmail의 선택 이력은 읽되, 예제 교통편을 실제 운임 후보로 넣지 않는다.
        memory.restore(state, prior_choices=MODES.keys() if archive and archive.clock == "gmail" else ())
        if not s["finished_at"]:
            prefs.apply_preferences(state, prefs.defaults(scenario_id), s["shared"], s["overrides"])
        s["personalized"] = bool(memory.rejections or memory.cleared or trip_memory.Memory.capture(state) != initial)
        _transport_modes(state)
    cards, mails, trip_id = ([], [], None) if scenario_id == "custom" else _booking_records()
    s.update(scenario_id=scenario_id, mode="cached" if s.get("restoring") else _mode(demo_key), state=state, steps=[], seq=0,
             events={e.event_id: e for e in events}, onboarded=False, chat_options=[],
             chat=[], cards={}, bookings=chat.booking_sources(cards, mails, trip_id, state.trip_id))
    for forecast in forecasts:
        _assess_weather(s, forecast)
    for event in events:
        # 화면에서 응답할 차례가 된 시각까지만 진행한다. 예제의 승인·거절 내용은 쓰지 않는다.
        if not archive:
            s["scenario_time"] = event.occurred_at
        if event.source == "user":
            break  # 승인·거절은 화면·챗봇이 /approve·/reject로 보낸다
        _process(s, event)
    s.pop("restoring", None)
    if archive and _weather is not None:
        weather_monitor.restore(s)
        if s.get("weather_watches"):
            _weather.wake.set()
    s.setdefault("scenario_time", datetime.now(UTC))
    if s.get("personalized"):
        for step in s["steps"]:
            if step["proposal_status"]:
                step["personalized"] = _taste(state)
    s["started"] = monotonic()

    if archive and archive.delay:
        s["active_delay"] = archive.delay.model_dump()


def reset(scenario_id: str = DEFAULT_SCENARIO, demo_key: str | None = None) -> None:
    """키 없는 로컬 시연. 실패하면 직전 여행을 유지한다."""
    load_dotenv()
    s = {}
    old = dict(tools_read._RECORDS)
    tools_read._RECORDS.clear()
    try:
        if scenario_id == "weather-live" and weather_monitor.enabled():
            # 고정 날짜인 S25와 별개로 실제 시계에서 확인하는 로컬용 여행이다.
            state = load_trip_state()
            state.trip_id = f"TRIP-{uuid.uuid4().hex}"
            state.items, state.plan, state.legs, state.alternatives = [], [], [], []
            state.traveler["must_keep"] = []
            s.update(scenario_id=scenario_id, mode="cached", state=state, steps=[], seq=0, events={},
                     onboarded=True, chat_options=[], chat=[], cards={}, bookings=[], started=monotonic())
        else:
            _initialize(s, scenario_id, demo_key)
    except Exception:
        tools_read._RECORDS.clear()
        tools_read._RECORDS.update(old)
        raise
    slack_watch.release(_S)
    _S.clear()
    _S.update(s)


@contextmanager
def _session(request: Request, demo_key: str | None, reset_id: str | None = None, *, require_open=False,
             previous_trip_id: uuid.UUID | None = None, request_id=None, allow_finished=False):
    with _session_body(request, demo_key, reset_id, require_open=require_open, previous_trip_id=previous_trip_id,
                       request_id=request_id, allow_finished=allow_finished) as s:
        yield s


@contextmanager
def _session_body(request: Request, demo_key: str | None, reset_id: str | None = None, *, require_open=False,
                  previous_trip_id: uuid.UUID | None = None, request_id=None, allow_finished=False):
    store = trip_memory.connect(request)
    updates = []
    watch, detected, plans = None, [], {}
    if store:
        request.state.gmail_connected = bool(personal_gmail.token(request, store))
        if gmail_watch.enabled() and request.headers.get("X-Trip-Id"):
            watch, detected = gmail_watch.snapshot(gmail_watch.key(store, trip_memory.requested_trip(request)),
                                                   store.google_email, plans=plans)
            request.state.watch_owner = store.google_email
            request.state.watch_key = gmail_watch.key(store, trip_memory.requested_trip(request))
        with _LOCK:
            # 서버 감지 중에는 탭의 정기 조회도 누락 복구용으로만 남긴다.
            interval = 300 if watch and watch["status"] == "active" else 60
            poll = trip_memory.reserve_gmail_poll(store, request, monotonic(), interval=interval)
        if poll:
            try:
                updates = _read_notices(personal_gmail.inbox(request, store, news=poll), poll.trip)
            except HTTPException as exc:
                poll = None
                # 메일 권한은 탭마다 다르다. 해당 응답에만 표시하고 일정은 계속 연다.
                request.state.gmail_error = "reconnect" if exc.status_code == 403 else "unavailable"
    with _LOCK:
        if store is None:
            _check_local_owner(request)
            if require_open and not _S:
                raise HTTPException(412, "먼저 여행을 열어 주세요.")
            if reset_id is not None or not _S:
                reset(reset_id or DEFAULT_SCENARIO, demo_key)
            _gmail_news(_S, demo_key)
            yield _S
            if watch := _S.get("slack_watch"):
                watch.update(_S["state"])
            return

        def initialize(s, sid, memory, archive):
            s["restoring"] = reset_id is None
            _initialize(s, sid, demo_key, memory, archive)

        with trip_memory.journey(store, request, reset_id, None if require_open else initialize,
                                 request_id=request_id, allow_finished=allow_finished) as s:
            if s.pop("refresh_preferences", False):
                _refresh_preferences(s)
            if s.get("gmail") and not s.get("finished_at"):
                if poll:
                    s["gmail_checked"] = not getattr(request.state, "gmail_error", None)
                if watch:
                    s["gmail_watch"] = watch
                else:
                    s.pop("gmail_watch", None)
                applicable = [e for e in detected if resolve_flight(s["state"], e)]
                _gmail_news(s, demo_key, updates, detected=applicable, plans=plans)
                if poll and poll.skipped:
                    s.setdefault("gmail_seen", set()).update(poll.skipped)
            if "saved_turn" in s or "restored_turn" in s:
                chat_resume.open_turn(s, _now(s), _save_chat_card)
            yield s
        if previous_trip_id and reset_id and str(previous_trip_id) != s["instance_id"]:
            trip_memory.release_custom_watch(store, previous_trip_id)


def _now(s: dict) -> datetime:
    """직접 만든 여행과 Gmail은 현지 시계, 예제는 시연 시작 후 경과 시간을 쓴다."""
    if s.get("clock") in ("live", "gmail"):
        return datetime.now(ZoneInfo(s["state"].tz))
    if "scenario_time" in s:
        return s["scenario_time"] + timedelta(seconds=monotonic() - s["started"])
    return datetime.now(UTC)


def _user_event(s: dict, type_: str, **fields) -> Decision:
    """화면의 버튼을 시나리오의 사용자 이벤트(user_approved·user_rejected)와 같은 모양으로 만든다."""
    if ("instance_id" in s and type_ in ("user_approved", "user_rejected")
            and not any(p.proposal_id == fields.get("proposal_ref") for p in s["state"].proposals)):
        raise HTTPException(404, "이 여행의 제안을 찾을 수 없어요.")
    s["seq"] += 1
    rid = f"api-{s['seq']}"
    now = _now(s)
    event = Event(event_id=f"API-{s['seq']}", source="user", source_record_id=rid, type=type_,
                  trip_id=s["state"].trip_id, tz=s["state"].tz, occurred_at=now, **fields)
    previous_bag = s["state"].traveler.get("checked_bag")
    decision = _process(s, event)
    if (type_ == "user_answer" and fields.get("field") == "traveler.checked_bag" and "instance_id" in s
            and previous_bag is None and s["state"].traveler.get("checked_bag") is not None):
        s["overrides"].add("checked_bag")
    if decision.decision == "apply_approved" and s["scenario_id"] in DEMO_REPLY_SCENARIOS:
        proposal = find_proposal(s["state"], event.proposal_ref)  # 화면은 "first_proposal"을 보낸다
        for item in s["state"].items:
            if (item.id == "CAR-1" and getattr(item, "vendor_status", None) == "waiting"
                    and item.vendor_proposal_id == proposal.proposal_id and not getattr(item, "vendor_history", None)):
                # 로컬 시연은 초기화 뒤 제안 ID가 같을 수 있어 요청마다 별도 ID를 쓴다.
                item.demo_request_id = uuid.uuid4().hex
    return decision


def _weather_panel(s: dict) -> dict:
    """감시 상태에 일정별 추천을 붙인다. 감시할 일정은 여기서 자동으로 넣는다."""
    if weather_monitor.auto(s) and _weather is not None:
        _weather.wake.set()
    data, picks = weather_monitor.panel(s), s.setdefault("weather_picks", {})
    items = {i.id: i for i in s["state"].items}
    for row in data["watches"]:
        item, advice = items[row["item_id"]], row["advice"]
        if row["status"] != "ok" or not advice or row["unclear"]:  # 야외인지 답하기 전에는 추천하지 않는다
            row["recommend"] = {"key": "", "status": "none", "card": None}
            continue
        # 예보 숫자만 조금 바뀌면 닫은 추천을 다시 띄우지 않는다. 위험 종류·이동 보류·대안 시각이 달라지면 새 추천이다
        basis = [item.id, item.revision, item.at, advice.get("hazards"), advice.get("restrict_travel"), advice.get("suggested_start")]
        key = sha256(json.dumps(basis, default=str).encode()).hexdigest()[:16]
        saved, card = picks.get(item.id), None
        if not saved or saved["key"] != key:
            status = "needed"
        elif (status := saved["status"]) == "pending":
            status = "pending" if monotonic() - saved["since"] < 90 else "expired"
        elif status == "ready":
            stored = s["cards"].get(saved["card_id"])
            fresh = as_utc(_now(s)) <= as_utc(saved["view"]["expires_at"])
            if stored and fresh and indoor_chat._valid(s, stored["_context"], _now(s)):
                card = {"card_id": saved["card_id"], **saved["view"]}
            else:
                status = "expired"
        row["recommend"] = {"key": key, "status": status, "card": card}
    return data


def _resolved_check(s, step):
    event = step.get("event", {})
    return event.get("event_id", "").endswith(_CHECK) and not _unclear_flight(s, Event.model_validate(event))


def _review_rows(s, slack):
    # #355 도착 시각이 그대로면 확인 보류만 해제되고 새 단계가 생기지 않는다.
    current = [step for step in s["steps"] if not _resolved_check(s, step)]
    return change_response.collect({**s, "steps": current}, slack, _now(s))


def _unclear_flight(s: dict, event: Event) -> bool:
    flight = resolve_flight(s["state"], event)
    return bool(flight and "gmail_chains" in s and flight.id in s["gmail_chains"].unclear)


def _flight_updates(s):
    """같은 예약의 최신 유효 소식만 남긴다. 공항 공지도 해당 편의 메일만 대체한다."""
    seen = set()
    for step in reversed(s["steps"]):
        if not step.get("news") or step["decision"] == "silent_duplicate":
            continue
        e = step.get("event", {})
        if e.get("source") not in ("email", "kac"):
            continue
        event = Event.model_validate(e)
        if event.event_id.endswith(_CHECK) and not _unclear_flight(s, event):
            continue
        flight = resolve_flight(s["state"], event)
        if not flight or flight.id in seen:
            continue
        seen.add(flight.id)
        news = dict(step["news"])
        if event.source == "email" and not news.get("unclear"):
            news["flight_id"] = flight.id
            if news.get("before"):
                news["before"] = parse_aware(flight.arrive).isoformat()
            news["warnings"] = gmail_priority.warnings(s["state"], flight, news)
        elif sum(getattr(i, "flight", None) == event.flight for i in s["state"].items) > 1:
            news["flight_id"] = flight.id
        elif news.get("unclear"):
            # 복원한 내부 기록에 ID가 있어도 단일 편명의 확인 필요 응답 형식은 유지한다.
            news.pop("flight_id", None)
        yield event, news


def _gmail_notices(s, monitor):
    notices = []
    unverified = s.get("unverified_flights", {})
    for event, notice in _flight_updates(s):
        if event.source != "email":
            continue
        flight = resolve_flight(s["state"], event)
        if flight and flight.id in unverified and unverified[flight.id].occurred_at <= event.occurred_at:
            del unverified[flight.id]  # 뒤에 온 등록 항공사 메일이 답이 됐다
        if saved := s.get("gmail_priorities", {}).get(event.source_record_id):
            summary, plan = saved
            if context := gmail_priority.inputs(summary, s["state"], {"pass": True}):
                notice["priority"] = gmail_priority.advice(context, plan)
        notices.append(notice)
    if asking := flight_check.rows(s):
        monitor["unverified"] = asking
    if notices:
        monitor["notice"] = notices[0]
    if len(notices) > 1:
        # 기존 화면에는 모든 일정 경고를, 편별 안내에는 그 편의 근거만 준다.
        warnings = {k: v for n in reversed(notices) for k, v in n.get("warnings", {}).items()}
        monitor.update(notices=notices, notice={**notices[0], "warnings": warnings})


def _chat_news(s):
    if s.get("gmail") and "instance_id" in s:
        updates = [news for _, news in _flight_updates(s)]
        if len(updates) > 1:
            return {**updates[0], "flights": updates}
        return updates[0] if updates else None
    return next((step["news"] for step in reversed(s["steps"]) if "news" in step
                 and (not step.get("event", {}).get("event_id", "").endswith(_CHECK)
                      or _unclear_flight(s, Event.model_validate(step["event"])))), None)


def _trip(s: dict) -> dict:
    state = s["state"]
    extra = {}
    if s.get("vendor_links") and not s.get("finished_at") and (replies := vendor_replies.summary(s, _now(s))):
        extra["vendor_replies"] = replies
    if ride := trip_history.approved_ride(s):
        extra["approved_ride"] = ride.model_dump(mode="json")
    if _weather is not None and not s.get("finished_at") and weather_monitor.enabled():
        extra["weather"] = _weather_panel(s)
    if "instance_id" in s:
        end = s.get("finished_at")
        if s.get("gmail") and not end:
            extra["gmail_monitor"] = {"missing": personal_gmail.missing_info(state)}
            watch = s.get("gmail_watch", {})
            has_flight = any(i.type == "flight" and i.status != "cancelled" for i in state.items)
            if has_flight and not s.get("gmail_checked") and not watch.get("checked"):
                extra["gmail_monitor"]["checking"] = True
            if has_flight and gmail_watch.enabled():
                extra["gmail_monitor"]["watch"] = s.get("gmail_watch", {"status": "off"})
            _gmail_notices(s, extra["gmail_monitor"])
        extra.update(instance_id=s["instance_id"], options=trip_memory.Memory.capture(state).options,
                     label=trip_history.Itinerary.capture(s).label,
                     expires_at=(end + trip_history.RETENTION).isoformat() if end else None,
                     shared=s["shared"], shared_revision=s["shared_revision"], overrides=sorted(s["overrides"]))
    if receipt := s.get("airport_taxi"):
        if notice := airport_taxi.saved_notice(s, receipt):
            extra["airport_taxi_notice"] = notice
        else:
            extra["airport_taxi"] = receipt.model_dump(mode="json")
    if airport_taxi.available(s):
        extra["taxi_airports"] = airport_taxi.airports(s)
        if s.get("place_taxi"):
            extra["has_place_taxi"] = True
    if delay := s.get("active_delay"):  # 저장해 두지 않고 지금 일정으로 계산한다: 어느 길로 바뀌어도 옛 위험이 남지 않는다
        extra["delay_impact"] = _delay_ahead(s, _delay_impact(state, delay))
    if "slack_watch" in s or "slack_replay" in s or s.get("slack_plans") or s.get("slack_recovery_error"):
        extra["slack"] = slack_cards.panel(s, _now(s))  # 채팅 질문은 /slack/watch 조회 때만 올린다(대화 순서가 섞이지 않게)
        extra["slack"]["asked"] = len(s.get("slack_asked", []))
    if os.getenv("REROUTE_RESPONSE_AGENT") == "1" and (rows := _review_rows(s, extra.get("slack"))):
        extra["response_review"] = change_response.view(s, rows)
        if extra["response_review"]["status"] == "running" and monotonic() >= s["change_response"]["until"]:
            extra["response_review"]["status"] = "available"
    return {"scenario_id": s["scenario_id"], "mode": s["mode"], "trip_id": state.trip_id, "tz": state.tz,
            "onboarded": s["onboarded"], "traveler": state.traveler,
            **snapshot(state), **extra, "steps": s["steps"], "chat": s["chat"],
            "schedule_log": [{k: v for k, v in entry.items() if k != "before_place"}
                             for entry in getattr(state, "schedule_log", [])],
            "vendor_requests": getattr(state, "vendor_requests", []),
            "alerts": s.get("alerts", [])}


def _answer(s: dict, d: Decision) -> JSONResponse:
    """hold(적용 안 됨)는 409로 돌려 화면이 실패를 구분하게 한다. 본문 형식은 같다."""
    body = {"decision": d.decision, "reason": d.reason, "trip": _trip(s)}
    return JSONResponse(body, status_code=409 if d.decision == "hold" else 200)


class ResetIn(BaseModel):
    scenario_id: str = DEFAULT_SCENARIO
    previous_trip_id: uuid.UUID | None = None


class TaxiConfirm(BaseModel, extra="forbid"):
    quote_id: str = Field(min_length=32, max_length=32)


@app.post("/airport-taxi")
def post_airport_taxi(request: Request, body: airport_taxi.Route | TaxiConfirm) -> JSONResponse:
    """개인 여행에서 사용자가 확인한 편도 구간을 비교·재확인한다."""
    # 다른 탭에서 바꾼 공통 예산과 수하물 설정도 승인 직전에 다시 읽는다.
    with _session(request, None) as s:
        if not airport_taxi.available(s):
            if not s.get("instance_id") and external.public():
                raise HTTPException(403, "개인 여행에서만 조회할 수 있어요.")
            raise HTTPException(412, "진행 중인 개인 여행을 열어 주세요.")
        if isinstance(body, TaxiConfirm):
            result = airport_taxi.review(s, _now(s), ref=body.quote_id)
        else:
            result = airport_taxi.review(s, _now(s), route=body)
        held = result["status"] == "hold" or isinstance(body, TaxiConfirm) and result["status"] != "approved"
        return JSONResponse({**result, "trip": _trip(s)}, status_code=409 if held else 200)


class ApproveIn(BaseModel):
    proposal_id: str = "first_proposal"


class DemoReplyIn(BaseModel, extra="forbid"):
    request_id: str = Field(min_length=32, max_length=32)
    outcome: Literal["confirmed", "declined", "timeout"]


class RejectIn(BaseModel):
    proposal_id: str = "first_proposal"
    reason: Reason = "custom"
    chosen_instead: str | None = None


DemoKey = Header(None, alias="X-Demo-Key")


@app.get("/map-usage")
def get_map_usage() -> dict:
    """시연 전 확인용: 오늘 쓴 지도 호출 수/상한. 세션·여행을 만들지 않는다."""
    return external.usage()


class LocateIn(BaseModel, extra="forbid"):
    item_ids: list[Annotated[str, Field(min_length=1, max_length=120)]] = Field(min_length=1, max_length=3)


@app.post("/trip/locations")
def locate_items(request: Request, body: LocateIn):
    """여행에 저장된 장소만 실시간 조회한다. 검색 결과는 세션과 DB에 쓰지 않는다."""
    store = _personal(request)

    def targets():
        with _LOCK, trip_memory.journey(store, request) as s:
            if not airport_taxi.available(s):
                raise HTTPException(412, "진행 중인 개인 여행에서만 위치를 찾을 수 있어요.")
            return [t for i in s["state"].items if i.id in body.item_ids and (t := map_places.target(s, i))]

    # 외부 호출 동안 전역 잠금을 놓고, 그 사이 장소가 바뀌거나 취소되면 응답에서 뺀다.
    results = {t: map_places.lookup(t) for t in targets()}
    return {"locations": {t.item_id: results[t] for t in targets() if t in results} if results else {}}


class PathsIn(BaseModel, extra="forbid"):
    points: list[tuple[Annotated[float, Field(ge=-90, le=90)], Annotated[float, Field(ge=-180, le=180)]]] = Field(
        min_length=2, max_length=12)


@app.post("/trip/paths")
def post_trip_paths(request: Request, body: PathsIn) -> dict:
    """내 일정 지도: 이어진 두 장소 사이 도로 경로([위도, 경도] 목록). 찾지 못한 구간은 null."""
    # ponytail: 열린 여행만 확인하고 좌표가 그 여행 장소인지는 보지 않는다. 남용은 하루 지도 호출 상한·캐시로 막는다
    with _session(request, None):
        pass
    pts = [{"latitude": lat, "longitude": lng} for lat, lng in body.points]
    segments = [routes.road_segment(a, b) for a, b in pairwise(pts)]
    result = {"paths": [s and s["path"] for s in segments]}
    legs = [s and s["leg"] for s in segments]
    if any(legs):
        result["legs"] = legs
    return result


class ReviewIn(BaseModel):
    key: str = Field(pattern=r"^[0-9a-f]{64}$")
    action: Literal["review", "dismiss"]
    consent: bool = Field(default=False, strict=True)


def _review_changes(rows, demo_key, request):
    """모델 호출 전 한도를 잡고 다른 여행의 요청은 계속 처리한다."""
    reserve = None
    if _mode(demo_key) == "cached":
        # 공개 화면은 시연 키를 보내지 않는다. 로그인한 여행만 기존 루티 한도를 함께 쓴다.
        if (os.getenv("REROUTE_CHAT_LIVE") != "1" or resolve_mode().mode == "cached"
                or not (store := trip_memory.connect(request))):
            return change_response.run(rows)
        reserve = store.reserve_chat_call
    with _budget_lock:
        limit = max(0, min(change_response.MAX_CALLS, DAILY_LLM_CALLS - _used_today()))
        day = _USED["day"]
        _USED["calls"] += limit
    plan = change_response.run(rows, limit, reserve)
    with _budget_lock:
        if day == _USED["day"]:
            _USED["calls"] -= limit - plan["calls"]
    return plan


@app.post("/trip/response")
def review_changes(request: Request, body: ReviewIn, demo_key: str | None = DemoKey) -> dict:
    """한 묶음으로 검토만 한다. 개별 카드의 승인·거절은 각 처리기에서 다시 검증한다."""
    if os.getenv("REROUTE_RESPONSE_AGENT") != "1":
        raise HTTPException(404, "변경 검토가 꺼져 있어요.")
    if body.action == "review" and not body.consent:
        raise HTTPException(422, "이번 검토에 사용할 정보에 동의해 주세요.")

    def current(s):
        slack = slack_cards.panel(s, _now(s)) if "slack_watch" in s or "slack_replay" in s else None
        rows = _review_rows(s, slack)
        if not rows or change_response.fingerprint(s, rows) != body.key:
            raise HTTPException(412, "변경 소식이 달라졌어요. 최신 여행을 확인해 주세요.")
        return rows

    with _session(request, demo_key, require_open=True) as s:
        rows = current(s)
        saved = s.get("change_response", {})
        if body.action == "dismiss":
            s["change_response"] = {"key": body.key, "status": "dismissed"}
            return _trip(s)
        if (saved.get("key") == body.key and saved["status"] != "retry"
                and (saved["status"] != "running" or monotonic() < saved["until"])):
            return _trip(s)
        token = uuid.uuid4().hex
        s["change_response"] = {"key": body.key, "status": "running", "token": token, "until": monotonic() + 60}

    plan = _review_changes(rows, demo_key, request)
    with _session(request, demo_key, require_open=True) as s:
        current(s)
        if s.get("change_response", {}).get("token") != token:
            raise HTTPException(412, "이 검토는 더 이상 유효하지 않아요.")
        s["change_response"] = {"key": body.key, **plan}
        return _trip(s)


@app.get("/trip")
def get_trip(request: Request, demo_key: str | None = DemoKey) -> dict:
    with _session(request, demo_key) as s:
        if place_search.enabled() and not s.get("finished_at") and monotonic() >= s.get("places_relive_at", 0):
            # 여행을 다시 열 때 한 번만 묻는다. 지도에 연결하지 못했을 때만 10분 뒤 다시 묻는다
            s["places_relive_at"] = monotonic() + 600 if place_search.relive(s["state"]) else float("inf")
        data = _trip(s)
        if "gmail_monitor" in data:
            error = getattr(request.state, "gmail_error", None)
            if (not getattr(request.state, "gmail_connected", False)
                    and s.get("gmail_watch", {}).get("status") not in ("active", "retry")):
                error = "reconnect"
            if error:
                data["gmail_monitor"]["error"] = error
        return data


def _fallback_transport(s: dict, proposal, at: datetime) -> str:
    state = s["state"]
    notice = s["events"].get(proposal.source_event_id)
    if not notice and s["scenario_id"] in DEMO_REPLY_SCENARIOS:
        _, events = load_scenario_inputs(s["scenario_id"])
        notice = next((e for e in events if e.event_id == proposal.source_event_id), None)
    if notice:
        impact = calc.propagate_delay(state, notice)
        if depart := impact.new_times.get("airport_exit"):
            impact.new_times["airport_exit"] = max(at, depart)
            options = find_alternatives(state, impact, state.traveler)
            other = next((a for a in options if a.passed and a.id != proposal.alternative_id), None)
            if other:
                name = next(a["name"] for a in state.alternatives if a["id"] == other.id)
                return (f"공항에서 숙소로 이동할 차선책은 {name}예요. 예상 비용 {other.cost:,}원, "
                        f"숙소 도착 예상 {other.arrive:%m/%d %H:%M}. 운행 여부는 확인해 주세요.")
    return "현재 조건에서 확인된 다른 이동편이 없어요. 숙소에 늦은 체크인 가능 여부를 문의해 주세요."


@app.post("/chat/demo-reply")
def demo_reply(request: Request, body: DemoReplyIn) -> JSONResponse:
    """예제에서만 서버의 고정 회신 기록을 재생한다. 사용자 입력으로 발신자나 본문을 만들지 않는다."""
    with _session(request, None, require_open=True) as s:
        state = s["state"]
        car = next((i for i in state.items if i.id == "CAR-1" and i.type == "rental"
                    and getattr(i, "demo_request_id", None) == body.request_id), None)
        if (s["scenario_id"] not in DEMO_REPLY_SCENARIOS or not car or getattr(car, "vendor_status", None) != "waiting"
                or getattr(car, "vendor_history", None) or car.status == "cancelled"):
            raise HTTPException(404, "현재 대기 중인 시연 요청이 없어요.")
        proposal = next((p for p in state.proposals if p.proposal_id == car.vendor_proposal_id
                         and p.status == "approved"), None)
        if not proposal:
            raise HTTPException(404, "승인된 요청을 찾을 수 없어요.")
        sid = {"confirmed": "S1", "declined": "E15", "timeout": "E14"}[body.outcome]
        _, events = load_scenario_inputs(sid)
        event = events[-1].model_copy(update={"proposal_id": proposal.proposal_id})
        now = _now(s)
        if event.item != car.id or event.trip_id != state.trip_id or (
                body.outcome != "timeout" and now >= parse_aware(car.reply_deadline)):
            raise HTTPException(422, "회신 대상이나 시각이 현재 요청과 맞지 않아요.")
        decision = followup.handle_followup(state, event)
        if car.vendor_status == "waiting":
            raise HTTPException(422, decision.reason)
        # 마감 재생 뒤 과거 시각으로 돌아가 승인하지 않도록 시연 시계도 전진시킨다.
        s.update(scenario_time=max(now, event.occurred_at), started=monotonic())
        text = "시연 기록 · " + decision.reason
        if car.vendor_status in ("declined", "timeout"):
            outcome = ("회신 마감까지 답을 받지 못했어요." if car.vendor_status == "timeout"
                       else "업체가 픽업 변경을 거절했어요.")
            text = f"시연 기록 · {outcome} 픽업 시간은 그대로예요.\n" + _fallback_transport(s, proposal, s["scenario_time"])
        s["cards"] = {k: c for k, c in s["cards"].items()
                      if c["action"].get("item_id") != car.id and not c.get("_delay")}
        _say(s, "assistant", text)
        return JSONResponse({"reply": text, "trip": _trip(s), "llm_calls": 0})


class WeatherIn(BaseModel, extra="forbid"):
    action: Literal["start", "outdoor", "indoor"]  # 루티의 질문에 대한 답: 지역(start), 야외인지 실내인지. 끄기는 없다
    item_id: str
    area: str = ""
    trip_key: str | None = None


@app.get("/weather/watch")
def get_weather_watch(request: Request):
    if _weather is None or not weather_monitor.enabled():
        raise HTTPException(404, "실시간 날씨 감지가 꺼져 있어요.")
    with _session(request, None, require_open=True) as s:
        return _weather_panel(s)


@app.post("/weather/watch")
def post_weather_watch(request: Request, body: WeatherIn):
    monitor = _weather
    if monitor is None or not weather_monitor.enabled():
        raise HTTPException(404, "실시간 날씨 감지가 꺼져 있어요.")
    with _session(request, None, require_open=True) as s:
        if body.trip_key and body.trip_key != (s.get("instance_id") or s["state"].trip_id):
            raise HTTPException(412, "여행이 바뀌었어요. 현재 여행의 일정을 다시 확인해 주세요.")
        try:
            if body.action == "start":
                weather_monitor.start(s, body.item_id, body.area, weather_monitor.clock())
            else:
                weather_monitor.answer(s, body.item_id, body.action == "outdoor")
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        result = _weather_panel(s)
    monitor.wake.set()
    return result


class RecommendIn(BaseModel, extra="forbid"):
    trip_key: str
    item_id: str
    key: str
    action: Literal["initial", "retry", "dismiss"]
    feedback: str = Field(default="", max_length=200)
    card_id: str | None = None  # 다시 고르기: 화면에 보이던 카드


@app.post("/weather/recommend")
def post_weather_recommend(request: Request, body: RecommendIn, demo_key: str | None = DemoKey) -> dict:
    """날씨 경고에 대한 추천 하나를 만든다. 지도와 모델은 여행 잠금 밖에서 부르고, 그새 바뀌었으면 결과를 버린다."""
    if _weather is None or not weather_monitor.enabled():
        raise HTTPException(404, "실시간 날씨 감지가 꺼져 있어요.")
    token = uuid.uuid4().hex
    with _session(request, demo_key, require_open=True) as s:
        data = _weather_panel(s)
        row = next((w for w in data["watches"] if w["item_id"] == body.item_id), None)
        if data["trip_key"] != body.trip_key or not row or not body.key or row["recommend"]["key"] != body.key:
            raise HTTPException(412, "일정이나 예보가 바뀌었어요. 다시 확인해 주세요.")
        status, saved = row["recommend"]["status"], s["weather_picks"].get(body.item_id) or {}
        same = saved.get("key") == body.key
        previous = list(saved.get("previous", [])) if same else []
        feedback = list(saved.get("feedback", [])) if same else []
        if status == "pending" and body.action != "dismiss" or body.action == "initial" and status in ("ready", "dismissed"):
            return data
        if body.action == "retry" and body.card_id != saved.get("card_id"):
            return data  # 다른 탭에서 이미 다시 골랐다. 지도·모델을 또 부르지 않고 최신 카드를 보여 준다
        s["cards"].pop(saved.get("card_id"), None)
        if body.action == "dismiss":
            s["weather_picks"][body.item_id] = {"key": body.key, "status": "dismissed"}
            return _weather_panel(s)
        if body.action == "retry":
            previous += [saved["chosen"]] if saved.get("chosen") else []
            feedback = [*feedback, *filter(None, [body.feedback.strip()])][-5:]
        s["weather_picks"][body.item_id] = {"key": body.key, "status": "pending", "since": monotonic(), "token": token,
                                            "previous": previous, "feedback": feedback}
        mode, store = _live_mode(request, s, _mode(demo_key))
        work = deepcopy({k: s[k] for k in ("state", "scenario_id", "rain_advice") if k in s})
        now = _now(s)

    def reserve() -> bool:
        with _budget_lock:
            if _used_today() >= DAILY_LLM_CALLS:
                return False
            _USED["calls"] += 1
        return not store or store.reserve_chat_call()

    result = None
    try:
        item = next(i for i in work["state"].items if i.id == body.item_id)
        result = weather_pick.pick(work, item, row["advice"], now, previous=previous, feedback=feedback, mode=mode,
                                   reserve=reserve, places=body.action == "retry" or weather_pick.maps_left())
    except Exception as exc:  # noqa: BLE001 — 추천 실패가 여행 화면을 막지 않게 '다시 확인하기'로 남긴다
        logging.getLogger(__name__).error("날씨 추천 실패 (%s)", type(exc).__name__)
    request.state.any_revision = True  # 계산하는 동안 채팅이 여행을 저장했어도 token과 카드 재검증으로 지킨다
    with _session(request, demo_key, require_open=True) as s:
        saved = s.setdefault("weather_picks", {}).get(body.item_id)
        if saved and saved.get("token") == token:
            if result is None:
                saved.update(status="expired")
            else:
                card_id = f"WXP-{uuid.uuid4().hex[:12]}"
                s["cards"][card_id] = {"card_id": card_id, "text": result["view"]["title"], "buttons": [], "auto": True,
                                       "action": {"type": indoor_chat.ACTION, "index": result["index"]},
                                       "_context": result["context"]}
                saved.update(status="ready", card_id=card_id, chosen=result["chosen"], view=result["view"])
        return _weather_panel(s)


def _live_mode(request: Request, s: dict, mode: str):
    """공개 서버의 cached라도 여행 소유자의 채팅·날씨 추천은 실제 모델을 쓴다. (모드, 계정별 한도를 셀 저장소)"""
    if (mode == "cached" and s.get("instance_id") and os.getenv("REROUTE_CHAT_LIVE") == "1"
            and agent.config.MODEL_SMALL and agent.config.MODEL_LARGE):
        return resolve_mode().mode, trip_memory.connect(request)
    return mode, None


@app.post("/approve")
def post_approve(request: Request, body: ApproveIn | None = None, demo_key: str | None = DemoKey) -> JSONResponse:
    with _session(request, demo_key) as s:
        s["mode"] = _mode(demo_key)
        _airport_check(s)
        for p in s["state"].proposals:
            notice = s.get("events", {}).get(p.source_event_id)
            if (p.status == "pending_approval" and (body or ApproveIn()).proposal_id in (p.proposal_id, "first_proposal")
                    and notice and _unclear_flight(s, notice)):
                raise HTTPException(409, "항공편 도착 시각이 서로 다른 안내가 있어요. 항공사에서 확인한 뒤 다시 승인해 주세요.")
        return _answer(s, _user_event(s, "user_approved", proposal_ref=(body or ApproveIn()).proposal_id))


def _airport_check(s: dict) -> None:
    """Gmail로 만든 여행의 출발 당일: 승인 직전에 공항 운항정보와 제안이 본 도착 시각을 맞춰 본다(다르거나 오래되면 409)."""
    booking = s.get("gmail_booking")
    news = [e for e in s["events"].values() if e.type == "flight_arrival_changed" and e.flight == (booking or {}).get("flight")]
    if booking and news and flight_monitor.active and \
            datetime.fromisoformat(booking["depart"]).date() == flight_monitor.clock().date():
        flight_monitor.approval_check(booking, max(news, key=lambda e: e.occurred_at).after.isoformat())


class FlightCheckIn(BaseModel, extra="forbid"):
    id: str = Field(max_length=64)
    answer: Literal["yes", "no"]
    after: datetime | None = None  # 항공사 앱에서 본 도착 시각(여행지 시각)


def _flight_answer(s: dict, rid: str, yes: bool, after: datetime | None = None) -> str:
    """등록 안 된 발신자의 변경 메일에 대한 사용자의 답. 맞다고 하면 항공사 소식처럼 계산하되 일정은 승인할 때만 바뀐다."""
    if rid not in (asked := flight_check.pending(s)):
        raise HTTPException(409, "이미 답했거나 새 소식으로 바뀐 안내예요.")
    name = asked[rid][1].flight
    if not yes:
        flight_check.settle(s, rid, None)
        return f"알겠어요. {name} 변경 메일은 반영하지 않았어요."
    zone = ZoneInfo(s["state"].tz)
    try:
        event = flight_check.confirm(s, rid, after and (after.astimezone(zone) if after.tzinfo else after.replace(tzinfo=zone)), _now(s))
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    _gmail_news(s, None, [], detected=[event])
    if event.source_record_id not in s.get("gmail_seen", ()):
        raise HTTPException(503, "지금은 계산하지 못했어요. 잠시 뒤 다시 눌러 주세요.")
    flight_check.settle(s, rid, event)
    if event.type == "flight_cancelled":
        return f"{name} 결항으로 알고 있을게요. 이어지는 일정을 확인하고, 대체편은 항공사에 문의해 주세요."
    notice = next((n for e, n in _flight_updates(s) if e.source_record_id == event.source_record_id), {})
    names = {i.id: i.display_name for i in s["state"].items}
    late = ", ".join(names[i] for i in notice.get("warnings", {}) if i in names)
    text = f"직접 확인한 시각으로 계산했어요. {name} 도착은 {event.after.astimezone(zone):%H:%M}이에요."
    if late:
        text += f" 확인이 필요한 일정: {late}."
    elif notice.get("unknown", True):  # 계산이 보류됐으면 괜찮다고 하지 않는다
        text += " 공항에서 나오는 데 걸리는 시간을 몰라, 다음 일정에 늦는지는 아직 알 수 없어요."
    else:
        text += " 지금 늦는 일정은 없어요."
    if any(p.status == "pending_approval" for p in s["state"].proposals):
        text += " 이동 방법을 비교해 보세요."
    return text


@app.post("/gmail/flight-check")
def post_flight_check(request: Request, body: FlightCheckIn) -> dict:
    with _session(request, None, require_open=True) as s:
        if "instance_id" not in s:
            raise HTTPException(401, "개인 여행 계정이 필요해요.")
        reply = _flight_answer(s, body.id, body.answer == "yes", body.after)
        _say(s, "assistant", reply)
        return {"reply": reply, "trip": _trip(s)}


@app.post("/reject")
def post_reject(request: Request, body: RejectIn | None = None, demo_key: str | None = DemoKey) -> JSONResponse:
    b = body or RejectIn()
    with _session(request, demo_key) as s:
        s["mode"] = _mode(demo_key)
        return _answer(s, _user_event(s, "user_rejected", proposal_ref=b.proposal_id, reason=b.reason,
                                      chosen_instead=b.chosen_instead))


@app.post("/reset")
def post_reset(request: Request, body: ResetIn | None = None, demo_key: str | None = DemoKey) -> dict:
    try:
        reset_input = body or ResetIn()
        with _session(request, demo_key, reset_input.scenario_id,
                      previous_trip_id=reset_input.previous_trip_id) as s:
            return _trip(s)
    except ValueError as e:
        raise HTTPException(404, "시나리오를 찾을 수 없어요.") from e


class OptionIn(BaseModel, extra="forbid"):
    name: str
    value: Any


@app.post("/options")
def post_options(request: Request, body: OptionIn | dict, demo_key: str | None = DemoKey) -> JSONResponse:
    """설문 한 항목 또는 개인 여행 설정 여러 개를 검증한 뒤 한 번에 저장한다."""
    with _session(request, demo_key) as s:
        single = isinstance(body, OptionIn)
        if not single and "instance_id" not in s:
            raise HTTPException(422, "설정 이름과 값이 필요해요.")
        changes = {body.name: body.value} if single else body
        if not changes:
            raise HTTPException(422, "설정 변경값이 필요해요.")
        state = s["state"]
        for name, value in changes.items():
            state, error = policy.set_user_option(state, name, value)
            if error:
                return JSONResponse({"error": error}, status_code=400 if single else 422)
        s["state"] = state
        if "instance_id" in s:
            for key in prefs.SHARED.intersection(changes):
                s["overrides"].add(key)
                state.traveler[key] = changes[key]
        if single:
            if "instance_id" in s:
                _recalculate(s)
            return JSONResponse({"traveler": state.traveler})
        _recalculate(s)
        return JSONResponse(_trip(s))


def _refresh_preferences(s):
    state = s["state"]
    previous = state.traveler.copy()
    prefs.apply_preferences(state, prefs.defaults(s["scenario_id"]), s["shared"], s["overrides"])
    if previous != state.traveler:
        s["cards"].clear()
        _recalculate(s)


@app.delete("/options/{name}")
def remove_override(request: Request, name: str):
    with _session(request, None) as s:
        if "instance_id" not in s or name not in prefs.SHARED:
            raise HTTPException(422, "공통 취향으로 지정할 수 없는 항목이에요.")
        s["overrides"].discard(name)
        _refresh_preferences(s)
        return _trip(s)


@app.delete("/memory")
def delete_memory(request: Request, demo_key: str | None = DemoKey) -> dict:
    """이번 여행의 선호만 지우고 승인 기록과 명시적 설정은 보존한다."""
    with _session(request, demo_key) as s:
        state = s["state"]
        if policy.clear_memory(state.trip_id, state=state):
            _recalculate(s)
        return _trip(s)


def _personal(request):
    store = trip_memory.connect(request)
    if not store:
        raise HTTPException(401, "개인 여행 계정이 필요해요.")
    return store


@app.get("/gmail/watch")
def watch_status(request: Request):
    store = _personal(request)
    if not gmail_watch.enabled():
        raise HTTPException(404)
    uid = gmail_watch.key(store, trip_memory.requested_trip(request))
    return gmail_watch.snapshot(uid, store.google_email)[0]


@app.post("/gmail/watch")
def enable_watch(request: Request):
    store = _personal(request)
    trip = trip_memory.requested_trip(request)
    if not gmail_watch.enabled():
        raise HTTPException(404)
    # 검증 실패 시 FastAPI가 요청 본문이나 비밀값을 되돌려 주지 않게 한다.
    refresh = request.headers.get("X-Gmail-Refresh", "")
    if (request.headers.get("X-Gmail-Consent") != "flight-watch-v1"
            or not refresh or len(refresh) > 4096 or not refresh.isascii() or any(c.isspace() for c in refresh)):
        raise HTTPException(400, "자동 감지에 따로 동의해 주세요.")
    try:
        gmail_watch.enroll(store, trip, refresh)
    except HTTPException:
        raise
    except gmail_watch.Reconnect:
        raise HTTPException(403, "로그인한 계정으로 Gmail 감지에 다시 동의해 주세요.") from None
    except gmail_watch.FAILURES:
        raise HTTPException(503, "자동 감지를 시작할 수 없어요. 잠시 뒤 다시 시도해 주세요.") from None
    return {"status": "active"}


@app.delete("/gmail/watch")
def disable_watch(request: Request):
    store = _personal(request)
    if not gmail_watch.enabled():
        raise HTTPException(404)
    try:
        gmail_watch.remove(gmail_watch.key(store, trip_memory.requested_trip(request)), store.google_email)
    except gmail_watch.StoreError:
        raise HTTPException(503, "감지 중지를 확인하지 못했어요. 다시 시도해 주세요.") from None
    return {"status": "off"}


@app.get("/trips")
def list_trips(request: Request):
    return _personal(request).trips()


class NewTrip(BaseModel, extra="forbid"):
    title: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=36)]
    start: date | None = None  # 여행 기간. 아직 안 정했으면 둘 다 없다
    end: date | None = None


@app.post("/trips")
def new_trip(request: Request, body: NewTrip):
    store = _personal(request)
    period = _period(body.start, body.end)
    with _LOCK:
        state = load_trip_state()
        state.items, state.plan, state.legs, state.alternatives = [], [], [], []
        state.traveler = {"must_keep": [], "checked_bag": None, "heavy_luggage": False,
                          "max_extra_cost": 50000, "max_transfers": 1}
        state.trip_id = f"TRIP-{uuid.uuid4().hex}"
        now = datetime.now(ZoneInfo(state.tz))
        s = {"scenario_id": "custom", "mode": "cached", "state": state, "steps": [], "seq": 0, "events": {},
             "onboarded": store.onboarded(), "chat": [], "cards": {}, "chat_options": [], "bookings": {},
             "clock": "live", "scenario_time": now, "started": monotonic(), "trip_start": period and period[0], "named": True,
             "label": trip_history.dated(trip_history.clean(body.title), [], state.tz, period and period[0])}
        trip_memory.start_custom(store, s, None, None)
        request.state.trip_revision = 0
        return _trip(s)


class CommonIn(BaseModel, extra="forbid"):
    revision: int = Field(ge=-1)
    options: dict


@app.post("/preferences")
def save_preferences(request: Request, body: CommonIn):
    prefs.check_preferences(body.options)
    options, revision = _personal(request).preferences(body.options, body.revision)
    return {"options": options, "revision": revision}


@app.delete("/chat")
def clear_chat(request: Request):
    with _session(request, None, allow_finished=True) as s:
        if "instance_id" not in s:
            raise HTTPException(401, "개인 여행 계정이 필요해요.")
        taxi_chat.dismiss(s)
        s.update(chat=[], cards={}, chat_options=[])
        s.pop("turn", None)
        s.pop("restored_turn", None)
        s.pop("preview_context", None)
        return _trip(s)


@app.post("/trip/finish")
def finish_trip(request: Request):
    _end_trip(request)
    return {"finished": True}


@app.delete("/trip")
def delete_trip(request: Request):
    """종료와 같이 닫고 목록에서도 바로 뺀다. DB 행은 종료한 여행과 똑같이 30일 뒤에 지워진다."""
    _end_trip(request, hidden=True)
    return {"deleted": True}


def _end_trip(request: Request, *, hidden=False):
    # 삭제는 목록에서 바로 하므로 이 서버가 아직 열지 않은 여행도 읽어 들인다. 종료한 여행은 DB가 고치지 못하게 막는다.
    with _session(request, None, allow_finished=hidden) as s:
        if "instance_id" not in s:
            raise HTTPException(401, "개인 여행 계정이 필요해요.")
        if s.get("finished_at"):
            raise HTTPException(412, "종료된 여행은 30일 뒤 자동으로 지워져요.")
        s.update(finish=True, hidden=hidden)
    if hasattr(request.state, "watch_key"):
        try:
            gmail_watch.remove(request.state.watch_key, request.state.watch_owner)
        except gmail_watch.StoreError:
            # 종료가 저장된 여행은 DB가 감지 대상에서 빼고 정리한다.
            logging.getLogger(__name__).warning("종료된 여행의 Gmail 감지 정리를 DB에서 재시도합니다")


class ChatIn(BaseModel):
    text: str = Field(min_length=1, max_length=500)
    request_id: uuid.UUID | None = None
    card_id: str | None = None  # 카드 버튼으로 고른 항목(choice)이 속한 카드
    choice: int | None = Field(None, ge=0, le=20)


class ConfirmIn(BaseModel):
    card_id: str
    ok: bool = True  # False = [취소]


def _say(s: dict, role: str, text: str, **extra) -> None:
    s["chat"].append(trip_history.message(role, text, **extra))


def _save_chat_card(s: dict, card: dict | None, delay: dict | None) -> None:
    if card is not None:
        # reset 뒤에도 겹치지 않게 한다. 지각 재계산용 기준 시각은 서버에만 둔다.
        if details := travel_choices.card_details(s, card["action"]):
            card["travel"] = details
        card["card_id"] = f"CARD-{uuid.uuid4().hex[:12]}"
        s["cards"][card["card_id"]] = {**card, "_delay": delay}
        card.pop("_context", None)


def _delay_impact(state, delay: dict):
    return calc.person_delay(state, delay["reported_at"], delay["minutes"], arrival=delay["arrival"], first_id=delay.get("item_id"))


def _delay_ahead(s: dict, impact) -> dict:
    """아직 닿지 않은 일정만: 신고는 여행 내내 남으므로 지나간 일정에 '지각'을 계속 붙이지 않는다."""
    now = _now(s)
    ahead = {k.removeprefix("arrive.") for k, at in impact.new_times.items() if k.startswith("arrive.") and at > now}
    maybe = [i for i in calc.assumed_late(impact) if i in ahead]
    return {"at_risk": [i for i in impact.at_risk if i in ahead], "unconfirmed": [i for i in impact.unconfirmed if i in ahead],
            **({"maybe": maybe} if maybe else {})}


def _forget_delay(s: dict, text: str) -> dict | None:
    """'이제 안 늦어': 기억해 둔 지각 신고와 그 카드를 거둔다."""
    if not s.get("active_delay") or not chat.delay_withdrawn(text):
        return None
    s.pop("active_delay")
    _clear_delay_cards(s)
    return {"intent": {"kind": "self_delay"}, "by": "rules", "llm_calls": 0, "card": None, "action": None,
            "reply": "늦는다고 하신 말은 거둘게요. 일정은 바꾸지 않았어요."}


def _clear_delay_cards(s: dict) -> None:
    s["cards"] = {key: card for key, card in s["cards"].items() if not card.get("_delay")}


class SlackIn(BaseModel, extra="forbid"):
    remember: bool = Field(default=False, strict=True)
    consent: bool = Field(default=False, strict=True)
    action: Literal["select", "start", "stop", "status", "disconnect", "answer"]
    value: str = Field(default="", max_length=500)
    lookback: str = Field(default="now", pattern=r"^(now|24h|3d|7d|[0-9]{4}-[0-9]{2}-[0-9]{2})$")


def _check_slack_access(request: Request) -> None:
    if slack_source.live_enabled() and slack_source.deployed():
        # 실제 소유권은 _session → journey에서 Supabase 사용자와 여행을 모두 대조한다.
        # 브라우저는 같은 사이트의 GET에 Origin을 붙이지 않는다. 다른 사이트의 요청에는 붙으므로 없는 GET만 받는다.
        origin = request.headers.get("origin")
        if not (origin is None and request.method == "GET") and not slack_oauth.allowed_origin(origin):
            raise HTTPException(403, "운영 ReRoute 화면에서 Slack을 연결해 주세요.")
        if not request.headers.get("X-Trip-Id") or not request.headers.get("Authorization"):
            raise HTTPException(401, "개인 여행을 열고 Slack을 연결해 주세요.")
        return
    if slack_source.live_enabled() and (not request.client or request.client.host not in ("127.0.0.1", "::1")
                                        or request.headers.get("origin") not in
                                        (None, *slack_oauth.ORIGINS)):
        raise HTTPException(403, "실제 그룹 DM은 로컬 HTTPS 시연에서만 사용할 수 있어요.")


_TAB_TTL = 120


def _expire_slack():
    slack_watch.release(_S)
    for key in ("slack_lease", "slack_until", "slack_watch", "slack_pending"):
        _S.pop(key, None)


def _expire_tab(lease):
    with _LOCK:
        if _S.get("slack_lease") is not lease:
            return
        remaining = _S["slack_until"] - monotonic()
        if remaining <= 0:
            _expire_slack()
        else:
            _schedule_expiry(lease, remaining)


def _schedule_expiry(lease, seconds):
    timer = Timer(seconds, _expire_tab, (lease,))
    timer.daemon = True
    timer.start()


def _check_local_owner(request: Request):
    # Supabase가 없는 로컬 단일 여행도 OAuth 시작 이후 다른 탭에 대화를 노출하지 않는다.
    if owner := _S.get("slack_owner"):
        if "slack_lease" in _S and monotonic() >= _S["slack_until"]:
            _expire_slack()
        watch = _S.get("slack_watch")
        if not _S.get("slack_private") and not (watch and watch.account.pending):
            _S.pop("slack_owner")
            return
        _check_slack_access(request)
        if request.headers.get("X-Slack-Session") != owner:
            if (_S.get("slack_private") and "slack_lease" not in _S and not (watch and watch.account.pending)
                    and (request.method, request.url.path) in (("GET", "/trip"), ("POST", "/reset"))):
                # 만료 후 같은 탭에서는 일정을 이어 보고, 새 탭에는 빈 세션만 제공한다.
                _S.clear()
                tools_read._RECORDS.clear()
                return
            raise HTTPException(403, "Slack을 연결한 탭에서 여행을 열어 주세요.")
        if "slack_lease" in _S:
            _S["slack_until"] = monotonic() + _TAB_TTL


app.add_api_route("/slack/events", slack_events.receive, methods=["POST"])


@app.post("/slack/heartbeat")
def keep_slack_tab(request: Request):
    if slack_source.deployed():
        return {"connected": False}
    _check_slack_access(request)
    with _LOCK:
        _check_local_owner(request)
        return {"connected": "slack_lease" in _S}


class SlackCallback(BaseModel, extra="forbid"):
    state: str = Field(min_length=1, max_length=128)
    code: str = Field(default="", max_length=1024)


@contextmanager
def _slack_account(request: Request):
    _check_slack_access(request)
    if not slack_source.live_enabled() or not slack_oauth.allowed_origin(request.headers.get("origin")):
        raise HTTPException(403, "개인 Slack 연결이 설정된 ReRoute 화면에서 시도해 주세요.")
    with _session(request, None, require_open=True) as s:
        if slack_source.deployed() and (s is _S or not s.get("instance_id")):
            raise HTTPException(403, "본인의 여행에서만 Slack을 연결할 수 있어요.")
        key = request.headers.get("X-Slack-Session", "")
        if s is _S and not (len(key) == 32 and key.isascii() and key.isalnum()):
            raise HTTPException(403, "연결을 시작한 탭을 확인해 주세요.")
        try:
            watch = s.setdefault("slack_watch", slack_watch.Watch())
            yield watch.account
            if s is _S:
                s["slack_owner"] = key
                if watch.account.connected:
                    s["slack_private"] = True
                    if "slack_lease" not in s:
                        s["slack_lease"] = object()
                        s["slack_until"] = monotonic() + _TAB_TTL
                        _schedule_expiry(s["slack_lease"], _TAB_TTL)
        except slack_source.ReadError as exc:
            raise HTTPException(412, str(exc)) from None


@app.post("/slack/oauth/start")
def start_slack_oauth(request: Request):
    with _slack_account(request) as account:
        url = account.begin(request.headers["origin"])
        return JSONResponse({"url": url}, headers={"Cache-Control": "no-store"})


@app.post("/slack/oauth/finish")
def finish_slack_oauth(request: Request, body: SlackCallback):
    with _slack_account(request) as account:
        account.finish(request.headers["origin"], body.state, body.code)
        return {"connected": True}


@app.post("/slack/groups")
def slack_groups(request: Request):
    with _slack_account(request) as account:
        return JSONResponse(account.groups(), headers={"Cache-Control": "no-store"})


def _slack(request: Request, s: dict, action: str, value: str, lookback: str = "now", *, request_id=None, remember=False) -> JSONResponse:
    _check_slack_access(request)
    try:
        reply = slack_watch.control(s, action, value, _now(s), lookback,
                                    getattr(request.state, "open_plans", None), remember)
    except slack_source.ReadError as exc:
        raise HTTPException(412, str(exc)) from None
    if action == "ask" and (question := slack_evidence.display_question(value)):
        _say(s, "user", question, external=True)
    _say(s, "assistant", reply, external=True, request_id=request_id)
    return JSONResponse({"reply": reply, "by": "rules", "llm_calls": 0, "action": None,
                         "card": None, "trip": _trip(s)})


@app.get("/slack/watch")
def get_slack_watch(request: Request) -> dict:
    _check_slack_access(request)
    # 배포 직후 이미 열려 있는 탭은 /trip보다 상태 조회가 먼저 올 수 있다.
    with _session(request, None, require_open=not slack_recovery.enabled()) as s:
        shown = slack_cards.panel(s, _now(s))
        _ask_slack_changes(s)
        return {**shown, "asked": len(s.get("slack_asked", []))}  # 늘면 화면이 채팅을 다시 읽는다


def _slack_ask_model():
    """루티 채팅의 확인 질문을 쓸 GPT. 키가 없거나(cached) 공개 서버거나 하루 한도를 넘으면 None(틀 문장)."""
    mode = resolve_mode().mode
    if mode == "cached" or external.public() or _used_today() >= DAILY_LLM_CALLS:
        return None
    _USED["calls"] += 1
    return agent.make_model(mode, timeout=10, max_retries=0)


def _ask_slack_changes(s: dict) -> None:
    """Slack에서 정해진 것 같은 일정 변경을 루티 채팅에서 한 번씩 확인차 묻는다(승인 카드를 붙여서).
    GPT에는 '어느 일정을 어떻게'만 보낸다. 문장이 준비되기 전에는 다음 조회 때 붙인다."""
    asked = s.setdefault("slack_asked", [])
    for card_id, (facts, fallback, _title, impact) in (s.get("slack_asks") or {}).items():
        if card_id in asked:
            continue
        text = slack_guide.ask_text(card_id, facts, fallback, _slack_ask_model)
        if text is None:
            continue
        asked.append(card_id)
        card = {"card_id": card_id, "action": {"type": "slack_change"}, "buttons": ["앱 일정에 반영", "그대로 두기"],
                "impact": impact}
        _say(s, "assistant", text, card=card)


@app.post("/slack/watch")
def post_slack_watch(request: Request, body: SlackIn) -> JSONResponse:
    with _session(request, None, require_open=True) as s:
        if body.action == "start" and slack_source.live_enabled() and not body.consent:
            _check_slack_access(request)
            raise HTTPException(412, "그룹 DM 참여자의 동의를 먼저 확인해 주세요.")
        if body.action == "answer":  # 루티 질문에 시각을 고름(일정은 그대로, 확정이면 확인 카드가 뜬다)
            _check_slack_access(request)
            text, status = slack_cards.answer(s, body.value, _now(s))
            if status == 404:
                raise HTTPException(404, text)
            _say(s, "assistant", text, external=True)
            return JSONResponse({"reply": text, "by": "rules", "llm_calls": 0, "action": None, "card": None, "trip": _trip(s)})
        return _slack(request, s, body.action, body.value, body.lookback, remember=body.remember)


def _booking_said(s: dict, text: str) -> dict | None:
    """"렌터카 20시로 바꿨어"(업체와 이미 바꿈, H5): 예약 값은 그대로 두고 말한 값만 적어 둔다."""
    said = {"intent": {"kind": "booking_said"}, "by": "rules", "llm_calls": 0, "card": None, "action": None}
    provenance = s.setdefault("provenance", {})
    trial = deepcopy(provenance)
    reply = booking_sync.user_claim(text, s["state"], trial, _now(s))
    if reply is None:
        return None
    item = next((i for i in s["state"].items if trial.get(i.id) != provenance.get(i.id)), None)
    if item:
        full, ask = chat.settle_half(text, trial[item.id]["claimed"]["value"], s["state"], item, _now(s))
        if ask:
            return {**said, **ask}  # 답을 들은 뒤에 적는다
        if full != text:  # 한쪽만 될 수 있다(영업시간 등): 그 시각으로 적는다
            trial = deepcopy(provenance)
            reply = booking_sync.user_claim(full, s["state"], trial, _now(s))
    s["provenance"] = trial
    return {**said, "reply": reply}


def _travel_pick(s, text) -> bool:
    """번호 고르기가 직전 이동 후보 카드·일정 후보를 가리킬 때만 규칙이 처리한다(다른 목록은 에이전트가 고른다)."""
    if not isinstance(travel_choices.travel_query.parse(text), int):
        return False
    last = s["chat"][-1].get("card") if s["chat"] else None
    return bool(s.get("chat_options") or (last and "_choice_ids" in s["cards"].get(last.get("card_id"), {})))


def _schedule_request(text, state, now):
    """여러 변경은 하나씩 확인한다. 다음 의도는 실행 카드와 함께 서버에만 둔다."""
    if chat_undo.is_undo(text):
        preview = chat_undo.preview(state, now, text)
        card = preview.get("card")
        return {"intent": {"kind": "undo"}, "by": "rules", "llm_calls": 0,
                "reply": card["text"] if card else preview["reply"], "card": card, "action": None}
    pair = chat_sequence.split_request(text, state, now)
    if not pair:
        return None
    first, second = pair
    out = {"intent": {"kind": "sequence"}, "by": "rules", "llm_calls": 0, "card": None, "action": None}
    if first.kind not in ("edit", "add"):
        return {**out, "reply": "요청을 하나씩 확인할게요. 먼저 바꿀 일정과 시간을 알려 주세요."}
    if ask := chat_sequence.unclear_half(text, pair, state, now):
        return {**out, **ask}
    result = chat.respond(first, state, now)
    card = result["card"]
    if not card or card["action"]["type"] not in ("edit_item", "add_item"):
        return {**out, "reply": (result["reply"] if not card else "업체 예약은 앱에서 변경할 수 없어요.")
                + " 다음 요청은 아직 처리하지 않았어요."}
    note = chat_resume.NEXT_NOTE
    card["text"] += "\n" + note
    return {**out, "card": card, "reply": card["text"], "_next": second.model_dump()}


@app.post("/chat")
def post_chat(request: Request, body: ChatIn, demo_key: str | None = DemoKey) -> JSONResponse:
    """말 한 줄 → 해석(AI 또는 규칙) → 답. 바꾸는 명령은 확인 카드만 돌려준다(실행은 /chat/confirm)."""
    command = slack_watch.command(body.text)
    with _session(request, demo_key, require_open=command is not None, request_id=body.request_id) as s:
        request_id = str(body.request_id) if body.request_id else None
        if request_id:
            for index, message in enumerate(s["chat"]):
                if message.get("request_id") != request_id:
                    continue
                answer = index + 1 if message["role"] == "user" else index
                if answer >= len(s["chat"]) or s["chat"][answer]["role"] != "assistant":
                    raise HTTPException(412, "이전 답변을 찾을 수 없어요. 여행을 다시 열어 주세요.")
                return JSONResponse({"reply": s["chat"][answer]["text"], "llm_calls": 0,
                                     "card": None, "action": None, "trip": _trip(s)})
        if command:
            return _slack(request, s, *command, request_id=request_id)
        watch = s.get("slack_watch")
        if (watch.signal if watch else "slack_replay" in s) and slack_evidence.question(body.text, implicit=True):
            return _slack(request, s, "ask", body.text, request_id=request_id)
        if body.choice is None and (answered := flight_check.said(s, body.text)):
            rid, what = answered
            reply = ("결항이면 기존 이동 제안이 취소돼요. 항공사 앱에서도 결항이면 '결항 맞아'라고 답해 주세요." if what == "cancel?"
                     else "메일에서 시각을 읽지 못했어요. 위 안내에 항공사 앱에서 본 도착 시각을 넣어 주세요." if what == "time?"
                     else _flight_answer(s, rid, what == "yes"))
            _say(s, "user", body.text, request_id=request_id)
            _say(s, "assistant", reply)
            return JSONResponse({"reply": reply, "llm_calls": 0, "card": None, "action": None, "trip": _trip(s)})
        s["mode"] = _mode(demo_key)
        button = (body.card_id, body.choice) if body.choice is not None else None
        # 직전에 물은 '오전인가요, 오후인가요?'의 답이면 원래 말에 넣어 처리한다. 대화에는 사용자가 한 말을 남긴다
        half = chat.half_answer(body.text, s.get("chat_options")) if button is None else None
        said = half["said"] if half else body.text
        forgot = _forget_delay(s, said) if button is None and not half else None
        out = forgot or (None if half else taxi_chat.reply(s, said, button, now=_now(s)))
        taxi_reply = out is not None and not forgot
        # 소유권을 확인한 여행의 채팅만 실제 모델을 쓴다. 후속 이벤트 모드(s["mode"])는 유지한다.
        mode, store = _live_mode(request, s, s["mode"])
        # cached(녹화 재생)에는 아직 에이전트 녹화가 없어 기존 해석 녹화를 쓴다. 최종 재녹화 때 함께 녹화(#317)
        use_agent = routie.enabled() and mode != "cached"
        # 근처 추천 목록은 규칙 처리기가 매 턴 먼저 지운다. 에이전트가 '첫 번째 거로' 같은 고르기를 처리하게 따로 쥔다
        held = {k: s[k] for k in ("nearby_pending",) if k in s}
        if half and half["intent"]:  # 무엇을 바꿀지는 이미 읽었으니 모델을 다시 부르지 않는다
            news = _chat_news(s)
            out = chat.reply(body.text, s["state"], None, _now(s), options=s["chat_options"], news=news)
        if not out:
            # 루티 에이전트가 켜져 있으면 이동·숙소 길 안내는 에이전트 도구(list_transport_options 등)가 고른다(#317)
            out = (indoor_chat.reply(s, said, _now(s), button)
                   or nearby_chat.reply(s, said, _now(s))
                   # 번호만 말한 고르기('2번으로')는 직전 카드의 후보 목록에 묶인 후속이라 규칙이 처리한다
                   or (None if use_agent else reschedule.reply(s, said, _now(s)))
                   or (None if use_agent and not _travel_pick(s, said) else travel_choices.reply(s, said))
                   or _booking_said(s, said)
                   or _schedule_request(said, s["state"], _now(s)))
            if use_agent and out and out.get("intent", {}).get("kind") == "sequence" and not (out.get("card") or out.get("options")):
                out = None  # 규칙이 카드 없이 '하나씩 말해 달라'고만 할 문장은 루티가 나눠 처리한다(#317)
        if out is None:
            def reserve() -> bool:
                # 모델을 부르기 직전에 1회를 잡는다(_session 잠금 안). 실패한 외부 요청도 한도에 포함한다.
                # 채팅 예외는 재시작에도 유지되는 Supabase 카운터까지 통과해야 한다.
                if _used_today() >= DAILY_LLM_CALLS or (store and not store.reserve_chat_call()):
                    return False
                _USED["calls"] += 1
                return True

            previous = s.get("preview_context")
            last_id = s["chat"][-1]["id"] if s["chat"] else None
            context = previous[1] if previous and previous[0] == last_id else None
            query = chat.preview_followup(said, context, s["state"])
            news = _chat_news(s)
            cards = active_booking_cards(s["state"], s["steps"])
            tried = (routie.turn(s, query, _now(s), mode, reserve, news, cards, held=held)
                     if use_agent else None)
            if tried and "reply" in tried:
                out = tried
                for key, value in (out.pop("_session_set", None) or {}).items():  # 도구가 사본에서 만든 후속 선택 목록
                    if value is None:
                        s.pop(key, None)
                    else:
                        s[key] = value
            elif tried:  # 에이전트 실패: 유료 재호출 없이 규칙만(이동 안내 → 기존 해석 규칙)
                out = (reschedule.reply(s, said, _now(s)) or travel_choices.reply(s, said)
                       or chat.reply(query, s["state"], None, _now(s), cards, s.get("bookings"),
                                     s.get("chat_options"), news=news))
                out["agent"] = tried["agent"]
            else:
                out = chat.reply(query, s["state"], mode, _now(s), cards, s.get("bookings"),
                                 s.get("chat_options"), reserve, news=news)
        taxi_chat.dismiss(s)
        s["cards"] = {k: v for k, v in s["cards"].items()
                      if v.get("auto") or v.get("action", {}).get("type") not in (indoor_chat.ACTION, taxi_chat.ACTION)}
        _say(s, "user", body.text, request_id=request_id, external=taxi_reply)
        if not out.pop("_retry_schedule", False):
            s["chat_options"] = out.get("options", [])
        delay = out.pop("_delay", None)
        if out.pop("_delay_impact", None) is not None:
            # 새 지각 신고가 이전 신고의 대기 카드와 표시를 대체한다. 카드를 승인하지 않아도 늦는 것은 그대로라 바로 기억한다.
            s.pop("active_delay", None)
            _clear_delay_cards(s)
            s["chat_options"] = []
            if delay:
                s["active_delay"] = delay
        _save_chat_card(s, out["card"], delay)
        if following := out.pop("_next", None):
            s["cards"][out["card"]["card_id"]]["_next"] = following
        if out["card"] and (out["card"].get("travel") or out["card"]["action"]["type"] == "user_rejected"):
            travel_choices.attach(s, out["card"], out.pop("_choice_ids", []))
        status = 200
        if out["action"]:  # 질문 답: 바꾸는 명령이 아니라 바로 기존 경로로
            action = dict(out["action"])
            d = _user_event(s, action.pop("type"), **action)
            out["reply"] += f" ({d.reason})"
            status = 409 if d.decision == "hold" else 200
        _say(s, "assistant", out["reply"], external=taxi_reply, card=out["card"],
             citations=out.get("citations"), booking_card=out.get("booking_card"),
             **({"did": did} if (did := (out.get("agent") or {}).get("did")) else {}))
        if preview_context := out.pop("_preview", None):
            s["preview_context"] = (s["chat"][-1]["id"], preview_context)
        if ref := out.pop("_travel_info", None):
            s["travel_info"] = (s["chat"][-1]["id"], *ref)
        if retry := out.pop("_retry_card", None):
            s["travel_retry"] = (len(s["chat"]), retry)
        chat_resume.close_turn(s, _now(s), out.pop("_resume_edit", None), out.pop("_picked", None))
        return JSONResponse({**out, "trip": _trip(s)}, status_code=status)


@app.post("/chat/confirm")
def post_chat_confirm(request: Request, body: ConfirmIn, demo_key: str | None = DemoKey) -> JSONResponse:
    """[바꾸기]면 카드의 명령을 기존 경로(승인·거절 이벤트, set_user_option)로 실행, [취소]면 아무것도 바꾸지 않는다."""
    if body.card_id.startswith(slack_cards.PREFIX):
        _check_slack_access(request)
        if "ok" not in body.model_fields_set:
            raise HTTPException(422, "적용 또는 거절을 직접 선택해 주세요.")
        with _session(request, None, require_open=True) as s:
            previous_state = s["state"]
            text, status = slack_cards.confirm(s, body.card_id, body.ok, _now(s))
            if status == 404:
                raise HTTPException(404, text)
            next_card = None
            if status == 200 and body.ok and s["state"] is not previous_state:
                _touch(s, previous_state)  # 사용자가 승인한 Slack 합의
                revised = _after_change(s, previous_state)
                if revised:
                    text += "\n" + "\n".join(revised)
                    if next_card := travel_choices.meeting_card(s, previous_state):
                        _save_chat_card(s, next_card, None)
                        travel_choices.attach(s, next_card, [])
                        text += "\n" + next_card["text"]
            _say(s, "assistant", text, external=True, **({"card": next_card} if next_card else {}))
            return JSONResponse({"reply": text, "trip": _trip(s), "llm_calls": 0}, status_code=status)
    with _session(request, demo_key) as s:
        s["mode"] = _mode(demo_key)
        card = s["cards"].get(body.card_id)
        if card is None:
            raise HTTPException(404, "없거나 이미 처리한 카드")
        if card["action"]["type"] == "booking_sync":
            return _confirm_booking(s, body)
        if card["action"]["type"] == taxi_chat.ACTION:
            if not s["chat"] or (s["chat"][-1].get("card") or {}).get("card_id") != body.card_id:
                raise HTTPException(409, "최신 카드에서 다시 선택해 주세요.")
            if "ok" not in body.model_fields_set or (body.ok and not card["buttons"]):
                raise HTTPException(422, "항목을 고르고 버튼으로 확인해 주세요.")
            ctx = card["_context"]
            if body.ok and "bag" in ctx:
                if not airport_taxi.available(s) or s["state"].traveler.get("checked_bag") is not None:
                    raise HTTPException(409, "여행 정보가 바뀌었어요. 공항 택시 견적을 다시 요청해 주세요.")
                text, status = _chat_option(s, "checked_bag", ctx["bag"])
                next_card = None
                if status == 200:
                    next_step = taxi_chat.reply(s, ctx["resume"])
                    text += "\n" + next_step["reply"]
                    next_card = next_step["card"]
                    _save_chat_card(s, next_card, None)
            elif body.ok:
                answer, status = taxi_chat.confirm(s, card, _now(s))
                text, next_card = answer["reply"], answer["card"]
                _save_chat_card(s, next_card, None)
            else:
                taxi_chat.dismiss(s)
                text, next_card, status = "택시 견적 확인을 취소했어요. 기존 일정은 그대로예요.", None, 200
            s["cards"].pop(body.card_id, None)
            _say(s, "assistant", text, card=next_card, external=True)
            return JSONResponse({"reply": text, "trip": _trip(s), "llm_calls": 0}, status_code=status)
        weather_card = card["action"]["type"] == indoor_chat.ACTION
        if weather_card and body.ok:
            if "ok" not in body.model_fields_set:
                raise HTTPException(422, "명시적으로 승인해 주세요.")
            if not card.get("auto") and (not s["chat"] or (s["chat"][-1].get("card") or {}).get("card_id") != body.card_id):
                raise HTTPException(409, "최신 카드에서 다시 선택해 주세요.")
            if card["action"].get("index") is None or card["_context"]["options"][card["action"]["index"]]["kind"] == "keep":
                raise HTTPException(409, "반영할 대안을 먼저 골라 주세요.")
        # 근처 추천은 수단을 바꾸면 새 카드가 나온다: 이전(차 기준) 카드로 승인하지 않게 최신 카드만 받는다
        if (body.ok and (card.get("_context") or {}).get("nearby")
                and (not s["chat"] or (s["chat"][-1].get("card") or {}).get("card_id") != body.card_id)):
            raise HTTPException(409, "최신 카드에서 다시 선택해 주세요.")
        if body.ok and not travel_choices.is_current(s, card):
            raise HTTPException(404, "이동 제안이 바뀌었어요. 최신 대안을 다시 확인해 주세요.")
        status, next_card, next_options, next_edit = 200, None, [], None
        if not body.ok:
            text = "취소했어요. 바뀐 것은 없어요."
        elif (action := dict(card["action"])).pop("type") == "set_option":
            text, status = _chat_option(s, action["name"], action["value"])
        elif weather_card or card["action"]["type"] in ("edit_item", "add_item", "undo_schedule", reschedule.ACTION):
            # 그새 상태·시각이 바뀌었을 수 있어 확인 때 다시 검사한다
            before, now = s["state"], _now(s)
            if weather_card:
                r = indoor_chat.apply(s, card, now)
            elif card["action"]["type"] == "undo_schedule":
                r = chat_undo.confirm(before, card["action"], now)
            elif card["action"]["type"] == reschedule.ACTION:
                r = reschedule.apply(before, action["moves"], now)
            elif card["action"]["type"] == "edit_item":
                r = schedule.edit_item(before, action["item_id"], action["changes"], now, action.get("revision"))
                if r.ok:
                    item = next(i for i in r.state.items if i.id == action["item_id"])
                    reason, blocked = weather.option_check(before, item, parse_aware(item.at), now)
                    if blocked:
                        r = schedule.Result(False, f"{reason}. 이전 카드는 적용하지 않았어요.")
            elif (card.get("_context") or {}).get("nearby") and (stale := nearby_chat.recheck(s, card, now)):
                r = schedule.Result(False, stale)
            else:
                r = schedule.add_item(before, action["item"], now)
                if r.ok and card.get("_note"):  # 승인 직전 재조회로 바뀐 비용을 알린다
                    r.message += card["_note"]
            gap = "\n" if card["action"]["type"] == reschedule.ACTION else " "
            text, status = (f"바꿨어요.{gap}{r.message}" if r.ok else r.message), 200 if r.ok else 409
            note = r.ok and card["action"]["type"] == "edit_item" and _appointment_notice(before, r.state, action["item_id"])
            if r.ok:
                s["state"] = r.state
                _touch(s, before)
                if weather_card:
                    context = card["_context"]
                    if context["options"][action["index"]]["kind"] != "time":
                        weather_monitor.stop(s, context["item_id"])
                    s.get("rain_advice", {}).pop(context["item_id"], None)
                    if card.get("auto"):
                        note = _weather_notice(before, r.state, context, action["index"])
                        action["item_id"] = context["item_id"]
                revised = _after_change(s, before, retell=False)  # 지각 신고는 아래에서 새 카드와 함께 다시 말한다
                for change in action.get("moves", []):  # 함께 옮긴 약속은 상대가 다를 수 있어 문구를 따로 만든다
                    if words := _appointment_notice(before, r.state, change["item_id"]):
                        _attach_appointment_draft(s, change["item_id"], words)
                        text += f"\n[상대에게 보낼 문구 초안 · 복사해서 직접 보내세요] \"{words}\""
                if note:
                    where = "연락 초안에서 복사해" if _attach_appointment_draft(s, action["item_id"], note) else "복사해서"
                    text += f"\n[상대에게 보낼 문구 초안 · {where} 직접 보내세요] \"{note}\""
                s["chat_options"] = []
                if revised:
                    text += "\n" + "\n".join(revised)
                delay = card.get("_delay") or s.get("active_delay")
                # 신고와 상관없는 변경에는 걸리는 일정이 있을 때만 다시 말한다
                if delay and (card.get("_delay") or any(_delay_ahead(s, _delay_impact(s["state"], delay)).values())):
                    _clear_delay_cards(s)
                    out = chat.delay_followup(s["state"], delay["reported_at"], delay["minutes"],
                                              {"reply": "", "card": None, "action": None},
                                              arrival=delay["arrival"], now=now, item_id=delay.get("item_id"))
                    s["active_delay"] = delay
                    text += "\n" + out["reply"]
                    next_card = out["card"]
                    _save_chat_card(s, next_card, out.get("_delay"))
                    next_options = out.get("options", [])
                if following := card.get("_next"):
                    if next_card or next_options:
                        text += "\n먼저 남은 지연 위험을 확인해 주세요. 두 번째 요청은 다시 말씀해 주세요."
                    else:
                        follow = chat_sequence.respond_next(chat.Intent.model_validate(following), s["state"], now)
                        text += "\n" + follow["reply"]
                        next_card = follow["card"]
                        _save_chat_card(s, next_card, None)
                        next_options = follow.get("options", [])
                        next_edit = follow.get("_resume_edit")
        elif card["action"]["type"] == "vendor_request":
            # 실제 발송은 없다(#69는 해커톤 이후): 시연용 모의 발송 기록만 남긴다
            s["state"].vendor_requests = [*getattr(s["state"], "vendor_requests", []), {
                **action, "simulated": True, "at": _now(s).isoformat()}]
            text = "업체 변경 요청을 시연용 모의 발송으로 기록했어요. 실제로는 보내지 않았어요. 예약은 업체 회신 전까지 그대로예요."
        else:
            d = _user_event(s, card["action"]["type"], **action)
            text, status = d.reason, 409 if d.decision == "hold" else 200
        # 실행이 끝난 뒤에만 지운다: 하루 상한(429) 등으로 막히면 카드가 남아 cached로 다시 확인 가능
        s["cards"].pop(body.card_id, None)  # 한 카드는 한 번만
        if paired := card.get("_paired"):
            s["cards"].pop(paired, None)
        s["chat_options"] = next_options
        _say(s, "assistant", text, **({"card": next_card} if next_card else {}))
        chat_resume.close_turn(s, _now(s), next_edit)
        return JSONResponse({"reply": text, "trip": _trip(s)}, status_code=status)


def _confirm_booking(s: dict, body) -> JSONResponse:
    """예약 맞추기 카드: 승인하면 그새 일정이 바뀌지 않았을 때만 반영한다. "같은 예약인가요?"를 거절하면 추가할지 묻는다."""
    suggestion = s.setdefault("booking_suggestions", {}).get(body.card_id)
    if suggestion is None:
        raise HTTPException(404, "더 새 소식이 있어 이 카드는 닫혔어요. 최신 알림을 확인해 주세요.")
    if body.ok and vendor_replies.invalidated(s, suggestion):
        s["cards"].pop(body.card_id, None)
        s["booking_suggestions"].pop(body.card_id)
        raise HTTPException(409, "업체가 해당 시각은 불가능하다고 알려왔어요. 최신 회신을 확인해 주세요.")
    if body.ok and _refresh_booking(s, body.card_id, suggestion):
        return JSONResponse({"reply": "항공편 소식이 바뀌었어요. 새 카드를 확인해 주세요.", "trip": _trip(s)}, status_code=409)
    s["cards"].pop(body.card_id, None)
    s["booking_suggestions"].pop(body.card_id)
    status, next_card = 200, None
    if not body.ok:
        text = "취소했어요. 바뀐 것은 없어요."
        s.setdefault("booking_declined", {}).update(dict.fromkeys(booking_sync.declined_keys(suggestion)))
        if suggestion.action == "same_item":
            follow = booking_sync.as_new(suggestion, s["state"])
            next_card = _booking_card(follow)
            _save_chat_card(s, next_card, None)
            s["booking_suggestions"][next_card["card_id"]] = follow
            text += " " + follow.text
    else:
        before = s["state"]
        new, text = booking_sync.apply(before, s.setdefault("provenance", {}), suggestion, _now(s))
        if new is None:
            status = 409
        else:
            vendor_replies.record_approval(s, suggestion)
            s["state"] = new
            revised = _after_change(s, before)
            if revised:
                text += "\n" + "\n".join(revised)
    _say(s, "assistant", text, **({"card": next_card} if next_card else {}))
    return JSONResponse({"reply": text, "trip": _trip(s)}, status_code=status)


def _chat_option(s, name, value):
    new, error = policy.set_user_option(s["state"], name, value)
    if error:
        return error, 409
    s["state"] = new
    if "instance_id" in s:
        if name in prefs.SHARED:
            s["overrides"].add(name)
            new.traveler[name] = value
        _recalculate(s)
    text = (f"이번 여행의 위탁 수하물을 ‘{'있음' if value else '없음'}’으로 설정했어요."
            if name == "checked_bag" and isinstance(value, bool) else chat.option_done_text(name, value))
    stale = [r["proposal_id"] for r in policy.recheck_after_options(s["state"]) if not r["valid"]]
    if stale:
        text += f" 바뀐 설정으로는 대기 중인 제안 {', '.join(stale)}이(가) 조건에 맞지 않아요."
    return text, 200


def _place_words(text: str) -> str:
    """카카오로 보내고 여행 기록에 남기는 말이라 전화번호·메일 주소·긴 숫자·비밀번호는 받지 않는다.
    메일 원문과 달리 사용자가 직접 찾는 말이라 'Guesthouse'나 '이름 없는 카페' 같은 가게 이름은 막지 않는다."""
    text = " ".join(text.split())
    if re.search(r"\d{2,4}[ .-]\d{3,4}[ .-]\d{4}|\d{8,}|\S@\S", text) or trip_history._SECRET.search(text):
        raise ValueError("장소 이름이나 주소로 찾아 주세요.")
    return text


PlaceWords = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80), AfterValidator(_place_words)]


class PlaceSearchIn(BaseModel, extra="forbid"):
    query: PlaceWords
    nationwide: bool = False


class PlaceIn(BaseModel, extra="forbid"):
    """/places/search 결과에서 고른 곳. query는 그 결과를 찾은 말이다."""
    place_id: str
    query: PlaceWords


PlaceKind = Literal["history", "art", "cafe", "food", "activity", "shopping", "sea", "nature"]


class ItemIn(BaseModel):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=50)]
    at: datetime  # 시간대가 없으면 여행지 시각으로 본다
    place_id: str | None = None  # 추천(#297)에서 고른 장소. 이름 대신 후보의 이름·위치·머무는 시간을 쓴다
    near: Annotated[str, StringConstraints(strip_whitespace=True, max_length=40)] | None = None  # 추천받을 때 쓴 지역
    query: PlaceWords | None = None  # 직접 찾은 장소면 찾은 말. 이름은 사용자가 쓴 그대로 둔다
    category: PlaceKind | None = None  # 고른 종류. 이름이 '우진해장국'이어도 목록에 식당으로 보인다


SPOT_GONE = "장소를 다시 찾아 주세요."


def _spot_fields(place_id: str, query: str) -> dict | None:
    """직접 찾아 고른 곳을 일정에 붙일 값. 여행 기록에는 장소 ID와 찾은 말만 남는다(trip_history)."""
    if not (place := place_search.spot(place_id, query)):
        return None
    return {"location": place["location"], "place_id": place["id"], "place_query": query, "coords": place["coords"],
            "place_coords": place["coords"], "kakao": {"name": place["name"], "location": place["location"]}}


@app.post("/items")
def post_items(request: Request, body: ItemIn, demo_key: str | None = DemoKey) -> JSONResponse:
    """사용자가 정한 일정을 직접 추가한다(#167). 겹침·지난 시각 검사는 챗봇과 같은 add_item. 모델 호출 0회."""
    with _session(request, demo_key) as s:
        at = body.at if body.at.tzinfo else body.at.replace(tzinfo=ZoneInfo(s["state"].tz))
        fields = {"name": body.name, "at": at.isoformat(), "place_category": body.category}
        if body.place_id and body.query:
            if (found := _spot_fields(body.place_id, body.query)) is None:
                return JSONResponse({"error": SPOT_GONE}, status_code=400)
            fields |= found
        elif body.place_id:
            live = body.place_id.startswith("KAKAO-")
            place = (place_search.find(body.place_id) if live
                     else None if s["scenario_id"] == "custom"  # 실제 여행에 가상 가게를 넣지 않는다
                     else place_recommendations.find_place(place_recommendations.load_candidates(), body.place_id))
            if place is None:
                return JSONResponse({"error": "장소 정보를 다시 확인해야 해요. 추천을 다시 받아 주세요." if live else "알 수 없는 장소예요."},
                                    status_code=400)
            if place["id"] in place_recommendations.taken(s["state"]):
                return JSONResponse({"error": f"{place['name']}은 이미 일정에 있어요."}, status_code=400)
            stay = place_recommendations.stay_minutes(s["state"].traveler.get("pace"))
            # 추천을 고른 뒤 시각을 바꿨을 수 있어 추천과 같은 검사를 다시 한다
            local = at.astimezone(ZoneInfo(s["state"].tz))
            if live:
                error, _, place = place_search.verify(s["state"], place, local, stay, _now(s), fresh=True)
            else:
                error, _ = place_recommendations.check_place(s["state"], place, local, stay, _now(s))
            if error:
                return JSONResponse({"error": error}, status_code=400)
            fields.update(name=place["name"], location=place["location"], place_id=place["id"], duration_min=stay,
                          coords=place.get("coords"), place_coords=place.get("coords"),
                          **{k: place[k] for k in ("opens", "closes") if place.get(k)})
            if live:  # 이름·주소·좌표는 서버 메모리에만 둔다. 여행 기록에는 ID와 검색 조건만 남는다(trip_history)
                fields.update(place_category=place["category"], place_near=body.near and trip_history.clean(body.near),
                              kakao={"name": place["name"], "location": place["location"]})
        r = schedule.add_item(s["state"], fields, _now(s))
        if not r.ok:
            if (dup := booking_sync.duplicate(body.name, at, s["state"])) and dup[0] == "same":
                # 같은 일정을 또 넣음(H11): 하나만 두고, 사용자도 넣었다는 것을 출처에 남긴다
                row = s.setdefault("provenance", {}).setdefault(dup[1].id, {})
                row["also"] = sorted({*row.get("also", []), "user"})
            return JSONResponse({"error": r.message}, status_code=400)
        before, s["state"] = s["state"], r.state
        _touch(s, before)
        # 채팅으로 추가할 때와 같이 대기 중인 이동 제안도 새 일정에 맞춰 다시 본다
        message = "\n".join([r.message, *_after_change(s, before)])
        return JSONResponse({"message": message, "trip": _trip(s)})


@app.post("/items/{item_id}/place")
def post_item_place(request: Request, item_id: str, body: PlaceIn, demo_key: str | None = DemoKey) -> JSONResponse:
    """장소 없이 넣은 일정에 장소를 정한다. 지도·날씨·택시가 이 위치를 쓴다."""
    with _session(request, demo_key) as s:
        if (fields := _spot_fields(body.place_id, body.query)) is None:
            return JSONResponse({"error": SPOT_GONE}, status_code=400)
        item = next((i for i in s["state"].items if i.id == item_id), None)
        if item and place_recommendations.kakao_named(item):  # 다시 찾지 못한 추천 장소의 저장용 이름은 새 장소에 맞지 않는다
            fields["name"] = body.query
        r = schedule.set_place(s["state"], item_id, fields)
        if not r.ok:
            return JSONResponse({"error": r.message}, status_code=400)
        before, s["state"] = s["state"], r.state
        _touch(s, before)
        return JSONResponse({"message": "\n".join([r.message, *_after_change(s, before)]), "trip": _trip(s)})


@app.post("/places/search")
def search_places(request: Request, body: PlaceSearchIn, demo_key: str | None = DemoKey) -> dict:
    """직접 추가할 장소를 이름이나 주소로 찾는다. 집 주소를 쓸 수도 있어 주소(URL)에 싣지 않는다."""
    with _session(request, demo_key) as s:
        area = "" if body.nationwide else map_places.region_of(s)
    if not place_search.enabled():
        raise HTTPException(503, "지금은 장소를 찾을 수 없어요.")
    try:  # 김포·인천은 공항이 있는 곳일 뿐이고 해외는 카카오에 없다. 전국에서 찾는다
        return place_search.search(body.query, area if area in ("제주", "제주시", "서귀포", "서울", "부산") else "")
    except place_search.Unavailable:
        raise HTTPException(503, "지금은 장소를 찾을 수 없어요.") from None


@app.get("/places/recommendations")
def get_place_recommendations(request: Request, at: datetime,
                              category: PlaceKind | None = None,
                              near: Annotated[str, StringConstraints(strip_whitespace=True, max_length=40)] | None = None,
                              demo_key: str | None = DemoKey) -> dict:
    """취향에 맞는 장소 최대 3곳(#297). 지도 키가 있으면 실제로 검색하고, 없으면 예제 여행만 시연 목록을 쓴다. 모델 호출은 없다."""
    with _session(request, demo_key) as s:
        at = at if at.tzinfo else at.replace(tzinfo=ZoneInfo(s["state"].tz))
        now, live = _now(s), place_search.enabled()
        if not live:
            if s["scenario_id"] == "custom":  # 실제 여행에 가상 가게를 권하지 않는다
                raise HTTPException(503, "지금은 장소를 찾을 수 없어요.")
            return place_recommendations.recommend_places(s["state"], at, now, place_recommendations.load_candidates(), category)
        state = s["state"].model_copy(deep=True)
    try:  # 지도 조회는 잠금을 풀고 한다
        return place_search.recommend(state, at, now, category, near or None)
    except place_search.Unavailable:
        raise HTTPException(503, "지금은 장소를 찾을 수 없어요.") from None


@app.delete("/items/{item_id}")
def delete_item(request: Request, item_id: str, demo_key: str | None = DemoKey) -> JSONResponse:
    """사용자가 정한 일정을 지운다(#167). 위험하다고 알린 일정이면 대기 중인 추천·연락 초안도 다시 만든다."""
    with _session(request, demo_key) as s:
        r = schedule.remove_item(s["state"], item_id)
        if not r.ok:
            return JSONResponse({"error": r.message}, status_code=400)
        before, s["state"] = s["state"], r.state
        _touch(s, before)
        return JSONResponse({"message": "\n".join([r.message, *_after_change(s, before)]), "trip": _trip(s)})


# 예제 대안의 이동 수단 종류(sample-data/scenarios/options.json과 같은 값). 기본 상태에 넣으면 녹화와 달라져 취향을 쓸 때만 채운다
MODES = {"ALT-TAXI": "taxi", "ALT-CALLTAXI": "taxi", "ALT-LIMO": "limousine", "ALT-BUS": "public", "ALT-BUS-CHEAP": "public"}


def _transport_modes(state) -> None:
    if state.traveler.get("preferred_transport", "any") != "any":
        for option in state.alternatives:
            if mode := MODES.get(option["id"]):
                option.setdefault("mode", mode)


def _shown(s: dict, state: TripState, event: Event, d: Decision) -> dict:
    """화면용 정보에 취향과 추천의 관계를 덧붙인다. 직접 고른 취향이 없으면 녹화와 같은 형식이다."""
    explicit = ({*s["shared"], *s["overrides"]} if "shared" in s  # 불러오는 중에는 instance_id가 아직 없다
                else {row["name"] for row in getattr(state, "options_log", [])})
    why = first_pick.explain(state, d, explicit)
    return {**shown(state, event, d), **({"why": why} if why else {})}


def _taste(state) -> dict:
    return {"budget": state.traveler.get("max_extra_cost"), "decide_style": state.traveler.get("decide_style", "compare")}


def _appointment_notice(before, after, item_id: str) -> str | None:
    """사람과의 약속 시각을 바꾸면 상대에게 보낼 문구 초안을 붙인다. 앱은 보내지 않는다(복사해서 직접 전송)."""
    old = next((i for i in before.items if i.id == item_id), None)
    new = next((i for i in after.items if i.id == item_id), None)
    if not (old and new and new.type == "appointment" and old.at and new.at and old.at != new.at):
        return None
    tz = ZoneInfo(after.tz)
    was, now_at = parse_aware(old.at).astimezone(tz), parse_aware(new.at).astimezone(tz)
    when = (lambda d: f"{d:%H:%M}") if was.date() == now_at.date() else (lambda d: f"{d:%m/%d %H:%M}")
    verb = "미뤄도" if now_at > was else "당겨도"
    return f"{new.display_name} 시간을 {when(was)}에서 {when(now_at)}로 {verb} 괜찮을까요?"


def _weather_notice(before, after, context, index) -> str | None:
    """날씨 추천을 승인했을 때 함께 가는 사람에게 보낼 문구. 앱은 보내지 않는다."""
    chosen = context["options"][index]
    if chosen["kind"] == "time":
        return _appointment_notice(before, after, context["item_id"])
    old = next(i for i in before.items if i.id == context["item_id"]).display_name
    return (f"날씨가 안 좋다고 해서 {old} 대신 {chosen['place']['name']}에 가려고 해요. 괜찮을까요?"
            if chosen["kind"] == "place" else f"날씨가 안 좋다고 해서 {old} 일정은 빼려고 해요. 괜찮을까요?")


def _attach_appointment_draft(s: dict, item_id: str, text: str) -> bool:
    """연락 초안 화면은 마지막 개입 단계의 초안을 보여 준다. 그 단계가 있으면 바뀐 약속 안내로 지각 안내를 대신한다.
    shortcut: 개입 단계가 없는 여행(지연 소식 없음)은 채팅 문구로만 안내한다, 단독 초안 목록이 생기면 옮긴다."""
    step = next((st for st in reversed(s["steps"]) if st.get("decision") == "intervene"), None)
    if step is None:
        return False
    drafts = [d for d in step["shown"]["drafts"]
              if d.get("kind") not in ("late_notice", "appointment_change") or d.get("item_id") not in (None, item_id)]
    step["shown"]["drafts"] = [*drafts, {"kind": "appointment_change", "text": text, "citations": [],
                                         "item_id": item_id, "needs_vendor_confirmation": False}]
    return True


def _after_change(s: dict, before, *, retell: bool = True) -> list[str]:
    """일정이 바뀐 뒤 할 일. 채팅 카드·예약 메일·Slack 합의·화면 추가와 삭제가 모두 여기를 거친다(tests/test_one_answer.py)."""
    messages = _recalculate_after_chat_edit(s, before)
    if delay := s.get("active_delay"):
        old, new = _delay_impact(before, delay), _delay_impact(s["state"], delay)
        first = next(iter(old.at_risk), None)
        if first is None or new.at_risk[:1] != [first] or new.new_times[f"arrive.{first}"] != old.new_times[f"arrive.{first}"]:
            _clear_delay_cards(s)  # 옛 일정으로 만든 제안. 첫 위험이 그대로면 아직 승인할 수 있게 둔다
        old, new = ({*v["at_risk"], *v.get("maybe", ())} for v in (_delay_ahead(s, old), _delay_ahead(s, new)))
        names = [i.display_name for i in s["state"].items if i.id in new - old]
        if names and retell:
            messages.append(f"{delay['minutes']}분 늦는다고 하신 것을 넣으면 {', '.join(names)}에도 늦을 수 있어요.")
    return messages


def _recalculate_after_chat_edit(s: dict, before) -> list[str]:
    """이미 평가한 운항 변경 중 일정 수정으로 영향이 바뀐 것만 다시 판단한다."""
    pending = {p.source_event_id for p in before.proposals if p.status == "pending_approval"}
    quiet = s.get("quiet", set()) - pending - s.get("unavailable", set())
    candidates = pending | s.get("unavailable", set()) | quiet
    after, affected = s["state"], set()
    log = after.schedule_log
    edited = {entry["item_id"] for entry in log[-(log[-1].get("batch") or 1):]}  # 함께 옮긴 약속은 모두 본다
    required = set(after.traveler.get("must_keep", []))

    def candidate_terms(state, impact, event):
        options = find_alternatives(state, impact, state.traveler, event=event)
        return [(a.id, a.passed, a.arrive, a.depart, a.airport_arrive, a.cost, a.transfers,
                 a.at_risk, required.intersection(a.unconfirmed or []),
                 a.reason if a.kind == "ground" and a.kept is not None else None) for a in options]

    for source in candidates:
        if not (event := s["events"].get(source)) or event.trip_id != before.trip_id:
            continue
        # 후보가 없으면 정정 때 철회되는 제안도 없다. 같은 편·운항일의 이전 통지를 되살리지 않는다.
        base = next((n for n in before.notified if n["event_id"] == source), None)
        if base and base.get("key") and superseded_question(event, base, before):
            s.get("unavailable", set()).discard(source)
            quiet.discard(source)
            continue
        if s.get("gmail"):
            ground_rides.refresh(after, event)  # 숙소를 바꿨으면 이전 숙소까지의 요금을 쓰지 않는다
        old, new = calc.propagate_delay(before, event), calc.propagate_delay(after, event)
        if source in quiet:  # 조용히 넘긴 소식은 늦는 일정이 새로 생길 때만 꺼낸다
            if set(new.at_risk) - set(old.at_risk):
                affected.add(source)
            continue
        # 무관한 장소 미정 안내는 기존 제안을 교체할 근거가 아니다.
        if (edited.intersection([*old.at_risk, *new.at_risk]) or old.at_risk != new.at_risk
                or old.unconfirmed != new.unconfirmed or old.new_times != new.new_times or old.transfer_time_unknown != new.transfer_time_unknown
                or candidate_terms(before, old, event) != candidate_terms(after, new, event)):
            affected.add(source)
    if not affected:
        return []
    steps = [(step, source) for step, source in _judged_steps(s) if source in affected]
    # 공항 출발 시각에는 여유가 있어도 개별 이동편은 약속에 늦을 수 있다.
    prior = {source: {a["id"] for a in step["shown"]["alternatives"] if a["pass"]}
             for step, source in steps}
    _recalculate(s, affected)
    names = {a["id"]: a.get("name", a["id"]) for a in after.alternatives}
    messages = []
    for step, source in steps:
        data = step["shown"]
        added = [a for a in data["alternatives"] if a["pass"] and edited.intersection(a.get("kept") or [])
                 and a["id"] not in prior[source]]
        if added and data.get("proposal_id"):
            for option in added:
                name = names.get(option["id"], option["id"])
                messages.append(f"{name} 이용이 새로 가능해졌어요. {option['reason']}")
            messages.append("이동편은 아직 확정되지 않았어요. 원하는 이동편을 별도로 승인해 주세요.")
        else:
            # 공항에서 나오는 시간을 모르면 거둘 이동 제안도 없었다
            head = "바뀐 도착 시각으로 다시 확인했어요" if not data["alternatives"] and (data["impact"] or {}).get("unconfirmed") or step["after_event"] in quiet else "기존 이동 제안 재계산"
            messages.append(f"{head}: {step['reason']}")
    return messages


def _recalculate(s: dict, affected: set[str] | None = None) -> None:
    """설정·기억·일정 변경 후 대기 중이거나 조건 때문에 숨긴 제안만 다시 계산한다."""
    state = s["state"].model_copy(deep=True)
    _transport_modes(state)
    pending = {p.source_event_id: p for p in state.proposals if p.status == "pending_approval"}
    # 저장된 예산으로 처음부터 추천이 없었어도 조건을 풀면 다시 비교한다.
    sources = set(pending) | s.get("unavailable", set()) if affected is None else affected
    for step, source in _judged_steps(s):
        event = s["events"].get(source)
        if source not in sources or not event:
            continue
        if s.get("gmail"):
            ground_rides.refresh(state, event)
        previous = pending.get(source)
        if previous:
            if affected is None:
                state.proposals.remove(previous)
            else:
                previous.status = "withdrawn"
        private = "instance_id" in s
        if (private or affected is not None) and previous:
            s["cards"] = {k: c for k, c in s["cards"].items()
                          if c["action"].get("proposal_ref") != previous.proposal_id}
        base = next((n for n in state.notified if n["event_id"] == source), None)
        if base:
            base.pop("flight_offer", None)
        impact = calc.propagate_delay(state, event)
        if affected is None and not calc.exit_unknown(impact) and (previous or not no_impact("flight_change", event, state)):
            impact = None  # 취향만 바뀌었다: 위험은 그대로이고 이동편만 다시 고른다
        if impact is not None and event.flight and resolve_flight(state, event) is None:
            # 다른 편으로 바꾸거나 취소한 항공편: 계산할 편이 없는 것이지 위험이 없는 것이 아니다
            d = Decision(decision="hold", reason="항공편이 바뀌거나 취소돼 이전 이동 제안을 거뒀어요. 이어지는 일정을 확인해 주세요.",
                         impact=impact)
        elif impact is not None and not impact.at_risk:
            if not impact.unconfirmed and no_impact("flight_change", event, state):
                d = Decision(decision="silent_no_impact", reason="일정 변경 후 남은 위험이 없어요.", impact=impact)
            else:
                d = Decision(decision="hold", reason="일정 변경 후 남은 위험을 판단하려면 일정 정보를 확인해야 해요.",
                             impact=impact)
        elif impact is not None and calc.exit_unknown(impact):
            d = _certain_risk(impact)
        else:
            # 개인화 지상 이동은 원문·거절 이력 검증을 거친다. 항공편은 기존 예약 검사를 유지한다.
            d = agent.personalized_ground(event, state) if private else None
            if d is None:
                d = _unrecorded(event, state)
                choice = next((a for a in d.alternatives if d.proposal and a.id == d.proposal.alternative_id), None)
                # 이동편이 없어도 검증된 업체 문의는 남긴다.
                if (choice is None and not d.drafts) or (
                    choice and choice.kind == "flight" and not user_events.remember_flight(state, event, choice)
                ):
                    impact = impact or calc.propagate_delay(state, event)
                    d = Decision(decision="intervene", reason="고른 취향에 맞는 이동 방법 없음", impact=impact,
                                 alternatives=find_alternatives(state, impact, state.traveler, event=event))
                elif choice:
                    d.reason += f" · {choice.reason}"
                    d.proposal.source_event_id = source
                    d.proposal.rental_item_ids = [x.item_id for x in d.drafts if x.kind == "vendor_request"]
        if (s.get("gmail") and not d.proposal and d.decision != "silent_no_impact" and d.impact
                and ground_rides.departed(d.impact)):
            d.reason = ground_rides.DEPARTED
        unavailable = s.setdefault("unavailable", set())
        if d.proposal:
            if private or affected is not None or any(p.proposal_id == d.proposal.proposal_id for p in state.proposals):
                d.proposal.proposal_id = f"PRP-{uuid.uuid4().hex}"
            state.proposals.append(d.proposal)
            unavailable.discard(source)
        else:
            unavailable.add(source)
        if "alerts" in s:
            # 알림은 그 판단 단계의 id로 열려 있다(답을 듣고 다시 판단했으면 답의 id)
            alerts.update(s["alerts"], state, event.model_copy(update={"event_id": step["after_event"]}), d,
                          recalculated_at=_now(s))
        step.update(reason=d.reason, decision=d.decision, proposal_status=d.proposal.status if d.proposal else None,
                    shown=_shown(s, state, event, d), personalized=_taste(state))
        if step.get("news") and d.impact and (news := _news(state, event, d)):
            step["news"] = news  # 채팅 답도 다시 계산한 위험을 쓴다
    s["state"] = state


class OnboardingIn(BaseModel, extra="forbid"):
    options: dict = {}
    shared_revision: int = -1  # 예전 화면이 보내던 값. 저장할 때 이 여행이 읽은 버전으로 확인한다
    start: date | None = None  # 예전 화면이 보내던 여행 기간. 이제 새 여행을 만들 때 정한다(NewTrip)
    end: date | None = None


def _apply_onboarding(s, body: OnboardingIn):
    """고른 카드만 저장한다. 처음이면 계정 공통 취향으로, 다시 고르면 이 여행에만. 공통 취향이 된 값을 돌려준다."""
    if "instance_id" not in s:
        raise HTTPException(422, "온보딩에서 선택할 수 없는 항목이에요.")
    options = dict(body.options)
    if "place_interests" in options and (
            error := policy._check_option(s["state"], "place_interests", options["place_interests"])):
        raise HTTPException(422, error)
    common = {k: v for k, v in options.items() if k != "place_interests"}
    prefs.check_preferences(common)
    if s["onboarded"]:
        s["overrides"].update(common)
        common = {}
    s["shared"].update(common)
    traveler = s["state"].traveler
    changed = any(traveler.get(k) != v for k, v in options.items())
    traveler.update(options)
    if changed:
        s["cards"].clear()
        _recalculate(s)
    return common


@app.post("/onboarding/done")
def post_onboarding_done(request: Request, body: OnboardingIn | None = None,
                         demo_key: str | None = DemoKey) -> dict:
    """완료 표시는 계정에 한 번 남긴다(로컬 시연은 현재 세션에만)."""
    period = _period(body.start, body.end) if body else None
    with _session(request, demo_key) as s:
        common = _apply_onboarding(s, body) if body and body.options else {}
        if "instance_id" in s and not s["onboarded"]:
            s["onboarding"] = common  # trip_memory.journey가 계정에 함께 저장한다
        if period and s["scenario_id"] == "custom":  # 예제 여행의 날짜는 정해져 있다
            s["trip_start"] = period[0]
        if "instance_id" not in s and getattr(s["state"], "options_log", None):  # 모두 건너뛰면 처음 추천 그대로
            _recalculate(s)
        s["onboarded"] = True
        return _trip(s)


def _booking_ai():
    """로그인 사용자 예약 메일을 AI로 읽는 함수. 실제 모델을 못 쓰면(녹화 재생 모드) None → 규칙으로 읽는다.
    호출마다 하루 상한(DAILY_LLM_CALLS)을 하나 잡고, 다 쓰면 그 메일은 규칙으로 읽는다. 같은 메일은 다시 부르지 않는다."""
    mode = _gmail_mode(None)
    if mode == "cached":
        return None
    reader = None

    def read(mail):
        nonlocal reader
        if _used_today() >= DAILY_LLM_CALLS:
            return None
        reader = reader or booking_extract.structured(agent.make_model(mode))
        _USED["calls"] += 1
        return booking_extract.read_mail(mail, reader)
    return read


def _review_key(card: dict) -> tuple[str, str]:
    """메일 ID는 이미 해시다. Slack은 방·메시지 식별자를 그대로 저장하지 않는다."""
    if card.get("source") == "slack":
        raw = card.get("source_record_id") or card["id"]
        return "slack", sha256(raw.encode()).hexdigest()
    return "gmail", card["id"]


# Google 접근 토큰은 최대 2048바이트. 암호화해 쿠키(브라우저 한도 4KB)에 담으므로 그 이상은 받지 않는다
GmailToken = Annotated[str, StringConstraints(min_length=1, max_length=2048, pattern=r"^[\x21-\x7e]+$")]


class GmailIn(BaseModel):
    token: GmailToken


def _gmail_store(request: Request) -> trip_memory.Store:
    store = trip_memory.connect(request)
    if not store:
        raise HTTPException(404, "개인 여행에서만 Gmail을 연결해요.")
    return store


@app.post("/gmail/session")
def open_gmail(request: Request, body: GmailIn, response: Response) -> dict:
    """Google 동의 직후 화면이 한 번 넘긴 토큰을 서버에 두고, 브라우저에는 세션 쿠키만 준다.
    메일함 주인 확인은 Gmail을 읽을 때마다 한다(personal_gmail.inbox)."""
    gmail_session.close(request.cookies.get(gmail_session.COOKIE))
    store = _gmail_store(request)
    sid, until = gmail_session.open_session(store.owner, body.token)
    with _LOCK:
        trip_memory.reset_gmail_poll(store)
    response.set_cookie(gmail_session.COOKIE, sid, max_age=gmail_session.TTL, httponly=True, secure=True,
                        samesite="strict", path="/")
    return {"expires_at": int(until * 1000)}


@app.get("/gmail/session")
def gmail_status(request: Request) -> dict:
    """연결돼 있으면 끝나는 시각(ms). 새로고침해도 늘리지 않는다"""
    found = gmail_session.lookup(request.cookies.get(gmail_session.COOKIE), _gmail_store(request).owner)
    return {"expires_at": int(found[1] * 1000) if found else 0}


@app.delete("/gmail/session")
def close_gmail(request: Request, response: Response) -> dict:
    """로그아웃·연결 끊기. 로그인 확인 없이도 이 브라우저의 세션은 지운다"""
    gmail_session.close(request.cookies.get(gmail_session.COOKIE))
    response.delete_cookie(gmail_session.COOKIE, path="/", secure=True, httponly=True, samesite="strict")
    return {"expires_at": 0}


@app.get("/bookings")
def get_bookings(request: Request, demo_key: str | None = DemoKey, start: date | None = None, end: date | None = None) -> dict:
    """저장한 선택은 같은 사용자·여행에서만 복원한다. 원본 예제 파일은 그대로 둔다.
    start·end: 여행 기간(온보딩·메일 연결 화면에서 고름). 그 기간의 예약만 '확실'로 고른다."""
    store = trip_memory.connect(request)
    if store:
        row = store.load(trip_memory.requested_trip(request))
    period = _period(start, end)
    cards, _ = personal_gmail.bookings(request, store, period, _booking_ai()) if store else _bookings(demo_key, period)
    data = {"source": "gmail", "trip_id": None, "tz": load_trip_state().tz, "cards": cards}
    if store:
        choices = store.booking_choices(row.id)
        data["cards"] = [c for c in data["cards"] if choices.get(_review_key(c)) is not False]
        data["picked"] = [c["id"] for c in data["cards"] if choices.get(_review_key(c))]
    return data


def _locate(state) -> None:
    """예약 메일의 주소로 지도 좌표를 찾는다(카카오→Google, 정확히 한 곳일 때만, 하루 상한 안에서).
    못 찾으면 비워 둔다: 이름으로 좌표를 짐작하지 않는다. 항공편은 공항 코드로 그린다."""
    for item in state.items:
        if item.type != "flight" and not routes.point(item) and (point := routes.geocode(getattr(item, "location", None))):
            item.coords = item.place_coords = point


class CreateTripIn(BaseModel):
    selected: dict[str, dict[str, str]]  # 고른 카드 ID → 사용자가 고친 값(칸 이름 → 글자)
    start: date | None = None  # 여행 기간. 예약 목록을 읽을 때와 같은 값이어야 같은 카드가 나온다
    end: date | None = None


def _preparing(s) -> bool:
    """예약을 넣기 전의 여행(처음 열리는 예제·빈 여행). 여기서 따로 정한 취향은 곧 만들 여행에 이어 쓴다."""
    return s["scenario_id"] != "custom" or not s["state"].items


@app.post("/trip")
def create_trip(request: Request, body: CreateTripIn, demo_key: str | None = DemoKey) -> dict:
    """고른 예약 카드로 새 여행을 연다(#166). 실제 예약은 바꾸지 않고, 모델 호출 0회."""
    from reroute.agent.booking_extract import Card

    store = trip_memory.connect(request)
    period = _period(body.start, body.end)
    cards, mails = personal_gmail.bookings(request, store, period, _booking_ai()) if store else _bookings(demo_key, period)
    with _LOCK:
        template = load_trip_state()
        current = None
        onboarded, taste = bool(store and store.onboarded()), {}
        previous = None
        if store and "X-Trip-Id" in request.headers:
            target = trip_memory.requested_trip(request)
            try:
                with trip_memory.journey(store, request) as current:
                    previous = current["instance_id"]
                    if _preparing(current):
                        taste = prefs.trip_taste(current)
            except HTTPException as exc:
                if exc.status_code != 410:
                    raise
                # 소유권 확인을 마친 구버전 예약 여행이다. 기존 행을 덮어쓰지 않는다.
            choices = store.booking_choices(target)
            if any(c["id"] in body.selected and choices.get(_review_key(c)) is False for c in cards):
                raise HTTPException(412, "이미 제외한 예약이 있어요. 예약 목록을 다시 열어 주세요.")
            if choices:  # 이 여행에서 따로 정한 취향은 이미 다른 예약 여행에 썼다
                taste = {}
        elif not store and _S:
            _check_local_owner(request)
            onboarded = _S["onboarded"]
            if _preparing(_S):
                template.traveler = dict(_S["state"].traveler)
        if store:
            template.traveler["must_keep"] = []
            template.traveler.pop("food_taste", None)
        try:
            state = build_trip(template, [Card.model_validate(c) for c in cards], body.selected, personal=store is not None)
        except ValueError as e:
            raise HTTPException(422, str(e)) from e
        _locate(state)
        picked = [c for c in cards if c["id"] in body.selected]
        s = {"scenario_id": "custom", "mode": "cached" if store else _gmail_mode(demo_key), "state": state, "steps": [], "seq": 0, "events": {},
             "onboarded": onboarded, "chat": [], "cards": {}, "chat_options": [],
             "bookings": {} if store else chat.booking_sources(picked, mails, None, None)}  # 고른 예약 메일만 근거로
        # 실제 메일함의 여행은 실제 시각으로 돈다. 이후 소식 메일은 세션을 열 때마다 관문·에이전트로 들어간다
        # 예제 택시·리무진 운임은 실제 메일 여행의 근거로 쓰지 않는다.
        state.alternatives = []
        s.update(gmail=True, clock="gmail", created_at=datetime.now(ZoneInfo(state.tz)), trip_start=period and period[0])
        s["gmail_booking"] = gmail_api.trip_booking([m for m in mails if m.record_id in body.selected], state)
        if store:
            s["vendor_links"] = vendor_replies.links(state, body.selected, mails)
            request.state.trip_revision = 0
            reviews = []
            for card in cards:
                if card["status"] == "excluded" or card["kind"] == "other":
                    continue
                source, record_id = _review_key(card)
                reviews.append({"source": source, "source_record_id": record_id, "picked": card["id"] in body.selected})
            trip_memory.start_custom(store, s, previous, reviews, taste)
            slack_watch.release(current)
        else:
            tools_read._RECORDS.clear()
            slack_watch.release(_S)
            _S.clear()
            _S.update(s)
        return _trip(s)
