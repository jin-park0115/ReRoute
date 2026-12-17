"""Gmail 지연 계산을 기존 ReRoute 에이전트의 입력으로 제공한다."""

import hashlib
import json
import logging
import os
import re
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from threading import Lock

from langchain_core.tools import StructuredTool
from langsmith import tracing_context
from pydantic import BaseModel

from reroute.agent import agent, config
from reroute.config import key_env
from reroute.gates.citations import verify_citations
from reroute.types import Citation, Event

log = logging.getLogger(__name__)
DAY_LIMIT = 8
pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="gmail-agent")
lock = Lock()
results: OrderedDict[str, dict] = OrderedDict()
running = False
budget_day = None
used = 0
LABELS = {"rental": "렌터카", "hotel": "숙소", "restaurant": "오마카세"}


class Recommendation(BaseModel):
    """모델이 선택한 행동 ID와 도착 변경 원문 인용."""

    action_id: str
    citation: Citation


def input_for(event: Event, itinerary: dict) -> tuple[dict, str] | None:
    # 발신 주소, 예약번호, 상호, 안내 본문은 보내지 않는다.
    if event is None or not event.sender_verified or event.source != "email":
        return None
    timing = re.search(r"\d{1,2}:\d{2}\s*(?:에서|to)\s*\d{1,2}:\d{2}", event.body)
    if not timing:
        return None
    facts = []
    actions = {}
    for item in itinerary["items"]:
        if not (impact := item.get("impact")):
            continue
        kind = item["kind"]
        facts.append(
            {
                "kind": kind,
                "reservation_at": item["at"],
                "status": impact["status"],
                "reason": impact["reason"],
            }
        )
        if impact.get("proposal"):
            actions[kind] = {"label": LABELS[kind], "text": impact["proposal"]}
            if kind == "rental":
                actions["rental_fallback"] = {
                    "label": LABELS[kind],
                    "text": "늦은 인수가 불가능하면, 예약 조건을 확인한 뒤 공항에서 숙소로 가는 별도 이동수단을 비교해 보세요.",
                }
    if not actions:
        return None
    return {"arrival": itinerary["outbound_arrival"], "impact": facts, "actions": actions}, timing[0]


def _models(facts):
    # 기존 로컬 모델을 먼저 시도한다. 실패하거나 꺼져 있으면 기존 하위·상위 설정을 사용한다.
    if local := agent.local_model():
        yield "local", local
    ambiguous = len(facts["impact"]) > 1 or any(i["status"] == "review" for i in facts["impact"])
    name = config.pick_model(ambiguous)
    if name and os.getenv(key_env(name)):
        yield "configured", agent.make_model("live", ambiguous=ambiguous)


def recommend(facts, quote):
    sources = {"delay": quote}

    def read_delay() -> dict:
        """항공사 연착 안내의 검증 가능한 시각 구간을 읽는다."""
        return sources.copy()

    def read_reservation_impact() -> dict:
        """코드로 계산한 예약 영향과 실제로 제안 가능한 행동 목록을 읽는다."""
        return facts

    tools = [StructuredTool.from_function(fn) for fn in (read_delay, read_reservation_impact)]
    with tracing_context(enabled=False):
        for source, model in _models(facts):
            try:
                app = agent.build_agent(
                    tools,
                    response_format=Recommendation,
                    model=model,
                    mode="live",
                    max_calls=8,
                )
                output = agent.run_event(
                    app,
                    "read_delay와 read_reservation_impact를 먼저 호출하세요. "
                    "지금 바로 권할 행동 하나의 ID를 선택하고 delay의 시각 구간을 그대로 인용하세요. "
                    "업체 문의와 그 결과에 따라 가능한 후속 행동의 순서를 고려하세요. "
                    "최종 답변은 반드시 Recommendation 구조화 응답으로 제출하세요.",
                )
            except (ValueError, *agent._provider_errors()):
                continue
            decision = output.get("decision")
            if not isinstance(decision, Recommendation) or decision.action_id not in facts["actions"]:
                continue
            if not {"read_delay", "read_reservation_impact"} <= {
                call["name"] for m in output["messages"] for call in getattr(m, "tool_calls", [])
            }:
                continue
            if (
                decision.citation.quote.split() != quote.split()
                or not verify_citations({"citations": [decision.citation]}, sources)["ok"]
            ):
                continue
            return {
                **facts["actions"][decision.action_id],
                "source": source,
                "llm_calls": output["llm_calls"],
            }
    return None


def _finish(key, facts, quote):
    global running
    result = {"status": "fallback"}
    try:
        if choice := recommend(facts, quote):
            result = {"status": "ready", **choice}
    except Exception:  # noqa: BLE001 공개 경로에서 공급자 오류와 프롬프트 상세를 노출하지 않는다.
        log.warning("Gmail 예약 제안 에이전트 실행 실패")
    finally:
        with lock:
            results[key] = result
            while len(results) > 32:
                results.popitem(last=False)
            running = False


def request(event, itinerary):
    """푸시 또는 최초 화면 호출에서 백그라운드에서 한 번만 실행한다."""
    global running, used, budget_day
    if os.getenv("REROUTE_GMAIL_AGENT_ENABLED") != "1" or not (inputs := input_for(event, itinerary)):
        return None
    facts, quote = inputs
    key = hashlib.sha256(json.dumps([facts, quote], sort_keys=True).encode()).hexdigest()
    day = datetime.now(UTC).date()
    with lock:
        if key in results:
            return results[key].copy()
        if day != budget_day:
            budget_day, used = day, 0
        if used >= DAY_LIMIT:
            return {"status": "fallback"}
        if not running:
            used += 1
            running = True
            pool.submit(_finish, key, facts, quote)
        return {"status": "pending"}
