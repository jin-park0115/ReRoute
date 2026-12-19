"""여행별 야외 일정 감시. 네트워크를 기다리는 동안 다른 여행과 채팅을 막지 않는다."""

import logging
import os
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from threading import Event, Thread
from uuid import uuid4
from zoneinfo import ZoneInfo

from reroute import external
from reroute.pipeline import open_meteo
from reroute.tools.timeutil import as_utc
from reroute.types import Item

logger = logging.getLogger(__name__)


def enabled() -> bool:
    # 백그라운드 스레드라 요청의 시연 암호를 볼 수 없다: 공개 서버에서는 계속 꺼 둔다
    # 날씨 실시간 감시는 서버 전체 작업이라 공개 서버에서는 계속 끈다(지도 조회만 상한으로 연다)
    return os.getenv("REROUTE_WEATHER_LIVE") == "1" and external.allowed() and not external.public()


def clock() -> datetime:
    return datetime.now(UTC)


def _item(session, item_id: str) -> Item | None:
    return next((i for i in session["state"].items if i.id == item_id and i.status != "cancelled"
                 and i.type in ("appointment", "ticket") and getattr(i, "at", None)), None)


def _schedule(state):
    # 다른 일정이 바뀌어도 시간대 후보를 다시 검사한다.
    return tuple((i.id, i.revision, i.status, getattr(i, "at", None), getattr(i, "duration_min", None))
                 for i in state.items), state.traveler.get("buffer_min"), tuple(state.traveler.get("must_keep") or [])


def _clear_forecast(state, item_id):
    # 실패·누락 이후 채팅 카드도 예전 예보를 근거로 쓰지 않는다.
    state.notified = [r for r in state.notified if r.get("weather_item") != item_id]


@dataclass
class Watch:
    token: str
    area: str
    schedule: tuple | None = None
    due: datetime | None = None
    checked: datetime | None = None
    peak: int | None = None
    advice: dict | None = None
    source_id: str | None = None
    status: str = "checking"

    def expired_suggestion(self, now: datetime) -> bool:
        at = (self.advice or {}).get("suggested_start")
        return bool(at and as_utc(at) <= now)


def stop(session, item_id: str):
    if not session.get("weather_watches", {}).pop(item_id, None):
        return
    state = session["state"]
    for item in state.items:
        if item.id == item_id and getattr(item, "weather_area", None):
            del item.weather_area
    _clear_forecast(state, item_id)


def start(session, item_id: str, area: str, now: datetime):
    item = _item(session, item_id)
    if not item or as_utc(item.at) <= now:
        raise ValueError("앞으로 시작할 약속이나 입장 일정을 선택해 주세요.")
    if area not in open_meteo.AREAS:
        raise ValueError("예보 지역을 목록에서 선택해 주세요.")
    watches = session.setdefault("weather_watches", {})
    if item_id in watches:
        if watches[item_id].area == area:
            return
        stop(session, item_id)
    # 기존 장소와 야외 여부는 보존한다. 알림을 켠 일정만 별도 지역으로 조회한다.
    item.weather_area = area
    watches[item_id] = Watch(uuid4().hex, area)


def restore(session):
    """여행을 다시 열 때 유효한 일정·지역만 새 감시로 복원한다. 예보는 다시 조회한다."""
    if session.get("finished_at") or not enabled():
        return
    now = clock()
    for item in session["state"].items:
        if not (area := getattr(item, "weather_area", None)):
            continue
        try:
            start(session, item.id, area, now)
        except (ValueError, TypeError):
            # 지난 일정, 취소한 일정, 더 이상 제공하지 않는 지역은 건너뛴다.
            del item.weather_area


def _active(session, now):
    watches = session.get("weather_watches", {})
    for item_id, watch in list(watches.items()):
        item = _item(session, item_id)
        if not item or as_utc(item.at) <= now:
            stop(session, item_id)
            continue
        yield item, watch


def panel(session):
    now = clock()
    rows = []
    for item, watch in _active(session, now):
        changed = watch.schedule != _schedule(session["state"])
        status = "checking" if changed else watch.status
        if as_utc(item.at) > now + open_meteo.HORIZON:
            status = "waiting"
        elif status == "ok" and watch.expired_suggestion(now):
            status = "checking"
        elif status == "ok" and watch.checked and now - watch.checked > timedelta(hours=1):
            status = "error"
        rows.append({"item_id": item.id, "area": watch.area, "status": status,
                     "next_check": watch.due.isoformat() if watch.due else None,
                     "checked": watch.checked.isoformat() if watch.checked else None,
                     "peak_pct": watch.peak if status == "ok" else None,
                     "advice": watch.advice if status == "ok" else None})
    return {"trip_key": session.get("instance_id") or session["state"].trip_id,
            "areas": list(open_meteo.AREAS), "watches": rows,
            "history": session.get("weather_log", []), "now": now.isoformat()}


