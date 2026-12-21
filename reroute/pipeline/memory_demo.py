"""S5의 이동 조건을 고정하고 거절 이력만 바꾸는 비교 시연."""

import json
from contextlib import nullcontext
from datetime import timedelta
from pathlib import Path

from langsmith import Client, trace, tracing_context

from reroute.agent import agent, config, tools_read, user_events
from reroute.agent.memory_model import MemoryDemoModel
from reroute.config import ModeError, resolve_mode
from reroute.pipeline.runner import snapshot
from reroute.tools import alternatives, calc, policy
from reroute.tools.loader import load_scenario_inputs
from reroute.types import Proposal


def run_demo(out: Path, *, mode: str | None = None, publish: bool = False) -> None:
    """기본 실행은 오프라인이다. 추적 전송과 유료 모델은 각각 명시적으로 선택한다."""
    mode = mode or ("scripted" if publish else "policy_demo")
    if mode not in ("policy_demo", "scripted", "replay"):
        raise ModeError("지원하지 않는 개인화 시연 모드")
    if mode == "replay" and (choice := resolve_mode(mode)).mode != "replay":
        raise ModeError(f"실제 모델 비교에는 쓰는 모델의 키가 필요합니다. {choice.note}")
    if publish and not config.langsmith_enabled():
        raise ModeError("LangSmith 전송에는 LANGSMITH_TRACING=true와 LANGSMITH_API_KEY가 필요합니다.")
    project, address = config.trace_destination() if publish else (None, None)
    client = Client() if publish else None
    tag = {"policy_demo": "규칙 비교", "scripted": "TEST · scripted", "replay": "replay"}[mode]
    print(f"S5 개인화 비교 · {tag} · " + ("모델 비용 발생 가능" if mode == "replay" else "유료 호출 없음"))
    previous = tools_read._RECORDS.copy()
    tools_read._RECORDS.clear()
    try:
        with (
            tracing_context(enabled=publish, project_name=project, address=address, client=client),
            trace(f"ReRoute · S5 개인화 [{tag}]", inputs={"scenario": "S5", "mode": mode},
                  tags=["memory-demo", mode, *config.trace_tags()],
                  metadata={"demo": True, "scripted": mode == "scripted"}) if publish else nullcontext() as root,
        ):
            record = _compare(mode, publish)
            if root:
                record["trace_id"] = str(root.id)
                root.end(outputs={"mode": mode, "steps": [
                    {"stage": s["label"], "history_size": len(s["preferences_log"]),
                     "choice": record["alternative_names"][s["recommendation_id"]], "tools": s["tool_calls"]}
                    for s in record["steps"]
                ]})
    finally:
        tools_read._RECORDS.clear()
        tools_read._RECORDS.update(previous)
        if client:
            client.flush(timeout=15)
    out.mkdir(parents=True, exist_ok=True)
    suffix = "demo" if mode == "policy_demo" else mode
    path = out / f"S5-memory-{suffix}.json"
    path.write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"시연 기록 · {path}")
    if client:
        target = f"{address['id']} / {address['environment']}" if address else project
        print(f"LangSmith · {target} · trace ID {record['trace_id']}")


def _compare(mode: str, publish: bool) -> dict:
    state, (flight, rejection) = load_scenario_inputs("S5")
    impact = calc.propagate_delay(state, flight)
    names = {a["id"]: a.get("name", a["id"]) for a in state.alternatives}
    steps = []

    def compare(stage: str, label: str) -> str:
        inputs = {"stage": stage, "budget": state.traveler["max_extra_cost"],
                  "history_size": len(state.preferences_log), "preferred": policy.preferred_choice(state.preferences_log),
                  "choices": [{"reason": p["reason"], "chosen": p["chosen"]} for p in state.preferences_log]}
        with trace(f"{len(steps) + 1}. {label}", inputs=inputs) if publish else nullcontext() as span:
            if mode == "policy_demo":
                options = alternatives.find_alternatives(state, impact, policy.get_user_policy(state))
                best = next((a for a in options if a.passed), None)
                if best is None:
                    raise ValueError("S5 시연에 필요한 이동편이 없습니다.")
                shown = {"alternatives": [a.model_dump(mode="json", by_alias=True) for a in options]}
                calls, count, reason = [], 0, best.reason
            else:
                # 과거 제안 목록으로 지운 선호를 추론하지 않도록 비교 입력은 이력 필드만 바꾼다.
                view = state.model_copy(deep=True, update={"proposals": []})
                if hasattr(view, "cleared_preference_ids"):
                    del view.cleared_preference_ids
                model = MemoryDemoModel() if mode == "scripted" else None
                d = agent.run(flight, view, "cached" if model else "replay", model=model, compare_memory=True)
                calls, count, reason = d.tool_calls, d.llm_calls, d.reason
                missing = {"get_trip_state", "get_user_policy", "find_alternatives"} - set(calls)
                if missing or d.decision != "intervene" or not d.proposal:
                    raise RuntimeError(f"{label} 비교 불가 · {d.decision} · 누락 도구 {sorted(missing)}")
                best = next(a for a in d.alternatives if a.id == d.proposal.alternative_id and a.passed)
                shown = d.model_dump(mode="json", by_alias=True, include={"impact", "alternatives", "drafts"})
            if span:
                span.end(outputs={"recommendation": names[best.id], "cost": best.cost, "reason": reason,
                                  "tool_calls": calls, "model_steps": count})
        steps.append({
            "stage": stage, "label": label, "recommendation_id": best.id,
            "shown": shown, "tool_calls": calls, "model_steps": count, "reason": reason,
            **snapshot(state),
        })
        print(f"{label} → {names[best.id]} · {best.cost:,}원 · {best.arrive:%H:%M} 도착")
        return best.id

    print(f"공항 출발 {impact.new_times['airport_exit']:%H:%M} · 예산 {state.traveler['max_extra_cost']:,}원"
          f" · 최대 환승 {state.traveler['max_transfers']}회")
    print("비용 때문에 택시를 거절하고 리무진을 고른 뒤, 같은 조건으로 다시 비교합니다.")
    choice = compare("initial", "거절 전")
    # 두 번째 제안은 사용자가 같은 조건으로 다시 비교를 요청한 예시다.
    # 같은 거절 이벤트를 재전송하거나, 거절 직후 자동으로 다시 권하지 않는다.
    for n, label in ((1, "비용 때문에 1회 거절 후"), (2, "비용 때문에 2회 거절 후")):
        ref = f"memory-demo-{n}"
        state.proposals.append(Proposal(proposal_id=ref, alternative_id=choice))
        event = rejection.model_copy(update={
            "event_id": f"{rejection.event_id}-{n}", "source_record_id": f"{rejection.source_record_id}-{n}",
            "proposal_ref": ref, "occurred_at": rejection.occurred_at + timedelta(minutes=5 * (n - 1)),
        })
        decision = user_events.handle(event, state)
        if not decision or decision.decision != "record_rejection":
            raise ValueError(f"S5의 {n}번째 거절을 기록하지 못했습니다.")
        choice = compare(f"rejected_{n}", label)

    policy.clear_memory(state.trip_id, state=state)
    compare("cleared", "이번 여행의 선호 기억 삭제 후")
    return {
        "mode": mode, "trace_id": None, "source_scenario_id": "S5", "trip_id": state.trip_id,
        "budget": state.traveler["max_extra_cost"], "max_transfers": state.traveler["max_transfers"],
        "airport_exit": impact.new_times["airport_exit"].isoformat(),
        "alternative_names": names, "steps": steps,
    }
