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
from typing import Any

from dotenv import load_dotenv
from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from reroute.agent import agent, chat, tools_read
from reroute.config import resolve_mode
from reroute.gates.kakao_schedule import Inbox
from reroute.gates.prefilter import gate_in
from reroute.gmail_api import router as gmail_router
from reroute.pipeline import kakao_watch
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
    d = s["kakao"].route(event, state)
    if d is None:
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
         "chat": [], "cards": {},  # 대화 기록·확인 대기 카드도 여행 단위: reset 때 같이 비운다
         "bookings": chat.booking_sources(*_booking_records()[:2], _booking_records()[2], state.trip_id)}
    old = dict(tools_read._RECORDS)
    tools_read._RECORDS.clear()  # runner.replay와 같은 이유: 원문 저장소가 프로세스 전역이라 이전 여행 원문이 섞이지 않게
    try:
        s["kakao"] = Inbox(state.trip_id)
        s["watch"] = kakao_watch.Watch()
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
    if previous := _S.get("watch"):
        previous.stop()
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
            "kakao_watch": _S["watch"].view(),
            "kakao_cards": [key for key, card in _S["cards"].items() if "kakao_id" in card],
            **snapshot(s), "steps": _S["steps"], "chat": _S["chat"],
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


def _local_kakao(request: Request) -> bool:
    """공개 데모나 다른 사이트에서 로컬 카톡에 접근할 수 없게 한다."""
    if os.getenv("REROUTE_PUBLIC") == "1" or os.getenv("RENDER_EXTERNAL_URL"):
        return False
    origin = request.headers.get("origin")
    if origin and origin not in ("http://localhost:5173", "http://127.0.0.1:5173"):
        return False
    return bool(request.client and request.client.host in ("127.0.0.1", "::1", "testclient")
                and request.url.hostname in ("127.0.0.1", "localhost", "::1", "testserver"))


@app.middleware("http")
async def guard_private_session(request: Request, call_next):
    """카톡을 연결한 여행은 조회 응답과 확인 카드도 이 PC에서만 허용한다."""
    if request.method != "OPTIONS" and _S.get("private") and not _local_kakao(request):
        return JSONResponse({"detail": "카톡을 연결한 여행은 로컬에서만 열 수 있어요."}, status_code=403)
    return await call_next(request)


def _shutdown_watch():
    with _LOCK:
        if watch := _S.get("watch"):
            watch.stop()


app.router.add_event_handler("shutdown", _shutdown_watch)


def _prune_kakao_cards():
    valid = {f.event_id for f in _S["kakao"].facts.values() if f.status == "confirmed" and not f.resolved}
    for key, card in list(_S["cards"].items()):
        if "kakao_id" in card and card["kakao_id"] not in valid:
            del _S["cards"][key]


def _receive_kakao(room: str, rows: list[dict]):
    """감지 스레드가 여행 잠금 안에서 호출한다. 한 번에 도착한 정정은 마지막 결과만 표시한다."""
    box, state = _S["kakao"], _S["state"]
    before = {name: fact.event_id for name, fact in box.facts.items()}
    now = _now()
    box.read_live(state, room, rows, now)
    _prune_kakao_cards()
    for name, fact in box.facts.items():
        if before.get(name) == fact.event_id or fact.resolved or fact.status == "clue":
            continue
        out = box.answer(f"카톡 {name} 언제야?", state, now)
        if out and out["citations"]:
            _record_chat(None, out)


def _watch_failed(message: str):
    _say("assistant", f"카톡 자동 감지가 중지됐어요. {message}")


