"""#1 환경 확인용: 모델 1번 호출 + LangSmith 트레이스 1개.

필요한 .env 값 (저장소 루트의 .env, 절대 커밋하지 않음):
  OPENAI_API_KEY=...
  OPENAI_MODEL=...            # 팀이 정한 모델 이름
  LANGSMITH_API_KEY=...
  LANGSMITH_TRACING=true
  LANGSMITH_PROJECT=reroute-dev
  REROUTE_MEMBER=동현          # 내 이름. 트레이스에 member:이름 태그로 붙음

실행: python scripts/hello_llm.py
"""

import os
import sys

from dotenv import load_dotenv

load_dotenv()

missing = [k for k in ("OPENAI_API_KEY", "OPENAI_MODEL") if not os.getenv(k)]
if missing:
    sys.exit(f".env에 값이 없습니다: {', '.join(missing)}")

from langchain_core.tracers.langchain import wait_for_all_tracers
from langchain_openai import ChatOpenAI

# temperature는 넣지 않음: 추론형 모델은 기본값(1) 외에는 400 에러
llm = ChatOpenAI(model=os.environ["OPENAI_MODEL"])
member = os.getenv("REROUTE_MEMBER")
tags = [f"member:{member}"] if member else []  # 공유 키라 누가 돌렸는지 트레이스에서 구분
reply = llm.invoke("ReRoute 환경 확인입니다. '연결 성공'이라고만 답해 주세요.", config={"tags": tags})
print("모델 응답:", reply.content)

tracing = os.getenv("LANGSMITH_TRACING", "").lower() == "true" and os.getenv("LANGSMITH_API_KEY")
if tracing:
    wait_for_all_tracers()  # 종료 전에 트레이스 전송을 끝냄
    print(f"트레이스 전송 완료 → LangSmith 프로젝트 '{os.getenv('LANGSMITH_PROJECT', 'default')}'에서 확인")
else:
    print("LangSmith 키 또는 LANGSMITH_TRACING=true가 없어 트레이스는 남지 않았습니다.")
