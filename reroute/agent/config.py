"""모델 선택·호출 상한·트레이스 설정 (#10)."""

import json
import os
from datetime import UTC, datetime
from pathlib import Path

from dotenv import load_dotenv
from langchain_core.tracers.base import BaseTracer

load_dotenv()

LANGSMITH_PROJECT = "reroute-dev"
RUNS_DIR = Path("runs")

# 모델: .env에서 받음. 작은/큰 모델을 따로 안 주면 OPENAI_MODEL 하나를 둘 다에 씀
MODEL_SMALL = os.getenv("OPENAI_MODEL_SMALL") or os.getenv("OPENAI_MODEL")
MODEL_LARGE = os.getenv("OPENAI_MODEL_LARGE") or os.getenv("OPENAI_MODEL")

# 이벤트 하나당 상한. 가정값: 실제 S1이 8회(할 일 목록 포함)라 여유를 둠. S1~S5 실측 후 조정
MAX_LLM_CALLS_PER_EVENT = 12
MAX_INPUT_TOKENS_PER_EVENT = 60_000


def pick_model(ambiguous: bool) -> str | None:
    """쉬운 판단은 작은 모델, 애매하면 큰 모델.

    애매함 기준(가정, #3 타입 확정 후 호출하는 쪽에서 판정):
    계산에 필요한 값이 비어 있거나, 같은 항목에 이전 제안·경고가 있어 정정 여부를 따져야 하는 경우.
    """
    return MODEL_LARGE if ambiguous else MODEL_SMALL


def langsmith_enabled() -> bool:
    return os.getenv("LANGSMITH_TRACING", "").lower() == "true" and bool(os.getenv("LANGSMITH_API_KEY"))


class LocalTraceWriter(BaseTracer):
    """LangSmith 키가 없을 때 runs/trace-YYYYMMDD.jsonl에 실행 기록을 남긴다."""

    def __init__(self, runs_dir: Path = RUNS_DIR):
        super().__init__()
        self.path = runs_dir / f"trace-{datetime.now(UTC):%Y%m%d}.jsonl"

    def _persist_run(self, run) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(run.model_dump(), ensure_ascii=False, default=str) + "\n")


def trace_tags() -> list[str]:
    """누가 돌린 실행인지 트레이스에서 구분(.env의 REROUTE_MEMBER). 키를 팀이 공유하기 때문."""
    member = os.getenv("REROUTE_MEMBER")
    return [f"member:{member}"] if member else []


def trace_callbacks() -> list:
    """LangSmith가 켜져 있으면 자동 추적되므로 추가 콜백 없음, 아니면 로컬 기록."""
    if langsmith_enabled():
        os.environ.setdefault("LANGSMITH_PROJECT", LANGSMITH_PROJECT)
        return []
    return [LocalTraceWriter()]
