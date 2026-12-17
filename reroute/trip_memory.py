"""#162. 사용자 토큰으로만 Supabase Auth와 PostgREST를 호출한다."""

import os
from collections import OrderedDict
from contextlib import contextmanager
from copy import deepcopy
from typing import Annotated, Literal
from uuid import UUID

import httpx
from fastapi import HTTPException, Request
from langsmith import tracing_context
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, ValidationError

from reroute import travel_preferences as prefs
from reroute.agent import tools_read
from reroute.pipeline import slack_watch
from reroute.tools import policy
from reroute.tools.timeutil import parse_aware
from reroute.types import Item, Proposal, TripState

# 여행 도중에만 쓰는 원문·카드·대화. API의 agent_lock 안에서만 다룬다.
_active: OrderedDict[tuple[str, UUID, UUID], dict] = OrderedDict()
MAX_ACTIVE = 64
_ERROR = "여행 기억을 읽거나 저장하지 못했어요. 연결을 확인한 뒤 다시 열어 주세요."
_STALE = "다른 화면에서 변경됐어요. 여행을 다시 열어 주세요."
ProposalKey = Annotated[str, Field(pattern=r"^PRP-[a-f0-9]{32}$")]
_FORMER_TRIP_ONLY = frozenset({"checked_bag", "heavy_luggage", "preferred_transport"})


class Rejection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    proposal_id: ProposalKey
    reason: policy.Reason
    chosen: str | None
    at: AwareDatetime


class Delay(BaseModel, extra="forbid"):
    reported_at: AwareDatetime
    minutes: int
    arrival: AwareDatetime


class VendorHistory(BaseModel, extra="forbid"):
    proposal_id: str
    status: str
    pickup_at: AwareDatetime
    revision: int


class Change(BaseModel, extra="forbid"):
    undo: bool = Field(default=False, exclude_if=lambda v: not v)
    item_id: str
    before: AwareDatetime | None
    after: AwareDatetime | None


class RequestRecord(BaseModel, extra="forbid"):
    item_id: str
    at: AwareDatetime


# 원문, 채널 증거, 모델 출력, 카드 및 임의 확장 필드는 저장하지 않는다.
_ITEM_FIELDS = {
    "id", "type", "revision", "status", "name", "location", "at", "flight", "arrive", "depart",
    "added_by", "opens", "pickup_at", "closes", "checkin_at", "checkin_until", "duration_min", "vendor_status",
    "demo_request_id", "vendor_proposal_id", "vendor_requested_at", "reply_deadline", "home_card",
}


