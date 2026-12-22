"""외부 유료·실시간 API 게이트. 공개 서버도 열되 하루 상한·캐시로 막는다. CI는 언제나 닫는다."""

import os
from contextvars import ContextVar
from datetime import UTC, datetime
from threading import Lock
from time import monotonic

FRESH: ContextVar[bool] = ContextVar("reroute_external_fresh", default=False)  # 승인 재확인: 캐시를 읽지 않음
CACHE_SEC = 600
CACHE_MAX = 500  # shortcut: 프로세스 메모리 상한, 여러 대로 늘리면 공유 저장소로
_LOCK = Lock()
_USED: dict = {"day": None, "calls": 0}
_CACHE: dict = {}  # shortcut: 프로세스 메모리, 여러 대로 늘리면 공유 저장소로


def public() -> bool:
    # Render는 RENDER_EXTERNAL_URL을 자동으로 넣는다: REROUTE_PUBLIC을 빠뜨려도 공개 서버로 잠근다
    return os.getenv("REROUTE_PUBLIC") == "1" or bool(os.getenv("RENDER_EXTERNAL_URL"))


def allowed() -> bool:
    # 시연 화면은 시연 암호를 보내지 않는다(api.ts): 공개 서버 지도 조회는 하루 상한(spend)으로만 막는다
    return not os.getenv("CI")


def daily_limit() -> int:
    try:
        return int(os.getenv("REROUTE_DAILY_MAP_CALLS") or 200)
    except ValueError:
        return 0  # 잘못된 설정이면 부르지 않는다(요청을 깨뜨리지 않고 닫힌 쪽으로)


def _today() -> int:
    today = datetime.now(UTC).date()
    if _USED["day"] != today:
        _USED.update(day=today, calls=0, automatic=0)
    return _USED["calls"]


def limited() -> bool:
    with _LOCK:
        return _today() >= daily_limit()


def usage() -> dict:
    """오늘(UTC 날짜) 쓴 지도 호출 수와 상한. 서버를 다시 켜면 0부터 센다."""
    with _LOCK:
        used, limit = _today(), daily_limit()
        return {"used": used, "limit": limit, "remaining": max(limit - used, 0), "day": str(_USED["day"]),
                "enabled": allowed(), "google_key": bool(os.getenv("REROUTE_GOOGLE_PLACES_KEY")),
                "kakao_key": bool(os.getenv("REROUTE_KAKAO_REST_KEY"))}  # 키 값은 내보내지 않는다


def spend(*, automatic=False) -> bool:
    """지도 API 호출 1회를 쓴다. 오늘 상한이면 False: 호출하지 말 것."""
    with _LOCK:
        used, limit = _today(), daily_limit()
        if used >= limit:
            return False
        if automatic:
            # 장소 자동 검색은 총량의 1/4까지만, 마지막 10%(최소 1회)는 이동 조회용으로 남긴다.
            if used >= limit - max(1, (limit + 9) // 10) or _USED.get("automatic", 0) >= limit // 4:
                return False
            _USED["automatic"] = _USED.get("automatic", 0) + 1
        _USED["calls"] += 1
        return True


def cached(key, fetch, fresh=None, *, spend_once=True):
    """같은 조회는 CACHE_SEC 동안 재사용. 성공(None 아님)만 담고, 상한이면 부르지 않고 None.
    fresh: 다른 스레드에서 부를 때 FRESH를 대신 넘긴다(스레드 풀은 ContextVar를 물려받지 않음).
    spend_once=False: fetch가 실제 HTTP 요청마다 spend()를 직접 부른다(대체 API로 여러 번 부르는 조회)."""
    hit = _CACHE.get(key)
    if hit and not (FRESH.get() if fresh is None else fresh) and monotonic() - hit[0] < CACHE_SEC:
        return hit[1]
    if not (spend() if spend_once else not limited()):
        return None
    value = fetch()
    if value is not None:
        with _LOCK:
            now = monotonic()
            for old in [k for k, (at, _) in _CACHE.items() if now - at >= CACHE_SEC]:
                del _CACHE[old]  # 만료된 조회는 지운다(출발 시각별 키가 쌓이지 않게)
            if len(_CACHE) >= CACHE_MAX:
                _CACHE.pop(next(iter(_CACHE)))
            _CACHE[key] = (now, value)
    return value
