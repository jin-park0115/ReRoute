"""Deep Agent 루프 (#5) + 호출 상한 (#10) + cached 모드 (#11)."""

import functools
import json
import logging
import os
from typing import Literal
from urllib.parse import urlsplit

from deepagents import create_deep_agent
from langchain.agents.middleware import (
    ModelCallLimitMiddleware,
    TodoListMiddleware,
    before_model,
    wrap_model_call,
)
from langchain.agents.structured_output import StructuredOutputError
from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage
from langchain_core.tools import StructuredTool
from langchain_core.utils.function_calling import convert_to_openai_tool
from langchain_openai import ChatOpenAI
from openai import APIError
from pydantic import BaseModel

from reroute.agent import config, questions, tools_read, user_events
from reroute.agent.cache import CacheMiss, FileLLMCache
from reroute.agent.drafts import build_drafts
from reroute.agent.prompts import SYSTEM_PROMPT
from reroute.config import key_env
from reroute.gates import local_slack
from reroute.gates.citations import (
    check_model_citations,
    filter_drafts,
    rental_context,
)
from reroute.gates.recheck import superseded_question
from reroute.gates.recurrence import notice_impact, remember, review_pickups
from reroute.knowledge import search
from reroute.tools import alternatives, calc, policy
from reroute.types import (
    AgentDecisionKind,
    Citation,
    Decision,
    Event,
    Proposal,
    TripState,
)

Mode = Literal["replay", "live", "cached"]
logger = logging.getLogger(__name__)


def _chat_model(name: str, **kwargs) -> BaseChatModel:
    if key_env(name) == "ANTHROPIC_API_KEY":
        from langchain_anthropic import (
            ChatAnthropic,  # Claude를 안 쓰는 사람은 패키지가 없어도 되게
        )

        return ChatAnthropic(model=name, **kwargs)
    return ChatOpenAI(model=name, **kwargs)


def local_url() -> str | None:
    """LOCAL_MODEL_URL(비우면 이 컴퓨터의 Ollama). 대화 원문이 가는 곳이라 Slack 로컬 판정과 같은 주소만 받는다(X23):
    https, 또는 http면 이 컴퓨터·사설망·Tailscale IP. 계정·쿼리가 붙었거나 그 밖의 주소면 None(로컬 모델 꺼짐)."""
    raw = os.getenv("LOCAL_MODEL_URL", "").strip() or "http://localhost:11434/v1"
    url = urlsplit(raw)
    try:
        url.port  # noqa: B018 — 포트가 숫자가 아니면 ValueError
    except ValueError:
        return _refused("포트가 잘못됨")
    if url.scheme not in ("http", "https") or not url.hostname or url.username is not None or url.query or url.fragment:
        return _refused("http(s)://호스트:포트/경로 형식이 아님(계정·쿼리는 넣지 않는다)")
    if url.scheme == "http" and not local_slack.inside(url.hostname):
        return _refused("http는 이 컴퓨터·사설망·Tailscale IP만 받고, 그 밖은 https만 받는다")
    return raw


@functools.cache
def _refused(reason: str) -> None:
    """받을 수 없는 주소는 한 번만 알린다. 주소 자체는 남기지 않는다."""
    logger.warning("LOCAL_MODEL_URL을 쓸 수 없어 챗봇 로컬 모델을 끔: %s", reason)


def local_model() -> BaseChatModel | None:
    """챗봇 말 해석용 로컬 모델(Ollama 등 OpenAI 호환 주소, 비용 0원). LOCAL_MODEL이 없거나 주소를 받을 수 없으면 꺼짐."""
    name = os.getenv("LOCAL_MODEL")
    if not name or (base := local_url()) is None:
        return None
    # 시간 제한: 작은 모델이 가끔 답을 끝내지 못한다(12/16 실측). 넘으면 상위 모델로 넘긴다
    return ChatOpenAI(model=name, base_url=base,
                      api_key="local", temperature=0, timeout=10, max_retries=0)


