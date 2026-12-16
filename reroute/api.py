"""localhost 서버 (#110). 기존 함수만 부르고, 상태는 이 프로세스 메모리의 여행 하나뿐이다.

실행: uvicorn reroute.api:app --port 8000   (localhost 전용, 배포 #36·#37 범위 밖)
응답 형식은 frontend/src/types/records.ts의 Snapshot·Step과 같은 이름을 쓴다.
"""

import hmac
import json
import os
import uuid
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from time import monotonic
from typing import Annotated, Any
from zoneinfo import ZoneInfo

from dotenv import load_dotenv
from fastapi import FastAPI, Header, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, StringConstraints

from reroute import gmail_push
from reroute.agent import agent, chat, tools_read, user_events
from reroute.config import resolve_mode
from reroute.gates import channel_filter
from reroute.gates.prefilter import gate_in
from reroute.gmail_api import router as gmail_router
from reroute.pipeline.gmail import read_folder
from reroute.pipeline.gmail_flow import _unrecorded
from reroute.pipeline.gmail_flow import agent_lock as _LOCK
from reroute.pipeline.runner import snapshot
from reroute.tools import calc, policy, schedule
from reroute.tools.alternatives import find_alternatives
from reroute.tools.booking_trip import build_trip
from reroute.tools.loader import ROOT, load_scenario_inputs, load_trip_state
from reroute.tools.policy import Reason
from reroute.tools.presentation import active_booking_cards, shown
from reroute.types import Decision, Event

DEFAULT_SCENARIO = "S1"
app = FastAPI(title="ReRoute (localhost)")
app.include_router(gmail_router)
app.include_router(gmail_push.router)


@app.on_event("startup")
def start_gmail_push():
    load_dotenv()
    gmail_push.start()


@app.on_event("shutdown")
def stop_gmail_push():
    gmail_push.stop()
# 화면 개발 서버(vite 기본 5173)에서 부를 수 있게. localhost만 허용
app.add_middleware(CORSMiddleware, allow_origins=["http://localhost:5173", "http://127.0.0.1:5173", "https://reroute-demo.vercel.app"],
                   allow_methods=["*"], allow_headers=["*"])
_S: dict[str, Any] = {}  # scenario_id, mode, state, steps, seq, scenario_time, started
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
    # Render는 RENDER_EXTERNAL_URL을 자동으로 넣는다: REROUTE_PUBLIC을 빠뜨려도 공개 서버로 잠근다
    public = os.getenv("REROUTE_PUBLIC") == "1" or bool(os.getenv("RENDER_EXTERNAL_URL"))
    if mode != "cached" and public:
        secret = os.getenv("REROUTE_DEMO_KEY") or ""
        if not (secret and demo_key and hmac.compare_digest(secret.encode(), demo_key.encode())):
            return "cached"
    return mode


def _process(s: dict, event: Event) -> Decision:
    """runner.replay의 이벤트 한 건 처리와 같은 순서: 동행 채널 필터 / 관문 → 에이전트."""
    # shortcut: runner.replay 루프 안의 분기를 옮겨 둠, runner에 '이벤트 한 건 처리' 함수가 생기면 그걸 부른다
    state = s["state"]
    paid = s["mode"] != "cached"
    if paid and _used_today() >= DAILY_LLM_CALLS:  # 이벤트마다 호출 전에 본다: 넘쳐도 이벤트 하나(최대 12회)까지
        raise HTTPException(429, f"오늘 실제 모델 호출 상한({DAILY_LLM_CALLS}회)에 닿았습니다. 시연 암호 없이 부르면 녹화 재생으로 동작합니다.")
    if event.source == "slack":
        d = channel_filter.handle(event, state)
    else:
        gate = gate_in(event, state)
        d = agent.run(event, state, s["mode"]) if gate["pass"] else Decision(decision=gate["decision"], reason=gate["reason"])
    if paid:  # shortcut: 실패한 이벤트 도중의 호출은 못 셈(이벤트당 상한 12회가 막음)
        _USED["calls"] += d.llm_calls
    if d.proposal:
        state.proposals.append(d.proposal)
    s["steps"].append({
        "after_event": event.event_id, "decision": d.decision, "reason": d.reason,
        "proposal_status": d.proposal.status if d.proposal else None, "llm_calls": d.llm_calls,
        "shown": shown(state, event, d),
    })
    return d


