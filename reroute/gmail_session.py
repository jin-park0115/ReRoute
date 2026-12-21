"""개인 Gmail 읽기 권한(access token)을 서버 키로 암호화해 HttpOnly 쿠키에 담는다. 화면 JS는 읽을 수 없다.

- 서버가 다시 시작하거나(배포·Render 잠들기) 여러 대여도 연결이 유지된다. 서버 메모리에 두면 그때마다 끊겼다
- 세션은 처음 연결한 때부터 55분 뒤 끝난다. 새로고침·조회로 늘리지 않는다
- Supabase 로그인 사용자와 세션 주인이 같을 때만 토큰을 돌려준다
- 키: GMAIL_WATCH_KEY(자동 감지와 같은 Fernet 키). 없으면(로컬) 프로세스마다 새 키라 재시작하면 다시 연결
"""
import json
import os
import secrets
import threading
from functools import lru_cache
from time import time
from uuid import UUID

from cryptography.fernet import Fernet, InvalidToken

COOKIE = "reroute_gmail"
TTL = 55 * 60
_KIND = "gmail-session"  # 같은 키로 봉인하는 자동 감지 데이터와 섞이지 않게
# ponytail: 로그아웃한 세션 번호는 메모리에만(재시작하면 잊음). 브라우저 쿠키는 지워지므로 훔친 복사본만 남은 55분 안에 쓸 수 있다
_CLOSED: dict[str, float] = {}
_LOCK = threading.Lock()


@lru_cache(maxsize=1)
def _fernet() -> Fernet:
    key = os.getenv("GMAIL_WATCH_KEY")
    return Fernet(key.encode("ascii") if key else Fernet.generate_key())


def open_session(owner: UUID, token: str, now: float | None = None) -> tuple[str, float]:
    """쿠키 값(암호문)과 끝나는 시각."""
    now = time() if now is None else now
    until = now + TTL
    body = {"k": _KIND, "o": str(owner), "t": token, "u": until, "n": secrets.token_urlsafe(8)}
    # 쿠키 값에 = 가 있으면 따옴표로 감싸여 오가므로 패딩을 떼어 둔다
    return _fernet().encrypt(json.dumps(body).encode()).decode("ascii").rstrip("="), until


def _open(value: str) -> dict | None:
    try:
        body = json.loads(_fernet().decrypt((value + "=" * (-len(value) % 4)).encode("ascii")))
    except (InvalidToken, ValueError, UnicodeError):
        return None
    return body if isinstance(body, dict) and body.get("k") == _KIND else None


def lookup(value: str | None, owner: UUID, now: float | None = None) -> tuple[str, float] | None:
    """(토큰, 끝나는 시각). 주인이 다르거나 끝났거나 로그아웃했으면 None"""
    body = _open(value) if value else None
    now = time() if now is None else now
    if not body or body["u"] <= now or body["o"] != str(owner):
        return None
    with _LOCK:
        if body["n"] in _CLOSED:
            return None
    return body["t"], body["u"]


def close(value: str | None) -> None:
    body = _open(value) if value else None
    if body:
        with _LOCK:
            now = time()
            for n in [n for n, until in _CLOSED.items() if until <= now]:
                del _CLOSED[n]
            _CLOSED[body["n"]] = body["u"]
