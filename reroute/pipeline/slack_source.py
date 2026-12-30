"""#161. 사용자가 선택한 그룹 DM 한 곳만 읽는다. 실제 수신과 필터는 #141을 재사용한다."""

import os
import re
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock
from time import monotonic
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from reroute import external
from reroute.types import Event

if TYPE_CHECKING:
    from reroute.pipeline.slack_oauth import Account

EXAMPLES = {"C-TRIP-JEJU": "제주여행", "C-AIRPORT": "공항픽업"}


class ReadError(Exception):
    """오류 원문·토큰은 응답이나 실행 기록으로 넘기지 않는다."""

    def __init__(self, message, retry=None):
        super().__init__(message)
        self.retry = retry


class ApprovalChanged(ReadError):
    """한도 대기 중 근거 또는 최신 대화가 바뀌었다."""

    def __init__(self):
        super().__init__("확인 중 Slack 대화가 바뀌었어요. 새 내용을 읽은 뒤 다시 확인해 주세요.", 3)


def _rate_limit(value):
    seconds = int(value) if value and value.isdecimal() and len(value) < 10 else 60
    return ReadError("Slack 요청 한도에 도달했어요. 잠시 후 다시 확인할게요.", max(1, seconds))


def _failure(code):
    if code in ("invalid_auth", "not_authed", "token_expired", "token_revoked", "account_inactive", "401"):
        return ReadError("Slack 인증을 확인해 주세요.")
    if code in ("missing_scope", "channel_not_found", "not_in_channel", "no_permission", "restricted_action", "403"):
        return ReadError("그룹 DM 참여 여부와 읽기 권한을 확인해 주세요.")
    return ReadError("Slack 연결에 실패했어요. 다시 확인할게요.", 30)


# 운영 화면 주소. EC2로 옮기는 동안 두 주소를 함께 허용한다
PRODUCTION = ("https://reroute-demo.vercel.app", "https://rerroute.duckdns.org")


def deployed():
    return external.public() or os.getenv("RENDER") == "true"


def live_enabled():
    """공개 시연 기본값은 예제다. 운영은 인증된 개인 여행과 고정 콜백을 모두 요구한다."""
    if os.getenv("REROUTE_SLACK_LIVE") != "1":
        return False
    return not deployed() or (
        os.getenv("REROUTE_SLACK_ORIGIN") in PRODUCTION
        and os.getenv("SUPABASE_URL", "").startswith("https://")
        and os.getenv("SUPABASE_PUBLISHABLE_KEY", "").startswith("sb_publishable_")
        and all(os.getenv(key, "").strip() for key in ("SLACK_CLIENT_ID", "SLACK_CLIENT_SECRET"))
    )


def _adapter():
    try:
        from reroute.pipeline import slack
    except ImportError:
        raise ReadError("Slack 수신 모듈을 설치한 뒤 다시 시도해 주세요.") from None
    return slack


@dataclass(frozen=True)
class Channel:
    id: str
    name: str
    live: bool = False
    account: "Account | None" = field(default=None, repr=False, compare=False)
    talk: tuple[Event, ...] = field(default=(), repr=False, compare=False)  # 예제 채널이 들려줄 시나리오 대화(S34)
    check_access: Callable[[], None] | None = field(default=None, repr=False, compare=False)
    approval_sources: frozenset[str] = frozenset()


    @property
    def label(self):
        return f"그룹 DM ({self.id})" if self.live else f"#{self.name}"

    @property
    def limited(self):
        return bool(deployed() and self.account and self.account.team
                    and self.account.team != os.getenv("REROUTE_SLACK_HOME_TEAM_ID"))


def select(target: str, account: "Account | None" = None) -> Channel:
    target = target.strip().removeprefix("#")
    if "://" in target:
        try:
            link = urlsplit(target)
        except ValueError:
            raise ReadError("Slack 채널 링크를 확인해 주세요.") from None
        match = re.fullmatch(r"/(?:archives|client/[A-Z0-9]+)/([A-Z0-9-]+)/?", link.path)
        if link.scheme != "https" or not re.fullmatch(r"[\w-]+\.slack\.com", link.netloc) or not match:
            raise ReadError("Slack 채널 링크를 확인해 주세요.")
        if (deployed() and account and account.team and link.path.startswith("/client/")
                and link.path.split("/")[2] != account.team):
            raise ReadError("연결한 워크스페이스의 그룹 DM을 골라 주세요.")
        target = match[1]
    if not target or re.search(r"[\s,#]", target):
        raise ReadError("채널 이름이나 링크, ID 한 개를 알려 주세요.")
    if live_enabled():
        if not account:
            raise ReadError("먼저 내 Slack 계정을 연결해 주세요.")
        account.token_for(target)
        _adapter()
        return Channel(target, "그룹 DM", True, account)
    choices = [Channel(cid, name) for cid, name in EXAMPLES.items()]
    matches = [c for c in choices if target.casefold() in (c.name.casefold(), c.id.casefold())]
    if len(matches) != 1:
        if "://" in target or re.fullmatch(r"[CG][A-Z0-9]+", target):
            raise ReadError("예제 모드에서는 실제 방을 열 수 없어요. 연결이 설정된 화면에서 내 Slack 계정을 연결해 주세요.")
        raise ReadError("사용자가 선택한 그룹 DM 한 곳을 지정해 주세요.")
    return matches[0]