@lru_cache(maxsize=1)
def _booking_records() -> tuple[list[dict], list, str | None]:
    """예제 예약 메일(sample-data의 가짜 메일)과 그 분류 결과(#113). 실제 Gmail 메일은 넣지 않는다(공개 기록 규칙)."""
    path = ROOT / "frontend" / "public" / "records" / "bookings.json"
    if not path.exists():
        return [], [], None
    data = json.loads(path.read_text(encoding="utf-8"))
    return data["cards"], read_folder(), data.get("trip_id")


def reset(scenario_id: str = DEFAULT_SCENARIO, demo_key: str | None = None) -> None:
    """시나리오의 시작 상태를 읽고, 첫 사용자 이벤트 전까지의 소식을 처리해 승인 대기 제안까지 만든다."""
    load_dotenv()  # 모드 결정이 .env의 키·REROUTE_MODE를 봐야 함 (키는 서버 .env에만)
    state, events = load_scenario_inputs(scenario_id)
    s = {"scenario_id": scenario_id, "mode": _mode(demo_key), "state": state, "steps": [], "seq": 0,
         "events": {e.event_id: e for e in events},  # 취향을 고른 뒤 추천을 다시 계산할 원본 이벤트(#167)
         "onboarded": False,  # shortcut: 서버 메모리에만, 영구 저장은 #168
         "chat": [], "cards": {}, "chat_options": [],  # 대화 기록·확인 대기 카드도 여행 단위: reset 때 같이 비운다
         "bookings": chat.booking_sources(*_booking_records()[:2], _booking_records()[2], state.trip_id)}
    old = dict(tools_read._RECORDS)
    tools_read._RECORDS.clear()  # runner.replay와 같은 이유: 원문 저장소가 프로세스 전역이라 이전 여행 원문이 섞이지 않게
    try:
        for event in events:
            # 화면에서 응답할 차례가 된 시각까지만 진행한다. 예제의 승인·거절 내용은 쓰지 않는다.
            s["scenario_time"] = event.occurred_at
            if event.source == "user":
                break  # 승인·거절은 화면·챗봇이 /approve·/reject로 보낸다
            _process(s, event)
    except Exception:
        tools_read._RECORDS.clear()  # 실패(CacheMiss 등)하면 이전 여행을 그대로 둔다
        tools_read._RECORDS.update(old)
        raise
    s["started"] = monotonic()
    _S.clear()  # 다 만든 뒤에만 바꿔 넣는다: 반쯤 만든 상태가 남지 않게
    _S.update(s)


def _now() -> datetime:
    """시연 시각에 실제로 기다린 시간을 더한 '지금'. 출발 직전의 늦은 승인·지난 시각 검사에 쓴다."""
    if "scenario_time" in _S:
        return _S["scenario_time"] + timedelta(seconds=monotonic() - _S["started"])
    return datetime.now(UTC)


def _user_event(type_: str, **fields) -> Decision:
    """화면의 버튼을 시나리오의 사용자 이벤트(user_approved·user_rejected)와 같은 모양으로 만든다."""
    _S["seq"] += 1
    rid = f"api-{_S['seq']}"
    now = _now()
    event = Event(event_id=f"API-{_S['seq']}", source="user", source_record_id=rid, type=type_,
                  trip_id=_S["state"].trip_id, tz=_S["state"].tz, occurred_at=now, **fields)
    return _process(_S, event)


def _trip() -> dict:
    s = _S["state"]
    return {"scenario_id": _S["scenario_id"], "mode": _S["mode"], "trip_id": s.trip_id, "tz": s.tz,
            **snapshot(s), "steps": _S["steps"], "chat": _S["chat"],
            "traveler": s.traveler, "onboarded": _S["onboarded"],
            # 챗봇이 바꾼 일정 기록, 업체 변경 요청(전부 시연용 모의 발송 — 화면에 그렇게 표시)
            "schedule_log": getattr(s, "schedule_log", []), "vendor_requests": getattr(s, "vendor_requests", [])}


def _answer(d: Decision) -> JSONResponse:
    """hold(적용 안 됨)는 409로 돌려 화면이 실패를 구분하게 한다. 본문 형식은 같다."""
    body = {"decision": d.decision, "reason": d.reason, "trip": _trip()}
    return JSONResponse(body, status_code=409 if d.decision == "hold" else 200)


class ResetIn(BaseModel):
    scenario_id: str = DEFAULT_SCENARIO


class ApproveIn(BaseModel):
    proposal_id: str = "first_proposal"


class RejectIn(BaseModel):
    proposal_id: str = "first_proposal"
    reason: Reason = "custom"
    chosen_instead: str | None = None


DemoKey = Header(None, alias="X-Demo-Key")


def _ensure(demo_key: str | None) -> None:
    if not _S:
        reset(demo_key=demo_key)


