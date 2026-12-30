"""슬랙 읽기 (#119): 예제 대화 파일(기본) 또는 슬랙 공식 API(읽기 전용) → 기존 Event(source="slack").

python -m reroute.pipeline.slack            # sample-data/chats/slack/ 예제 대화
python -m reroute.pipeline.slack --slack    # 시연 전용 워크스페이스 (SLACK_BOT_TOKEN, SLACK_CHANNEL 필요)

- 별도 CLI는 워크스페이스 내부용 앱의 봇 토큰만 쓴다. 권한은 읽기(channels:history, groups:history)뿐이고,
  봇을 초대한 채널만 읽힌다. 마켓플레이스 밖 배포 앱은 2025-05-29부터 대화 읽기 횟수가 제한된다(내부용 앱 제외).
- 마지막으로 읽은 메시지 시각을 runs/slack/cursor.json에 두고 그 뒤 메시지만 가져온다(서버 없이 주기적 읽기).
  처음 읽을 때는 최근 24시간만 본다. 커서는 메시지를 다 처리한 뒤에 옮긴다(도중에 실패하면 다음에 다시 읽음).
- 스레드 답글은 conversations.replies로 따로 읽는다. 매번 최근 24시간 글을 다시 훑어 답글이 달린 첫 글을 찾고,
  최근 24시간 안의 스레드는 답글을 다시 받아 마지막으로 읽은 시각(쓴 시각·고친 시각 중 늦은 것) 뒤의 것만 처리한다
  (나중에 달린 답글도, 고친 답글도 놓치지 않음. 24시간보다 오래된 스레드는 읽지 않는다).
- 메시지 시각은 고친 메시지면 고친 시각이다(순서·"내일" 같은 상대 날짜 계산 모두).
- 말한 사람은 이름 대신 이름표로: 사용자 목록에 있으면 그 이름표, 없으면 사용자 ID로 만든 짧은 이름표(동행자-xxxx).
- 요청 한도(429)는 실패로 알리고, 커서를 옮기지 않아 다음 실행에 다시 읽는다.
- 바꾼 Event는 실행기의 슬랙 분기 그대로 channel_filter(#28 → #119 감지)로만 간다. AI는 부르지 않는다.
- 출력·기록에 토큰과 버린 메시지 원문을 남기지 않는다.
- 감지 목록(runs/slack/changes.json)은 여행 마지막 일정 다음 날이 지나면 지운다. 슬랙을 읽기 전에 확인해서,
  읽기가 실패해도 지우고, 끝난 여행은 더 읽지 않는다. --forget으로 바로 지울 수 있다.
"""

import argparse
import hashlib
import html
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, datetime, timedelta
from pathlib import Path
from time import monotonic
from zoneinfo import ZoneInfo

from reroute.gates import channel_filter
from reroute.pipeline.slack_source import ApprovalChanged
from reroute.tools.loader import DATA, ROOT, load_trip_state
from reroute.tools.timeutil import parse_aware
from reroute.types import Event, TripState

CHATS = DATA / "chats" / "slack"
CURSOR = ROOT / "runs" / "slack" / "cursor.json"  # runs/는 git에 안 올라간다
# 실행마다 감지 목록(원문 제외)을 이어받아야 다음 실행에서도 "같은 변화 1건"·"30분 더 늦게"가 맞다
CHANGES = ROOT / "runs" / "slack" / "changes.json"
ENV_FILE = ROOT / ".env"
API = "https://slack.com/api/conversations.history"
REPLIES_API = "https://slack.com/api/conversations.replies"
MAX_PAGES = 20
EXTERNAL_PAGE_SIZE = 15
FIRST_LOOKBACK = timedelta(hours=24)  # 커서가 없을 때 처음 읽는 범위: 채널 전체 기록을 읽지 않게
# 사람이 쓴 대화만: 채널 주제·이름 바꾸기·고정 같은 시스템 메시지는 읽지 않는다
CHAT_SUBTYPES = {None, "thread_broadcast", "file_share", "me_message"}


