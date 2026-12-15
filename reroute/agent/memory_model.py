"""Deep Agents의 실제 도구 응답을 읽는 오프라인 시연용 테스트 모델."""

import json

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult


class MemoryDemoModel(BaseChatModel):
    """도구 호출 순서만 정해 두고, 추천 결과는 실행 때 반환된 후보에서 고른다."""

    @property
    def _llm_type(self) -> str:
        return "reroute-scripted-test"

    def bind_tools(self, tools, **kwargs):
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs) -> ChatResult:
        results = {m.name: m.content for m in messages if isinstance(m, ToolMessage)}
        args = {}
        for name in ("get_trip_state", "get_user_policy", "propagate_delay", "find_alternatives"):
            if name not in results:
                break
        else:
            options = json.loads(results["find_alternatives"])
            best = next((a for a in options if a["pass"]), None)
            name = "AgentOutput"
            args = {"decision": "intervene" if best else "hold",
                    "reason": best["reason"] if best else "조건을 충족하는 후보 없음",
                    "alternative_id": best["id"] if best else None}
        msg = AIMessage(content="", tool_calls=[{"name": name, "args": args, "id": f"test-{name}"}])
        return ChatResult(generations=[ChatGeneration(message=msg)])
