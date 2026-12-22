"""실행기 (#21): 시나리오마다 독립 상태로 관문 → 에이전트를 돌리고 runs/에 기록한다."""

import json
from copy import deepcopy
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from reroute.agent import agent, cache, tools_read
from reroute.gates import channel_filter
from reroute.gates.prefilter import gate_in
from reroute.tools import weather
from reroute.tools.loader import load_all_scenarios, load_scenario_inputs
from reroute.tools.presentation import shown
from reroute.types import Decision, Event, Mode, RunLogLine, TripState

RUNS = Path(__file__).resolve().parents[2] / "runs"
# 미구현 선택 기능은 건너뛰고 성공 건수에서 뺀다. 구현되면 여기서 지운다 (S7은 #28로 구현됨)
OPTIONAL: dict[str, str] = {}


def dev_scenarios() -> list[str]:
    return sorted((s["scenario_id"] for s in load_all_scenarios("dev")), key=lambda sid: int(sid[1:]))  # S9 다음 S10


def replay(scenario_id: str, mode: Mode = "replay", runs_dir: Path | None = None,
           budget: int | None = None, answers: dict[str, dict] | None = None) -> dict[str, Any]:
    """budget을 주면 개인 기준의 추가 비용 한도만 바꿔서 돈다(#32 예산 비교 시연용).
    answers({이벤트 ID: 바꿀 필드})를 주면 사용자 답만 바꿔 다른 갈래를 돈다(#272 S3 수하물 있음·없음)."""
    runs_dir = runs_dir or RUNS  # 기본값을 정의 시점에 묶지 않음: 테스트가 RUNS를 바꾸면 그대로 따름
    state, events = load_scenario_inputs(scenario_id)
    if unknown := sorted(set(answers or {}) - {e.event_id for e in events}):
        # 오타 난 ID가 기본 답으로 조용히 돌아 잘못된 갈래가 저장되지 않게 실행 전에 멈춘다(#286 리뷰)
        raise ValueError(f"{scenario_id}에 없는 이벤트: {', '.join(unknown)}")
    events = [_answered(e, (answers or {}).get(e.event_id)) for e in events]
    if budget is not None:
        state.traveler["max_extra_cost"] = budget
    tools_read._RECORDS.clear()  # ponytail: 원문 저장소가 프로세스 전역이라 시나리오마다 비움. 동현 쪽 초기화 함수가 생기면 교체
    lines: list[RunLogLine] = []
    initial = snapshot(state)
    timeline: list[dict] = []
    for event in events:
        before = dict(cache.ORIGIN)
        if getattr(event, "restart_before", False):
            # 시나리오에서 재시작을 모의한다. 저장 가능한 여행 상태만 복구하며 원문은 복원하지 않는다.
            state = TripState.model_validate_json(state.model_dump_json())
            tools_read._RECORDS.clear()
        if event.source == "weather":
            d = weather.handle(event, state)
        elif event.source == "slack":  # 동행 채널은 코드 규칙으로만 거른다(#28). AI에 넘기지 않음
            d = channel_filter.handle(event, state)
        else:
            gate = gate_in(event, state)
            if gate["pass"]:
                d = agent.run(event, state, mode)
            else:
                d = Decision(decision=gate["decision"], reason=gate["reason"])
        if d.proposal:
            state.proposals.append(d.proposal)
        lines.append(RunLogLine(
            scenario_id=scenario_id, event_id=event.event_id, mode=mode,
            decision=d.decision, reason=d.reason, at_risk=d.at_risk,
            proposal_status=d.proposal.status if d.proposal else None,
            tool_calls=d.tool_calls, llm_calls=d.llm_calls, citations=d.citations,
            ts=datetime.now(UTC),
        ))
        timeline.append({
            "after_event": event.event_id,
            # 원문(body)까지. 단 버린 동행 메시지(#28)는 원문 없이 남긴다
            "event": event.model_dump(mode="json", exclude={"text", "body"} if channel_filter.ignored(d) else None),
            "shown": shown(state, event, d),
            # 이 이벤트의 모델 응답 출처(#268): 공급자 실제 호출 수와 기록 재생 수. 채점기가 실측·재생·혼합을 가른다
            "model_origin": _origin(d.llm_calls, cache.ORIGIN["cache"] - before["cache"]),
            **snapshot(state),
        })

    runs_dir.mkdir(parents=True, exist_ok=True)
    # 예산·답만 바꾼 기록이 같은 초에 나와도 서로 덮어쓰지 않게
    tag = (f"-b{budget}" if budget is not None else "") + ("-alt" if answers else "")
    out = runs_dir / f"{scenario_id}{tag}-{datetime.now():%Y%m%d-%H%M%S}.jsonl"
    out.write_text("".join(l.model_dump_json() + "\n" for l in lines), encoding="utf-8")
    # 채점기는 *.jsonl만 읽으므로 화면(#32)용 상태는 .state.json으로 따로 둔다: 시작 상태 + 이벤트마다 처리 직후 상태
    record = {"scenario_id": scenario_id, "budget": state.traveler.get("max_extra_cost"),
              "initial": initial, "steps": timeline}
    out.with_suffix(".state.json").write_text(json.dumps(record, ensure_ascii=False, indent=1), encoding="utf-8")
    return {"log": [l.model_dump(mode="json") for l in lines], "final_state": state, "path": out}


