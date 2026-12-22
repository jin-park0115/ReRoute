"""공통 타입과 실행 기록 형식 (#3). 형식을 바꾸려면 PR 설명에 적고 전원 승인."""

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr

# 에이전트(AI) 응답 형식에 들어가는 결정 종류. 바꾸면 모델 입력이 달라져 녹화(cached)가 모두 깨진다
AgentDecisionKind = Literal[
    "intervene", "hold", "silent_duplicate", "silent_no_impact",
    "resume_silent", "resume_resolved", "correct", "apply_approved", "record_rejection",
    # 채널용(선택, #28)
    "extract_fact", "ignore_private", "ignore_sensitive", "clue_only_unverified", "not_followed",
]
# 기록에 남는 결정 종류 전체. 코드 규칙만 내는 종류는 여기에만 더한다
DecisionKind = Literal[
    AgentDecisionKind,
    # 동행 채널 대화의 일정 변화 감지(#119, AI 없음): 확정은 #33 확인 카드로, 제안은 알림만. 단서는 clue_only_unverified
    "change_confirmed", "change_proposed",
]
Mode = Literal["replay", "live", "cached"]
ItemStatus = Literal["booked", "at_risk", "rescheduled", "cancelled", "unresolved"]
ProposalStatus = Literal["pending_approval", "approved", "rejected", "expired", "withdrawn"]


class _Open(BaseModel):
    """입력 데이터용: 아직 정하지 않은 필드도 버리지 않고 보존."""
    model_config = ConfigDict(extra="allow")


class Event(_Open):
    event_id: str
    source: Literal["kac", "email", "sms", "user", "vendor_reply", "slack", "weather"]
    source_record_id: str
    sender_verified: bool = False
    trip_id: str
    type: str
    flight: str | None = None
    before: datetime | None = None
    after: datetime | None = None
    tz: str = "Asia/Seoul"
    occurred_at: datetime
    # 기존 알림에 빈 출발 공항을 추가하면 녹화된 모델 입력이 달라진다.
    departure_airport: str | None = Field(default=None, exclude_if=lambda v: v is None)


class Item(_Open):
    id: str
    type: str
    status: ItemStatus = "booked"
    revision: int = 1

    @property
    def display_name(self) -> str:
        if self.type == "flight" and getattr(self, "flight", None):
            return self.flight
        return getattr(self, "name", None) or self.id


class Citation(BaseModel):
    source_record_id: str
    quote: str  # 원문 그대로의 짧은 문구


DraftKind = Literal["schedule_diff", "vendor_request", "late_notice", "hotel_notice", "flight_change_request",
                    "appointment_change"]


class Draft(BaseModel):
    """사용자가 바로 쓸 결과물 초안 (#7). 인용은 #19에서 원문과 대조한다."""
    kind: DraftKind  # 변경 일정표 / 업체 요청 / 지각 안내 / (마감 위험 시) 숙소 안내
    text: str
    citations: list[Citation] = []  # 이 초안의 근거. 초안마다 1개 이상
    item_id: str | None = Field(default=None, exclude_if=lambda v: v is None)
    needs_vendor_confirmation: bool = False  # True면 업체 회신 전이라 확정 표현 금지


class Proposal(BaseModel):
    proposal_id: str
    alternative_id: str
    status: ProposalStatus = "pending_approval"
    # 이전에 저장한 제안은 두 필드가 없다. 빈 목록은 업체 요청이 없는 새 제안이다.
    source_event_id: str | None = Field(default=None, exclude_if=lambda v: v is None)
    rental_item_ids: list[str] | None = Field(default=None, exclude_if=lambda v: v is None)


class TripState(_Open):
    trip_id: str
    tz: str
    traveler: dict[str, Any]
    items: list[Item]
    plan: list[str] = []
    legs: list[dict[str, Any]] = []
    alternatives: list[dict[str, Any]] = []
    proposals: list[Proposal] = []
    notified: list[dict[str, Any]] = []
    preferences_log: list[dict[str, Any]] = []
    ignored_log: list[dict[str, Any]] = []
    # 동행 채널에서 감지한 일정 변화(#119). 비공개 속성이라 model_dump에 안 나온다:
    # AI가 보는 get_trip_state와 녹화 입력에 대화 내용이 섞이지 않게. #33 확인 카드는 channel_filter.changes(state)로 읽는다
    _channel_changes: list[dict[str, Any]] = PrivateAttr(default_factory=list)