def make_model(mode: Mode = "replay", ambiguous: bool = False, **limits) -> BaseChatModel:
    """limits: 유료 호출에만 붙는 timeout·max_retries (예: 서버 잠금 안에서 부르는 채팅 해석)."""
    # cached는 .env와 상관없이 예제를 녹화한 모델 이름으로 재생한다: 녹화 키에 모델 이름이 들어가서
    # .env의 애매한 판단 모델(예: Claude)로 찾으면 키가 있는 환경에서만 녹화를 못 찾는다(#269)
    name = config.RECORDED_MODEL if mode == "cached" else config.pick_model(ambiguous)
    if not name:
        raise RuntimeError(".env에 LLM_MODEL(또는 OPENAI_MODEL)이 없습니다")
    if mode == "cached":
        # 기록만 재생: 키가 없어도 되고, 기록이 없으면 CacheMiss로 멈춘다(유료 호출 안 함)
        return _chat_model(name, api_key="cached-mode", cache=FileLLMCache(read_only=True))
    # replay·live: 캐시는 쓰기 전용(#267) → 호출 수 = 실제 요청 수. temperature는 지정하지 않음: 추론형 모델은 기본값(1) 외에는 400 에러
    # shortcut: SDK 자동 재시도(일시 오류 때 최대 2번)는 콜백 없이 다시 요청해 호출 수·상한에서 빠진다.
    # max_retries를 바꾸면 녹화 키(llm_string)도 바뀌어 cached 재생이 깨지므로 그대로 둔다. 정확히 세야 하면 HTTP 단에서 센다
    return _chat_model(name, cache=limits.pop("cache") if "cache" in limits else FileLLMCache(), **limits)


def input_token_limit(max_tokens: int):
    """지금까지 모델이 보고한 입력 토큰 합이 상한 이상이면 다음 호출 전에 끝낸다."""

    @before_model(can_jump_to=["end"])
    def _limit(state, runtime):
        used = _input_tokens(state["messages"])
        if used >= max_tokens:
            return {"jump_to": "end", "messages": [AIMessage(content=f"입력 토큰 상한 {max_tokens} 도달 ({used})")]}
        return None

    return _limit


class _RetryBudgetExceeded(Exception):
    pass


def _retry_limit(limit):
    @wrap_model_call
    def guard(request, handler):
        payload = {
            "messages": [m.model_dump(mode="json") for m in [request.system_message, *request.messages] if m],
            "tools": [convert_to_openai_tool(t) for t in request.tools],
            "response_format": AgentOutput.model_json_schema(),
        }
        # UTF-8 바이트 상계에 공급자 요청 포맷 여유분을 더한다.
        estimate = len(json.dumps(payload, ensure_ascii=False).encode("utf-8")) + 512
        if _input_tokens(request.messages) + estimate > limit:
            raise _RetryBudgetExceeded
        return handler(request)

    return guard


def provider_errors():
    """모델 제공자 오류·시간 초과. api는 이 오류를 그 이벤트의 보류로 바꾼다(X8)."""
    try:
        from anthropic import APIError as AnthropicError
    except ImportError:
        return (TimeoutError, APIError)
    return (TimeoutError, APIError, AnthropicError)


def build_agent(
    tools: list,
    response_format=None,
    model: BaseChatModel | None = None,
    mode: Mode = "replay",
    retry: bool = False,
    max_calls: int = config.MAX_LLM_CALLS_PER_EVENT,
    max_input_tokens: int = config.MAX_INPUT_TOKENS_PER_EVENT,
    system_prompt: str = SYSTEM_PROMPT,
    reserve=None,
    extra_middleware=(),
):
    @before_model(can_jump_to=["end"])
    def check_reservation(state, runtime):
        if not reserve():
            return {"jump_to": "end"}
        return None

    return create_deep_agent(
        model=model or make_model(mode),
        tools=tools,
        system_prompt=system_prompt,
        response_format=response_format,
        middleware=[
            TodoListMiddleware(),  # 계획(write_todos): deepagents 0.7.49는 기본으로 넣지 않음
            ModelCallLimitMiddleware(run_limit=max_calls, exit_behavior="end"),
            input_token_limit(max_input_tokens),
            *([_retry_limit(max_input_tokens)] if retry else []),
            *([check_reservation] if reserve else []),
            *extra_middleware,
        ],
    )


