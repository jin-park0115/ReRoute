"""#135 사용자가 고른 여행 대화만 읽는다. 원문·방 이름·보낸 사람은 저장하지 않는다."""

import hashlib
import json
import re
import secrets
from dataclasses import dataclass, field
from datetime import datetime
from zoneinfo import ZoneInfo

from reroute.gates import channel_filter
from reroute.types import Event, TripState

_DATE = r"(\d{4})\s*[년./-]\s*(\d{1,2})\s*[월./-]\s*(\d{1,2})[일.]?"
_TIME = r"(오전|오후)?\s*(\d{1,2}):(\d{2})"
_DAY = re.compile(rf"[- ]*{_DATE}(?:\s*[월화수목금토일]요일)?[- ]*")
_MOBILE = re.compile(rf"{_DATE}\s+{_TIME},\s*(.{{1,100}}?)\s*:\s*(.*)")
_PC = re.compile(rf"\[([^\]]{{1,100}})\]\s*\[{_TIME}\]\s*(.*)")
_SYSTEM = re.compile(r".*님이 .*(?:들어왔습니다|나갔습니다|초대했습니다)\.?|삭제된 메시지입니다\.?")
_SKIP = re.compile(r"(?:사진(?: \d+장)?|동영상|이모티콘|음성메시지|파일:.*)")
LIMIT = 1_000_000


def _stamp(parts, tz):
    year, month, day, half, hour, minute = parts
    h = int(hour)
    if half:
        if not 1 <= h <= 12:
            raise ValueError
        h = h % 12 + (12 if half == "오후" else 0)
    return datetime(int(year), int(month), int(day), h, int(minute), tzinfo=ZoneInfo(tz))


def _lines(text, tz):
    day = current = None
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        header, pc, mobile = _DAY.fullmatch(line), _PC.fullmatch(line), _MOBILE.fullmatch(line)
        if header or pc or mobile or _SYSTEM.fullmatch(line):
            if current:
                yield current
                current = None
            if header:
                day = header.groups()
            elif pc:
                if not day:
                    raise ValueError
                current = [_stamp((*day, *pc.groups()[1:4]), tz), pc[1], pc[5]]
            elif mobile:
                day = mobile.groups()[:3]
                current = [_stamp(mobile.groups()[:6], tz), mobile[7], mobile[8]]
        elif current:
            current[2] += " " + line
    if current:
        yield current


def _agent_rows(text, tz):
    # agent-kakao read의 JSON만 받는다. 외부 명령이나 메시지 속 링크는 실행하지 않는다.
    data = json.loads(text)
    if data["ok"] is not True or data["command"] != "read":
        raise ValueError
    for row in data["data"]["messages"]:
        stamp = _stamp((*re.fullmatch(_DATE, row["date"]).groups(), *re.fullmatch(_TIME, row["time"]).groups()), tz)
        if not isinstance(row["sender"], str) or not isinstance(row["text"], str):
            raise TypeError
        yield stamp, row["sender"], row["text"]


def private(text: str) -> bool:
    return (any(re.search(p, text) for p in channel_filter.SENSITIVE_PATTERNS)
            or any(w in text for w in channel_filter.SENSITIVE_WORDS)
            or any(w in text for w in getattr(channel_filter, "REASON_WORDS", ()))
            or any(w in text for w in getattr(channel_filter, "EMOTION_WORDS", ()))
            or bool(re.search(r"병원|아파|건강|약 먹|사귀|연애|헤어지|입원|수술|진료|감기|여권|비번|비밀번호|임신|남친|여친|@|https?://|\d{5}", text)))