def _watch_control(action: str, room: str) -> JSONResponse:
    w = _S["watch"]
    card = None
    # 같은 확인 카드를 다른 방에 재사용할 수 없도록 이전 요청을 폐기한다.
    if action in ("stop", "select", "start"):
        for key, old in list(_S["cards"].items()):
            if old["action"]["type"] == "kakao_start":
                del _S["cards"][key]
        if w.status == "pending":
            w.stop()
    if action == "stop":
        w.stop()
        reply = "카톡 자동 감지를 중지했어요. 새 대화는 읽지 않아요."
    elif action == "status" or w.status == "active":
        reply = {"active": "카톡 자동 감지 중이에요. 다른 방을 지정하려면 먼저 중지해 주세요.",
                 "pending": "아직 읽지 않았어요. 시작하려면 ‘자동 감지 시작’이라고 말해 주세요.",
                 "idle": "감지 중인 카톡방이 없어요."}.get(w.status, "카톡 자동 감지가 중지돼 있어요.")
        reply += (" " + w.notice) if w.notice else ""
    elif action == "help" or not (room or w.room) or (action == "select" and not room):
        reply = 'PC 카톡방을 별도 창으로 열고 카톡 "제주 여행" 읽어줘처럼 정확한 창 제목을 알려 주세요.'
    elif len(room) > 100 or any(not c.isprintable() for c in room):
        reply = "채팅방 제목은 한 줄에 100자 이내로 입력해 주세요."
    else:
        _S["private"] = True
        w.room, w.status, w.notice, w.checked_at = room or w.room, "pending", "", None
        reply = (f"선택한 PC 카톡방에서 지금부터 8초마다 새 메시지를 확인할까요? "
                 f"이 시연에서 ‘오늘’은 {_now():%Y-%m-%d}이에요. 다른 방의 기존 근거는 교체돼요. "
                 "비공식 도구가 클립보드를 사용하며 카카오 이용 제한 위험이 있어요. "
                 "‘카톡 감지 중지’로 언제든 멈출 수 있어요.")
        card = {"action": {"type": "kakao_start"}, "text": reply, "buttons": ["감지 시작", "취소"]}
    # 이름은 현재 로컬 세션의 watch에만 보관한다. 대화 이력에는 넣지 않는다.
    label = {"select": "카톡방 지정", "start": "자동 감지 시작", "stop": "자동 감지 중지"}.get(action, "카톡 감지 상태")
    return _record_chat(label, {"reply": reply, "card": card, "action": None, "by": "rules",
                                "intent": {"kind": "kakao_watch"}, "llm_calls": 0})


def _confirm_watch(ok: bool) -> tuple[str, int]:
    w = _S["watch"]
    if w.status != "pending" or not w.room:
        return "채팅방을 다시 지정해 주세요.", 409
    if not ok:
        w.stop()
        return "자동 감지를 시작하지 않았어요.", 200
    try:
        w.start(_LOCK, _receive_kakao, _watch_failed)
    except (kakao_watch.WatchError, OSError, RuntimeError, ValueError) as exc:
        w.stop(kakao_watch.failure(exc))
        return f"자동 감지를 시작하지 못했어요. {w.notice}", 409
    box = _S["kakao"]
    if not box.reader.same_room(box.trip_id, w.room):
        _S["kakao"] = Inbox(box.trip_id, external=box.external)
        _prune_kakao_cards()
    return "카톡 자동 감지를 시작했어요. 새 약속이 감지되면 여기에 알려 드릴게요.", 200


@app.post("/kakao/import")
def import_kakao(body: dict, request: Request):
    """개인 대화는 로컬 세션에서만 처리한다. 입력 원문이나 경로를 응답에 싣지 않는다."""
    if not _local_kakao(request):
        raise HTTPException(403, "개인 대화는 로컬에서만 가져올 수 있어요.")
    with _LOCK:
        if not _S:
            raise HTTPException(409, "여행을 먼저 열어 주세요.")
        if not all(isinstance(body.get(k), str) for k in ("trip_id", "room", "text", "via")):
            raise HTTPException(400, "여행, 대화방, 대화 내용과 입력 경로가 필요해요.")
        box = _S["kakao"]
        if _S["watch"].status == "active":
            raise HTTPException(409, "자동 감지를 먼저 중지해 주세요.")
        try:
            result = box.import_text(_S["state"], body["trip_id"], body["room"], body["text"], body["via"])
        except ValueError:
            raise HTTPException(400, "여행과 대화 날짜·입력 형식을 확인해 주세요.") from None
        _S["private"] = True
        _prune_kakao_cards()
        return result