@app.get("/trip")
def get_trip(demo_key: str | None = DemoKey) -> dict:
    with _LOCK:
        _ensure(demo_key)
        return _trip()


@app.post("/approve")
def post_approve(body: ApproveIn | None = None, demo_key: str | None = DemoKey) -> JSONResponse:
    with _LOCK:
        _ensure(demo_key)
        _S["mode"] = _mode(demo_key)
        return _answer(_user_event("user_approved", proposal_ref=(body or ApproveIn()).proposal_id))


@app.post("/reject")
def post_reject(body: RejectIn | None = None, demo_key: str | None = DemoKey) -> JSONResponse:
    b = body or RejectIn()
    with _LOCK:
        _ensure(demo_key)
        _S["mode"] = _mode(demo_key)
        return _answer(_user_event("user_rejected", proposal_ref=b.proposal_id, reason=b.reason,
                                   chosen_instead=b.chosen_instead))


@app.post("/reset")
def post_reset(body: ResetIn | None = None, demo_key: str | None = DemoKey) -> dict:
    with _LOCK:
        try:
            reset((body or ResetIn()).scenario_id, demo_key)
        except ValueError as e:  # 알 수 없는 시나리오
            raise HTTPException(404, str(e)) from e
        return _trip()


class ChatIn(BaseModel):
    text: str = Field(min_length=1, max_length=500)


class ConfirmIn(BaseModel):
    card_id: str
    ok: bool = True  # False = [취소]


def _say(role: str, text: str, **extra) -> None:
    _S["chat"].append({"role": role, "text": text, "at": datetime.now(UTC).isoformat(), **extra})


@app.post("/chat")
def post_chat(body: ChatIn, demo_key: str | None = DemoKey) -> JSONResponse:
    """말 한 줄 → 해석(AI 또는 규칙) → 답. 바꾸는 명령은 확인 카드만 돌려준다(실행은 /chat/confirm)."""
    with _LOCK:
        _ensure(demo_key)
        _S["mode"] = _mode(demo_key)
        paid = _S["mode"] != "cached"
        # 하루 상한에 닿았으면 AI 대신 규칙으로 해석: 대화는 계속, 유료 호출 0회
        out = chat.reply(body.text, _S["state"], None if paid and _used_today() >= DAILY_LLM_CALLS else _S["mode"], _now(),
                         active_booking_cards(_S["state"], _S["steps"]), _S.get("bookings"), _S.get("chat_options"))
        if paid:
            _USED["calls"] += out["llm_calls"]
        _say("user", body.text)
        if "options" in out:  # #170: 다음 말 '첫 번째 걸로'가 고를 후보
            _S["chat_options"] = out["options"]
        if out["card"]:
            out["card"]["card_id"] = f"CARD-{uuid.uuid4().hex[:12]}"  # reset 뒤에도 겹치지 않게(순번은 reset마다 0부터)
            _S["cards"][out["card"]["card_id"]] = out["card"]
        status = 200
        if out["action"]:  # 질문 답: 바꾸는 명령이 아니라 바로 기존 경로로
            action = dict(out["action"])
            d = _user_event(action.pop("type"), **action)
            out["reply"] += f" ({d.reason})"
            status = 409 if d.decision == "hold" else 200
        _say("assistant", out["reply"], card=out["card"], citations=out.get("citations"), booking_card=out.get("booking_card"))
        return JSONResponse({**out, "trip": _trip()}, status_code=status)