ANSWER_FIELDS = {"value", "body"}  # 이벤트 ID·종류·필드는 바꾸지 않는다(Event가 extra="allow"라 직접 막는다)


def _answered(event: Event, change: dict | None) -> Event:
    """사용자 답만 바꾸고 다시 검증한다(값 형식이 틀리면 여기서 멈춘다)."""
    if not change:
        return event
    if event.type != "user_answer":
        raise ValueError(f"{event.event_id}: 사용자 답이 아닌 소식은 바꾸지 않는다")
    if extra := sorted(set(change) - ANSWER_FIELDS):
        raise ValueError(f"{event.event_id}: 답의 value·body만 바꿀 수 있다({', '.join(extra)})")
    if event.field == "traveler.checked_bag" and "value" in change and type(change["value"]) is not bool:
        raise ValueError(f"{event.event_id}: 수하물 답은 true/false만 받는다")
    if change.get("value", event.value) != event.value and "body" not in change:
        raise ValueError(f"{event.event_id}: 값을 바꾸면 답 본문도 함께 바꾼다(원래 본문과 값이 어긋남)")
    return type(event).model_validate({**event.model_dump(), **change})


def _origin(calls: int, cached: int) -> dict:
    """모델 호출 중 기록 재생(cache)과 실제 호출(provider) 수(#268)."""
    return {"provider": max(calls - cached, 0), "cache": cached}


def snapshot(state: TripState) -> dict:
    """이후 거절이나 기억 삭제가 과거 시점의 기록을 바꾸지 않도록 복사한다."""
    return {
        "preferences_log": deepcopy(state.preferences_log),
        "proposals": [p.model_dump(mode="json") for p in state.proposals],
        "items": [i.model_dump(mode="json") for i in state.items],
        "notified": [{"event_id": r["event_id"], "revision": r["revision"]} for r in state.notified],
    }


def run_many(scenario_ids: list[str], mode: Mode = "replay", runs_dir: Path | None = None,
             budget: int | None = None) -> list[dict]:
    """시나리오별 성공(ok)·실패(failed)·건너뜀(skipped)과 사유. 한 시나리오가 실패해도 계속 간다."""
    results = []
    for sid in scenario_ids:
        if sid in OPTIONAL:
            results.append({"scenario_id": sid, "status": "skipped", "reason": OPTIONAL[sid]})
            continue
        try:
            out = replay(sid, mode, runs_dir, budget)
        except Exception as exc:  # noqa: BLE001 — 저장된 응답 없음(CacheMiss)·데이터 오류 등은 사유로 남기고 다음 시나리오로
            results.append({"scenario_id": sid, "status": "failed", "reason": f"{type(exc).__name__}: {exc}"})
            continue
        log = out["log"]
        results.append({"scenario_id": sid, "status": "ok", "path": str(out["path"]),
                        "reason": f"이벤트 {len(log)}건 · AI {sum(l['llm_calls'] for l in log)}회"})
    return results