class Monitor:
    """세션의 감시 ID만 잠금 밖으로 전달한다. 중지·초기화·만료 뒤의 응답은 버린다."""

    def __init__(self, lock, sessions, process):
        self.lock = lock
        self.sessions = sessions
        self.process = process
        self.cache = open_meteo.Cache()
        self.wake = Event()
        self.stopped = Event()
        self.thread = Thread(target=self.run, name="reroute-weather", daemon=True)

    def shutdown(self):
        self.stopped.set()
        self.wake.set()
        if self.thread.is_alive():
            self.thread.join(timeout=10)

    def run(self):
        while not self.stopped.is_set():
            self.wake.clear()
            try:
                self.tick()
            except Exception as exc:  # noqa: BLE001 — 단일 감시 스레드가 죽지 않도록 오류 종류만 남긴다.
                logger.error("날씨 감시 작업 재시도 예정 (%s)", type(exc).__name__)
            self.wake.wait(30)

    def tick(self):
        if self.stopped.is_set() or not enabled():
            return
        now = clock()
        pending = {}
        with self.lock:
            for session in self.sessions():
                for item, watch in _active(session, now):
                    if as_utc(item.at) > now + open_meteo.HORIZON:
                        continue
                    if (not watch.due or watch.due <= now or watch.schedule != _schedule(session["state"])
                            or watch.expired_suggestion(now)):
                        pending.setdefault(watch.area, set()).add(watch.token)
        for area, tokens in pending.items():
            if self.stopped.is_set() or not enabled():
                return
            entry = self.cache.read(area, clock())
            with self.lock:
                if self.stopped.is_set() or not enabled():
                    return
                now = clock()
                for session in self.sessions():
                    for item, watch in _active(session, now):
                        if watch.token not in tokens or as_utc(item.at) > now + open_meteo.HORIZON:
                            continue
                        try:
                            self._apply(session, item, watch, entry, now)
                        except (ValueError, KeyError, TypeError, AttributeError, OverflowError) as exc:
                            watch.status, watch.due = "error", now + timedelta(minutes=10)
                            _clear_forecast(session["state"], item.id)
                            watch.source_id = None
                            logger.error("야외 일정 예보 처리 실패 (%s)", type(exc).__name__)

    def _apply(self, session, item, watch, entry, now):
        state = session["state"]
        signature = _schedule(state)
        changed = signature != watch.schedule
        watch.schedule, watch.due = signature, entry.retry_at
        forecast = entry.forecast
        start = as_utc(item.at)
        end = start + timedelta(minutes=getattr(item, "duration_min", None) or 60)
        window = forecast.window(start, end) if forecast else None
        if not window:
            _clear_forecast(state, item.id)
            watch.status = "missing" if forecast else "error"
            watch.source_id = watch.advice = watch.peak = None
            return
        peak, _ = window
        event = open_meteo.event_for(state, item, forecast, now)
        watch.checked, watch.peak, watch.status = forecast.issued_at, peak, "ok"
        if not changed and not watch.expired_suggestion(now) and event.source_record_id == watch.source_id:
            # 공급자가 발표 버전을 주지 않는다. 조회 시각만 갱신하고 알림은 반복하지 않는다.
            if watch.advice:
                watch.advice = {**watch.advice, "issued_at": forecast.issued_at.isoformat()}
        else:
            decision = self.process(session, event)
            if decision.decision == "hold":
                _clear_forecast(state, item.id)
                watch.status, watch.source_id = "error", None
                return
            watch.source_id = event.source_record_id
            watch.advice = decision.weather[0].model_dump(mode="json") if decision.weather else None
        # 챗봇에서 다른 시각으로 옮길 때는 최초 3시간 후보 범위 밖이라도 당일 예보를 쓸 수 있다.
        zone = ZoneInfo(state.tz)
        day = start.astimezone(zone).date()
        for r in state.notified:
            if r.get("weather_item") == item.id:
                r["issued_at"] = forecast.issued_at.isoformat()
                r["weather_hours"] = {t.isoformat(): p for t, p in forecast.hours.items()
                                      if (t - timedelta(hours=1)).astimezone(zone).date() == day}
                if forecast.metrics is not None:
                    r["weather_metrics"] = {t.isoformat(): row for t, row in forecast.metrics.items()
                                            if t.isoformat() in r["weather_hours"]}