def load_examples(folder: Path = CHATS) -> list[dict]:
    """예제 대화 파일들 → [{channel, users, messages}]."""
    return [json.loads(p.read_text(encoding="utf-8")) for p in sorted(folder.glob("*.json"))]


def fetch(channel: str, token: str, oldest: str | None = None, opener=urllib.request.urlopen, *, limit=200, check=None) -> list[dict]:
    """슬랙 공식 API로 oldest 이후 메시지(오래된 순). 실패하면 사유와 함께 에러."""
    return _pages(API, {"channel": channel, **({"oldest": oldest} if oldest else {})}, token, opener, limit, check)


def fetch_replies(channel: str, token: str, thread_ts: str, oldest: str, opener=urllib.request.urlopen, *,
                  limit=200, check=None) -> list[dict]:
    """스레드 답글 중 oldest 이후 것(첫 글 제외, 오래된 순)."""
    replies = _pages(REPLIES_API, {"channel": channel, "ts": thread_ts, "oldest": oldest}, token, opener, limit, check)
    return [m for m in replies if m["ts"] != thread_ts and float(m["ts"]) > float(oldest)]


def _merge_page_message(first: dict, second: dict) -> dict:
    """본문 수정과 답글 추가는 서로 다른 시각에 일어날 수 있다."""
    body = second if _stamp(second) > _stamp(first) else first
    thread = max((first, second), key=lambda m: (
        float(m.get("latest_reply") or 0), m.get("reply_count") or 0, m.get("thread_ts") == m["ts"],
    ))
    return {**body, **{key: thread[key] for key in ("reply_count", "latest_reply", "thread_ts") if key in thread}}


def _page(url, params, token, opener):
    request = urllib.request.Request(f"{url}?{urllib.parse.urlencode(params)}",
                                     headers={"Authorization": f"Bearer {token}"})
    try:
        with opener(request, timeout=10) as response:
            data = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:  # 429 등. 토큰은 메시지에 넣지 않는다
        wait = exc.headers.get("Retry-After") if exc.headers else None
        raise RuntimeError(f"슬랙 읽기 실패: HTTP {exc.code}" + (f", {wait}초 뒤 다시" if wait else "")) from None
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise RuntimeError(f"슬랙 읽기 실패: 연결 안 됨({type(exc).__name__})") from None
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise RuntimeError("슬랙 읽기 실패: 응답이 JSON이 아님") from None
    except ValueError:  # 토큰에 줄바꿈 등이 섞인 헤더 오류. 원래 메시지에 토큰이 들어 있어 버린다
        raise RuntimeError("슬랙 읽기 실패: 토큰 형식이 이상함(공백·줄바꿈 확인)") from None
    if not isinstance(data, dict):
        raise RuntimeError("슬랙 읽기 실패: 응답 형식이 다름")  # noqa: TRY004
    if not data.get("ok"):
        raise RuntimeError(f"슬랙 읽기 실패: {data.get('error', 'unknown')}")  # 토큰은 메시지에 넣지 않는다
    return data


def _versions(data):
    """승인 확인 한 번 동안만 메시지 버전과 답글 변화를 비교한다. 원문·토큰은 남기지 않는다."""
    if not isinstance(data.get("messages"), list):
        raise ApprovalChanged
    rows = []
    for m in data["messages"]:
        if not isinstance(m, dict) or not m.get("ts"):
            raise ApprovalChanged
        rows.append((m["ts"], _message_id(m), m.get("user"), m.get("thread_ts"), m.get("reply_count"), m.get("latest_reply")))
    more = bool((data.get("response_metadata") or {}).get("next_cursor"))
    if not more and data.get("has_more"):
        raise ApprovalChanged
    return rows, more


