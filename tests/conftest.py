"""테스트에서는 실제 모델을 절대 부르지 않는다: make_model을 각본대로 답하는 가짜 모델로 바꾼다."""

import json
import os

# .env를 읽기 전에 끈다(load_dotenv는 이미 있는 값을 덮지 않음): 가짜 모델 실행이 LangSmith로 나가지 않게
os.environ["LANGSMITH_TRACING"] = "false"
os.environ["KAC_MONITOR_ENABLED"] = "0"
# 로컬 .env의 실제 Supabase 계정은 격리한다. DB 테스트는 자체 모의 서버를 설정한다.
os.environ["SUPABASE_URL"] = ""
os.environ["SUPABASE_PUBLISHABLE_KEY"] = ""
os.environ["REROUTE_PLACES_LIVE"] = "0"  # 로컬 .env에 지도 키가 있어도 장소를 실제로 검색하지 않는다
os.environ["REROUTE_GMAIL_TRIP"] = "0"  # 로컬 .env의 시연 Gmail 여행도 격리한다
# 로컬 .env에 슬랙 2차 판정(로컬 Gemma)을 켜 두어도 테스트는 모델 서버를 부르지 않는다. 필요한 테스트만 직접 켠다
for _key in ("REROUTE_LOCAL_SLACK", "REROUTE_LOCAL_SLACK_MODEL", "REROUTE_LOCAL_SLACK_URL"):
    os.environ[_key] = ""

import pytest
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage

from reroute.agent import agent


class ScriptedModel(GenericFakeChatModel):
    def bind_tools(self, tools, **kwargs):
        return self

    def _generate(self, messages, *args, **kwargs):
        # 개입 결정은 알림 원문 인용이 필수(#152). 각본에 인용 칸이 없으면 실제 모델처럼 이번 알림 원문 첫 줄을 인용
        result = super()._generate(messages, *args, **kwargs)
        gen = result.generations[0]
        calls = [
            {**c, "args": {**c["args"], "citations": _notice_cites(messages)}}
            if c["name"] == "AgentOutput" and c["args"].get("decision") == "intervene" and "citations" not in c["args"] else c
            for c in gen.message.tool_calls
        ]
        if calls != gen.message.tool_calls:  # 각본(S1_SCRIPT 등)은 여러 테스트가 같이 쓰므로 복사본만 고친다
            gen.message = gen.message.model_copy(update={"tool_calls": calls})
        return result


def _notice_cites(messages) -> list[dict]:
    from reroute.agent import tools_read

    text = next((str(m.content) for m in messages if "새 이벤트가 들어왔습니다" in str(m.content)), "")
    if not text:
        return []
    sid = json.loads(text.split("\n")[1])["source_record_id"]
    line = next((x.strip() for x in tools_read.sources().get(sid, "").splitlines() if x.strip()), "")
    return [{"source_record_id": sid, "quote": line}] if line else []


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
def fresh_external():
    from reroute import external

    external._CACHE.clear()
    external._USED.update(day=None, calls=0)
    # 서버의 하루 모델 호출 한도도 테스트마다 비운다(루티 에이전트는 턴당 2~4회를 쓴다)
    from reroute import api

    api._USED.update(day=None, calls=0)


@pytest.fixture(autouse=True)
def fresh_slack_talk(monkeypatch):
    from reroute.gates import channel_filter, local_slack

    channel_filter._recent.clear()
    channel_filter._context.clear()  # 앞 대화 원문(메모리)이 다른 테스트로 새지 않게: 메시지 번호·시각이 테스트마다 같다
    from reroute.pipeline import slack_guide

    slack_guide.forget()  # 루티 문장 캐시(카드 번호가 테스트마다 같다)
    # Gemma 입장 판정은 테스트에서 실제 Ollama를 부르지 않는다. 켜는 테스트가 바꿔 끼운다(None = 답 없음)
    monkeypatch.setattr(local_slack, "stance", lambda *a, **k: None)
    monkeypatch.setattr(local_slack, "guide", lambda *a, **k: None)
    yield
    for pool in (slack_guide._pool, slack_guide._ask_pool):
        pool.submit(lambda: None).result()  # 뒤에서 쓰던 문장이 다음 테스트의 가짜 Gemma를 부르지 않게


@pytest.fixture(autouse=True)
def fake_model(monkeypatch):
    monkeypatch.setattr(agent, "make_model", lambda mode="replay", ambiguous=False, **_: ScriptedModel(messages=iter(list(S1_SCRIPT))))
    monkeypatch.setattr(agent, "local_model", lambda: None)  # .env에 LOCAL_MODEL이 있어도 로컬 모델(Ollama)을 부르지 않는다


@pytest.fixture
def gmail_inbox(monkeypatch):
    """Gmail 대신: 저장소의 예약 메일(sample-data)과 그 녹화 카드. 받은편지함 소식은 비워 둔다(네트워크·모델 없음).
    예약 가져오기는 Gmail로만 돈다(예제 모드 없음): 저장소·예약 선택 테스트가 이 받은편지함을 쓴다."""
    import json

    from reroute import gmail_api
    from reroute.pipeline.gmail import read_folder
    from reroute.tools.loader import ROOT

    cards = json.loads((ROOT / "frontend/public/records/bookings.json").read_text(encoding="utf-8"))["cards"]
    mails = read_folder()
    monkeypatch.setattr(gmail_api, "trip_enabled", lambda: True)
    monkeypatch.setattr(gmail_api, "received", list)
    monkeypatch.setattr(gmail_api, "booking_cards", lambda mode, period=None: (cards, mails))
    return cards, mails