class Itinerary(BaseModel, extra="forbid"):
    version: Literal[1] = 1
    trip_id: str
    items: list[Item]
    plan: list[str]
    proposals: list[Proposal]
    pending_sources: list[str]
    changes: list[Change]
    requests: list[RequestRecord]
    history: dict[str, list[VendorHistory]] = {}
    delay: Delay | None = None
    onboarded: bool
    seq: int = Field(ge=0)
    scenario_time: AwareDatetime
    started_at: AwareDatetime

    @classmethod
    def capture(cls, s: dict):
        state = s["state"]
        changes = getattr(state, "schedule_log", [])
        requests = getattr(state, "vendor_requests", [])
        closed = [p.model_copy(deep=True) for p in state.proposals if p.status not in ("pending_approval", "rejected")]
        if not (s["scenario_id"] == "custom" or changes or requests or s["onboarded"] or closed):
            return None  # 설정·거절만 바뀐 예제는 기존 선호 기반 재추천을 유지
        sources = {p.source_event_id for p in state.proposals if p.status == "pending_approval" and p.source_event_id}
        return cls(
            trip_id=state.trip_id,
            items=[i.model_dump(include=_ITEM_FIELDS, exclude={"name", "location"}
                                if s["scenario_id"] == "custom" and not i.id.startswith("USR-") else set())
                   for i in state.items],
            plan=state.plan, proposals=closed, pending_sources=sorted(sources | s.get("unavailable", set())),
            changes=changes, requests=[{"item_id": r["item_id"], "at": r["at"]} for r in requests],
            history={i.id: i.vendor_history for i in state.items if getattr(i, "vendor_history", None)},
            delay=s.get("active_delay"),
            onboarded=s["onboarded"], seq=s["seq"], scenario_time=s["scenario_time"], started_at=s["started_at"],
        )

    def apply(self, state: TripState, custom: bool):
        template = {i.id: i for i in state.items}
        ids = {i.id for i in self.items}
        if len(ids) != len(self.items) or (not custom and self.trip_id != state.trip_id):
            raise HTTPException(503, _ERROR)
        if not set(self.plan).issubset(ids) or (not custom and not template.keys() <= ids):
            raise HTTPException(503, _ERROR)
        items = []
        for item in self.items:
            original = template.get(item.id)
            if (original and original.type != item.type) or set(item.model_extra or {}) - _ITEM_FIELDS:
                raise HTTPException(503, _ERROR)
            if not original and item.type not in ("appointment", "ticket"):
                raise HTTPException(503, _ERROR)
            for field, value in (item.model_extra or {}).items():
                if value is None:
                    continue
                if field == "duration_min":
                    if type(value) is not int or value < 0:
                        raise HTTPException(503, _ERROR)
                elif not isinstance(value, str):
                    raise HTTPException(503, _ERROR)
                elif field in {"at", "arrive", "depart", "pickup_at", "checkin_at", "checkin_until",
                               "vendor_requested_at", "reply_deadline"}:
                    try:
                        parse_aware(value)
                    except ValueError:
                        raise HTTPException(503, _ERROR) from None
            restored = original.model_copy(update=item.model_dump()) if original else item.model_copy()
            if not original and not getattr(restored, "name", None):
                restored.name = "예약 일정"
            items.append(restored)
            if item.id in self.history:
                items[-1].vendor_history = [v.model_dump(mode="json") for v in self.history[item.id]]
        state.trip_id, state.items, state.plan = self.trip_id, items, self.plan.copy()
        if custom:
            state.legs = [leg for leg in state.legs if leg.get("from") in ids and leg.get("to") in ids]
        if custom and not any(i.type == "flight" for i in items):
            state.alternatives = []
        if any(p.status in ("pending_approval", "rejected") for p in self.proposals):
            raise HTTPException(503, _ERROR)
        state.proposals = [p.model_copy(deep=True) for p in self.proposals]
        state.schedule_log = [c.model_dump(mode="json") for c in self.changes]
        state.vendor_requests = [dict(r.model_dump(mode="json"), text="업체 변경 요청 (원문 미저장)", simulated=True)
                                 for r in self.requests]