class _ApprovalPages:
    """외부 설치의 분당 호출 제한으로 대기했다면 근거가 있는 쪽과 최신 쪽만 재검사한다."""

    def __init__(self, sources):
        self.sources = sources
        self.methods = set()
        self.threads = set()
        self.started = monotonic()
        self.waited = False
        self.pages = []
        self.last = None

    def record(self, url, params, data):
        self.waited |= url in self.methods
        self.methods.add(url)
        self.last = params
        rows, more = _versions(data)
        evidence = any(row[1] in self.sources for row in rows)
        # history는 최신순, replies는 오래된 순이다.
        if url == REPLIES_API and evidence:
            self.threads.add(params["ts"])
        newest = "cursor" not in params if url == API else not more and params["ts"] in self.threads
        if evidence or newest:
            self.pages.append((url, params, (rows, more)))

    def verify(self, token, opener):
        if not self.waited and monotonic() - self.started < 45:
            return []
        # 마지막 응답은 방금 받았다. 나머지는 최신 채널 글이 맨 마지막에 오도록 확인한다.
        for url, params, versions in reversed(self.pages):
            if params is self.last:
                continue
            data = _page(url, params, token, opener)
            current = _versions(data)
            if current == versions:
                continue
            if url != API or "cursor" in params:
                raise ApprovalChanged
            # 최신 페이지 맨 앞에 추가된 새 글은 기존 판정 경로에서 읽는다.
            # 페이지가 밀리면 한 쪽 더 읽어 원래 보였던 동의의 수정·삭제까지 확인한다.
            old, more = versions
            rows, has_next = current
            if not old or not rows or float(rows[0][0]) <= float(old[0][0]):
                raise ApprovalChanged
            offset = next((i for i, row in enumerate(rows) if row == old[0]), None)
            if not offset:
                raise ApprovalChanged
            previous = rows[offset:]
            if len(previous) < len(old) and has_next:
                cursor = data["response_metadata"]["next_cursor"]
                extra, has_next = _versions(_page(url, {**params, "cursor": cursor}, token, opener))
                previous += extra
            if previous[:len(old)] != old or more != (len(previous) > len(old) or has_next):
                raise ApprovalChanged
            added = data["messages"][:offset]
            if any(float(m["ts"]) <= float(old[0][0]) or m.get("reply_count") or m.get("latest_reply") for m in added):
                raise ApprovalChanged
            return added
        return []


def _pages(url: str, base: dict, token: str, opener, limit=200, check=None) -> list[dict]:
    messages, page = {}, None
    cursors = set()
    stalled = 0
    while True:
        params = {**base, "limit": str(limit), **({"cursor": page} if page else {})}
        data = _page(url, params, token, opener)
        if check:
            check.record(url, params, data)
        before = len(messages)
        for m in data.get("messages", []):
            if not isinstance(m, dict) or not (ts := m.get("ts")):
                continue
            messages[ts] = _merge_page_message(messages[ts], m) if ts in messages else m
        page = (data.get("response_metadata") or {}).get("next_cursor")
        if not page:  # 다음 쪽 커서가 있으면 has_more 표시와 상관없이 끝까지 읽는다
            if data.get("has_more"):
                raise RuntimeError("슬랙 읽기 실패: 다음 쪽 정보 누락")
            break
        # 외부 설치는 15건씩 읽으므로 전체 쪽수 대신 반복 응답과 진행 없는 조회를 막는다.
        stalled = stalled + 1 if len(messages) == before else 0
        if not isinstance(page, str) or page in cursors or stalled >= MAX_PAGES:
            raise RuntimeError("슬랙 읽기 실패: 다음 쪽을 확인할 수 없음")
        cursors.add(page)
        if limit != EXTERNAL_PAGE_SIZE and len(cursors) >= MAX_PAGES:
            raise RuntimeError(f"슬랙 읽기 중단: {MAX_PAGES}쪽 넘음")
    return sorted(messages.values(), key=lambda m: float(m["ts"]))