@app.post("/chat/confirm")
def post_chat_confirm(body: ConfirmIn, demo_key: str | None = DemoKey) -> JSONResponse:
    """[바꾸기]면 카드의 명령을 기존 경로(승인·거절 이벤트, set_user_option)로 실행, [취소]면 아무것도 바꾸지 않는다."""
    with _LOCK:
        _ensure(demo_key)
        _S["mode"] = _mode(demo_key)
        card = _S["cards"].get(body.card_id)
        if card is None:
            raise HTTPException(404, "없거나 이미 처리한 카드")
        status = 200
        if not body.ok:
            text = "취소했어요. 바뀐 것은 없어요."
        elif (action := dict(card["action"])).pop("type") == "set_option":
            new, error = policy.set_user_option(_S["state"], action["name"], action["value"])  # 그새 상태가 바뀌었을 수 있어 다시 검사
            if error:
                text, status = error, 409
            else:
                _S["state"] = new
                text = chat.option_done_text(action["name"], action["value"])
                stale = [r["proposal_id"] for r in policy.recheck_after_options(new) if not r["valid"]]
                if stale:
                    text += f" 바뀐 설정으로는 대기 중인 제안 {', '.join(stale)}이(가) 조건에 맞지 않아요."
        elif card["action"]["type"] in ("edit_item", "add_item"):
            # 그새 상태·시각이 바뀌었을 수 있어 확인 때 다시 검사한다
            r = (schedule.edit_item(_S["state"], action["item_id"], action["changes"], _now(), action.get("revision"))
                 if card["action"]["type"] == "edit_item"
                 else schedule.add_item(_S["state"], action["item"], _now()))
            if r.ok:
                _S["state"] = r.state
            text, status = (f"바꿨어요. {r.message}" if r.ok else r.message), 200 if r.ok else 409
        elif card["action"]["type"] == "vendor_request":
            # 실제 발송은 없다(#69는 해커톤 이후): 시연용 모의 발송 기록만 남긴다
            _S["state"].vendor_requests = [*getattr(_S["state"], "vendor_requests", []), {
                **action, "simulated": True, "at": _now().isoformat()}]
            text = "업체 변경 요청을 시연용 모의 발송으로 기록했어요. 실제로는 보내지 않았어요. 예약은 업체 회신 전까지 그대로예요."
        else:
            d = _user_event(card["action"]["type"], **action)
            text, status = d.reason, 409 if d.decision == "hold" else 200
        # 실행이 끝난 뒤에만 지운다: 하루 상한(429) 등으로 막히면 카드가 남아 cached로 다시 확인 가능
        _S["cards"].pop(body.card_id)  # 한 카드는 한 번만
        _say("assistant", text)
        return JSONResponse({"reply": text, "trip": _trip()}, status_code=status)


class OptionIn(BaseModel):
    name: str
    value: Any


@app.post("/options")
def post_options(body: OptionIn, demo_key: str | None = DemoKey) -> JSONResponse:
    """설정 하나를 바꾼다(온보딩 설문 #167). 값 검사는 챗봇과 같은 set_user_option. 모델 호출 0회."""
    with _LOCK:
        _ensure(demo_key)
        new, error = policy.set_user_option(_S["state"], body.name, body.value)
        if error:
            return JSONResponse({"error": error}, status_code=400)
        _S["state"] = new
        return JSONResponse({"traveler": new.traveler})


class ItemIn(BaseModel):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=50)]
    at: datetime  # 시간대가 없으면 여행지 시각으로 본다


@app.post("/items")
def post_items(body: ItemIn, demo_key: str | None = DemoKey) -> JSONResponse:
    """사용자가 정한 일정을 직접 추가한다(#167). 겹침·지난 시각 검사는 챗봇과 같은 add_item. 모델 호출 0회."""
    with _LOCK:
        _ensure(demo_key)
        at = body.at if body.at.tzinfo else body.at.replace(tzinfo=ZoneInfo(_S["state"].tz))
        r = schedule.add_item(_S["state"], {"name": body.name, "at": at.isoformat()}, _now())
        if not r.ok:
            return JSONResponse({"error": r.message}, status_code=400)
        _S["state"] = r.state
        return JSONResponse({"message": r.message, "trip": _trip()})


@app.delete("/items/{item_id}")
def delete_item(item_id: str, demo_key: str | None = DemoKey) -> JSONResponse:
    """사용자가 정한 일정을 지운다(#167). 위험하다고 알린 일정이면 대기 중인 추천·연락 초안도 다시 만든다."""
    with _LOCK:
        _ensure(demo_key)
        r = schedule.remove_item(_S["state"], item_id)
        if not r.ok:
            return JSONResponse({"error": r.message}, status_code=400)
        _S["state"] = r.state
        if any(item_id in (s["shown"]["impact"] or {}).get("at_risk", []) for s in _S["steps"]):
            _recalculate()
        return JSONResponse({"message": r.message, "trip": _trip()})


# 예제 대안의 이동 수단 종류(sample-data/scenarios/options.json과 같은 값). 기본 상태에 넣으면 녹화와 달라져 취향을 쓸 때만 채운다
MODES = {"ALT-TAXI": "taxi", "ALT-CALLTAXI": "taxi", "ALT-LIMO": "limousine", "ALT-BUS": "public"}


