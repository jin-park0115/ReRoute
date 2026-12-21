"""개인 Gmail 읽기 권한(access token)을 서버 메모리에만 둔다. 브라우저에는 임의의 세션 ID만 HttpOnly 쿠키로 준다.

- 세션은 처음 연결한 때부터 55분 뒤 끝난다. 새로고침·조회로 늘리지 않는다
- Supabase 로그인 사용자와 세션 주인이 같을 때만 토큰을 돌려준다
- 메모리에는 세션 ID의 해시만 키로 둔다
"""
import hashlib
import secrets
import threading
from time import time
from uuid import UUID

COOKIE = "reroute_gmail"
TTL = 55 * 60
# ponytail: 프로세스 메모리(서버 1개). 재시작·잠들면 사라져 다시 연결해야 함. 여러 대로 늘리면 공용 저장소로
_SESSIONS: dict[str, tuple[UUID, str, float]] = {}  # sha256(세션 ID) → (주인, 토큰, 끝나는 시각)
_LOCK = threading.Lock()


def _key(sid: str) -> str:
    return hashlib.sha256(sid.encode()).hexdigest()


def _sweep(now: float) -> None:
    for k in [k for k, (_, _, until) in _SESSIONS.items() if until <= now]:
        del _SESSIONS[k]


def open_session(owner: UUID, token: str, now: float | None = None) -> tuple[str, float]:
    """새 세션 ID와 끝나는 시각. 같은 주인의 이전 세션은 지운다."""
    now = time() if now is None else now
    sid = secrets.token_urlsafe(32)
    with _LOCK:
        _sweep(now)
        for k in [k for k, (o, _, _) in _SESSIONS.items() if o == owner]:
            del _SESSIONS[k]
        _SESSIONS[_key(sid)] = (owner, token, now + TTL)
    return sid, now + TTL


def lookup(sid: str | None, owner: UUID, now: float | None = None) -> tuple[str, float] | None:
    """(토큰, 끝나는 시각). 주인이 다르거나 끝났으면 None"""
    if not sid:
        return None
    now = time() if now is None else now
    with _LOCK:
        found = _SESSIONS.get(_key(sid))
        if not found or found[2] <= now:
            _SESSIONS.pop(_key(sid), None)
            return None
        return (found[1], found[2]) if found[0] == owner else None


def close(sid: str | None) -> None:
    if sid:
        with _LOCK:
            _SESSIONS.pop(_key(sid), None)
