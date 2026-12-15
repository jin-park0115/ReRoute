"""슬랙 읽기 (#119): 예제 대화 파일(기본) 또는 슬랙 공식 API(읽기 전용) → 기존 Event(source="slack").

python -m reroute.pipeline.slack            # sample-data/chats/slack/ 예제 대화
python -m reroute.pipeline.slack --slack    # 시연 전용 워크스페이스 (SLACK_BOT_TOKEN, SLACK_CHANNEL 필요)

- 워크스페이스 내부용(custom) 앱의 봇 토큰만 쓴다. 권한은 읽기(channels:history, groups:history)뿐이고,
  봇을 초대한 채널만 읽힌다. 마켓플레이스 밖 배포 앱은 2025-05-29부터 대화 읽기 횟수가 제한된다(내부용 앱 제외).
- 마지막으로 읽은 메시지 시각을 runs/slack/cursor.json에 두고 그 뒤 메시지만 가져온다(서버 없이 주기적 읽기).
- 바꾼 Event는 실행기의 슬랙 분기 그대로 channel_filter(#28 → #119 감지)로만 간다. AI는 부르지 않는다.
- 출력·기록에 토큰과 버린 메시지 원문을 남기지 않는다.
"""

import argparse
import json
import os
import urllib.parse
import urllib.request
from datetime import UTC, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from reroute.gates import channel_filter
from reroute.tools.loader import DATA, ROOT, load_trip_state
from reroute.types import Event, TripState

CHATS = DATA / "chats" / "slack"
CURSOR = ROOT / "runs" / "slack" / "cursor.json"  # runs/는 git에 안 올라간다
API = "https://slack.com/api/conversations.history"
MAX_PAGES = 20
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
        with opener(request, timeout=10) as response:
            data = json.loads(response.read().decode("utf-8"))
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
            channel=channel, author=users.get(m.get("user"), "동행자"), text=m["text"],
        ))
    return events


def read_cursor(path: Path = CURSOR) -> dict[str, str]:
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def save_cursor(cursor: dict[str, str], path: Path = CURSOR) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(cursor, ensure_ascii=False, indent=1), encoding="utf-8")


def read_new(channel: str, token: str, state: TripState, cursor_path: Path = CURSOR, opener=urllib.request.urlopen,
             users: dict[str, str] | None = None) -> list[Event]:
    """마지막으로 읽은 뒤의 새 메시지만 Event로 바꾸고 커서를 앞으로 옮긴다."""
    cursor = read_cursor(cursor_path)
    messages = fetch(channel, token, cursor.get(channel), opener=opener)
    events = to_events(messages, channel, state, users, after=cursor.get(channel))
    if messages:
        cursor[channel] = messages[-1]["ts"]
        save_cursor(cursor, cursor_path)
    return events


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
    if args.slack:
        token, channel = os.environ.get("SLACK_BOT_TOKEN"), os.environ.get("SLACK_CHANNEL")
        if not token or not channel:
            print(".env에 SLACK_BOT_TOKEN과 SLACK_CHANNEL이 필요합니다")
            return 1
        events = read_new(channel, token, state)
    else:
        events = [e for chat in load_examples() for e in to_events(chat["messages"], chat["channel"], state,
                                                                    chat.get("users"))]
    for row in summarize(events, state):
        print(json.dumps(row, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