def _message_id(m: dict) -> str | None:
    """삭제 표시·시스템 글은 근거가 아니다. 같은 글도 수정 버전이 다르면 다른 근거다."""
    if m.get("subtype") not in CHAT_SUBTYPES or m.get("bot_id") or not (m.get("text") or "").strip():
        return None
    edited = (m.get("edited") or {}).get("ts")
    return f"SLK-{m['ts']}" + (f"-e{edited}" if edited else "")


def to_events(messages: list[dict], channel: str, state: TripState, users: dict[str, str] | None = None,
              after: str | None = None) -> list[Event]:
    """슬랙 메시지 → Event. 시스템 메시지·봇·빈 글과 after(ts) 이전 메시지는 뺀다."""
    users = users or {}
    events = []
    for m in messages:
        event_id = _message_id(m)
        if not event_id:
            continue
        if after is not None and float(m["ts"]) <= float(after):
            continue
        uid = m.get("user")
        alias = users.get(uid) or (f"동행자-{hashlib.sha256(f'{state.trip_id}/{uid}'.encode()).hexdigest()[:4]}"
                                   if uid else channel_filter.UNKNOWN_AUTHOR)
        events.append(Event(
            event_id=event_id,
            source="slack", source_record_id=f"{channel}/{m['ts']}",
            trip_id=state.trip_id, type="channel_message", tz=state.tz,
            occurred_at=datetime.fromtimestamp(_stamp(m), UTC).astimezone(ZoneInfo(state.tz)),
            channel=channel, author=alias, text=plain(m["text"]),
            # 스레드 답글이면 원글(source_record_id 형식). 대답("ㅇㅋ")은 같은 대화의 제안에만 잇는다
            **({"thread": f"{channel}/{m['thread_ts']}"} if m.get("thread_ts") not in (None, m["ts"]) else {}),
        ))
    return events


def _stamp(m: dict) -> float:
    """메시지의 시각: 고친 메시지면 고친 시각(그 뒤의 말보다 먼저 처리되지 않게)."""
    return max(float(m["ts"]), float((m.get("edited") or {}).get("ts") or 0))


def plain(text: str) -> str:
    """슬랙 표기(<@U123>, <tel:…|010-…>, <https://…|글자>, &lt;)를 사람이 읽는 글로. 전화번호도 글자로 드러나 민감 정보 규칙에 걸린다."""
    text = re.sub(r"<@[A-Z0-9]+(?:\|[^<>]*)?>", "@동행자", text)  # <@U123|김민지>의 이름도 남기지 않는다
    text = re.sub(r"<[^<>|]+\|([^<>]+)>", r"\1", text)
    text = re.sub(r"<([^<>]+)>", r"\1", text)
    return html.unescape(text)


def read_cursor(path: Path | None = None) -> dict:
    path = path or CURSOR
    if not path.exists():
        return {}
    try:
        cursor = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        cursor = None
    if not isinstance(cursor, dict):
        raise RuntimeError(f"커서 파일이 깨졌습니다({path.name}). 지우면 최근 24시간부터 다시 읽습니다")  # noqa: TRY004
    return cursor


def save_cursor(cursor: dict, path: Path | None = None) -> None:
    path = path or CURSOR
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(cursor, ensure_ascii=False, indent=1), encoding="utf-8")


