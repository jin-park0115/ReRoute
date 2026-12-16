"""사용자가 허용한 PC 카톡 창 하나의 새 메시지만 읽는다. 창 검색·발송·로그 저장은 하지 않는다."""

import hashlib
import json
import re
import secrets
import sys
from dataclasses import dataclass, field
from datetime import UTC, datetime
from threading import Event, Thread

INTERVAL = 8
_CHANNEL = r"(?:카카오톡|카톡|카카오|단톡방|채팅방|대화방|톡방)"
_ROOM = r"(?:단톡방|채팅방|대화방|톡방)"
_WATCH = r"(?:자동\s*(?:감지|수신)|감지|모니터링|연동|수신|읽기)"
_START = r"(?:시작|켜|켜기|연결|등록|지정|추가|읽어|읽기|감지|연동)"
_END = r"(?:\s*(?:해|해줘|해 줘|해주세요|해 주세요|줘|주세요|할래|하자|해줄래))?[.!?]*"


def command(text: str) -> tuple[str, str] | None:
    """제어 명령과 방 이름을 모델 호출 전에 분리한다. 일반적인 일정 질문은 그대로 둔다."""
    t = text.strip()
    compact = re.sub(r"\s+", "", t)
    if not re.search(rf"{_CHANNEL}|자동감지|자동수신|^감지(?:시작|중지|상태|그만|하지)", compact):
        return None
    # 폼에서 보낸 제목은 명령으로 다시 해석하지 않는다.
    explicit = re.fullmatch(r"(?:카카오톡|카톡)\s*채팅방\s*지정\s*[:：]\s*(.*)", t)
    if explicit:
        return "select", explicit[1].strip()
    # 따옴표 안에 '중지' 같은 말이 있어도 제목 전체를 하나로 본다.
    quoted = re.fullmatch(rf'(?:{_CHANNEL}\s*)?["“‘\']([^"”’\']+)["”’\']\s*(?:{_ROOM})?'
                          rf'(?:을|를)?\s*(?:{_WATCH}\s*)?(?:{_START})?{_END}', t)
    if quoted:
        return "select", quoted[1].strip()
    if re.search(r"(?:읽지|감지하지|수신하지)(?:마|말)", compact):
        return "stop", ""
    if re.search(r"(?:시작|연결|중지|종료|중단|해제)(?:하)?지(?:마|말)|하지말", compact):
        return "help", ""
    if re.search(r"(중지|멈춰|중단|그만|꺼줘|끄기|해제|종료|끊어)", compact):
        return "stop", ""
    if re.search(r"어떤(?:카톡|채팅|대화|톡)?방|무슨방|어느방|감지상태|수신상태|연동상태|읽고있|감지중", compact):
        return "status", ""
    rest = re.sub(r"^(?:카카오톡방|카톡방|카카오톡|카톡|카카오)\s*", "", t)
    if re.fullmatch(_WATCH, rest) or rest in ("상태", "상태 확인"):
        return "status", ""
    if re.fullmatch(rf"(?:{_ROOM}\s*)?(?:{_WATCH}\s*)?{_START}{_END}", rest):
        return "start", ""
    prefix = re.fullmatch(rf"(?:{_ROOM}\s*)?(?:지정|등록|연결)\s*[:：]?\s+(.+)", rest)
    if prefix:
        return "select", prefix[1].strip(' "\'')
    rest = re.sub(r"자동\s*감지(?=해|하)", "감지", rest)
    suffix = re.fullmatch(rf"(.+?)\s*(?:{_ROOM})?(?:을|를)?\s*(?:{_WATCH}\s*)?{_START}{_END}", rest)
    if suffix:
        return "select", suffix[1].strip()
    if re.search(rf"{_ROOM}|자동감지|자동수신|감지시작|감지해|읽어줘", compact):
        return "help", ""
    return None


class WatchError(Exception):
    """원문·경로·방 이름이 없는 사용자 안내."""


