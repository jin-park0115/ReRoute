"""#162. 사용자 토큰으로 여행을 관리한다. 감지 작업에는 여행별 기획 쓰기 권한만 준다."""

import hashlib
import json
import os
import secrets
from collections import OrderedDict
from contextlib import contextmanager
from copy import deepcopy
from datetime import UTC, date, datetime
from typing import Annotated, Literal
from uuid import UUID

import httpx
from fastapi import HTTPException, Request
from langsmith import tracing_context
from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
)

from reroute import personal_gmail
from reroute import travel_preferences as prefs
from reroute import trip_history as history
from reroute.agent import tools_read
from reroute.gates import trip_plan
from reroute.pipeline import slack_recovery, slack_source, slack_watch
from reroute.tools import policy
from reroute.types import TripState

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


class Memory(BaseModel):
    model_config = ConfigDict(extra="forbid")
    options: dict = {}
    rejections: list[Rejection] = []
    cleared: list[ProposalKey] = []
    overrides: list[str] | None = None
    overrides_version: Literal[1, 2] = 1
    onboarded: bool | None = Field(default=None, exclude_if=lambda v: v is None)  # None은 여행별 완료 값이 생기기 전의 여행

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
        memory.onboarded = session.get("onboarded")
        return memory

    @classmethod
    def capture(cls, state: TripState) -> "Memory":
        return cls(
            options={k: state.traveler[k] for k in (*policy.OPTION_NAMES, "decide_style", "buffer_min", "can_drive",
                                                     # 장소 추천 취향(#297)은 여행별 값이라 공통 취향(SHARED) 대신 여기 저장한다
                                                     "place_interests", "pace", "place_budget")
                     if k in state.traveler},
            rejections=[{k: row[k] for k in Rejection.model_fields} for row in state.preferences_log],
            cleared=getattr(state, "cleared_preference_ids", []),
        )

    def restore(self, state: TripState, *, prior_choices=()) -> None:
        # 일정 저장 이전 버전에서 사라진 직접 추가 항목만 제외한다.
        if isinstance(self.options.get("must_keep"), list):
            self.options["must_keep"] = [i for i in self.options["must_keep"]
                                         if not isinstance(i, str) or not i.startswith("USR-")
                                         or any(item.id == i for item in state.items)]
        if isinstance(interests := self.options.get("place_interests"), list):  # 8종류로 나누기 전의 관심사
            self.options["place_interests"] = [i for i in interests if i not in ("sightseeing", "photo")]
        # 저장소에서 읽은 값도 사용자 입력과 똑같이 검사한다. 횟수는 행 순서로 다시 센다.
        for name, value in self.options.items():
            if policy._check_option(state, name, value):
                raise HTTPException(503, _ERROR)
        state.traveler.update(self.options)
        if self.cleared:
            state.cleared_preference_ids = self.cleared.copy()
        seen = set(self.cleared)
        counts: dict[str, int] = {}
        valid = {a["id"] for a in state.alternatives}.union(prior_choices)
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
    itinerary: history.Itinerary | None = None
    chat_log: list[history.Message] = []
    finished_at: AwareDatetime | None = None
    slack_plans: list[trip_plan.SavedPlan] = Field(default_factory=list)
    slack_plan_writer: str | None = Field(default=None, exclude=True, repr=False)
    updated_at: str | None = Field(default=None, exclude=True, repr=False)  # DB가 저장할 때마다 찍는다. 비교용이라 받은 글자 그대로 둔다

    @field_validator("slack_plans", mode="before")
    @classmethod
    def valid_plans(cls, value):
        return trip_plan.validated(value)


def snapshot(session):
    log = history.transcript(session["chat"], session["state"].items)
    turn = session.get("turn")
    if turn and log and log[-1]["id"] == turn.message and not session.get("finish") and not session.get("finished_at"):
        log[-1]["resume"] = turn.model_dump(mode="json", exclude_none=True)
    return {"memory": Memory.from_session(session).model_dump(mode="json"),
            "itinerary": history.Itinerary.capture(session).model_dump(mode="json"),
            "chat_log": log}