def read_new(channel: str, token: str, state: TripState, cursor_path: Path | None = None, opener=urllib.request.urlopen,
             users: dict[str, str] | None = None, now: datetime | None = None, *, limit=200,
             verified: set[str] | None = None, history_floor: datetime | None = None,
             context: frozenset[str] = frozenset(), approval_sources: frozenset[str] = frozenset()) -> tuple[list[Event], dict]:
    """(마지막으로 읽은 뒤의 새 메시지·스레드 답글 Event, 다 처리하면 저장할 다음 커서). 커서는 여기서 옮기지 않는다."""
    saved = read_cursor(cursor_path)
    recent = ((now or datetime.now(UTC)) - FIRST_LOOKBACK).timestamp()
    oldest = saved.get(channel) or f"{recent:.6f}"
    # 기본 조회는 최근 24시간과 아직 읽지 않은 글을 포함한다.
    window = min(float(oldest), recent)
    since = keep_since = recent
    if history_floor is not None:
        # 첫 조회의 커서는 선택한 시작일이다. 승인 때는 근거 원글부터 답글과 이후 대화를 확인한다.
        keep_since = history_floor.timestamp()
        window = keep_since if verified is not None else max(keep_since, window)
        since = window
    if context:
        # 중단 직전의 제안에 달린 답글을 잇기 위해 첫 복구 조회에서만 원글을 함께 읽는다.
        window = since = max(keep_since, min(window, min(float(k.split("-")[1]) for k in context) - 0.000001))
    check = _ApprovalPages(approval_sources) if approval_sources else None
    options = {"check": check} if check else {}
    messages = fetch(channel, token, f"{window:.6f}", opener=opener, limit=limit, **options)
    history = {m["ts"]: m for m in messages}
    # 정기 조회에서 빠진 이전 스레드도 승인 시 같은 답글을 새 글로 세지 않게 커서를 둔다.
    # 특정 카드의 재확인 범위가 짧아져도 다른 카드의 답글 커서는 유지한다.
    known = {t: seen for t, seen in saved.get(f"{channel}#threads", {}).items()
             if verified is not None or float(t) >= keep_since}
    # 여러 쪽을 읽는 도중에 작성된 답글보다 먼저 수정된 앞쪽 답글도 다음에 확인한다.
    scans = {t: at for t, at in saved.get(f"{channel}#scans", {}).items() if t in known}
    # 뒤쪽 페이지의 수정 시각으로 아직 보지 못한 앞쪽 새 글을 건너뛰지 않는다.
    known_edits = saved.get(f"{channel}#edits", {})
    edits = {ts: at for ts, at in known_edits.items() if verified is not None or float(ts) >= keep_since}

    def unseen(row, seen):
        stamp = _stamp(row)
        return stamp > float(seen) and (stamp > float(known_edits.get(row["ts"], 0)) or _message_id(row) in context)

    def remember_edits(rows, through):
        """작성 시각이 따라잡을 때까지만 글별로 마지막 수정 시각을 보관한다."""
        for row in rows:
            ts = row["ts"]
            if edited := (row.get("edited") or {}).get("ts"):
                edits[ts] = max(edited, edits.get(ts, edited), key=float)
            boundary = min(float(through), scans.get(row.get("thread_ts"), float(through)))
            if ts in edits and float(edits[ts]) <= boundary:
                del edits[ts]

    threads, replies = dict(known), []
    for m in messages:
        has_replies = m.get("reply_count") or m.get("latest_reply") or m.get("thread_ts") == m["ts"]
        if not has_replies or float(m["ts"]) < since:
            continue  # 답글 없는 글, 이번 조회 범위보다 오래된 스레드
        seen = known.get(m["ts"], m["ts"])
        threads[m["ts"]] = seen
        # 고친 답글은 latest_reply가 그대로라, 최근 스레드는 답글을 매번 다시 받아 쓴·고친 시각으로 거른다
        started = (now or datetime.now(UTC)).timestamp()
        replies_page = fetch_replies(channel, token, m["ts"], m["ts"], opener=opener, limit=limit, **options)
        # 채널에도 공유한 답글은 두 API 중 최신 판 하나만 판정·검증한다.
        for i, row in enumerate(replies_page):
            if row["ts"] in history:
                history[row["ts"]] = replies_page[i] = _merge_page_message(history[row["ts"]], row)
        if verified is not None:
            verified.update(key for r in replies_page if r.get("user") and (key := _message_id(r)))
        edit_floor = scans.pop(m["ts"], seen)
        got = [r for r in replies_page if unseen(r, edit_floor if r.get("edited") else seen)]
        # 채널에서 먼저 읽은 공유 답글은 재생하지 않는다. 앞쪽 페이지에서 빠졌던 수정만 예외다.
        replies += [r for r in got if r["ts"] not in history or _stamp(r) <= float(seen)]
        if context:
            replies += [r for r in replies_page if _stamp(r) <= float(seen) and _message_id(r) in context]
        if got:
            threads[m["ts"]] = max([seen] + [r["ts"] for r in got], key=float)
        if started < float(threads[m["ts"]]):
            scans[m["ts"]] = started
        remember_edits(replies_page, threads[m["ts"]])
    if check:
        for message in check.verify(token, opener):
            history[message["ts"]] = message
    if verified is not None:
        verified.update(key for m in history.values() if m.get("user") and (key := _message_id(m)))
    # 새 글. 단, 지난 실행에서 스레드 답글로 이미 읽은 '채널에도 보내기' 답글은 빼고
    fresh = [m for m in history.values() if unseen(m, oldest)
             and not (m.get("thread_ts") not in (None, m["ts"])
                      and _stamp(m) <= float(known.get(m["thread_ts"], 0)))]
    previous = [m for m in history.values() if _message_id(m) in context and _stamp(m) <= float(oldest)] if context else []
    merged = sorted({r["ts"]: r for r in previous + fresh + replies}.values(), key=_stamp)
    events = to_events(merged, channel, state, users)
    # 원글·스레드별 작성 시각만 전진한다. 그보다 늦은 수정본은 따로 기억한다.
    stamps = [m["ts"] for m in fresh]
    newest = max(stamps + ([saved[channel]] if saved.get(channel) else []), key=float, default=None)
    remember_edits(history.values(), newest or oldest)
    nxt = {"ts": newest, "threads": threads}
    if scans:
        nxt["scans"] = scans
    if edits:
        nxt["edits"] = edits
    return events, nxt


