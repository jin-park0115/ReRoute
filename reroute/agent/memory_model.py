"""Deep Agents의 실제 도구 응답을 읽는 오프라인 시연용 테스트 모델."""

import json

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult


def _notice_quote(messages) -> list[dict]:
    """프롬프트에 실린 이번 알림의 본문 첫 줄을 그대로 인용한다."""
    text = next((str(m.content) for m in messages if "새 이벤트가 들어왔습니다" in str(m.content)), "")
    event = json.loads(text.split("\n")[1]) if text else {}
    line = next((x.strip() for x in (event.get("body") or "").splitlines() if x.strip()), "")
    return [{"source_record_id": event["source_record_id"], "quote": line}] if line else []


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
                    "alternative_id": best["id"] if best else None,
                    "citations": _notice_quote(messages)}  # 개입은 알림 원문 인용이 필수(#152)
        msg = AIMessage(content="", tool_calls=[{"name": name, "args": args, "id": f"test-{name}"}])
        return ChatResult(generations=[ChatGeneration(message=msg)])