class _CallCounter(BaseCallbackHandler):
    """이번 이벤트의 모델 호출 수(실행 기록 llm_calls)."""

    def __init__(self):
        self.n = 0

    def on_chat_model_start(self, *args, **kwargs):
        self.n += 1


def run_event(agent, event_text: str, metadata: dict | None = None, *, counter=None) -> dict:
    """이벤트 하나를 처리. 결정이 안 나오면(호출·토큰 상한 등) hold로 끝낸다."""
    counter = counter or _CallCounter()
    try:
        with config.trace_scope():
            result = agent.invoke(
                {"messages": [{"role": "user", "content": event_text}]},
                config={"callbacks": [*config.trace_callbacks(), counter], "tags": config.trace_tags(), "metadata": metadata or {}},
            )
    except StructuredOutputError:  # 모델이 깨진 JSON을 내도 요청 전체(예: GET /trip)를 500으로 만들지 않고 보류
        return {"decision": "hold", "reason": "bad_output", "detail": "모델 응답 형식 오류", "messages": [],
                "llm_calls": counter.n}
    common = {"messages": result["messages"], "llm_calls": counter.n}
    decision = result.get("structured_response")
    if decision is None:
        return {"decision": "hold", "reason": "no_decision", "detail": result["messages"][-1].content, **common}
    return {"decision": decision, **common}


class AgentOutput(BaseModel):
    """모델이 채우는 부분. 호출 기록·제안 ID는 코드가 채운다."""
    decision: AgentDecisionKind  # 코드 규칙 전용 종류(#119)는 모델에 보이지 않게
    reason: str
    at_risk: list[str] = []
    alternative_id: str | None = None  # find_alternatives 결과 중 pass인 후보의 id
    citations: list[Citation] = []


def _tool(fn, module) -> StructuredTool:
    t = StructuredTool.from_function(fn)
    # shortcut: 모듈 설명에 '임시 구현'이 있으면 stub 태그, 실제 구현으로 바뀌면 자동으로 빠짐
    t.tags = ["stub"] if "임시 구현" in (module.__doc__ or "") else []
    return t


def make_tools(event: Event, state: TripState) -> list[StructuredTool]:
    """이번 이벤트·상태에 묶인 도구. 계산은 모두 파이썬 함수가 한다."""

    def propagate_delay() -> dict:
        """이번 이벤트로 바뀐 시각을 일정 전체에 전파해 위험 항목과 계산식을 돌려준다."""
        return notice_impact(state, event).model_dump(mode="json")

    def find_alternatives() -> list[dict]:
        """위험 항목의 대안 후보와 각 후보의 통과 여부·제외 이유(사용자 기준 반영)."""
        impact = notice_impact(state, event)
        return [a.model_dump(mode="json", by_alias=True) for a in alternatives.find_alternatives(
            state, impact, state.traveler, event=event,
        )]

    def search_failure_knowledge(query: str, type: str | None = None) -> list[dict]:
        """업체 영업시간·수하물 처리 같은 실패 사례 지식을 키워드로 찾는다. type: rental|flight|hotel|appointment"""
        return search.search_failure_knowledge(query, type)

    return [
        *[_tool(f, tools_read) for f in tools_read.make_read_tools(state, event.event_id)],
        _tool(propagate_delay, calc),
        _tool(find_alternatives, alternatives),
        _tool(search_failure_knowledge, search),
    ]


def _input_tokens(messages) -> int:
    return sum((m.usage_metadata or {}).get("input_tokens", 0) for m in messages if isinstance(m, AIMessage))


def _large_model(mode: Mode, model: BaseChatModel | None, large_model: BaseChatModel | None) -> BaseChatModel | None:
    """재시도용 상위 모델. 주입한 모델이거나 상위·하위가 같은 모델이면 다시 불러도 의미가 없어 None."""
    if large_model is not None:
        return large_model
    if model is not None or config.pick_model(True) == config.pick_model(False):
        return None
    return make_model(mode, ambiguous=True)


