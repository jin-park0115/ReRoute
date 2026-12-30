"""동의한 여행 한 건의 Slack 연결만 복구한다. 대화와 사용자 JWT는 보관하지 않는다."""

import hashlib
import hmac
import os
import secrets
from datetime import UTC, datetime, timedelta
from uuid import UUID

import httpx
from cryptography.fernet import Fernet, InvalidToken
from fastapi import HTTPException
from pydantic import AwareDatetime, BaseModel, Field

from reroute.pipeline import slack_source as source

_PATH = "/rest/v1/rpc/slack_recovery"
_PENDING = "pending:"
_UNCONFIRMED = "Slack 연결 유지 등록 여부를 확인하지 못해 감지를 시작하지 않았어요. 잠시 후 감지 시작을 다시 눌러 주세요."
_FAILED = "Slack 연결 유지 정보를 확인하지 못했어요. 잠시 후 여행을 다시 열거나 연결을 해제해 주세요."
_EXPIRED = "Slack 연결 유지가 만료됐어요. 다시 연결해 주세요."


class PendingRegistration(source.ReadError):
    """등록 확인 전 중단되어 복구할 토큰이 없는 상태."""


def _cipher():
    return Fernet(os.environ["SLACK_RECOVERY_KEY"].strip().encode("ascii"))


def enabled():
    if not source.deployed() or not source.live_enabled() or not os.getenv("SLACK_RECOVERY_DB_TOKEN", "").strip():
        return False
    try:
        _cipher()
        return True
    except (KeyError, ValueError):
        return False


class Saved(BaseModel, extra="forbid"):
    """원문·발췌·방 이름은 저장하지 않는다."""

    owner: str
    trip: str
    team: str = Field(pattern=r"^T[A-Z0-9]+$")
    user: str = Field(pattern=r"^[UW][A-Z0-9]+$")
    room: str = Field(pattern=r"^[CG][A-Z0-9]+$")
    token: str = Field(repr=False, min_length=1)
    writer: str = Field(repr=False, pattern=r"^[0-9a-f]{64}$")
    start: AwareDatetime
    since: AwareDatetime | None
    label: str
    cursor: dict | None = None
    context: list[str] = []
    # 승인 시점에만 보류한다. 일정과 같은 쓰기로 저장된 번호가 맞아야 제외한다.
    approval: UUID | None = None
    held: list[str] = []
    declined: list[str] = Field(default_factory=list, max_length=100)

    def seal(self):
        # 커서 저장으로 동의 기간을 연장하지 않는다.
        return _cipher().encrypt(self.model_dump_json().encode()).decode()


def _body(op, owner, trip, **args):
    return {"p_token": os.environ["SLACK_RECOVERY_DB_TOKEN"].strip(), "op": op,
            "args": {"owner": str(owner), "trip": str(trip), **args}}


class Recovery:
    """작업자는 브라우저의 인증 헤더를 받지 않는다. 시작 시각부터 최대 7일."""

    def __init__(self, store, saved, *, confirmed=True, applied=()):
        self.url = store.url + _PATH
        self.apikey = store.headers["apikey"]
        self.expires = saved.start + timedelta(days=7)
        self.sealed = saved.seal()
        self._receipt_key = hmac.digest(saved.writer.encode(), b"direct-edit", "sha256")
        self.applied = frozenset(applied)
        self.declined = list(saved.declined)
        self.confirmed = confirmed
        self.failed = False

    def receipt(self, event_id):
        """감지 한 건 안에서만 같은 메시지 버전인지 비교한다."""
        return hmac.digest(self._receipt_key, event_id.encode(), "sha256").hex()

    def already_applied(self, event_id):
        return bool(self.applied) and self.receipt(event_id) in self.applied

    def expired(self):
        return datetime.now(UTC) >= self.expires

    def _worker(self, op, saved, **args):
        body = _body(op, saved.owner, saved.trip, key=saved.writer, **args)
        response = httpx.request("POST", self.url, headers={"apikey": self.apikey}, json=body,
                                 timeout=3, follow_redirects=False)
        if not response.is_success:
            raise httpx.HTTPError(_FAILED)
        if response.json() is not True:
            raise source.ReadError(_EXPIRED)

    def check_access(self):
        """다른 프로세스가 감지를 끝냈다면 읽기 위치가 같아도 Slack에 접근하지 않는다."""
        if self.expired():
            raise source.ReadError(_EXPIRED)
        try:
            saved = Saved.model_validate_json(_cipher().decrypt(self.sealed))
            self._worker("active", saved)
        except (httpx.HTTPError, KeyError, ValueError, InvalidToken):
            raise source.ReadError("Slack 연결 유지 권한을 확인하지 못했어요. 잠시 후 다시 확인할게요.",
                                   retry=30) from None

    def checkpoint(self, cursor=None, context=None, *, approval=None, held=()):
        """기획을 저장한 뒤에만 읽기 위치를 전진시킨다. 늦게 끝난 작업은 재등록할 수 없다."""
        if self.expired():
            raise source.ReadError(_EXPIRED)
        try:
            saved = Saved.model_validate_json(_cipher().decrypt(self.sealed))
            # 거절 직후에는 저장된 커서와 기획 문맥을 그대로 두고 식별자만 기록한다.
            if context is None:
                cursor, context = saved.cursor, saved.context
            if (self.confirmed and not self.failed and saved.approval == approval
                    and saved.cursor == cursor and saved.context == context
                    and saved.declined == self.declined):
                return
            saved.approval, saved.held = approval, list(held)
            saved.cursor, saved.context, saved.declined = cursor, context, self.declined
            sealed = saved.seal()
            self._worker("checkpoint", saved, sealed=sealed)
            self.sealed, self.failed, self.confirmed = sealed, False, True
        except (httpx.HTTPError, KeyError, ValueError, InvalidToken):
            self.failed = True