class DesktopRoom:
    """agent-kakao 1.7.0의 읽기와 파서만 사용한다. 기본 sync는 원문 로그를 써서 호출하지 않는다."""

    def __init__(self, title: str):
        if sys.platform != "win32":
            raise WatchError("자동 감지는 Windows PC 카카오톡에서 사용할 수 있어요.")
        try:
            from agent_kakao import __version__, messages
            from agent_kakao.bridge import Bridge
        except ImportError:
            raise WatchError("로컬 서버에 agent-kakao 1.7.0을 연결한 뒤 다시 시작해 주세요.") from None
        if __version__ != "1.7.0":
            raise WatchError("이 시연에서는 agent-kakao 1.7.0을 사용해 주세요.")

        class ReadOnlyBridge(Bridge):
            def config(self):
                return {"defaults": {"lock_wait_s": 1, "auto_open": False}, "safe_mode": "strict",
                        "rooms": {"selected": {"title": title, "send": False}}}

        self.bridge = ReadOnlyBridge()
        self.messages = messages
        self.handle = None
        self.key = secrets.token_bytes(32)
        self.tail = None

    def poll(self) -> list[dict]:
        from agent_kakao.errors import KakaoError

        try:
            return self._read()
        except KakaoError as exc:
            raise WatchError(failure(exc)) from None

    def _read(self):
        bridge = self.bridge
        with bridge.lock():
            if bridge.win.locked():
                raise WatchError("PC 잠금을 풀고 다시 시작해 주세요.")
            handle = bridge.hwnd(bridge.room("selected"))
            if self.handle is not None and self.handle != handle:
                raise WatchError("채팅창이 바뀌었어요. 방을 확인하고 다시 시작해 주세요.")
            self.handle = handle
            rows = self.messages.parse(bridge.win.read_raw(handle))
        if not rows:
            raise WatchError("대화를 읽지 못했어요. 메시지가 있는 채팅창을 열어 주세요.")
        # 처음 본 대화는 기준점으로만 사용한다. 원문 대신 세션별 지문만 다음 조회까지 보관한다.
        keys = [hashlib.blake2s(json.dumps(row, sort_keys=True).encode(), key=self.key).digest() for row in rows]
        fresh = []
        if self.tail is not None:
            delta, aligned = self.messages.new_since_at(self.tail, keys)
            if not aligned:
                raise WatchError("메시지 일부가 누락됐을 수 있어요. 대화를 확인하고 다시 시작해 주세요.")
            if delta:
                fresh = rows[-len(delta):]
        self.tail = keys[-50:]
        return fresh


def failure(exc: Exception) -> str:
    if isinstance(exc, WatchError):
        return str(exc)
    return {
        "room_not_open": "제목이 정확히 같은 PC 카톡방을 별도 창으로 열어 주세요.",
        "room_ambiguous": "같은 제목의 창이 여러 개예요. 대상 창 하나만 열어 주세요.",
        "clipboard_has_non_text": "클립보드에 이미지나 파일이 있어요. 텍스트를 복사한 뒤 다시 시작해 주세요.",
        "busy": "다른 작업이 카카오톡을 사용 중이에요. 잠시 후 다시 시작해 주세요.",
        "kakao_not_running": "PC 카카오톡을 실행한 뒤 다시 시작해 주세요.",
    }.get(getattr(exc, "code", ""), "카카오톡을 읽지 못했어요. 창과 날짜 표시를 확인하고 다시 시작해 주세요.")


@dataclass
class Watch:
    """여행 세션마다 하나. 읽기와 중지를 서버의 여행 잠금 안에서 직렬화한다."""

    room: str = field(default="", repr=False)
    status: str = "idle"
    checked_at: str | None = None
    notice: str = ""
    _stop: Event = field(default_factory=Event, repr=False)

    def view(self):
        return {"room": self.room, "status": self.status, "checked_at": self.checked_at, "notice": self.notice}

    def stop(self, notice=""):
        self._stop.set()
        self.status = "error" if notice else "stopped"
        self.notice = notice

    def start(self, lock, receive, failed):
        source = DesktopRoom(self.room)
        source.poll()  # 사용자가 확인한 뒤에만 기준점을 읽는다.
        self.status, self.notice = "active", ""
        self.checked_at = datetime.now(UTC).isoformat()
        stop = self._stop = Event()

        def loop():
            while not stop.wait(INTERVAL):
                with lock:
                    if stop.is_set():
                        return
                    try:
                        rows = source.poll()
                        if rows:
                            receive(self.room, rows)
                        del rows  # 다음 확인까지 원문을 붙잡지 않는다.
                        self.checked_at = datetime.now(UTC).isoformat()
                    except Exception as exc:  # noqa: BLE001 - 스레드 종료 시 원문이 포함된 외부 오류를 출력하지 않는다.
                        self.stop(failure(exc))
                        failed(self.notice)
                        return

        Thread(target=loop, name="kakao-read", daemon=True).start()
