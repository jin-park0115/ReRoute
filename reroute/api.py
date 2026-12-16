"""여행 API. 로컬 단일 여행과 Supabase 사용자별 여행을 지원한다.

실행: uvicorn reroute.api:app --port 8000   (localhost 전용, 배포 #36·#37 범위 밖)
응답 형식은 frontend/src/types/records.ts의 Snapshot·Step과 같은 이름을 쓴다.
"""

import hmac
import json
import os
import uuid
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from time import monotonic
from typing import Any

from dotenv import load_dotenv
from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from reroute import gmail_push, trip_memory
from reroute.agent import agent, chat, tools_read
from reroute.config import resolve_mode
from reroute.gates import channel_filter
from reroute.gates.prefilter import gate_in
from reroute.gmail_api import router as gmail_router
from reroute.pipeline.gmail import read_folder
from reroute.pipeline.gmail_flow import agent_lock as _LOCK
from reroute.pipeline.runner import snapshot
from reroute.tools import policy, schedule
from reroute.tools.loader import ROOT, load_scenario_inputs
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
        if not gate["pass"]:
            d = Decision(decision=gate["decision"], reason=gate["reason"])
        elif s.get("personalized") and s["mode"] == "cached" and event.type == "flight_arrival_changed":
            d = agent.run(event, state, "cached", personalize_ground=True)
            if d.decision == "hold" and d.alternatives and not any(a.passed for a in d.alternatives):
                s["notices"][event.event_id] = event
        else:
            d = agent.run(event, state, s["mode"])
    if paid:  # shortcut: 실패한 이벤트 도중의 호출은 못 셈(이벤트당 상한 12회가 막음)
        _USED["calls"] += d.llm_calls
    if d.proposal:
        if "records" in s:
            # 같은 예제의 같은 이벤트라도 새 제안은 이전 승인·거절 요청과 구분한다.
            d.proposal.proposal_id = f"PRP-{uuid.uuid4().hex}"
            s["notices"][event.event_id] = event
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


def _initialize(s: dict, scenario_id: str, demo_key: str | None, memory: trip_memory.Memory | None = None):
    state, events = load_scenario_inputs(scenario_id)
    if memory is not None:
        initial = trip_memory.Memory.capture(state)
        memory.restore(state)
        s["personalized"] = bool(memory.rejections or memory.cleared or (memory.options and memory.options != initial.options))
        s["notices"] = {}
    cards, mails, trip_id = _booking_records()
    s.update(scenario_id=scenario_id, mode=_mode(demo_key), state=state, steps=[], seq=0,
             chat=[], cards={}, bookings=chat.booking_sources(cards, mails, trip_id, state.trip_id))
    for event in events:
        # 화면에서 응답할 차례가 된 시각까지만 진행한다. 예제의 승인·거절 내용은 쓰지 않는다.
        s["scenario_time"] = event.occurred_at
        if event.source == "user":
            break  # 승인·거절은 화면·챗봇이 /approve·/reject로 보낸다
        _process(s, event)
    s["started"] = monotonic()


def reset(scenario_id: str = DEFAULT_SCENARIO, demo_key: str | None = None) -> None:
    """키 없는 로컬 시연. 실패하면 직전 여행을 유지한다."""
    load_dotenv()
    s = {}
    old = dict(tools_read._RECORDS)
    tools_read._RECORDS.clear()
    try:
        _initialize(s, scenario_id, demo_key)
    except Exception:
        tools_read._RECORDS.clear()
        tools_read._RECORDS.update(old)
        raise
    _S.clear()
    _S.update(s)


@contextmanager
def _session(request: Request, demo_key: str | None, reset_id: str | None = None):
    store = trip_memory.connect(request)
    with _LOCK:
        if store is None:
            if reset_id is not None or not _S:
                reset(reset_id or DEFAULT_SCENARIO, demo_key)
            yield _S
            return

        def initialize(s, sid, memory):
            _initialize(s, sid, demo_key, memory)

        with trip_memory.journey(store, request, reset_id, initialize) as s:
            yield s


def _now(s: dict) -> datetime:
    """시연 시각에 실제로 기다린 시간을 더한 '지금'. 출발 직전의 늦은 승인·지난 시각 검사에 쓴다."""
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
    return _process(s, event)