class Impact(BaseModel):
    at_risk: list[str]
    calc_steps: list[str]  # 사람이 읽는 계산식
    new_times: dict[str, datetime] = {}
    transfer_time_unknown: bool = Field(default=False, exclude_if=lambda value: not value)
    unconfirmed: list[str] = Field(default_factory=list, exclude_if=lambda value: not value)


# B 트랙 새 옵션(#105). trip_state에 넣지 않고 읽을 때 기본값을 쓴다: state가 바뀌면 녹화 응답이 CacheMiss가 된다
# 사용: state.traveler.get(key, TRAVELER_DEFAULTS[key])
TRAVELER_DEFAULTS: dict[str, Any] = {"preferred_transport": "any", "notify_by": "app", "allow_flight_change": True}


class Alternative(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    id: str
    cost: int | None  # None이면 요금 미확인. 이런 후보는 통과하지 않는다
    transfers: int
    arrive: datetime  # 숙소 도착 예상. 항공편은 공항에서 택시 직행 기준.
    passed: bool = Field(alias="pass")
    reason: str
    # 기존 지상 기록을 유지한다. 아래 항공편 필드만 None이면 생략하고 계산된 빈 목록은 보존한다.
    kind: Literal["ground", "flight"] = Field(default="ground", exclude_if=lambda v: v == "ground")
    flight: str | None = Field(default=None, exclude_if=lambda v: v is None)
    depart: datetime | None = Field(default=None, exclude_if=lambda v: v is None)
    airport_arrive: datetime | None = Field(default=None, exclude_if=lambda v: v is None)
    kept: list[str] | None = Field(default=None, exclude_if=lambda v: v is None)
    at_risk: list[str] | None = Field(default=None, exclude_if=lambda v: v is None)
    unconfirmed: list[str] | None = Field(default=None, exclude_if=lambda v: v is None)


class ScheduleChange(BaseModel):
    """동행 채널 대화에서 코드 규칙으로 읽은 일정 변화(#119). 감지만 하고, 반영은 #33 확인 카드를 거친다."""
    change: Literal["new", "changed", "cancelled", "none"]
    status: Literal["confirmed", "proposed", "clue"]
    item_id: str | None = None  # 기존 일정 항목. 새 일정이면 None
    item: str  # 사람이 읽는 이름 (예: 친구와 저녁 약속, 공항 카페)
    before: datetime | None = None
    after: datetime | None = None  # 규칙으로 못 읽으면 None (그때 status는 clue)
    who: str | None = None
    why: str | None = None  # 바뀐 사유. 정해 둔 말로만 남긴다(아파서·병원에 가야 해서). 어디가 어떻게 아픈지는 남기지 않는다
    quote: str


class WeatherAdvice(BaseModel):
    """원래 일정과 대안의 시간대별 강수 확률. 일정 변경은 별도 확인이 필요하다."""
    item_id: str
    name: str
    area: str
    start: datetime
    end: datetime
    peak_pct: int
    suggested_start: datetime | None = None
    suggested_pct: int | None = None
    source_record_id: str
    issued_at: datetime
    comparisons: list[str]


class Decision(BaseModel):
    decision: DecisionKind
    reason: str
    at_risk: list[str] = []
    proposal: Proposal | None = None
    drafts: list[Draft] = []
    citations: list[Citation] = []
    tool_calls: list[str] = []
    llm_calls: int = 0
    # 시연 화면(#32)이 다시 계산하지 않고 보여 주도록 코드가 낸 계산·대안을 그대로 싣는다. jsonl에는 안 들어감
    impact: Impact | None = None
    alternatives: list[Alternative] = []
    weather: list[WeatherAdvice] = Field(default_factory=list, exclude_if=lambda v: not v)
    # 동행 채널 일정 변화(#119). 값이 없으면 출력에서 빼서 기존 기록 형식이 그대로다
    schedule_change: ScheduleChange | None = Field(default=None, exclude_if=lambda v: v is None)


class RunLogLine(BaseModel):
    """runs/<scenario>-<time>.jsonl 한 줄."""
    scenario_id: str
    event_id: str
    mode: Mode
    decision: DecisionKind
    reason: str
    at_risk: list[str]
    proposal_status: ProposalStatus | None
    tool_calls: list[str]
    llm_calls: int
    citations: list[Citation]
    ts: datetime