def enroll(store, row, secret, watch, start, since):
    account = watch.account
    if not enabled() or not watch.channel.live or not account.user or not account.team:
        raise source.ReadError("연결 유지를 사용할 수 없어요. 선택을 해제하거나 Slack을 다시 연결해 주세요.")
    saved = Saved(owner=str(store.owner), trip=str(row.id), team=account.team, user=account.user,
                  room=watch.channel.id, token=account.token_for(watch.channel.id), writer=secret,
                  start=start, since=since, label=watch.range_label)
    # 등록·재조회 응답이 모두 유실돼도 실패한 연결이 살아나지 않도록 토큰 없이 먼저 등록한다.
    # sealed의 최소 길이는 100바이트다. 이번 요청을 구분할 난수 외에는 어떤 복구 정보도 없다.
    pending = _PENDING + secrets.token_hex(48)
    recovery = Recovery(store, saved, confirmed=False)
    body = _body("enroll", store.owner, row.id, writer=row.slack_plan_writer, sealed=pending)
    # 화면의 15초 제한 안에 등록과 재확인을 모두 시도할 수 있도록 대기 시간을 나눈다.
    try:
        registered = store._request("POST", _PATH, json=body, timeout=3)
    except HTTPException as error:
        if error.status_code != 503:
            raise
        try:
            check = _body("get", store.owner, row.id, writer=row.slack_plan_writer)
            result = store._request("POST", _PATH, json=check, timeout=3)
        except HTTPException:
            raise HTTPException(503, _UNCONFIRMED) from None
        if not isinstance(result, dict) or result.get("sealed") != pending:
            raise HTTPException(503, _UNCONFIRMED) from None
        registered = True
    if registered is not True:
        raise source.ReadError(_FAILED)
    # 등록 확인 뒤에만 암호문을 쓴다. 저장 지연은 감지 상태에서 알리고 다음 조회에서 재시도한다.
    recovery.checkpoint()
    return recovery


def load(store, row):
    body = _body("get", store.owner, row.id, writer=row.slack_plan_writer)
    result = store._request("POST", _PATH, json=body)
    if not isinstance(result, dict) or "sealed" not in result:
        raise source.ReadError(_FAILED)
    if result["sealed"] is None:
        return None
    if isinstance(result["sealed"], str) and result["sealed"].startswith(_PENDING):
        raise PendingRegistration("Slack 연결 유지 등록이 완료되지 않아 감지를 복구하지 않았어요. Slack을 다시 연결해 주세요.")
    try:
        saved = Saved.model_validate_json(_cipher().decrypt(result["sealed"]))
    except (InvalidToken, TypeError, ValueError):
        raise source.ReadError(_FAILED) from None
    if (saved.owner != str(store.owner) or saved.trip != str(row.id)
            or hashlib.sha256(saved.writer.encode()).hexdigest() != row.slack_plan_writer):
        raise source.ReadError(_FAILED)
    if saved.start + timedelta(days=7) <= datetime.now(UTC):
        return None
    if saved.approval:
        if not row.itinerary or row.itinerary.slack_approval != saved.approval:
            saved.context = sorted(set(saved.context).union(saved.held))
        saved.approval, saved.held = None, []
    return saved