class Memory(BaseModel):
    model_config = ConfigDict(extra="forbid")
    itinerary: Itinerary | None = Field(default=None, exclude_if=lambda v: v is None)
    options: dict = {}
    rejections: list[Rejection] = []
    cleared: list[ProposalKey] = []
    overrides: list[str] | None = None
    overrides_version: Literal[1, 2] = 1

    def explicit_keys(self):
        if self.overrides is None:
            # 최초 형식에는 지정 목록이 없어 저장된 설정을 해당 여행에서만 보존한다.
            return set(self.options).intersection(prefs.SHARED)
        keys = set(self.overrides).intersection(prefs.SHARED)
        if self.overrides_version == 1 and keys.isdisjoint(_FORMER_TRIP_ONLY):
            # 4개만 추적하던 형식에서는 빈 목록이어도 짐·교통수단이 따로 저장돼 있다.
            # 7개를 추적한 초기 버전에서 세 항목 중 하나가 이미 표시됐다면 그 목록을 따른다.
            keys.update(_FORMER_TRIP_ONLY.intersection(self.options))
        return keys

    @classmethod
    def from_session(cls, session):
        memory = cls.capture(session["state"])
        memory.overrides = sorted(session["overrides"])
        memory.overrides_version = 2
        memory.itinerary = Itinerary.capture(session)
        return memory

    @classmethod
    def capture(cls, state: TripState) -> "Memory":
        return cls(
            options={k: state.traveler[k] for k in (*policy.OPTION_NAMES, "decide_style", "buffer_min", "can_drive")
                     if k in state.traveler},
            rejections=[{k: row[k] for k in Rejection.model_fields} for row in state.preferences_log],
            cleared=getattr(state, "cleared_preference_ids", []),
        )

    def restore(self, state: TripState) -> None:
        # 구버전 행과 초기화한 여행에는 직접 추가한 일정이 없다.
        if not self.itinerary and isinstance(self.options.get("must_keep"), list):
            self.options["must_keep"] = [i for i in self.options["must_keep"]
                                         if not isinstance(i, str) or not i.startswith("USR-")]
        # 저장소에서 읽은 값도 사용자 입력과 똑같이 검사한다. 횟수는 행 순서로 다시 센다.
        for name, value in self.options.items():
            if policy._check_option(state, name, value):
                raise HTTPException(503, _ERROR)
        state.traveler.update(self.options)
        if self.cleared:
            state.cleared_preference_ids = self.cleared.copy()
        seen = set(self.cleared)
        counts: dict[str, int] = {}
        valid = {a["id"] for a in state.alternatives}
        for row in self.rejections:
            if row.proposal_id in seen:
                continue
            if row.chosen is not None and row.chosen not in valid:
                raise HTTPException(503, _ERROR)
            seen.add(row.proposal_id)
            counts[row.reason] = counts.get(row.reason, 0) + 1
            state.preferences_log.append({**row.model_dump(), "at": row.at.isoformat(), "count": counts[row.reason]})


class TripRow(BaseModel):
    id: UUID
    user_id: UUID
    scenario_id: str
    revision: int
    memory: Memory