def _trip(s: dict) -> dict:
    state = s["state"]
    extra = {}
    if "instance_id" in s:
        extra = {"instance_id": s["instance_id"], "options": trip_memory.Memory.capture(state).options}
    return {"scenario_id": s["scenario_id"], "mode": s["mode"], "trip_id": state.trip_id, "tz": state.tz,
            **snapshot(state), **extra, "steps": s["steps"], "chat": s["chat"],
            "schedule_log": getattr(state, "schedule_log", []), "vendor_requests": getattr(state, "vendor_requests", [])}


def _answer(s: dict, d: Decision) -> JSONResponse:
    """hold(적용 안 됨)는 409로 돌려 화면이 실패를 구분하게 한다. 본문 형식은 같다."""
    body = {"decision": d.decision, "reason": d.reason, "trip": _trip(s)}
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


@app.get("/trip")
def get_trip(request: Request, demo_key: str | None = DemoKey) -> dict:
    with _session(request, demo_key) as s:
        return _trip(s)


@app.post("/approve")
def post_approve(request: Request, body: ApproveIn | None = None, demo_key: str | None = DemoKey) -> JSONResponse:
    with _session(request, demo_key) as s:
        s["mode"] = _mode(demo_key)
        return _answer(s, _user_event(s, "user_approved", proposal_ref=(body or ApproveIn()).proposal_id))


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
        with _session(request, demo_key, (body or ResetIn()).scenario_id) as s:
            return _trip(s)
    except ValueError as e:
        raise HTTPException(404, "시나리오를 찾을 수 없어요.") from e


@app.post("/options")
def save_options(request: Request, body: dict | None = None, demo_key: str | None = DemoKey) -> dict:
    with _session(request, demo_key) as s:
        if "instance_id" not in s:
            raise HTTPException(501, "개인화 저장소가 연결되지 않았어요.")
        if not body:
            raise HTTPException(422, "설정 변경값이 필요해요.")
        state = s["state"]
        for name, value in body.items():
            state, error = policy.set_user_option(state, name, value)
            if error:
                raise HTTPException(422, error)
        s["state"] = state
        _refresh_recommendation(s)
        return _trip(s)


@app.delete("/memory")
def delete_memory(request: Request, demo_key: str | None = DemoKey) -> dict:
    """이번 여행의 선호만 지우고 승인 기록과 명시적 설정은 보존한다."""
    with _session(request, demo_key) as s:
        state = s["state"]
        if policy.clear_memory(state.trip_id, state=state):
            _refresh_recommendation(s)
        return _trip(s)


def _refresh_recommendation(s: dict) -> None:
    """예산 때문에 모든 후보가 사라진 뒤에도 조건을 풀면 같은 소식으로 다시 비교한다."""
    state = s["state"]
    for source, event in s.get("notices", {}).items():
        old = next((p for p in state.proposals if p.source_event_id == source), None)
        if old and (old.status != "pending_approval" or old.alternative_id.startswith("ALT-FLIGHT-")):
            continue
        d = agent.personalized_ground(event, state)
        if d is None:
            continue
        if old:
            state.proposals.remove(old)
            s["cards"] = {k: c for k, c in s["cards"].items()
                          if c["action"].get("proposal_ref") != old.proposal_id}
        if d.proposal:
            d.proposal.proposal_id = f"PRP-{uuid.uuid4().hex}"
            state.proposals.append(d.proposal)
        for step in s["steps"]:
            if step["after_event"] == source:
                step.update(shown=shown(state, event, d), reason=d.reason, decision=d.decision,
                            proposal_status=d.proposal.status if d.proposal else None)


class ChatIn(BaseModel):
    text: str = Field(min_length=1, max_length=500)


class ConfirmIn(BaseModel):
    card_id: str
    ok: bool = True  # False = [취소]


def _say(s: dict, role: str, text: str, **extra) -> None:
    s["chat"].append({"role": role, "text": text, "at": datetime.now(UTC).isoformat(), **extra})


