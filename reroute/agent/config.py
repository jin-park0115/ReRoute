"""모델 선택·호출 상한·트레이스 설정 (#10)."""

import json
import os
import warnings
from contextlib import nullcontext
from datetime import UTC, datetime
from pathlib import Path

from dotenv import load_dotenv
from langchain_core.tracers.base import BaseTracer
from langsmith import tracing_context
from langsmith.address import AgentAddress, EnvAddressError, resolve_destination
from langsmith.run_helpers import get_tracing_context
from langsmith.utils import get_tracer_project

from reroute.config import ModeError, models
from reroute.tools.calc import pickup_done
from reroute.tools.timeutil import as_utc, local_time, parse_aware

load_dotenv()

LANGSMITH_PROJECT = "reroute-dev"
RUNS_DIR = Path("runs")

# 모델: .env에서 받음(LLM_MODEL 또는 예전 OPENAI_MODEL). 작은/큰 모델을 따로 안 주면 하나를 둘 다에 씀.
# 이름이 claude-… 이면 Claude, 나머지는 OpenAI(reroute.config.key_env). 두 칸에 서로 다른 회사 모델도 된다
MODEL_SMALL, MODEL_LARGE = models()
# sample-data/cache 예제를 녹화한 모델. .env 없이 cached로 재생할 때 쓴다(다시 녹화하면 같이 바꾼다)
RECORDED_MODEL = "gpt-6-luna"

# 이벤트 하나당 상한. 가정값: 실제 S1이 8회(할 일 목록 포함)라 여유를 둠. S1~S5 실측 후 조정
MAX_LLM_CALLS_PER_EVENT = 12
MAX_INPUT_TOKENS_PER_EVENT = 60_000


# 애매함 기준 숫자. 가정값: 팀 합의 전 임시. 실측 후 조정
AMBIGUOUS_MARGIN_MIN = 15  # 가정값: 마감 전 여유가 0~이 분이면(간신히 맞춤) 애매함. 이미 늦은 건 계산이 확정. 실측 후 조정
AMBIGUOUS_MIN_ALTERNATIVES = 3  # 가정값: 통과 대안이 이 개수 이상이면 애매함. 2개는 보통이고 #14 추천 순위가 정함. 실측 후 조정


def _deadline_gaps(state, impact) -> dict[str, int]:
    """항목별 (마감 - 예상 시각) 분. 수하물 미상이면 new_times 키가 갈라져 비어 있고, 그건 ①이 잡는다."""
    nt, gaps = impact.new_times, {}
    for item in state.items:
        done = pickup_done(impact, item.id)
        if item.type == "rental" and done is not None and getattr(item, "closes", None) \
                and not getattr(item, "open_24h", False):
            day = parse_aware(item.pickup_at).astimezone(done.tzinfo).date()
            deadline = local_time(day, item.closes, state.tz)
            gaps[item.id] = int((as_utc(deadline) - as_utc(done)).total_seconds() // 60)
        elif item.type == "appointment" and "airport_exit" in nt:
            gaps[item.id] = int((as_utc(parse_aware(item.at)) - as_utc(nt["airport_exit"])).total_seconds() // 60)
        elif item.type == "hotel" and "taxi_hotel_arrival" in nt and getattr(item, "checkin_until", None):
            gaps[item.id] = int((as_utc(parse_aware(item.checkin_until)) - as_utc(nt["taxi_hotel_arrival"])).total_seconds() // 60)
    return gaps


def ambiguity(state, impact, alternatives) -> list[str]:
    """애매한 이유 목록(비면 쉬움). LLM이 아니라 코드가 판정: 같은 입력이면 같은 결과."""
    reasons = []
    if state.traveler.get("checked_bag") is None:
        reasons.append("missing_value:traveler.checked_bag")
    for item_id, gap in _deadline_gaps(state, impact).items():
        if 0 <= gap <= AMBIGUOUS_MARGIN_MIN:
            reasons.append(f"near_deadline:{item_id}:{gap}min")
    passed = [a.id for a in alternatives if a.passed]
    if len(passed) >= AMBIGUOUS_MIN_ALTERNATIVES:
        reasons.append(f"many_alternatives:{len(passed)}")
    return reasons


def pick_model(ambiguous: bool) -> str | None:
    """쉬운 판단은 작은 모델, 애매하면 큰 모델.

    애매함 판정은 ambiguity()가 한다(호출하는 쪽에서 결과를 넘김).
    """
    return MODEL_LARGE if ambiguous else MODEL_SMALL


def langsmith_enabled() -> bool:
    return os.getenv("LANGSMITH_TRACING", "").lower() == "true" and bool(os.getenv("LANGSMITH_API_KEY"))


class LocalTraceWriter(BaseTracer):
    """LangSmith 키가 없을 때 runs/trace/trace-YYYYMMDD.jsonl에 실행 기록을 남긴다(채점기는 runs/*.jsonl만 읽으므로 하위 폴더)."""

    def __init__(self, runs_dir: Path = RUNS_DIR):
        super().__init__()
        self.path = runs_dir / "trace" / f"trace-{datetime.now(UTC):%Y%m%d}.jsonl"

    def _persist_run(self, run) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(run.model_dump(), ensure_ascii=False, default=str) + "\n")


def trace_tags() -> list[str]:
    """누가 돌린 실행인지 트레이스에서 구분(.env의 REROUTE_MEMBER). 키를 팀이 공유하기 때문."""
    member = os.getenv("REROUTE_MEMBER")
    return [f"member:{member}"] if member else []


def trace_destination() -> tuple[str | None, AgentAddress | None]:
    """SDK가 지정한 에이전트 또는 프로젝트를 쓰고, 둘 다 없을 때만 팀 기본값을 쓴다."""
    try:
        project, address = resolve_destination()
    except EnvAddressError:
        raise ModeError(
            "LangSmith 기록 위치를 확인해 주세요. LANGSMITH_PROJECT 하나 또는 "
            "LANGSMITH_AGENT_ID와 LANGSMITH_AGENT_ENVIRONMENT 한 쌍만 설정하세요."
        ) from None
    if address is None and not get_tracer_project(return_default_value=False):
        project = LANGSMITH_PROJECT
    return project, address


def trace_scope():
    """호출 범위에서만 기록 위치를 정한다. 상위 실행의 추적 금지와 목적지를 우선한다."""
    ctx = get_tracing_context()
    if not langsmith_enabled() or ctx["enabled"] is False or ctx["parent"] or ctx["project_name"] or ctx["address"]:
        return nullcontext()
    try:
        project, address = trace_destination()
    except ModeError as exc:
        warnings.warn(str(exc), stacklevel=2)
        return tracing_context(enabled=False)
    return tracing_context(**(ctx | {"project_name": project, "address": address}))


def trace_callbacks() -> list:
    """개인 여행은 로컬에도 남기지 않는다. LangSmith가 켜져 있으면 SDK가 자동 추적한다."""
    if get_tracing_context().get("enabled") is False or langsmith_enabled():
        return []
    return [LocalTraceWriter()]
