"""공통 타입과 실행 기록 형식 (#3). 형식을 바꾸려면 PR 설명에 적고 전원 승인."""

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_serializer

DecisionKind = Literal[
    "intervene", "hold", "silent_duplicate", "silent_no_impact",
    "resume_silent", "resume_resolved", "correct", "apply_approved", "record_rejection",
    # 채널용(선택, #28)
    "extract_fact", "ignore_private", "ignore_sensitive", "clue_only_unverified", "not_followed",
]
Mode = Literal["replay", "live", "cached"]
ItemStatus = Literal["booked", "at_risk", "rescheduled", "cancelled", "unresolved"]
ProposalStatus = Literal["pending_approval", "approved", "rejected", "expired", "withdrawn"]


class _Open(BaseModel):
    """입력 데이터용: 아직 정하지 않은 필드도 버리지 않고 보존."""
    model_config = ConfigDict(extra="allow")


class Event(_Open):
    event_id: str
    source: Literal["email", "sms", "user", "vendor_reply", "slack"]
    source_record_id: str
    sender_verified: bool = False
    trip_id: str
    type: str
    flight: str | None = None
    before: datetime | None = None
    after: datetime | None = None
    tz: str = "Asia/Seoul"
    occurred_at: datetime


class Item(_Open):
    id: str
    type: str
    status: ItemStatus = "booked"
    revision: int = 1


class Citation(BaseModel):
    source_record_id: str
    quote: str  # 원문 그대로의 짧은 문구


DraftKind = Literal["schedule_diff", "vendor_request", "late_notice", "hotel_notice", "flight_change_request"]


class Draft(BaseModel):
    """사용자가 바로 쓸 결과물 초안 (#7). 인용은 #19에서 원문과 대조한다."""
    kind: DraftKind  # 변경 일정표 / 업체 요청 / 지각 안내 / (마감 위험 시) 숙소 안내
    text: str
    citations: list[Citation] = []  # 이 초안의 근거. 초안마다 1개 이상
    needs_vendor_confirmation: bool = False  # True면 업체 회신 전이라 확정 표현 금지


class Proposal(BaseModel):
    proposal_id: str
    alternative_id: str
    status: ProposalStatus = "pending_approval"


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


class Impact(BaseModel):
    at_risk: list[str]
    calc_steps: list[str]  # 사람이 읽는 계산식
    new_times: dict[str, datetime] = {}


# B 트랙 새 옵션(#105). trip_state에 넣지 않고 읽을 때 기본값을 쓴다: state가 바뀌면 녹화 응답이 CacheMiss가 된다
# 사용: state.traveler.get(key, TRAVELER_DEFAULTS[key])
TRAVELER_DEFAULTS: dict[str, Any] = {"preferred_transport": "any", "notify_by": "app", "allow_flight_change": True}


class Alternative(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    id: str
    cost: int
    transfers: int
    arrive: datetime
    passed: bool = Field(alias="pass")
    reason: str
    kind: Literal["ground", "flight"] = "ground"  # flight: A 트랙 대체 항공편(#105)

    # 항공편의 arrive는 공항 도착, hotel_arrival은 택시로 바로 이동했을 때의 숙소 도착이다.
    flight: str | None = None
    depart: datetime | None = None
    hotel_arrival: datetime | None = None
    kept: list[str] | None = None
    at_risk: list[str] | None = None
    unconfirmed: list[str] | None = None

    @model_serializer(mode="wrap")
    def _hide_default_kind(self, handler):
        # 기본값(ground)은 출력에서 뺀다: 도구 결과가 바뀌면 녹화 응답(cached)이 모두 CacheMiss가 된다
        data = handler(self)
        if data.get("kind") == "ground":
            del data["kind"]
        # 미지정 필드는 생략하되, 계산 결과가 빈 목록인 경우는 보존한다.
        return {key: value for key, value in data.items() if value is not None}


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