@app.post("/chat")
def post_chat(request: Request, body: ChatIn, demo_key: str | None = DemoKey) -> JSONResponse:
    """말 한 줄 → 해석(AI 또는 규칙) → 답. 바꾸는 명령은 확인 카드만 돌려준다(실행은 /chat/confirm)."""
    with _session(request, demo_key) as s:
        s["mode"] = _mode(demo_key)
        paid = s["mode"] != "cached"
        # 하루 상한에 닿았으면 AI 대신 규칙으로 해석: 대화는 계속, 유료 호출 0회
        out = chat.reply(body.text, s["state"], None if paid and _used_today() >= DAILY_LLM_CALLS else s["mode"], _now(s),
                         active_booking_cards(s["state"], s["steps"]), s.get("bookings"))
        if paid:
            _USED["calls"] += out["llm_calls"]
        _say(s, "user", body.text)
        if out["card"]:
            out["card"]["card_id"] = f"CARD-{uuid.uuid4().hex[:12]}"  # reset 뒤에도 겹치지 않게(순번은 reset마다 0부터)
            s["cards"][out["card"]["card_id"]] = out["card"]
        status = 200
        if out["action"]:  # 질문 답: 바꾸는 명령이 아니라 바로 기존 경로로
            action = dict(out["action"])
            d = _user_event(s, action.pop("type"), **action)
            out["reply"] += f" ({d.reason})"
            status = 409 if d.decision == "hold" else 200
        _say(s, "assistant", out["reply"], card=out["card"], citations=out.get("citations"), booking_card=out.get("booking_card"))
        return JSONResponse({**out, "trip": _trip(s)}, status_code=status)


@app.post("/chat/confirm")
def post_chat_confirm(request: Request, body: ConfirmIn, demo_key: str | None = DemoKey) -> JSONResponse:
    """[바꾸기]면 카드의 명령을 기존 경로(승인·거절 이벤트, set_user_option)로 실행, [취소]면 아무것도 바꾸지 않는다."""
    with _session(request, demo_key) as s:
        s["mode"] = _mode(demo_key)
        card = s["cards"].get(body.card_id)
        if card is None:
            raise HTTPException(404, "없거나 이미 처리한 카드")
        status = 200
        if not body.ok:
            text = "취소했어요. 바뀐 것은 없어요."
        elif (action := dict(card["action"])).pop("type") == "set_option":
            new, error = policy.set_user_option(s["state"], action["name"], action["value"])  # 그새 상태가 바뀌었을 수 있어 다시 검사
            if error:
                text, status = error, 409
            else:
                s["state"] = new
                if "instance_id" in s:
                    _refresh_recommendation(s)
                text = chat.option_done_text(action["name"], action["value"])
                stale = [r["proposal_id"] for r in policy.recheck_after_options(new) if not r["valid"]]
                if stale:
                    text += f" 바뀐 설정으로는 대기 중인 제안 {', '.join(stale)}이(가) 조건에 맞지 않아요."
        elif card["action"]["type"] in ("edit_item", "add_item"):
            # 그새 상태·시각이 바뀌었을 수 있어 확인 때 다시 검사한다
            r = (schedule.edit_item(s["state"], action["item_id"], action["changes"], _now(s), action.get("revision"))
                 if card["action"]["type"] == "edit_item"
                 else schedule.add_item(s["state"], action["item"], _now(s)))
            if r.ok:
                s["state"] = r.state
            text, status = (f"바꿨어요. {r.message}" if r.ok else r.message), 200 if r.ok else 409
        elif card["action"]["type"] == "vendor_request":
            # 실제 발송은 없다(#69는 해커톤 이후): 시연용 모의 발송 기록만 남긴다
            s["state"].vendor_requests = [*getattr(s["state"], "vendor_requests", []), {
                **action, "simulated": True, "at": _now(s).isoformat()}]
            text = "업체 변경 요청을 시연용 모의 발송으로 기록했어요. 실제로는 보내지 않았어요. 예약은 업체 회신 전까지 그대로예요."
        else:
            d = _user_event(s, card["action"]["type"], **action)
            text, status = d.reason, 409 if d.decision == "hold" else 200
        # 실행이 끝난 뒤에만 지운다: 하루 상한(429) 등으로 막히면 카드가 남아 cached로 다시 확인 가능
        s["cards"].pop(body.card_id)  # 한 카드는 한 번만
        _say(s, "assistant", text)
        return JSONResponse({"reply": text, "trip": _trip(s)}, status_code=status)


def _todo(issue: str):
    def handler():
        raise HTTPException(501, f"아직 없음: {issue}")
    return handler


# shortcut: 자리만. 구현되면 아래 줄을 실제 처리로 바꾼다

app.get("/bookings")(_todo("#113 D 트랙"))
app.post("/trip")(_todo("#113 D 트랙"))