@app.post("/chat")
def post_chat(body: ChatIn, request: Request, demo_key: str | None = DemoKey) -> JSONResponse:
    """말 한 줄 → 해석(AI 또는 규칙) → 답. 바꾸는 명령은 확인 카드만 돌려준다(실행은 /chat/confirm)."""
    with _LOCK:
        if control := kakao_watch.command(body.text):
            if not _local_kakao(request):
                raise HTTPException(403, "카톡 감지는 로컬 PC에서만 사용할 수 있어요.")
            if not _S:
                raise HTTPException(400, "여행을 먼저 열어 주세요.")
            return _watch_control(*control)
        _ensure(demo_key)
        _S["mode"] = _mode(demo_key)
        local = _S["kakao"].answer(body.text, _S["state"], _now())
        if local is not None:
            return _record_chat(body.text, local)
        paid = _S["mode"] != "cached"
        # 하루 상한에 닿았으면 AI 대신 규칙으로 해석: 대화는 계속, 유료 호출 0회
        out = chat.reply(body.text, _S["state"], None if paid and _used_today() >= DAILY_LLM_CALLS else _S["mode"], _now(),
                         active_booking_cards(_S["state"], _S["steps"]), _S.get("bookings"))
        if paid:
            _USED["calls"] += out["llm_calls"]
        return _record_chat(body.text, out)


def _record_chat(text: str | None, out: dict) -> JSONResponse | None:
    """카톡 근거 답변과 일반 챗봇의 카드·대화 기록을 같은 방식으로 처리한다."""
    if text is not None:
        _say("user", text)
    if (out["card"] and (kid := out["card"].get("kakao_id"))
            and any(c.get("kakao_id") == kid for c in _S["cards"].values())):
        out["reply"] = out["reply"].removesuffix(out["card"]["text"]) + "앞서 보여 드린 카드에서 확인해 주세요."
        out["card"] = None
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
    if text is not None:
        return JSONResponse({**out, "trip": _trip()}, status_code=status)


@app.post("/chat/confirm")
def post_chat_confirm(body: ConfirmIn, request: Request, demo_key: str | None = DemoKey) -> JSONResponse:
    """[바꾸기]면 카드의 명령을 기존 경로(승인·거절 이벤트, set_user_option)로 실행, [취소]면 아무것도 바꾸지 않는다."""
    with _LOCK:
        _ensure(demo_key)
        _S["mode"] = _mode(demo_key)
        card = _S["cards"].get(body.card_id)
        if card is None:
            raise HTTPException(404, "없거나 이미 처리한 카드")
        status = 200
        fact = None
        if kid := card.get("kakao_id"):
            fact = next((f for f in _S["kakao"].facts.values() if f.event_id == kid), None)
            if not fact or fact.status != "confirmed" or fact.resolved:
                raise HTTPException(409, "최신 대화에서 다시 확인해 주세요.")
        if card["action"]["type"] == "kakao_start":
            if not _local_kakao(request):
                raise HTTPException(403, "카톡 감지는 로컬 PC에서만 사용할 수 있어요.")
            text, status = _confirm_watch(body.ok)
        elif not body.ok:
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
        elif card["action"]["type"] == "cancel_appointment" and fact:
            r = schedule.cancel_appointment(_S["state"], action["item_id"], action["revision"], _now())
            if r.ok:
                _S["state"] = r.state
            text, status = (f"취소했어요. {r.message}" if r.ok else r.message), 200 if r.ok else 409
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
        if fact and status == 200:
            fact.resolved = True
            if body.ok and fact.change == "new":
                fact.item_id = _S["state"].schedule_log[-1]["item_id"]
        _S["cards"].pop(body.card_id)  # 한 카드는 한 번만
        _say("assistant", text)
        return JSONResponse({"reply": text, "trip": _trip()}, status_code=status)


def _todo(issue: str):
    def handler():
        raise HTTPException(501, f"아직 없음: {issue}")
    return handler


# shortcut: 자리만. 구현되면 아래 줄을 실제 처리로 바꾼다
app.post("/options")(_todo("#109 set_user_option"))
app.get("/bookings")(_todo("#113 D 트랙"))
app.post("/trip")(_todo("#113 D 트랙"))