def commit_cursor(channel: str, nxt: dict | str | None, cursor_path: Path | None = None) -> None:
    """메시지를 다 처리한 뒤 호출: 그 뒤부터 다음에 읽는다."""
    if isinstance(nxt, str):
        nxt = {"ts": nxt, "threads": {}}
    if not nxt:
        return
    cursor = read_cursor(cursor_path)
    if nxt.get("ts"):
        cursor[channel] = nxt["ts"]
    for key in ("threads", "edits", "scans"):
        if nxt.get(key):
            cursor[f"{channel}#{key}"] = nxt[key]
        else:
            cursor.pop(f"{channel}#{key}", None)
    save_cursor(cursor, cursor_path)


KEEP_AFTER_TRIP = timedelta(days=1)  # 여행 마지막 일정 다음 날까지만 감지 목록을 둔다


def trip_end(state: TripState) -> datetime | None:
    """여행의 마지막 시각: 일정 항목 중 가장 늦은 것. 확정된 변경이 더 늦으면 그 시각(최대 하루까지)."""
    span = channel_filter.trip_span(state)
    times = [span[1]] if span else []
    # 잘못 읽은 단서 하나로 보관 기간이 길어지지 않게 확정된 변경만, 그것도 최대 하루까지
    moved = [parse_aware(c["after"]) for c in channel_filter.changes(state)
             if c.get("after") and c.get("status") == "confirmed"]
    if span and moved:
        times.append(min(max(moved), span[1] + KEEP_AFTER_TRIP))
    return max(times) if times else None


def forget_changes(trip_id: str, path: Path | None = None) -> int:
    """이 여행의 감지 목록(모든 채널)을 지운다. 지운 건수."""
    path = path or CHANGES
    saved = load_changes(path)
    mine = [k for k in saved if k.split("/", 1)[0] == trip_id]
    count = sum(len(saved.pop(k)) for k in mine)
    if mine:
        path.write_text(json.dumps(saved, ensure_ascii=False, indent=1), encoding="utf-8")
    return count