def run(event: Event, state: TripState, mode: Mode = "replay", model: BaseChatModel | None = None,
        *, compare_memory: bool = False, personalize_ground: bool = False, fallback_ground: bool = False,
        large_model: BaseChatModel | None = None) -> Decision:
    """runner가 부르는 입구(#3 계약). Deep Agent가 도구로 읽고 계산한 뒤 결정한다."""
    # 승인·거절·정정은 코드 규칙으로 끝낸다(#9): AI 호출 0회
    if d := user_events.handle(event, state) or user_events.correction(event, state):
        return d
    # 보류 → 질문 → 재개(#8): 모르는 값 때문에 결과가 갈릴 때만 질문 하나, AI 호출 0회
    if event.type == "user_answer":
        return _resume(event, state, mode, model, fallback_ground=fallback_ground)
    if d := ask_if_needed(event, state):
        return d
    impact = notice_impact(state, event)
    if impact.transfer_time_unknown:
        return Decision(decision="hold", reason="환승 시간과 다음 편 출발 시각 확인 필요", impact=impact)
    if q := questions.needs_deadline(state, impact):
        return _ask(event, state, *q)
    tools_read.register_event(event)
    alts = alternatives.find_alternatives(state, impact, state.traveler, event=event)
    has_flights = any(a.kind == "flight" for a in alts)
    if personalize_ground and not has_flights:
        return _ground_result(event, state, impact, alts)
    reasons = config.ambiguity(state, impact, alts)
    agent = build_agent(make_tools(event, state), response_format=AgentOutput, mode=mode,
                        model=model or make_model(mode, ambiguous=bool(reasons)))
    meta = {"model": config.pick_model(bool(reasons)) if model is None else "injected", "ambiguity": reasons}
    prompt = f"새 이벤트가 들어왔습니다:\n{event.model_dump_json()}"
    if has_flights:
        prompt += ("\n원문과 정책을 읽고 propagate_delay, find_alternatives를 호출하세요. "
                   "기존 편의 위험 일정이 있으면 intervene으로 알리고, 도구가 추천한 첫 통과 후보의 id를 그대로 선택하세요. "
                   "항공편과 지상 이동을 함께 비교합니다. 필수 일정 확인 필요는 실패가 아닙니다. "
                   "항공편 비용에는 도착 후 이동비가 빠져 있습니다. 승인 전이며 실제 예약은 변경하지 않습니다.")
    if any(i.type == "flight" and i.id in impact.at_risk for i in state.items):
        prompt += ("\n환승 공항의 도착 변경입니다. 도구로 다음 편 탑승 가능 여부를 확인하고, "
                   "탑승 불가 시 해당 항공편 위험을 알리세요. 최종 도착 시각이 없으면 지상 대안은 고르지 마세요.")
    elif sum(i.type == "rental" for i in state.items) > 1:
        prompt += ("\n렌터카 예약이 여러 건입니다. 계산 도구가 위험으로 판정한 항목만 안내하고, "
                   "이동 대안은 도구의 첫 통과 후보 ID로 제안하세요.")
    if alternatives.no_meeting_route(alts):
        prompt += ("\n약속과 이동 조건을 모두 만족하는 지상 후보가 없습니다. alternative_id는 비워 두고, "
                   "계산상 위험한 일정과 별도로 준비할 수 있는 문의를 안내하세요.")
    if compare_memory:
        prompt += ("\n사용자가 같은 조건에서 이동편을 다시 비교해 달라고 요청했습니다. "
                   "get_trip_state, get_user_policy로 여행 상태와 이번 여행의 거절 이력을 읽고 "
                   "propagate_delay, find_alternatives로 계산하세요. 통과 후보의 추천 순위를 반영하세요.")
    out = run_event(agent, prompt, metadata=meta)
    called = [c["name"] for m in out["messages"] if isinstance(m, AIMessage) for c in m.tool_calls if c["name"] != "AgentOutput"]
    shown = {"tool_calls": called, "llm_calls": out["llm_calls"], "impact": impact, "alternatives": alts}
    o = out["decision"]
    if not isinstance(o, AgentOutput):
        return Decision(decision="hold", reason=f"결정 없음: {out['detail']}", **shown)

    # 모델 인용 검증(#152): 필수 원문을 빠뜨리거나 틀리면 하위 모델만 상위 모델로 이벤트당 1회 재시도
    sources, contexts = tools_read.sources(), tools_read.booking_contexts()
    origin = "large" if reasons and model is None else "small"
    check = check_model_citations(o.citations, decision=o.decision, origin=origin, event=event, state=state,
                                  impact=impact, sources=sources, source_contexts=contexts)
    retried = ""
    if check.decision.action == "retry":
        large = _large_model(mode, model, large_model)
        calls_left = config.MAX_LLM_CALLS_PER_EVENT - out["llm_calls"]
        tokens_left = config.MAX_INPUT_TOKENS_PER_EVENT - _input_tokens(out["messages"])
        if large is None or calls_left < 1 or tokens_left < 1:
            why = "상위 모델 없음" if large is None else "호출·토큰 한도 소진"
            return Decision(decision="hold", reason=f"근거 인용 검증 실패({check.decision.reason}), 재시도 불가: {why}", **shown)
        hint = ", ".join(f"{e['source_record_id']}({e['reason']})" for e in check.retry_errors)
        counter = _CallCounter()
        try:
            again = run_event(
                build_agent(make_tools(event, state), response_format=AgentOutput, model=large,
                            retry=True, max_calls=calls_left, max_input_tokens=tokens_left),
                prompt + f"\n이전 응답의 근거 인용을 검증하지 못했습니다: {hint}. 해당 원문을 다시 읽고 문장을 그대로 인용하세요.",
                counter=counter, metadata={**meta, "model": "retry_large", "citation_retry": check.decision.to_dict()},
            )
        except _RetryBudgetExceeded:
            shown["llm_calls"] += counter.n
            return Decision(decision="hold", reason="재시도 입력 한도 부족", **shown)
        except provider_errors():
            shown["llm_calls"] += counter.n
            return Decision(decision="hold", reason="재시도 모델 호출 실패", **shown)
        called += [c["name"] for m in again["messages"] if isinstance(m, AIMessage)
                   for c in m.tool_calls if c["name"] != "AgentOutput"]
        shown["llm_calls"] += again["llm_calls"]
        if _input_tokens(again["messages"]) > tokens_left:
            return Decision(decision="hold", reason="재시도 입력 한도 초과", **shown)
        o = again["decision"]
        if not isinstance(o, AgentOutput):
            return Decision(decision="hold", reason="재시도 결정 없음", **shown)
        check = check_model_citations(o.citations, decision=o.decision, origin="large", event=event, state=state,
                                      impact=impact, sources=sources, source_contexts=contexts)
        retried = f" · 근거 인용 재시도 1회({hint})"
    if check.decision.action != "continue":  # ask는 답할 질문 칸이 아직 없어 hold로 둔다(#156)
        return Decision(decision="hold", reason=f"근거 인용 검증 실패({check.decision.action}/{check.decision.reason}){retried}",
                        **shown)

    return _checked(event, state, impact, alts, o, shown, check.verified, retried)


