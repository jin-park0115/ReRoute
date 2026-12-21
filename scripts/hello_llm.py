"""#1 환경 확인용: 쓰는 모델마다 1번 호출 + LangSmith 트레이스. 유료 호출(모델 수만큼, 보통 1~2회).

필요한 .env 값 (저장소 루트의 .env, 절대 커밋하지 않음):
  LLM_MODEL=...               # 또는 예전 이름 OPENAI_MODEL. claude-… 이면 Claude, 나머지는 OpenAI
  LLM_MODEL_SMALL=... / LLM_MODEL_LARGE=...   # (선택) 쉬운/애매한 판단에 다른 모델
  OPENAI_API_KEY=... / ANTHROPIC_API_KEY=...  # 쓰는 회사 키만
  LANGSMITH_API_KEY=...
  LANGSMITH_TRACING=true
  LANGSMITH_ENDPOINT=https://apac.api.smith.langchain.com  # 팀 APAC 키 사용 시
  LANGSMITH_AGENT_ID=reroute
  LANGSMITH_AGENT_ENVIRONMENT=local  # 위 두 줄을 생략하고 LANGSMITH_PROJECT만 지정해도 된다
  REROUTE_MEMBER=동현          # 내 이름. 트레이스에 member:이름 태그로 붙음

실행: python scripts/hello_llm.py
"""

import os
import sys
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # export_demo.py와 같은 방식

from reroute.config import ModeError, key_env, models

names = [m for m in dict.fromkeys(models()) if m]  # 같은 모델은 한 번만
missing = ["LLM_MODEL(또는 OPENAI_MODEL)"] if not names else sorted({key_env(m) for m in names if not os.getenv(key_env(m))})
if missing:
    sys.exit(f".env에 값이 없습니다: {', '.join(missing)}")

from langchain_core.tracers.langchain import wait_for_all_tracers

from reroute.agent import config
from reroute.agent.agent import _chat_model

tracing = config.langsmith_enabled()
if tracing:
    try:
        project, address = config.trace_destination()
    except ModeError as exc:
        sys.exit(str(exc))
    target = f"{address['id']} / {address['environment']}" if address else project

with config.trace_scope():
    for name in names:  # temperature는 넣지 않음: 추론형 모델은 기본값(1) 외에는 400 에러
        reply = _chat_model(name).invoke("ReRoute 환경 확인입니다. '연결 성공'이라고만 답해 주세요.", config={"tags": config.trace_tags()})
        print(f"{name} 응답:", reply.content)

if tracing:
    wait_for_all_tracers()  # 종료 전에 트레이스 전송을 끝냄
    print(f"트레이스 전송 요청 완료 → LangSmith '{target}'에서 확인")
else:
    print("LangSmith 키 또는 LANGSMITH_TRACING=true가 없어 트레이스는 남지 않았습니다.")
