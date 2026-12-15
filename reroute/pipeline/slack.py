"""슬랙 읽기 (#119): 예제 대화 파일(기본) 또는 슬랙 공식 API(읽기 전용) → 기존 Event(source="slack").

python -m reroute.pipeline.slack            # sample-data/chats/slack/ 예제 대화
python -m reroute.pipeline.slack --slack    # 시연 전용 워크스페이스 (SLACK_BOT_TOKEN, SLACK_CHANNEL 필요)

- 워크스페이스 내부용(custom) 앱의 봇 토큰만 쓴다. 권한은 읽기(channels:history, groups:history)뿐이고,
  봇을 초대한 채널만 읽힌다. 마켓플레이스 밖 배포 앱은 2025-05-29부터 대화 읽기 횟수가 제한된다(내부용 앱 제외).
- 마지막으로 읽은 메시지 시각을 runs/slack/cursor.json에 두고 그 뒤 메시지만 가져온다(서버 없이 주기적 읽기).
  처음 읽을 때는 최근 24시간만 본다. 커서는 메시지를 다 처리한 뒤에 옮긴다(도중에 실패하면 다음에 다시 읽음).
- 아직 못 하는 것: 스레드 답글(conversations.replies), 요청 한도(429)는 실패로 알리고 다음 실행에 다시 읽는다.
- 바꾼 Event는 실행기의 슬랙 분기 그대로 channel_filter(#28 → #119 감지)로만 간다. AI는 부르지 않는다.
- 출력·기록에 토큰과 버린 메시지 원문을 남기지 않는다.
"""

import argparse
import html
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from reroute.gates import channel_filter
from reroute.tools.loader import DATA, ROOT, load_trip_state
from reroute.types import Event, TripState

CHATS = DATA / "chats" / "slack"
CURSOR = ROOT / "runs" / "slack" / "cursor.json"  # runs/는 git에 안 올라간다
API = "https://slack.com/api/conversations.history"
MAX_PAGES = 20
FIRST_LOOKBACK = timedelta(hours=24)  # 커서가 없을 때 처음 읽는 범위: 채널 전체 기록을 읽지 않게
SKIP_SUBTYPES = {"channel_join", "channel_leave", "bot_message", "message_deleted", "message_changed"}


def load_examples(folder: Path = CHATS) -> list[dict]:
    """예제 대화 파일들 → [{channel, users, messages}]."""
    return [json.loads(p.read_text(encoding="utf-8")) for p in sorted(folder.glob("*.json"))]


def fetch(channel: str, token: str, oldest: str | None = None, opener=urllib.request.urlopen) -> list[dict]:
    """슬랙 공식 API로 oldest 이후 메시지(오래된 순). 실패하면 사유와 함께 에러."""
    messages, page = [], None
    for _ in range(MAX_PAGES):  # 새 메시지가 한 번에 200개를 넘어도 건너뛰지 않게 끝까지 넘긴다
        params = {"channel": channel, "limit": "200", **({"oldest": oldest} if oldest else {}),
                  **({"cursor": page} if page else {})}
        request = urllib.request.Request(f"{API}?{urllib.parse.urlencode(params)}",
                                         headers={"Authorization": f"Bearer {token}"})
        try:
            with opener(request, timeout=10) as response:
                data = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:  # 429 등. 토큰은 메시지에 넣지 않는다
            wait = exc.headers.get("Retry-After") if exc.headers else None
            raise RuntimeError(f"슬랙 읽기 실패: HTTP {exc.code}" + (f", {wait}초 뒤 다시" if wait else "")) from None
        if not data.get("ok"):
            raise RuntimeError(f"슬랙 읽기 실패: {data.get('error', 'unknown')}")  # 토큰은 메시지에 넣지 않는다
        messages += data.get("messages", [])
        page = (data.get("response_metadata") or {}).get("next_cursor")
        if not data.get("has_more") or not page:
            break
    else:
        raise RuntimeError(f"슬랙 읽기 중단: {MAX_PAGES}쪽 넘음")  # 커서를 옮기지 않아 다음에 이어 읽는다
    return sorted(messages, key=lambda m: float(m["ts"]))