def personalized_ground(event: Event, state: TripState) -> Decision | None:
    """조건 변경 후 지상 대안만 재계산한다. 항공편은 별도 검증을 거친다."""
    impact = notice_impact(state, event)
    alts = alternatives.find_alternatives(state, impact, state.traveler, event=event)
    if any(a.kind == "flight" for a in alts):
        return None
    return _ground_result(event, state, impact, alts)


def _ground_result(event, state, impact, alts):
    # 개인별로 달라진 입력에는 일치하는 녹화가 없다. 계산한 후보도 같은 검증과 초안 절차를 거친다.
    shown = {"impact": impact, "alternatives": alts, "llm_calls": 0, "tool_calls": ["propagate_delay", "find_alternatives"]}
    best = next((a for a in alts if a.passed), None)
    if not impact.at_risk or impact.transfer_time_unknown or (not best and not alternatives.no_meeting_route(alts)):
        return Decision(decision="hold", reason="개인 설정으로 추천 가능한 이동편 확인 필요", **shown)
    choice = AgentOutput(decision="intervene", alternative_id=best.id if best else None,
                         reason=f"개인 설정으로 다시 계산 · {best.reason}" if best else "약속과 이동 조건을 모두 충족하는 이동편이 없어요.")
    return _checked(event, state, impact, alts, choice, shown)