class Store:
    def __init__(self, url: str, key: str, authorization: str):
        self.url = url
        self.headers = {"apikey": key, "Authorization": authorization}
        data = self._request("GET", "/auth/v1/user")
        try:
            self.owner = UUID(data["id"])
        except (KeyError, ValueError, TypeError, AttributeError):
            raise HTTPException(401, "사용자를 확인할 수 없어요.") from None

    def _request(self, method, path, *, prefer="return=representation", **kwargs):
        try:
            res = httpx.request(method, self.url + path, headers={**self.headers, "Prefer": prefer},
                                timeout=8, follow_redirects=False, **kwargs)
            if res.status_code in (401, 403):
                raise HTTPException(401, "인증이 만료됐어요. 다시 연결해 주세요.")
            if res.status_code in (409, 412):
                raise HTTPException(412, _STALE)
            if not res.is_success:
                raise HTTPException(503, _ERROR)
            return res.json()
        except (httpx.HTTPError, ValueError):
            raise HTTPException(503, _ERROR) from None

    def _row(self, method, trip_id=None, revision=None, **kwargs) -> TripRow:
        params = {}
        if trip_id is not None:
            params = {"id": f"eq.{trip_id}", "user_id": f"eq.{self.owner}"}
        if revision is not None:
            params["revision"] = f"eq.{revision}"
        rows = self._request(method, "/rest/v1/trip_memory", params=params, **kwargs)
        if rows == [] and method == "GET":
            raise HTTPException(404, "이 여행을 찾을 수 없어요.")
        if rows == [] and method == "PATCH":
            raise HTTPException(412, "다른 화면에서 기억이 바뀌었어요. 여행을 다시 열어 주세요.")
        return self._validate_row(rows, trip_id)

    def _validate_row(self, rows, trip_id=None) -> TripRow:
        try:
            row = TripRow.model_validate(rows[0])
        except (ValidationError, TypeError, IndexError, KeyError):
            raise HTTPException(503, _ERROR) from None
        if row.user_id != self.owner or (trip_id and row.id != trip_id):
            raise HTTPException(404, "이 여행을 찾을 수 없어요.")
        return row

    def load(self, trip_id: UUID) -> TripRow:
        return self._row("GET", trip_id)

    def create(self, scenario_id: str, memory: Memory) -> TripRow:
        return self._row("POST", json={"scenario_id": scenario_id, "memory": memory.model_dump(mode="json")})

    def save(self, row: TripRow, memory: Memory) -> TripRow:
        return self._row("PATCH", row.id, row.revision,
                         json={"revision": row.revision + 1, "memory": memory.model_dump(mode="json")})

    def preferences(self):
        rows = self._request("GET", "/rest/v1/travel_preferences", params={"user_id": f"eq.{self.owner}"})
        if not rows:
            return {}, -1
        if rows[0]["user_id"] != str(self.owner):
            raise HTTPException(503, _ERROR)
        prefs.check_preferences(rows[0]["options"])
        return rows[0]["options"], rows[0]["revision"]

    def save_onboarding(self, row, memory, changes):
        revision, shared = changes
        rows = self._request("POST", "/rest/v1/rpc/save_travel_onboarding",
                             json={"p_trip": str(row.id), "p_revision": row.revision,
                                   "p_memory": memory.model_dump(mode="json"),
                                   "p_shared_revision": revision, "p_shared": shared})
        return self._validate_row(rows, row.id)

    def onboarded(self) -> bool:
        rows = self._request("GET", "/rest/v1/user_onboarding",
                             params={"user_id": f"eq.{self.owner}", "select": "user_id,onboarding_done"})
        if rows == []:
            return False
        if rows != [{"user_id": str(self.owner), "onboarding_done": True}]:
            raise HTTPException(503, _ERROR)
        return True

    def finish_onboarding(self):
        # 다른 탭에서 이미 완료했다면 최초 완료 시각을 유지한다.
        self._request("POST", "/rest/v1/user_onboarding", json={"onboarding_done": True},
                      prefer="resolution=ignore-duplicates,return=representation")

    def booking_choices(self, trip_id: UUID) -> dict[tuple[str, str], bool]:
        rows = self._request("GET", "/rest/v1/booking_review",
                             params={"user_id": f"eq.{self.owner}", "trip_id": f"eq.{trip_id}",
                                     "select": "user_id,trip_id,source,source_record_id,picked"})
        choices = {}
        try:
            for r in rows:
                if r["user_id"] != str(self.owner) or r["trip_id"] != str(trip_id) or type(r["picked"]) is not bool:
                    raise ValueError
                choices[r["source"], r["source_record_id"]] = r["picked"]
        except (KeyError, TypeError, ValueError):
            raise HTTPException(503, _ERROR) from None
        return choices

    def create_reviewed(self, memory: Memory, previous: str | None, reviews: list[dict]) -> TripRow:
        rows = self._request("POST", "/rest/v1/rpc/create_reviewed_trip",
                             json={"p_previous": previous, "p_memory": memory.model_dump(mode="json"),
                                   "p_reviews": reviews})
        return self._validate_row(rows)


def connect(request: Request) -> Store | None:
    url = os.getenv("SUPABASE_URL", "").rstrip("/")
    key = os.getenv("SUPABASE_PUBLISHABLE_KEY", "")
    auth = request.headers.get("Authorization", "")
    if not url and not key and not auth and "x-trip-id" not in request.headers:
        return None  # 키 없는 기존 로컬 시연
    if not url.startswith("https://") or not key.startswith("sb_publishable_"):
        raise HTTPException(503, "개인화 저장소 설정을 확인해 주세요.")
    if not auth.startswith("Bearer ") or not auth[7:].strip() or not auth.isascii():
        raise HTTPException(401, "로그인이 필요해요.")
    return Store(url, key, auth)


def stop_watches():
    for session in _active.values():
        slack_watch.release(session)


def _remember(store: Store, row: TripRow, session: dict) -> None:
    session["revision"] = row.revision
    key = (store.url, store.owner, row.id)
    previous = _active.get(key)
    if previous and previous.get("slack_watch") is not session.get("slack_watch"):
        slack_watch.release(previous)
    _active[key] = session
    if watch := session.get("slack_watch"):
        watch.update(session["state"])
    _active.move_to_end(key)
    if len(_active) > MAX_ACTIVE:
        _, evicted = _active.popitem(last=False)
        slack_watch.release(evicted)