def to_events(messages: list[dict], channel: str, state: TripState, users: dict[str, str] | None = None,
              after: str | None = None) -> list[Event]:
    """슬랙 메시지 → Event. 시스템 메시지·봇·빈 글과 after(ts) 이전 메시지는 뺀다."""
    users = users or {}
    events = []
    for m in messages:
        if m.get("subtype") in SKIP_SUBTYPES or m.get("bot_id") or not (m.get("text") or "").strip():
            continue
        if after is not None and float(m["ts"]) <= float(after):
            continue
        events.append(Event(
            event_id=f"SLK-{m['ts']}", source="slack", source_record_id=f"{channel}/{m['ts']}",
            trip_id=state.trip_id, type="channel_message", tz=state.tz,
            occurred_at=datetime.fromtimestamp(float(m["ts"]), UTC).astimezone(ZoneInfo(state.tz)),
            channel=channel, author=users.get(m.get("user"), "동행자"), text=plain(m["text"]),
        ))
    return events


def plain(text: str) -> str:
    """슬랙 표기(<@U123>, <tel:…|010-…>, <https://…|글자>, &lt;)를 사람이 읽는 글로. 전화번호도 글자로 드러나 민감 정보 규칙에 걸린다."""
    text = re.sub(r"<@[A-Z0-9]+>", "@동행자", text)
    text = re.sub(r"<[^<>|]+\|([^<>]+)>", r"\1", text)
    text = re.sub(r"<([^<>]+)>", r"\1", text)
    return html.unescape(text)


def read_cursor(path: Path = CURSOR) -> dict[str, str]:
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def save_cursor(cursor: dict[str, str], path: Path = CURSOR) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(cursor, ensure_ascii=False, indent=1), encoding="utf-8")


def read_new(channel: str, token: str, state: TripState, cursor_path: Path = CURSOR, opener=urllib.request.urlopen,
             users: dict[str, str] | None = None, now: datetime | None = None) -> tuple[list[Event], str | None]:
    """(마지막으로 읽은 뒤의 새 메시지 Event, 다 처리하면 저장할 다음 커서). 커서는 여기서 옮기지 않는다."""
    last = read_cursor(cursor_path).get(channel)
    oldest = last or f"{((now or datetime.now(UTC)) - FIRST_LOOKBACK).timestamp():.6f}"
    messages = fetch(channel, token, oldest, opener=opener)
    events = to_events(messages, channel, state, users, after=oldest)
    return events, (messages[-1]["ts"] if messages else None)


def commit_cursor(channel: str, ts: str | None, cursor_path: Path = CURSOR) -> None:
    """메시지를 다 처리한 뒤 호출: 그 시각 이후부터 다음에 읽는다."""
    if ts:
        cursor = read_cursor(cursor_path)
        cursor[channel] = ts
        save_cursor(cursor, cursor_path)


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
    args = parser.parse_args(argv)
    state = load_trip_state()
    next_ts = channel = None
    if args.slack:
        from dotenv import load_dotenv  # .env.example대로 .env에 둔 토큰·채널을 읽는다

        load_dotenv(ROOT / ".env")
        token, channel = os.environ.get("SLACK_BOT_TOKEN"), os.environ.get("SLACK_CHANNEL")
        if not token or not channel:
            print(".env에 SLACK_BOT_TOKEN과 SLACK_CHANNEL이 필요합니다")
            return 1
        events, next_ts = read_new(channel, token, state)
    else:
        events = [e for chat in load_examples() for e in to_events(chat["messages"], chat["channel"], state,
                                                                    chat.get("users"))]
    for row in summarize(events, state):
        print(json.dumps(row, ensure_ascii=False))
    if channel:
        commit_cursor(channel, next_ts)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
