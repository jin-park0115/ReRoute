"""#161. 사용자가 선택한 그룹 DM 한 곳만 읽는다. 실제 수신과 필터는 #141을 재사용한다."""

import os
import re
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from reroute.types import Event

if TYPE_CHECKING:
    from reroute.pipeline.slack_oauth import Account

EXAMPLES = {"C-TRIP-JEJU": "제주여행", "C-AIRPORT": "공항픽업"}


class ReadError(Exception):
    """오류 원문·토큰은 응답이나 실행 기록으로 넘기지 않는다."""

    def __init__(self, message, retry=None):
        super().__init__(message)
        self.retry = retry


def _rate_limit(value):
    seconds = int(value) if value and value.isdecimal() and len(value) < 10 else 60
    return ReadError("Slack 요청 한도에 도달했어요. 잠시 후 다시 확인할게요.", max(1, seconds))


def _failure(code):
    if code in ("invalid_auth", "not_authed", "token_expired", "token_revoked", "account_inactive", "401"):
        return ReadError("Slack 인증을 확인해 주세요.")
    if code in ("missing_scope", "channel_not_found", "not_in_channel", "no_permission", "restricted_action", "403"):
        return ReadError("그룹 DM 참여 여부와 읽기 권한을 확인해 주세요.")
    return ReadError("Slack 연결에 실패했어요. 다시 확인할게요.", 30)


def live_enabled():
    return (os.getenv("REROUTE_SLACK_LIVE") == "1" and os.getenv("REROUTE_PUBLIC") != "1"
            and not os.getenv("RENDER_EXTERNAL_URL"))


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


    @property
    def label(self):
        return f"그룹 DM ({self.id})" if self.live else f"#{self.name}"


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
        raise ReadError("사용자가 선택한 그룹 DM 한 곳을 지정해 주세요.")
    return matches[0]


def _example(channel, state, position, start):
    """시작 뒤 생성되는 예제 두 건. 실제 Slack과 연결하지 않는다."""
    texts = (("저녁 8시로 하자", "그래 저녁 8시로 하자!") if channel.id == "C-TRIP-JEJU"
             else ("내일 10시에 공항 카페에서 보자",) * 2)
    if position >= len(texts):
        return [], position
    eid = f"example-{channel.id}-{position}"
    return [Event(event_id=eid, source="slack", source_record_id=eid, type="channel_message",
                  trip_id=state.trip_id, channel=channel.id, author=("동행자A", "동행자B")[position],
                  occurred_at=start + timedelta(seconds=position + 1), tz=state.tz, text=texts[position])], position + 1


def example_change(event, state, rows, proof):
    """#141이 없는 개발 환경에서만 예제 두 쌍의 감지 결과를 재생한다."""
    if event.channel not in EXAMPLES or not event.event_id.startswith(f"example-{event.channel}-"):
        return
    dinner = event.channel == "C-TRIP-JEJU"
    item = next((i for i in state.items if i.type == "appointment" and "저녁" in getattr(i, "name", "")), None)
    if dinner and not item:
        return
    day = event.occurred_at.astimezone(ZoneInfo(state.tz)) + timedelta(days=0 if dinner else 1)
    after = day.replace(hour=20 if dinner else 10, minute=0, second=0, microsecond=0)
    proof["quote"] = "저녁 8시로 하자" if dinner else "10시에"
    rows.append({"event_id": event.event_id, "change": "changed" if dinner else "new",
                 "status": "confirmed" if event.event_id.endswith("-1") else "proposed",
                 "item_id": item.id if dinner else None, "item": item.name if dinner else "공항 카페",
                 "after": after.isoformat(), "who": event.author})


def read(channel: Channel, state, cursor, start: datetime, stopped, since: datetime | None = None):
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

    def open_page(req, **kwargs):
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
    if cursor is None and since is not None:
        # #141은 now - FIRST_LOOKBACK으로 스레드 원글의 하한만 정한다.
        # 첫 조회에서만 그 하한을 넓히고 이후에는 기본 24시간을 사용한다.
        options["now"] = min(datetime.now(UTC), floor + slack.FIRST_LOOKBACK)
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