@dataclass
class Reader:
    """방별·여행별 메시지 지문만 기억한다. 같은 내보내기와 다른 입력 형식의 재수집도 거른다."""

    key: bytes = field(default_factory=lambda: secrets.token_bytes(32), repr=False)
    seen: set[str] = field(default_factory=set)
    aliases: dict[str, str] = field(default_factory=dict)
    latest: datetime | None = None
    channel: str = ""
    path: str = ""

    def _id(self, *parts):
        return hashlib.blake2s(json.dumps(parts).encode(), key=self.key, digest_size=16).hexdigest()

    def same_room(self, trip_id: str, room: str) -> bool:
        return self.channel == self._id(trip_id, room.strip())

    def read(self, state: TripState, trip_id: str, room: str, text: str, via: str) -> list[Event]:
        if state.trip_id != trip_id or not room.strip():
            raise ValueError("대상 여행과 대화방을 확인해 주세요.")
        if via not in ("file", "paste", "agent-kakao") or len(text) > LIMIT:
            raise ValueError("입력 경로 또는 크기를 확인해 주세요.")
        try:
            parse = _agent_rows if via == "agent-kakao" else _lines
            rows = sorted(parse(text.lstrip("\ufeff"), state.tz), key=lambda row: row[0])
        except (KeyError, TypeError, AttributeError, ValueError, RecursionError):
            raise ValueError("대화 날짜와 시각 또는 입력 형식을 확인해 주세요.") from None
        if not rows:
            raise ValueError("날짜와 작성 시각이 표시된 대화가 필요해요.")
        return self._events(state, room, via, rows)

    def live(self, state: TripState, room: str, messages: list[dict]) -> list[Event]:
        """watch의 새 행만 처리한다. 날짜가 없으면 오래된 메시지를 오늘로 추정하지 않는다."""
        rows = []
        for row in messages:
            date, clock = re.fullmatch(_DATE, row["date"]), re.fullmatch(_TIME, row["time"])
            if not date or not clock:
                raise ValueError("메시지 날짜·시간을 확인할 수 없어요.")
            rows.append((_stamp((*date.groups(), *clock.groups()), state.tz), row["sender"], row["text"]))
        return self._events(state, room, "watch", rows)

    def _events(self, state, room, via, rows):
        trip_id = state.trip_id
        events = []
        channel = self._id(trip_id, room.strip())
        if self.channel and self.channel != channel:
            raise ValueError("다른 대화방을 가져오려면 여행을 다시 열어 주세요.")
        self.channel = channel
        self.path = via
        for at, name, body in rows:
            self.latest = max(self.latest or at, at)
            body = " ".join(body.split())
            if not body or _SKIP.fullmatch(body) or len(body) > 300 or private(body):
                continue
            if not re.search(r"저녁|약속|카페|식당|보자|만나|미루|늦게|일찍|당기|취소|확정|어때", body):
                continue
            sender = self._id(channel, name.strip())
            ident = self._id(sender, at.isoformat(), body)
            if ident in self.seen:
                continue
            self.seen.add(ident)
            alias = self.aliases.setdefault(sender, f"동행자 {len(self.aliases) + 1}")
            events.append(Event(event_id=f"K-{ident}", source_record_id=f"kakao/{ident}", source="kakao",
                                trip_id=trip_id, channel=channel, author=alias, type="channel_message",
                                occurred_at=at, tz=state.tz, text=body))
        return events


def main() -> int:
    """로컬에서 내보내기 파일·표준 입력을 확인한다. 앱 반영은 /chat/confirm에서만 한다."""
    import argparse
    import sys
    from pathlib import Path

    from reroute.gates.kakao_schedule import Inbox
    from reroute.tools.loader import load_trip_state

    parser = argparse.ArgumentParser(description="카카오톡 일정 확인 (로컬 읽기 전용)")
    parser.add_argument("--trip", required=True)
    parser.add_argument("--room", required=True, help="대화방 별칭")
    parser.add_argument("--file", type=Path, help="지정하지 않으면 표준 입력")
    parser.add_argument("--agent-kakao", action="store_true", help="agent-kakao read 응답 JSON")
    parser.add_argument("--ask")
    args = parser.parse_args()
    state = load_trip_state()
    box = Inbox(state.trip_id)
    via = "agent-kakao" if args.agent_kakao else "file" if args.file else "paste"
    try:
        if args.file:
            with args.file.open(encoding="utf-8-sig") as stream:
                text = stream.read(LIMIT + 1)
        else:
            text = sys.stdin.read(LIMIT + 1)
        result = box.import_text(state, args.trip, args.room, text, via)
    except (ValueError, OSError):
        parser.error("여행, 대화방, UTF-8 입력과 날짜 형식을 확인해 주세요.")
    if args.ask:
        answer = box.answer(args.ask, state, box.reader.latest)
        result["answer"] = answer["reply"] if answer else "카카오톡의 약속을 질문해 주세요."
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