class Store:
    def __init__(self, url: str, key: str, authorization: str):
        self.url = url
        self.headers = {"apikey": key, "Authorization": authorization}
        data = self._request("GET", "/auth/v1/user")
        try:
            self.owner = UUID(data["id"])
            # 브라우저의 프로필이나 user_metadata 대신 인증 서버가 확인한 기본 주소만 사용한다.
            self.google_email = data.get("email") if data.get("email_confirmed_at") else None
            # 공급자는 Supabase가 관리하는 필드로만 확인한다. 이용자 입력 프로필은 신뢰하지 않는다.
            if data.get("is_anonymous") is not False or data["app_metadata"]["provider"] != "google":
                raise HTTPException(401, "Google 로그인이 필요해요.")
        except (KeyError, ValueError, TypeError, AttributeError):
            raise HTTPException(401, "사용자를 확인할 수 없어요.") from None

    def _request(self, method, path, *, prefer="return=representation", timeout=8, **kwargs):
        try:
            res = httpx.request(method, self.url + path, headers={**self.headers, "Prefer": prefer},
                                timeout=timeout, follow_redirects=False, **kwargs)
            if res.status_code in (401, 403):
                raise HTTPException(401, "인증이 만료됐어요. 다시 연결해 주세요.")
            if res.status_code in (409, 412):
                raise HTTPException(412, _STALE)
            if not res.is_success:
                raise HTTPException(503, _ERROR)
            return res.json()
        except (httpx.HTTPError, ValueError):
            raise HTTPException(503, _ERROR) from None

    def _row(self, method, trip_id=None, revision=None, updated_at=None, **kwargs) -> TripRow:
        params = {}
        if trip_id is not None:
            params = {"id": f"eq.{trip_id}", "user_id": f"eq.{self.owner}"}
        if revision is not None:
            params["revision"] = f"eq.{revision}"
        if updated_at is not None:
            params["updated_at"] = f"eq.{updated_at}"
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
        if row.user_id != self.owner or (trip_id and row.id != trip_id) or row.scenario_id == "kac-monitor-v1":
            raise HTTPException(404, "이 여행을 찾을 수 없어요.")
        return row

    def load(self, trip_id: UUID) -> TripRow:
        row = self._row("GET", trip_id)
        if row.itinerary and row.itinerary.hidden:
            raise HTTPException(404, "삭제한 여행이에요.")
        return row

    def trips(self):
        params = {"user_id": f"eq.{self.owner}", "scenario_id": "neq.kac-monitor-v1",
                  "select": "id,scenario_id,finished_at,label:itinerary->>label,hidden:itinerary->hidden,"
                            "start:itinerary->>start,tz:itinerary->>tz,items:itinerary->items",
                  "order": "updated_at.desc,id"}
        rows = [r for r in self._request("GET", "/rest/v1/trip_memory", params=params) if not r.pop("hidden", None)]
        for row in rows:
            start, tz, items = (row.pop(k, None) for k in ("start", "tz", "items"))
            if row.get("label") is not None:  # 예전에 만든 날로 저장한 이름도 다시 열기 전에 떠나는 날로 보여 준다
                row["label"] = history.dated(row["label"], items, tz, start and date.fromisoformat(start))
            elif row["scenario_id"] == "custom":
                row["needs_reselection"] = True
        return rows

    def preferences(self, options=None, revision=None):
        path = "/rest/v1/travel_preferences"
        owner = {"user_id": f"eq.{self.owner}"}
        if options is None:
            rows = self._request("GET", path, params=owner)
            if not rows:
                return {}, -1
        elif revision == -1:
            rows = self._request("POST", path, json={"options": options})
        else:
            rows = self._request("PATCH", path, params={**owner, "revision": f"eq.{revision}"},
                                 json={"options": options, "revision": revision + 1})
        if not rows:
            raise HTTPException(412, _STALE)
        if rows[0]["user_id"] != str(self.owner):
            raise HTTPException(503, _ERROR)
        prefs.check_preferences(rows[0]["options"])
        return rows[0]["options"], rows[0]["revision"]

    def create(self, session) -> TripRow:
        data = snapshot(session)
        return self._row("POST", json={"scenario_id": session["scenario_id"], "memory": data["memory"],
                                       "itinerary": data["itinerary"]})

    def save(self, row: TripRow, changes) -> TripRow:
        """일정을 쓸 때는 읽은 뒤 다른 서버가 남긴 '알린 메일' 기록을 지우지 않는다. 그 기록은 버전을 올리지 않아(save_told)
        저장 시각으로 알아본다. 버전이 바뀌었으면 지금처럼 거절하고, 버전이 같으면 기록만 합쳐 다시 저장한다.
        다섯 번 모두 겹치면 남의 기록을 덮지 않고 거절한다(412: 다시 열면 이어서 할 수 있다)."""
        if not changes.get("itinerary") or "finished_at" in changes:  # 일정을 쓰지 않거나, 종료해서 기록을 남기지 않는다
            return self._row("PATCH", row.id, row.revision, json={"revision": row.revision + 1, **changes})
        latest = row
        for left in reversed(range(5)):
            try:
                return self._row("PATCH", row.id, row.revision, latest.updated_at,
                                 json={"revision": row.revision + 1, **changes})
            except HTTPException as error:
                if error.status_code != 412 or not left or (latest := self.load(row.id)).revision != row.revision:
                    raise
            changes = {**changes, "itinerary": history.keep_told(changes["itinerary"], latest.itinerary)}

    def save_told(self, row: TripRow, session) -> TripRow:
        """조회에서 띄운 '메일을 못 읽었어요' 안내의 기록만 저장된 일정에 더한다(재시작 뒤 같은 안내를 되풀이하지 않게).
        버전은 조건으로만 쓰고 올리지 않아, 화면에 떠 있던 카드의 승인을 막지 않는다. 조회의 다른 변화는 저장하지 않는다.
        버전이 그대로라 같은 버전의 두 서버가 서로의 기록을 덮을 수 있어, 저장 시각(updated_at)도 함께 비교한다.
        그새 다른 화면이나 서버가 저장했으면 최신 행을 다시 읽어 기록만 더한다(두 번까지). 버전이 바뀌었으면 이 세션은 옛 버전이라,
        돌려주는 행은 처음 것 그대로다: 최신 버전을 붙이면 옛 일정이 다음 저장 때 다른 화면의 변경을 덮는다."""
        latest = row
        for _ in range(3):
            if latest.finished_at or not latest.itinerary or latest.itinerary.trip_id != row.itinerary.trip_id:
                return row
            itinerary = history.with_told(latest.itinerary, session)
            if itinerary is None:
                return row
            try:
                saved = self._row("PATCH", row.id, latest.revision, latest.updated_at,
                                  json={"itinerary": itinerary.model_dump(mode="json")})
                return saved if saved.revision == row.revision else row
            except HTTPException as error:
                if error.status_code != 412:
                    return row  # 기록을 못 남겨도 조회는 막지 않는다. 다음 조회 때 다시 저장한다
            try:
                latest = self.load(row.id)
            except HTTPException:
                return row
        return row

    def open_plans(self, row: TripRow, watch=None, start=None, since=None):
        """소유자 인증으로 감지 한 건의 쓰기 권한만 발급한다. JWT와 Store를 작업에 넘기지 않는다."""
        secret = secrets.token_hex(32)
        registered = self._row("PATCH", row.id, row.revision,
                               json={"slack_plan_writer": hashlib.sha256(secret.encode()).hexdigest()})
        if watch is not None:
            watch.recovery = slack_recovery.enroll(self, registered, secret, watch, start, since)
        return registered.slack_plans, self._plan_writer(row, secret)

    def _plan_writer(self, row, secret):
        url, key = self.url, self.headers["apikey"]
        owner, trip = str(self.owner), str(row.id)

        def write(plans):
            try:
                result = httpx.request("POST", url + "/rest/v1/rpc/save_slack_plans",
                                       headers={"apikey": key}, timeout=3, follow_redirects=False,
                                       json={"p_trip": trip, "p_owner": owner, "p_key": secret,
                                             "p_plans": [p.model_dump(mode="json") for p in plans]})
                return result.is_success and result.json() is True
            except (httpx.HTTPError, ValueError):
                return False

        return write

    def resume_slack(self, row, session):
        """인증된 개인 여행을 열 때만 복구한다. 저장소 장애가 여행 조회까지 막지 않게 한다."""
        if (not row.slack_plan_writer or row.finished_at or not slack_recovery.enabled()
                or "slack_watch" in session or session.get("checked_slack") == row.slack_plan_writer):
            return
        try:
            saved = slack_recovery.load(self, row)
            if saved:
                watch = slack_watch.Watch()
                recovery = slack_recovery.Recovery(self, saved, applied=session.get("slack_applied", ()))
                watch.resume(session["state"], saved, recovery, row.slack_plans,
                             self._plan_writer(row, saved.writer))
                session["slack_watch"] = watch
            session["checked_slack"] = row.slack_plan_writer
        except slack_recovery.PendingRegistration as error:
            session["slack_recovery_error"] = str(error)
        except (HTTPException, slack_source.ReadError):
            session["slack_recovery_error"] = True
        else:
            session.pop("slack_recovery_error", None)

    def save_onboarding(self, row, memory, shared, revision):
        """여행의 답·계정 공통 취향·계정 완료 표시를 함께 저장한다. 하나라도 실패하면 모두 취소된다."""
        rows = self._request("POST", "/rest/v1/rpc/save_travel_onboarding",
                             json={"p_trip": str(row.id), "p_revision": row.revision, "p_memory": memory,
                                   "p_shared_revision": revision, "p_shared": shared})
        return self._validate_row(rows, row.id)

    def onboarded_memories(self) -> list[Memory]:
        """온보딩을 끝낸 최근 여행들의 기억."""
        rows = self._request("GET", "/rest/v1/trip_memory",
                             params={"user_id": f"eq.{self.owner}", "scenario_id": "neq.kac-monitor-v1",
                                     "memory->>onboarded": "eq.true", "select": "memory",
                                     "order": "updated_at.desc,id", "limit": 10})
        try:
            return [Memory.model_validate(r["memory"]) for r in rows]
        except (KeyError, TypeError, ValueError):
            raise HTTPException(503, _ERROR) from None

    def last_taste(self, shared: dict) -> dict:
        """새 여행이 지난 여행에서 이어받는 취향. 장소 취향은 계정 공통 설정이 없어 최근 여행의 값을 쓴다.
        온보딩 답을 여행에만 저장하던 때(12/22~24)의 계정은 공통 취향이 비어 있어 나머지도 이어받는다."""
        for memory in self.onboarded_memories():
            keys = {*prefs.PLACE_TASTE, *(() if shared else memory.explicit_keys())}
            if taste := {k: v for k, v in memory.options.items() if k in keys}:
                return taste
        return {}

    def onboarded(self) -> bool:
        """온보딩은 계정에서 한 번만 한다."""
        rows = self._request("GET", "/rest/v1/user_onboarding",
                             params={"user_id": f"eq.{self.owner}", "select": "user_id,onboarding_done"})
        if rows == []:  # 계정 기록 없이 여행에만 완료를 남기던 때(12/22~24)의 계정
            if not self.onboarded_memories():
                return False
            # 여행을 모두 지워도 다시 묻지 않게 계정에도 남긴다
            self._request("POST", "/rest/v1/user_onboarding", json={"onboarding_done": True},
                          prefer="resolution=ignore-duplicates,return=representation")
            return True
        if rows != [{"user_id": str(self.owner), "onboarding_done": True}]:
            raise HTTPException(503, _ERROR)
        return True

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

    def reserve_chat_call(self) -> bool:
        """배포 채팅의 하루 모델 한도에서 1회를 잡는다. 저장소 오류(마이그레이션 전 포함)면 잡지 않은 것으로 본다."""
        try:
            return self._request("POST", "/rest/v1/rpc/reserve_chat_llm_call", json={}) is True
        except HTTPException:
            return False

    def create_reviewed(self, session, previous: str | None, reviews: list[dict]) -> TripRow:
        data = snapshot(session)
        rows = self._request("POST", "/rest/v1/rpc/create_trip_with_history",
                             json={"p_previous": previous, "p_memory": data["memory"], "p_itinerary": data["itinerary"],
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


def weather_sessions():
    """호출자가 agent_lock을 잡고 있는 동안에만 현재 여행을 순회한다."""
    return (s for s in _active.values() if s.get("weather_watches"))


def stop_watches():
    for session in _active.values():
        slack_watch.release(session)


def _cleanup_stamp(row: TripRow) -> tuple[int, bytes]:
    """진행 정보(resume)는 직렬화에서 빠진다. 대화 사본 대신 비교할 값만 남긴다."""
    data = row.model_dump(mode="json", include={"id", "memory", "chat_log"})
    return row.revision, hashlib.sha256(json.dumps(data, sort_keys=True).encode()).digest()


def _only_turn_closed(stamp: tuple[int, bytes], after: TripRow, old: dict) -> bool:
    """응답이 끊긴 저장에서 진행 정보만 지워졌는지 확인한다."""
    revision, digest = stamp
    return (
        not after.finished_at and old["revision"] == revision and after.revision == revision + 1
        and all(m.resume is None for m in after.chat_log)
        and _cleanup_stamp(after)[1] == digest
        and after.itinerary == history.Itinerary.capture(old)
    )


def _expire_turn(store: Store, row: TripRow, old: dict | None) -> None:
    """응답 유실·충돌 시 같은 대화가 아직 진행 중일 때만 다시 닫는다."""
    last = row.chat_log[-1]
    if old:
        old.pop("pending_cleanup", None)
    pending = None
    for attempt in range(3):
        try:
            if attempt:
                row = store.load(row.id)
                if row.finished_at or not row.chat_log:
                    return
                current = row.chat_log[-1]
                if current.id != last.id or current.resume != last.resume:
                    if pending and old and _only_turn_closed(_cleanup_stamp(pending), row, old):
                        old["revision"] = row.revision
                    return
            log = [m.model_dump(mode="json", exclude_none=True) for m in row.chat_log]
            pending = row
            saved = store.save(row, {"chat_log": log})
            # 대화만 닫은 세션의 Slack 감지는 이어 간다. 다른 탭의 일정이 끼어들면 다시 읽는다.
            if old is not None and old["revision"] == row.revision:
                old["revision"] = saved.revision
            return
        except HTTPException as exc:
            if exc.status_code == 404:
                return
            if exc.status_code not in (412, 503) or attempt == 2:
                # 정리가 이미 저장됐으면 다음 전환의 resume 조회에서 빠진다. 원래 여행을 읽을 때 확인한다.
                if exc.status_code == 503 and pending and old and old["revision"] == pending.revision:
                    old["pending_cleanup"] = _cleanup_stamp(pending)
                raise
            if exc.status_code == 412:
                pending = None  # 충돌로 거절된 쓰기는 우리 저장으로 인정하지 않는다.


def _expire_other_turns(store: Store, selected: UUID) -> None:
    """재시작 직후에도 같은 사용자의 다른 여행에 남은 진행 정보만 만료한다."""
    params = {"user_id": f"eq.{store.owner}", "scenario_id": "neq.kac-monitor-v1",
              "finished_at": "is.null", "chat_log": 'cs.[{"resume":{}}]',
              "select": "id,revision,chat_log,user_id,scenario_id,memory"}
    params["id"] = f"neq.{selected}"
    for data in store._request("GET", "/rest/v1/trip_memory", params=params):
        row = store._validate_row([data])
        if row.id == selected or not row.chat_log or not row.chat_log[-1].resume:
            continue
        old = _active.get((store.url, store.owner, row.id))
        if old:
            turn = old.get("turn")
            message = turn.message if turn else old.get("closing_turn")
            if message and message != str(row.chat_log[-1].id):
                continue  # 정리를 재시도할 때 다른 탭의 새 대화는 닫지 않는다.
        _expire_turn(store, row, old)


def _close_other_cards(store: Store, selected: UUID, session: dict, *, created=False) -> None:
    """새 여행이 이미 저장됐다면 정리 오류로 같은 여행을 다시 만들게 하지 않는다."""
    if session.get("selected_trip") and not any(
        other.get("turn") for (url, owner, trip), other in _active.items()
        if (url, owner) == (store.url, store.owner) and trip != selected
    ):
        return  # 같은 여행의 화면 갱신 때마다 다른 여행을 조회하지 않는다.
    try:
        _expire_other_turns(store, selected)
    except HTTPException:
        if not created:
            raise
        # 생성된 여행의 ID는 반환한다. 다음 /trip에서 정리를 다시 시도한다.
        session.pop("selected_trip", None)
    else:
        session["selected_trip"] = True

    for (url, owner, trip), old in _active.items():
        if (url, owner) != (store.url, store.owner) or trip == selected:
            continue
        old.pop("selected_trip", None)
        _retire_cards(old, deferred=not session.get("selected_trip"))


def _retire_cards(old: dict, *, deferred=False) -> None:
    """지난 카드 번호를 버리고 Slack 합의는 기존 감지에서 다시 표시한다."""
    turn = old.pop("turn", None)
    if not deferred:
        old.pop("closing_turn", None)
    elif turn:
        old["closing_turn"] = turn.message
    old.pop("saved_turn", None)
    old.pop("restored_turn", None)
    old.pop("preview_context", None)
    old["cards"].clear()
    old["chat_options"].clear()
    old.pop("slack_pending", None)
    old.pop("pending_taxi", None)
    for message in old["chat"]:
        if message.pop("card", None):
            message["historical_card"] = True


def _remember(store: Store, row: TripRow, session: dict) -> None:
    session["revision"] = row.revision
    key = (store.url, store.owner, row.id)
    previous = _active.get(key)
    if previous and previous.get("slack_watch") is not session.get("slack_watch"):
        slack_watch.release(previous)
    _active[key] = session
    if watch := session.get("slack_watch"):
        watch.update(session["state"], applied=session.get("slack_applied", ()))
    _active.move_to_end(key)
    if len(_active) > MAX_ACTIVE:
        _, evicted = _active.popitem(last=False)
        slack_watch.release(evicted)


def release_custom_watch(store: Store, trip_id: UUID) -> None:
    """인증된 소유자의 예약 여행에서 시연으로 돌아갈 때만 이전 감지를 종료한다."""
    session = _active.get((store.url, store.owner, trip_id))
    if slack_recovery.enabled():
        try:
            row = store.load(trip_id)
        except HTTPException as exc:
            if exc.status_code != 404:
                raise
        else:
            if row.scenario_id == "custom" and not row.finished_at and row.slack_plan_writer:
                store._row("PATCH", row.id, row.revision, json={"slack_plan_writer": None})
    if session and session.get("scenario_id") == "custom":
        slack_watch.release(session)
        session["slack_plans"] = slack_watch.saved_plans(session)
        session.pop("slack_watch", None)
        session.pop("slack_pending", None)
        session.pop("pending_taxi", None)


def start_custom(store: Store, session: dict, previous: str | None, reviews: list[dict] | None, taste=None) -> None:
    """예약·빈 여행은 공통 취향과 지난 여행의 장소 취향으로 시작한다. 준비용 여행에서 따로 정한 값(taste)이 먼저다."""
    shared, revision = store.preferences()
    taste = {**store.last_taste(shared), **(taste or {})}
    session.update(shared=shared, shared_revision=revision, overrides=set(prefs.SHARED.intersection(taste)))
    prefs.apply_preferences(session["state"], prefs.defaults("custom"), shared, session["overrides"])
    Memory(options=taste).restore(session["state"])
    row = store.create_reviewed(session, previous, reviews) if reviews is not None else store.create(session)
    session.update(instance_id=str(row.id), records={})
    _close_other_cards(store, row.id, session, created=True)
    _remember(store, row, session)


def reset_gmail_poll(store: Store) -> None:
    """재연결한 사용자의 다음 여행 조회만 앞당긴다. 처리한 메일 ID는 유지한다."""
    for (url, owner, _), current in _active.items():
        if (url, owner) == (store.url, store.owner) and current.get("gmail") and not current.get("finished_at"):
            current.pop("gmail_next_poll", None)
            current.pop("gmail_checked", None)


def reserve_gmail_poll(store: Store, request: Request, now: float, *, interval=60) -> personal_gmail.NewsPoll | None:
    """잠금 안에서 여행별 조회 차례와 처리한 ID를 복사한다. 메일은 잠금을 풀고 읽는다."""
    if request.method != "GET" or request.url.path != "/trip" or not personal_gmail.token(request, store):
        return None
    current = _active.get((store.url, store.owner, requested_trip(request)))
    if not current or not current.get("gmail") or current.get("finished_at"):
        return None
    if now < current.get("gmail_next_poll", 0):
        return None
    current["gmail_next_poll"] = now + interval
    trip = deepcopy({k: current[k] for k in ("state", "provenance", "vendor_links") if k in current})
    trip["since"] = current.get("scenario_time") or current.get("created_at")
    return personal_gmail.NewsPoll(frozenset(current.get("gmail_seen", ())), vendors=bool(current.get("vendor_links")),
                                   trip=trip)


def requested_trip(request: Request) -> UUID:
    try:
        return UUID(request.headers.get("X-Trip-Id", ""))
    except ValueError:
        raise HTTPException(400, "여행 ID가 필요해요.") from None


@contextmanager
def journey(store: Store, request: Request, reset_id: str | None = None, initialize=None, *,
            request_id: UUID | None = None, allow_finished=False):
    """시나리오가 같아도 개별 여행은 다르다. 저장 성공 뒤에만 메모리 사본을 교체한다."""
    raw = request.headers.get("X-Trip-Id")
    duplicate, stale = False, None
    if raw is None and reset_id is not None:
        row = None
        current = None
    else:
        trip_id = requested_trip(request)
        row = store.load(trip_id)
        expected = request.headers.get("X-Trip-Revision")
        duplicate = request_id is not None and any(m.request_id == request_id for m in row.chat_log)
        if (request.method != "GET" and expected is not None and expected != str(row.revision) and not duplicate
                and not getattr(request.state, "any_revision", False)):
            raise HTTPException(412, _STALE)
        if row.finished_at and request.method != "GET" and not allow_finished:
            raise HTTPException(412, "종료된 여행이에요. 다른 여행을 열어 주세요.")
        if reset_id is not None and reset_id != row.scenario_id:
            raise HTTPException(400, "다른 시나리오는 새 여행으로 시작해 주세요.")
        current = _active.get((store.url, store.owner, row.id))
        if current and (stamp := current.pop("pending_cleanup", None)) and _only_turn_closed(stamp, row, current):
            # 전환 실패 직후 원래 여행을 바로 열어도 종료된 루티 카드는 다시 승인할 수 없다.
            current["revision"] = row.revision
            _retire_cards(current)
        if current and current["revision"] != row.revision:
            stale, current = current, None

    session = deepcopy(current) if current and reset_id is None else {"records": {}}
    # Gmail과 같은 잠금 안에서만 원문을 교체하고, 예외 경로에서도 반드시 되돌린다.
    previous = tools_read._RECORDS
    tools_read._RECORDS = session["records"]
    try:
        with tracing_context(enabled=False):
            if "state" not in session:
                if row and row.scenario_id == "custom" and not row.itinerary:
                    raise HTTPException(410, "예약으로 만든 여행이 만료됐어요. 예약을 다시 선택해 주세요.")
                followup = (row and request.url.path == "/chat" and request.method == "POST"
                            and row.chat_log and row.chat_log[-1].resume)
                if initialize is None or (reset_id is None and request.method != "GET" and not duplicate and not allow_finished
                                          and not followup):
                    raise HTTPException(412, "여행을 다시 열고 최신 제안을 확인해 주세요.")
                shared, revision = store.preferences()
                archive = row.itinerary if row else None
                memory = row.memory if row else Memory()
                session.update(shared=shared, shared_revision=revision, overrides=memory.explicit_keys(),
                               finished_at=row.finished_at if row else None)
                initialize(session, row.scenario_id if row else reset_id, memory, archive)
                if row:
                    session["chat"] = [m.model_dump(mode="json", exclude_none=True) for m in row.chat_log]
                    if reset_id is None and row.chat_log and row.chat_log[-1].resume and not row.finished_at:
                        session["saved_turn"] = row.chat_log[-1].resume
                    if archive and reset_id is None and archive.slack_approval:
                        session["slack_approval"] = archive.slack_approval
                    if archive and reset_id is None and archive.slack_applied:
                        session["slack_applied"] = archive.slack_applied
                if stale and reset_id is None and stale["state"].trip_id == session["state"].trip_id:
                    # 다른 화면이 저장해 세션을 새로 읽어도, 저장하지 못한 안내 기록은 잇는다(같은 안내를 되풀이하지 않게)
                    session["booking_told"] = {**session.get("booking_told", {}), **stale.get("booking_told", {})}
                session["onboarded"] = bool(memory.onboarded) or store.onboarded()
                if not row:
                    row = store.create(session)
                session["instance_id"] = str(row.id)
            elif not session["onboarded"] and request.method == "GET":  # 다른 여행에서 온보딩을 끝냈을 수 있다
                session["onboarded"] = store.onboarded()
            if current and reset_id is None and initialize is not None and not row.finished_at:
                shared, revision = store.preferences()
                if session["shared_revision"] != revision:
                    session.update(shared=shared, shared_revision=revision, refresh_preferences=True)
            writing = request.method != "GET" and not duplicate
            before = snapshot(session) if writing else None
            if reset_id is not None and raw and row.itinerary:
                # 재시작과 명시적인 시연 초기화를 구분해 지운 판단이 부활하지 않게 한다.
                before["itinerary"] = row.itinerary.model_dump(mode="json")
            if reset_id is None:
                session["slack_plans"] = row.slack_plans
                if current and row.itinerary and row.itinerary.bookings:
                    # 버전이 같아도 다른 서버가 이미 알린 메일이 있을 수 있다. 다시 알리지 않고, 저장할 때 지우지도 않는다
                    session["booking_told"] = {**dict.fromkeys(row.itinerary.bookings.told), **session.get("booking_told", {})}
            if (request.method == "GET" and request.url.path in ("/trip", "/slack/watch")
                    and request.headers.get("origin") in (None, *slack_source.PRODUCTION)):
                store.resume_slack(row, session)
            if request.method == "POST" and request.url.path == "/slack/watch":
                request.state.open_plans = lambda *args: store.open_plans(row, *args)
                try:
                    yield session
                finally:
                    del request.state.open_plans
            else:
                yield session
            if writing and (session.get("close_plan_writer") or reset_id is not None):
                session.pop("slack_applied", None)
            elif writing and (watch := session.get("slack_watch")):
                # 일정과 한 번에 저장한다. 충돌한 요청의 비교값은 감지 작업에 넘기지 않는다.
                session["slack_applied"] = watch.direct_receipts(session["state"], session.get("slack_applied", []))
            after = snapshot(session) if writing else None
            if writing and reset_id is not None and raw and (row.slack_plans or row.slack_plan_writer):
                after.update(slack_plans=[], slack_plan_writer=None)
            elif writing and session.pop("close_plan_writer", False) and row.slack_plan_writer:
                after["slack_plan_writer"] = None
            if session.pop("finish", False):
                # 구버전 여행과 공통 취향도 종료 당시의 상태로 고정한다.
                row = store.save(row, {**after, "finished_at": datetime.now(UTC).isoformat()})
                slack_watch.release(_active.pop((store.url, store.owner, row.id), None))
                request.state.trip_revision = row.revision
                return
            if request.method == "GET" and not row.finished_at and row.itinerary:
                row = store.save_told(row, session)
            if (common := session.pop("onboarding", None)) is not None:
                row = store.save_onboarding(row, after["memory"], common, session["shared_revision"])
                session["shared_revision"] += bool(common)
                before["memory"] = after["memory"]  # 여행 기간은 일정에 있어 아래에서 이어 저장한다
            if writing and after != before:
                if row.finished_at:
                    row = store.save(row, {"chat_log": []})
                else:
                    row = store.save(row, after)
                    if watch := session.get("slack_watch"):
                        watch.finish_approval()
            elif (request.method == "GET" and request.url.path != "/slack/watch" and not row.finished_at
                  and row.itinerary and row.itinerary.airport_taxi):
                # Slack 상태 조회에서 부수적으로 일정 버전을 올리지 않는다.
                arrival = history.capture_arrival(session)
                if arrival and arrival != row.itinerary.taxi_arrival:
                    itinerary = row.itinerary.model_copy(update={"taxi_arrival": arrival})
                    row = store.save(row, {"itinerary": itinerary.model_dump(mode="json")})
            request.state.trip_revision = row.revision
            if request.url.path == "/trip" or reset_id is not None:
                _close_other_cards(store, row.id, session, created=reset_id is not None and raw is None)
            if not row.finished_at:
                _remember(store, row, session)
    finally:
        # 복구 도중 여행 요청 자체가 실패하면 세션 밖에서 감지를 계속하지 않는다.
        if (watch := session.get("slack_watch")) and watch.recovery and row:
            if watch.approving is not None:
                # 일정 저장 응답까지 유실됐다면 다음 조회에서 DB의 승인 번호로 판단한다.
                _active.pop((store.url, store.owner, row.id), None)
            kept = _active.get((store.url, store.owner, row.id), {})
            if kept.get("slack_watch") is not watch:
                slack_watch.release(session)
        tools_read._RECORDS = previous