def load_changes(path: Path | None = None) -> dict[str, list[dict]]:
    """{여행/채널: 감지 목록}. 깨졌으면 알려 준다(지우면 감지 목록 없이 다시 시작)."""
    path = path or CHANGES
    if not path.exists():
        return {}
    try:
        saved = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        saved = None
    if not isinstance(saved, dict) or not all(isinstance(v, list) and all(_record_ok(r) for r in v) for v in saved.values()):
        raise RuntimeError(f"감지 목록 파일이 깨졌습니다({path.name}). 지우면 감지 목록 없이 다시 시작합니다")
    return saved


_RECORD_KEYS = {"event_id", "change", "status", "item_id", "after"}


def _record_ok(row) -> bool:
    """감지 목록 한 건의 모양: 감지기가 읽는 칸이 다 있고 시각은 ISO 형식."""
    if not isinstance(row, dict) or not _RECORD_KEYS <= row.keys():
        return False
    try:
        return all(row.get(k) is None or bool(parse_aware(row[k])) for k in ("before", "after"))
    except (TypeError, ValueError):
        return False


def summarize(events: list[Event], state: TripState) -> list[dict]:
    """메시지마다 필터·감지 결과. 버린 메시지는 원문 없이 사유만."""
    rows = []
    for event in events:
        d = channel_filter.handle(event, state)
        row = {"event_id": event.event_id, "decision": d.decision, "reason": d.reason}
        if d.schedule_change:
            row["schedule_change"] = d.schedule_change.model_dump(mode="json", exclude={"quote"})
        rows.append(row)
    return rows


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="슬랙 대화 → 일정 변화 감지(#119). 기본은 예제 대화 파일")
    parser.add_argument("--slack", action="store_true", help="시연 워크스페이스에서 새 메시지 읽기(SLACK_BOT_TOKEN)")
    parser.add_argument("--forget", action="store_true", help="이 여행의 감지 목록(runs/slack/changes.json)을 지운다")
    args = parser.parse_args(argv)
    state = load_trip_state()
    if args.forget:
        print(f"감지 목록 {forget_changes(state.trip_id)}건을 지웠습니다")
        return 0
    next_ts = channel = None
    if args.slack:
        # 보관 기간 확인은 슬랙을 읽기 전에: 토큰·네트워크가 실패해도 만료된 감지 목록(사유 포함)은 지운다
        mine = [c for k, rows in load_changes().items() if k.startswith(f"{state.trip_id}/") for c in rows]
        channel_filter.changes(state).extend(mine)
        end = trip_end(state)
        channel_filter.changes(state).clear()
        if end is not None and datetime.now(UTC) >= end + KEEP_AFTER_TRIP:
            print(f"여행이 끝나 감지 목록 {forget_changes(state.trip_id)}건을 지웠습니다. 끝난 여행의 대화는 더 읽지 않습니다")
            return 0
        from dotenv import load_dotenv  # .env.example대로 .env에 둔 토큰·채널을 읽는다

        load_dotenv(ENV_FILE)
        # 끝의 줄바꿈은 지운다(값에 섞이면 헤더 오류 메시지에 토큰이 그대로 찍힌다)
        token, channel = ((os.environ.get(k) or "").strip() or None for k in ("SLACK_BOT_TOKEN", "SLACK_CHANNEL"))
        if not token or not channel:
            print(".env에 SLACK_BOT_TOKEN과 SLACK_CHANNEL이 필요합니다")
            return 1
        events, next_ts = read_new(channel, token, state)
        key = f"{state.trip_id}/{channel}"  # 여행·채널마다 따로: 다른 채널의 같은 말을 중복으로 보지 않게
        saved = load_changes()
        channel_filter.changes(state).extend(saved.get(key, []))
    else:
        events = [e for chat in load_examples() for e in to_events(chat["messages"], chat["channel"], state,
                                                                    chat.get("users"))]
    for row in summarize(events, state):
        print(json.dumps(row, ensure_ascii=False))
    if channel:
        saved[key] = channel_filter.changes(state)
        CHANGES.parent.mkdir(parents=True, exist_ok=True)
        CHANGES.write_text(json.dumps(saved, ensure_ascii=False, indent=1), encoding="utf-8")
        commit_cursor(channel, next_ts)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