def _example(channel, state, position, start):
    """시작 뒤 생성되는 예제 대화. 시나리오에 정해 둔 대화가 있으면 그것을 쓴다. 실제 Slack과 연결하지 않는다."""
    texts = ("저녁 8시로 하자", "그래 저녁 8시로 하자!") if channel.id == "C-TRIP-JEJU" else ("내일 10시에 공항 카페에서 보자",) * 2
    talk = [(e.author, e.text) for e in channel.talk] or list(zip(("동행자A", "동행자B"), texts))
    if position >= len(talk):
        return [], position
    author, text = talk[position]
    eid = f"example-{channel.id}-{position}"
    return [Event(event_id=eid, source="slack", source_record_id=eid, type="channel_message",
                  trip_id=state.trip_id, channel=channel.id, author=author,
                  occurred_at=start + timedelta(seconds=position + 1), tz=state.tz, text=text)], position + 1


_slots = {}
_lock = Lock()


def _pace(team, method, stopped, approval):
    """외부 설치의 history·replies는 워크스페이스와 메서드별로 1분에 한 번이다."""
    while not stopped.is_set():
        with _lock:
            now = monotonic()
            remaining = _slots.get((team, method), 0) - now
            if remaining <= 0:
                for key in [k for k, until in _slots.items() if until <= now]:
                    del _slots[key]
                _slots[team, method] = now + 61
                return
        if approval:  # 승인 요청이 서버 잠금을 잡은 채 대기하지 않는다.
            raise _rate_limit(str(int(remaining) + 1))
        if stopped.wait(remaining):
            break
    raise ReadError("감지를 중지했어요.")


def read(channel: Channel, state, cursor, start: datetime, stopped, since: datetime | None = None, *,
         approval=False, verified: set[str] | None = None, context=frozenset()):
    """첫 성공 전까지 같은 시작점을 사용한다. 이후에는 처리한 위치부터 이어 읽는다."""
    if not channel.live:
        # 이전 대화를 선택하면 시작 5분 전 제안과 2분 전 합의를 한 번에 보여 준다.
        if since is not None and cursor is None:
            history = []
            for i, minutes in enumerate((5, 2)):
                at = start - timedelta(minutes=minutes)
                if at >= since:
                    rows, _ = _example(channel, state, i, start)
                    history.append(rows[0].model_copy(update={"occurred_at": at}))
            if history:
                return history, 2
        return _example(channel, state, cursor or 0, start)
    if not channel.account:
        raise _failure("no_permission")
    slack = _adapter()
    team = channel.account.team if deployed() else None
    limited = channel.limited

    def open_page(req, **kwargs):
        if limited:
            _pace(team, urlsplit(req.full_url).path, stopped, approval)
            if channel.check_access and not stopped.is_set():
                channel.check_access()  # 대기하는 사이 다른 서버에서 연결을 해제했을 수 있다.
        if stopped.is_set():
            raise ReadError("감지를 중지했어요.")
        try:
            return urllib.request.urlopen(req, **kwargs)
        except urllib.error.HTTPError as exc:
            if exc.code == 429:
                raise _rate_limit(exc.headers.get("Retry-After") if exc.headers else None) from None
            raise _failure(str(exc.code)) from None

    # Slack의 oldest는 해당 시각을 제외한다. 선택한 시작일의 자정은 포함한다.
    floor = start if since is None else since - timedelta(microseconds=1)
    initial = {"ts": f"{floor.timestamp():.6f}", "threads": {}}
    options = {}
    if verified is not None:
        options["verified"] = verified
    if limited:
        options["limit"] = 15
        if channel.approval_sources and verified is not None:
            options["approval_sources"] = channel.approval_sources
    if since is not None or context:
        options["history_floor"] = floor
    if context:
        options["context"] = context
    with TemporaryDirectory() as folder:
        path = Path(folder) / "cursor.json"
        slack.commit_cursor(channel.id, cursor or initial, path)
        try:
            events, nxt = slack.read_new(channel.id, channel.account.token_for(channel.id), state, cursor_path=path, opener=open_page, **options)
        except RuntimeError as exc:
            if "쪽 넘음" in str(exc):
                raise ReadError("대화가 너무 많아요. 조회 범위를 줄여 다시 시작해 주세요.") from None
            raise _failure(str(exc).rsplit(": ", 1)[-1]) from None
    if cursor is None and since is not None:
        # 오래된 글만 있거나 결과가 비어도 긴 기간을 반복 조회하지 않는다.
        nxt["ts"] = max(nxt["ts"], f"{start.timestamp():.6f}", key=float)
    return [e for e in events if e.occurred_at > floor], nxt
