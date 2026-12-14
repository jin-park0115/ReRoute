"""Deep Agent 루프 골격 (#5) + 호출 상한 (#10) + cached 모드 (#11).

도구와 결정 형식(Decision)은 #3 확정 전이라 호출하는 쪽에서 넘겨받는다.
"""

from typing import Literal

from deepagents import create_deep_agent
from langchain.agents.middleware import ModelCallLimitMiddleware, before_model
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage
from langchain_openai import ChatOpenAI

from reroute.agent import config
from reroute.agent.cache import FileLLMCache
from reroute.agent.prompts import SYSTEM_PROMPT

Mode = Literal["replay", "live", "cached"]


def make_model(mode: Mode = "replay", ambiguous: bool = False) -> ChatOpenAI:
    name = config.pick_model(ambiguous)
    if not name:
        raise RuntimeError(".env에 OPENAI_MODEL이 없습니다")
    if mode == "cached":
        # 기록만 재생: 키가 없어도 되고, 기록이 없으면 CacheMiss로 멈춘다(유료 호출 안 함)
        return ChatOpenAI(model=name, api_key="cached-mode", cache=FileLLMCache(read_only=True))
    # temperature는 지정하지 않음: 추론형 모델은 기본값(1) 외에는 400 에러
    return ChatOpenAI(model=name, cache=FileLLMCache())


def input_token_limit(max_tokens: int):
    """지금까지 모델이 보고한 입력 토큰 합이 상한 이상이면 다음 호출 전에 끝낸다."""

    @before_model(can_jump_to=["end"])
    def _limit(state, runtime):
        used = sum((m.usage_metadata or {}).get("input_tokens", 0) for m in state["messages"] if isinstance(m, AIMessage))
        if used >= max_tokens:
            return {"jump_to": "end", "messages": [AIMessage(content=f"입력 토큰 상한 {max_tokens} 도달 ({used})")]}
        return None

    return _limit


def build_agent(
    tools: list,
    response_format=None,
    model: BaseChatModel | None = None,
    mode: Mode = "replay",
    max_calls: int = config.MAX_LLM_CALLS_PER_EVENT,
    max_input_tokens: int = config.MAX_INPUT_TOKENS_PER_EVENT,
):
    return create_deep_agent(
        model=model or make_model(mode),
        tools=tools,
        system_prompt=SYSTEM_PROMPT,
        response_format=response_format,
        middleware=[
            ModelCallLimitMiddleware(run_limit=max_calls, exit_behavior="end"),
            input_token_limit(max_input_tokens),
        ],
    )


def run_event(agent, event_text: str) -> dict:
    """이벤트 하나를 처리. 결정이 안 나오면(호출·토큰 상한 등) hold로 끝낸다."""
    result = agent.invoke(
        {"messages": [{"role": "user", "content": event_text}]},
        config={"callbacks": config.trace_callbacks()},
    )
    decision = result.get("structured_response")
    if decision is None:
        return {"decision": "hold", "reason": "no_decision", "detail": result["messages"][-1].content}
    return {"decision": decision, "messages": result["messages"]}