def release_custom_watch(store: Store, trip_id: UUID) -> None:
    """인증된 소유자의 예약 여행에서 시연으로 돌아갈 때만 이전 감지를 종료한다."""
    session = _active.get((store.url, store.owner, trip_id))
    if session and session.get("scenario_id") == "custom":
        slack_watch.release(session)
        session.pop("slack_watch", None)
        session.pop("slack_pending", None)


def start_custom(store: Store, session: dict, previous: str | None, reviews: list[dict]) -> None:
    """새 예약 여행은 예제와 별도 ID를 쓴다. 선택한 메일 원문는 메모리에만 둔다."""
    shared, revision = store.preferences()
    session.update(shared=shared, shared_revision=revision, overrides=set())
    prefs.apply_preferences(session["state"], prefs.defaults("custom"), shared, set())
    row = store.create_reviewed(Memory.from_session(session), previous, reviews)
    session.update(instance_id=str(row.id), records={})
    _remember(store, row, session)


def requested_trip(request: Request) -> UUID:
    try:
        return UUID(request.headers.get("X-Trip-Id", ""))
    except ValueError:
        raise HTTPException(400, "여행 ID가 필요해요.") from None


@contextmanager
def journey(store: Store, request: Request, reset_id: str | None = None, initialize=None):
    """시나리오가 같아도 개별 여행은 다르다. 저장 성공 뒤에만 메모리 사본을 교체한다."""
    raw = request.headers.get("X-Trip-Id")
    if raw is None and reset_id is not None:
        row = None
        current = None
    else:
        trip_id = requested_trip(request)
        row = store.load(trip_id)
        if reset_id is not None and reset_id != row.scenario_id:
            raise HTTPException(400, "다른 시나리오는 새 여행으로 시작해 주세요.")
        current = _active.get((store.url, store.owner, row.id))
        if current and current["revision"] != row.revision:
            current = None

    session = deepcopy(current) if current and reset_id is None else {"records": {}}
    # Gmail과 같은 잠금 안에서만 원문을 교체하고, 예외 경로에서도 반드시 되돌린다.
    previous = tools_read._RECORDS
    tools_read._RECORDS = session["records"]
    try:
        with tracing_context(enabled=False):
            if "state" not in session:
                if row and row.scenario_id == "custom" and (not row.memory.itinerary or reset_id):
                    raise HTTPException(410, "예약으로 만든 여행이 만료됐어요. 예약을 다시 선택해 주세요.")
                if initialize is None or (reset_id is None and request.method != "GET"):
                    raise HTTPException(412, "여행을 다시 열고 최신 제안을 확인해 주세요.")
                shared, revision = store.preferences()
                memory = row.memory.model_copy(deep=True) if row else Memory()
                if reset_id:
                    memory.itinerary = None
                if row:
                    session["instance_id"] = str(row.id)
                session.update(shared=shared, shared_revision=revision, overrides=memory.explicit_keys())
                initialize(session, row.scenario_id if row else reset_id, memory)
                session["onboarded"] = store.onboarded()
                if not row:
                    row = store.create(reset_id, Memory.from_session(session))
                session["instance_id"] = str(row.id)
            elif not session["onboarded"] and request.method == "GET":
                session["onboarded"] = store.onboarded()
            if current and reset_id is None and initialize is not None:
                shared, revision = store.preferences()
                if session["shared_revision"] != revision:
                    session.update(shared=shared, shared_revision=revision, refresh_preferences=True)
            was_done = session["onboarded"]
            before = row.memory if reset_id else Memory.from_session(session)
            yield session
            after = Memory.from_session(session)
            if changes := session.pop("onboarding_changes", None):
                row = store.save_onboarding(row, after, changes)
            else:
                if request.method != "GET" and after != before:
                    row = store.save(row, after)
                if not was_done and session["onboarded"]:
                    store.finish_onboarding()
            _remember(store, row, session)
    finally:
        tools_read._RECORDS = previous