def _checked(event, state, impact, alts, o, shown, verified=(), retried=""):
    sources, contexts = tools_read.sources(), tools_read.booking_contexts()
    has_flights = any(a.kind == "flight" for a in alts)
    # 위험 여부는 계산이 정한다: 계산상 위험이 없는데 개입하겠다면 지어낸 것이므로 보류(E04)
    if o.decision == "intervene" and not impact.at_risk:
        return Decision(decision="hold", reason="검증 실패: 계산상 위험 없음인데 개입 결정", **shown)
    passed = {a.id: a for a in alts if a.passed}
    chosen = None
    reason = o.reason
    if o.decision == "intervene" and o.alternative_id:
        chosen = passed.get(o.alternative_id)
        if chosen is None:  # 모델이 없는 후보나 제외된 후보를 고르면 제안하지 않음
            return Decision(decision="hold", reason=f"검증 실패: 대안 {o.alternative_id}는 통과 후보가 아님", **shown)
        # 반복 선택이 유효할 때만 제안과 초안도 도구의 개인화 순위에 맞춘다.
        preferred = policy.preferred_choice(state.preferences_log)
        if preferred in passed and preferred != chosen.id:
            chosen = passed[preferred]
            name = next((a.get("name", chosen.id) for a in state.alternatives if a["id"] == chosen.id), chosen.id)
            reason = f"항공편 변경에 따른 이동 대안 · {name} · {chosen.reason}"
    if has_flights:
        if o.decision != "intervene":
            return Decision(decision="hold", reason="항공편 변경 여부 재확인 필요", **shown)
        if chosen is None and passed:
            return Decision(decision="hold", reason="통과 후보 선택 필요", **shown)
        # 후보의 시각·비용·확인 항목은 계산 결과만 사용한다.
        reason = " · ".join(impact.calc_steps)
        if chosen:
            reason += f" · {chosen.reason}"
    reason += retried
    proposal = Proposal(proposal_id=f"PRP-{event.event_id}", alternative_id=chosen.id,
                        source_event_id=event.event_id, rental_item_ids=[]) if chosen else None
    # 초안은 코드만 쓴다(#7): 같은 입력이면 같은 글, 인용은 원문 부분 문자열
    drafts = []
    excluded_sources = set()
    if o.decision == "intervene":
        candidates = build_drafts(event, state, impact, chosen, sources)
        checks = []
        for draft in candidates:
            accepted, report = filter_drafts(
                [draft], sources, impact=impact, event_source_id=event.source_record_id,
                context=rental_context(state, impact, draft.item_id), source_contexts=contexts,
            )
            drafts.extend(accepted)
            checks.extend(report)
        if proposal:
            proposal.rental_item_ids = [d.item_id for d in drafts if d.kind == "vendor_request" and d.item_id]
        blocked = [check for check in checks if not check["ok"]]
        if blocked:
            # 다른 예약 원문이 모델 인용을 통해 다시 표시되지 않게 한다.
            excluded_sources = {
                error["source_record_id"] for check in blocked for error in check["missing"]
                if error["reason"] == "context_mismatch" and error["source_record_id"] != event.source_record_id
            }
            details = [
                f"{check['kind']}({error['reason']}, {error['source_record_id']})"
                for check in blocked for error in check["missing"]
            ]
            reason += f" · 초안 {len(blocked)}건 차단: " + ", ".join(details)
            # 업체 요청이 차단된 제안으로 승인·회신 대기를 시작하지 않는다.
            if not drafts or any(check["kind"] in ("vendor_request", "flight_change_request") for check in blocked):
                proposal = None

    if chosen and chosen.kind == "flight":
        if not proposal or not any(d.kind == "flight_change_request" for d in drafts):
            return Decision(decision="hold", reason="항공편 변경 원문 근거 확인 필요", **shown)
        if not user_events.remember_flight(state, event, chosen):
            return Decision(decision="hold", reason="항공편 제안의 원본 알림 없음", **shown)
    cites = [c for c in verified if c.source_record_id not in excluded_sources]
    if len(cites) < len(o.citations):
        reason += f" · 검증 실패 인용 {len(o.citations) - len(cites)}건 제외"
    for draft in drafts:
        for cite in draft.citations:
            if cite.source_record_id in excluded_sources:
                continue
            if not any(c.source_record_id == cite.source_record_id and cite.quote in c.quote for c in cites):
                cites.append(cite)
    decision = Decision(
        decision=o.decision, reason=reason, at_risk=impact.at_risk, proposal=proposal,
        drafts=drafts, citations=cites, **shown,
    )
    return remember(state, event, decision)


