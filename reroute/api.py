"""localhost 서버 (#110). 기존 함수만 부르고, 상태는 이 프로세스 메모리의 여행 하나뿐이다.

실행: uvicorn reroute.api:app --port 8000   (localhost 전용, 배포 #36·#37 범위 밖)
응답 형식은 frontend/src/types/records.ts의 Snapshot·Step과 같은 이름을 쓴다.
"""

import threading
from datetime import UTC, datetime
from typing import Any

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from reroute.agent import agent, tools_read
from reroute.config import resolve_mode
from reroute.gates import channel_filter
from reroute.gates.prefilter import gate_in
from reroute.pipeline.runner import snapshot
from reroute.tools.loader import load_scenario_inputs
from reroute.tools.policy import Reason
from reroute.types import Decision, Event

DEFAULT_SCENARIO = "S1"
app = FastAPI(title="ReRoute (localhost)")
# 화면 개발 서버(vite 기본 5173)에서 부를 수 있게. localhost만 허용
app.add_middleware(CORSMiddleware, allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
                   allow_methods=["*"], allow_headers=["*"])
_S: dict[str, Any] = {}  # scenario_id, mode, state, steps, seq
# 일반 함수 핸들러는 스레드풀에서 동시에 돈다: 승인 두 번 눌림 등이 _S를 같이 바꾸지 않게 한 번에 하나씩
_LOCK = threading.Lock()


def _process(s: dict, event: Event) -> Decision:
    """runner.replay의 이벤트 한 건 처리와 같은 순서: 동행 채널 필터 / 관문 → 에이전트."""
    # shortcut: runner.replay 루프 안의 분기를 옮겨 둠, runner에 '이벤트 한 건 처리' 함수가 생기면 그걸 부른다
    state = s["state"]
    if event.source == "slack":
        d = channel_filter.handle(event, state)
    else:
        gate = gate_in(event, state)
        d = agent.run(event, state, s["mode"]) if gate["pass"] else Decision(decision=gate["decision"], reason=gate["reason"])
    if d.proposal:
        state.proposals.append(d.proposal)
    s["steps"].append({
        "after_event": event.event_id, "decision": d.decision, "reason": d.reason,
        "proposal_status": d.proposal.status if d.proposal else None, "llm_calls": d.llm_calls,
        "shown": d.model_dump(mode="json", by_alias=True, include={"impact", "alternatives", "drafts"}),
    })
    return d


def reset(scenario_id: str = DEFAULT_SCENARIO) -> None:
    """시나리오의 시작 상태를 읽고, 첫 사용자 이벤트 전까지의 소식을 처리해 승인 대기 제안까지 만든다."""
    load_dotenv()  # 모드 결정이 .env의 키·REROUTE_MODE를 봐야 함 (키는 서버 .env에만)
    state, events = load_scenario_inputs(scenario_id)
    s = {"scenario_id": scenario_id, "mode": resolve_mode().mode, "state": state, "steps": [], "seq": 0}
    old = dict(tools_read._RECORDS)
    tools_read._RECORDS.clear()  # runner.replay와 같은 이유: 원문 저장소가 프로세스 전역이라 이전 여행 원문이 섞이지 않게
    try:
        for event in events:
            if event.source == "user":
                break  # 승인·거절은 화면·챗봇이 /approve·/reject로 보낸다
            _process(s, event)
    except Exception:
        tools_read._RECORDS.clear()  # 실패(CacheMiss 등)하면 이전 여행을 그대로 둔다
        tools_read._RECORDS.update(old)
        raise
    _S.clear()  # 다 만든 뒤에만 바꿔 넣는다: 반쯤 만든 상태가 남지 않게
    _S.update(s)


def _user_event(type_: str, **fields) -> Decision:
    """화면의 버튼을 시나리오의 사용자 이벤트(user_approved·user_rejected)와 같은 모양으로 만든다."""
    _S["seq"] += 1
    rid = f"api-{_S['seq']}"
    event = Event(event_id=f"API-{_S['seq']}", source="user", source_record_id=rid, type=type_,
                  trip_id=_S["state"].trip_id, tz=_S["state"].tz, occurred_at=datetime.now(UTC), **fields)
    return _process(_S, event)


def _trip() -> dict:
    s = _S["state"]
    return {"scenario_id": _S["scenario_id"], "mode": _S["mode"], "trip_id": s.trip_id, "tz": s.tz,
            **snapshot(s), "steps": _S["steps"]}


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


def _ensure() -> None:
    if not _S:
        reset()


@app.get("/trip")
def get_trip() -> dict:
    with _LOCK:
        _ensure()
        return _trip()


@app.post("/approve")
def post_approve(body: ApproveIn | None = None) -> JSONResponse:
    with _LOCK:
        _ensure()
        return _answer(_user_event("user_approved", proposal_ref=(body or ApproveIn()).proposal_id))


@app.post("/reject")
def post_reject(body: RejectIn | None = None) -> JSONResponse:
    b = body or RejectIn()
    with _LOCK:
        _ensure()
        return _answer(_user_event("user_rejected", proposal_ref=b.proposal_id, reason=b.reason,
                                   chosen_instead=b.chosen_instead))


@app.post("/reset")
def post_reset(body: ResetIn | None = None) -> dict:
    with _LOCK:
        try:
            reset((body or ResetIn()).scenario_id)
        except ValueError as e:  # 알 수 없는 시나리오
            raise HTTPException(404, str(e)) from e
        return _trip()


def _todo(issue: str):
    def handler():
        raise HTTPException(501, f"아직 없음: {issue}")
    return handler


# shortcut: 자리만. 구현되면 아래 줄을 실제 처리로 바꾼다
app.post("/chat")(_todo("#33 챗봇 엔진"))
app.post("/options")(_todo("#109 set_user_option"))
app.get("/bookings")(_todo("#113 D 트랙"))
app.post("/trip")(_todo("#113 D 트랙"))