def _recalculate() -> None:
    """지금 취향과 일정으로 승인 대기 추천을 다시 계산한다(#167). 계산·초안·인용 검사는 기존 함수 그대로, 모델 호출 0회."""
    state = _S["state"].model_copy(deep=True)
    if state.traveler.get("preferred_transport", "any") != "any":
        for option in state.alternatives:
            if mode := MODES.get(option["id"]):
                option.setdefault("mode", mode)
    steps, dropped = list(_S["steps"]), []
    # 조건에 맞는 방법이 없어 치워 둔 제안도 다시 본다: 설정을 되돌리면 추천이 돌아온다
    state.proposals += [p.model_copy(deep=True) for p in _S.get("dropped", [])]
    for p in [p for p in state.proposals if p.status == "pending_approval"]:
        event = _S["events"].get(p.source_event_id)
        k = next((i for i, s in enumerate(steps) if s["after_event"] == p.source_event_id), None)
        if event is None or k is None:
            continue
        d = _unrecorded(event, state)
        choice = next((a for a in d.alternatives if d.proposal and a.id == d.proposal.alternative_id), None)
        base = next(n for n in state.notified if n["event_id"] == event.event_id)
        base.pop("flight_offer", None)
        if choice is None or (choice.kind == "flight" and not user_events.remember_flight(state, event, choice)):
            # 조건에 맞는 방법이 없으면 예전 추천을 승인하지 못하게 제안을 없애고, 제외 이유만 보여 준다
            state.proposals.remove(p)
            dropped.append(p)
            impact = calc.propagate_delay(state, event)
            d = Decision(decision="intervene", reason="고른 취향에 맞는 이동 방법 없음", impact=impact,
                         alternatives=find_alternatives(state, impact, state.traveler, event=event))
        else:
            p.alternative_id = d.proposal.alternative_id
            p.rental_item_ids = [x.item_id for x in d.drafts if x.kind == "vendor_request" and x.item_id]
            d.proposal = p
            d.reason += f" · {choice.reason}"
        steps[k] = {**steps[k], "reason": d.reason, "proposal_status": d.proposal.status if d.proposal else None,
                    "shown": shown(state, event, d), "personalized": {"budget": state.traveler.get("max_extra_cost"),
                                                                "decide_style": state.traveler.get("decide_style", "compare")}}
    _S["state"], _S["steps"], _S["dropped"] = state, steps, dropped


@app.post("/onboarding/done")
def post_onboarding_done(demo_key: str | None = DemoKey) -> dict:
    """고른 취향(온보딩·설정 화면)을 추천에 반영하고 완료로 표시. /reset이면 다시 처음부터."""
    with _LOCK:
        _ensure(demo_key)
        if getattr(_S["state"], "options_log", None):  # 모두 건너뛰면 처음 추천 그대로
            _recalculate()
        _S["onboarded"] = True
        return _trip()


@app.get("/bookings")
def get_bookings() -> dict:
    """예약 확인 화면(#166)의 카드. 공개 데모는 예제 메일의 분류 기록(bookings.json) 그대로."""
    path = ROOT / "frontend" / "public" / "records" / "bookings.json"
    if not path.exists():
        raise HTTPException(404, "예약 카드 기록이 없어요.")
    return json.loads(path.read_text(encoding="utf-8"))


class CreateTripIn(BaseModel):
    selected: dict[str, dict[str, str]]  # 고른 카드 ID → 사용자가 고친 값(칸 이름 → 글자)


@app.post("/trip")
def create_trip(body: CreateTripIn, demo_key: str | None = DemoKey) -> dict:
    """고른 예약 카드로 새 여행을 연다(#166). 실제 예약은 바꾸지 않고, 모델 호출 0회."""
    from reroute.agent.booking_extract import Card

    cards, mails, booking_trip = _booking_records()
    with _LOCK:
        template = load_trip_state()
        if _S:  # 온보딩에서 고른 취향은 새 여행에도 이어 간다
            template.traveler = dict(_S["state"].traveler)
        try:
            state = build_trip(template, [Card.model_validate(c) for c in cards], body.selected)
        except ValueError as e:
            raise HTTPException(422, str(e)) from e
        times = [datetime.fromisoformat(t) for i in state.items for k in ("arrive", "pickup_at", "at", "checkin_until")
                 if isinstance(t := getattr(i, k, None), str)]
        picked = [c for c in cards if c["id"] in body.selected]
        s = {"scenario_id": "custom", "mode": _mode(demo_key), "state": state, "steps": [], "seq": 0, "events": {},
             "onboarded": _S.get("onboarded", False), "chat": [], "cards": {}, "chat_options": [],
             "bookings": chat.booking_sources(picked, mails, booking_trip, booking_trip),  # 고른 예약 메일만 근거로
             "scenario_time": min(times, default=datetime.now(UTC)), "started": monotonic()}
        tools_read._RECORDS.clear()
        _S.clear()
        _S.update(s)
        return _trip()