def ask_if_needed(event: Event, state: TripState) -> Decision | None:
    """첫 판단과 여행 복원에서 같은 조건으로 질문과 원래 사건을 연결한다."""
    if q := questions.needs_question(event, state, calc.propagate_delay):
        return _ask(event, state, *q)
    return None


def _ask(event: Event, state: TripState, field: str, text: str) -> Decision:
    # notified의 다른 독자(dedupe·recheck·runner)가 쓰는 키를 모두 채운 '질문 알림' 기록
    state.notified.append({
        "event_id": f"Q-{event.event_id}", "source": "question", "source_record_id": field,
        "hash": None, "occurred_at": event.occurred_at.isoformat(), "key": None, "revision": None,
        "question": field, "event": event.model_dump(mode="json"),
    })
    return Decision(decision="hold", reason=f"질문: {text}")


def _resume(event: Event, state: TripState, mode: Mode, model: BaseChatModel | None,
            *, fallback_ground: bool = False) -> Decision:
    """질문에 답이 오면 상태를 고치고 질문했던 이벤트를 다시 판단한다."""
    field = getattr(event, "field", None)
    asked = next((n for n in reversed(state.notified) if n.get("question") == field), None)
    if asked is None:
        return Decision(decision="hold", reason=f"묻지 않은 항목의 답: {field}")
    original = Event.model_validate(asked["event"])
    if asked.get("answered") or superseded_question(original, asked, state):
        return Decision(decision="hold", reason="이미 답했거나 최신 운항 통지가 있어 이전 질문의 판단을 재개하지 않음")
    tools_read.register_event(event)  # 다시 판단할 때 사용자 답변도 인용할 수 있게(E05)
    group = field.split(".")[0]
    setattr(state, group, getattr(questions.apply_answer(state, event), group))
    asked["answered"] = True
    impact = calc.propagate_delay(state, original)
    repeated = review_pickups(state, impact, original)
    if repeated and set(impact.at_risk) == repeated:
        return Decision(decision="resume_silent", reason=f"{', '.join(sorted(repeated))} 답 반영 후 같은 픽업 위험 유지",
                        impact=impact)
    if not impact.at_risk:  # 답을 넣고 다시 계산하니 문제 없음 → 조용히 재개
        return Decision(decision="resume_silent", reason="답 반영 후 위험 없음: " + " / ".join(impact.calc_steps),
                        impact=impact)
    try:
        return run(original, state, mode, model)
    except CacheMiss:
        # 녹화와 다른 답이면 이미 반영한 답을 유지하고 지상 이동만 다시 계산한다.
        if not fallback_ground or mode != "cached" or original.type != "flight_arrival_changed":
            raise
        result = personalized_ground(original, state)
        if result is None:
            raise
        return result
