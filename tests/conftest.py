"""테스트에서는 실제 모델을 절대 부르지 않는다: make_model을 각본대로 답하는 가짜 모델로 바꾼다."""

import os

# .env를 읽기 전에 끈다(load_dotenv는 이미 있는 값을 덮지 않음): 가짜 모델 실행이 LangSmith로 나가지 않게
os.environ["LANGSMITH_TRACING"] = "false"
os.environ["KAC_MONITOR_ENABLED"] = "0"
# 로컬 .env의 실제 Supabase 계정은 격리한다. DB 테스트는 자체 모의 서버를 설정한다.
os.environ["SUPABASE_URL"] = ""
os.environ["SUPABASE_PUBLISHABLE_KEY"] = ""

import pytest
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage

from reroute.agent import agent


class ScriptedModel(GenericFakeChatModel):
    def bind_tools(self, tools, **kwargs):
        return self


def _call(name, args=None, i="1"):
    return AIMessage(content="", tool_calls=[{"name": name, "args": args or {}, "id": i}])


S1_SCRIPT = [  # 계산 도구 2개를 부르고 택시 대안으로 개입
    _call("propagate_delay", i="1"),
    _call("find_alternatives", i="2"),
    _call("AgentOutput", {
        "decision": "intervene",
        "reason": "20:30 도착으로 렌터카 마감 20:00 이후 인수",
        "at_risk": ["CAR-1", "APT-1"],
        "alternative_id": "ALT-TAXI",
    }, i="3"),
]


@pytest.fixture(autouse=True)
def fake_model(monkeypatch):
    monkeypatch.setattr(agent, "make_model", lambda mode="replay", ambiguous=False: ScriptedModel(messages=iter(list(S1_SCRIPT))))
