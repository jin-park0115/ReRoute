"""여행별 야외 일정 감시. 네트워크를 기다리는 동안 다른 여행과 채팅을 막지 않는다."""

import logging
import math
import os
import re
from copy import deepcopy
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from threading import Event, Thread
from uuid import uuid4
from zoneinfo import ZoneInfo

from reroute import external
from reroute.pipeline import open_meteo, routes
from reroute.tools import weather
from reroute.tools.timeutil import as_utc
from reroute.types import Item

logger = logging.getLogger(__name__)


def enabled() -> bool:
    # 이 스레드는 키 없는 무료 예보만, 지역별로 30분에 한 번 부른다. 유료 지도·모델은 화면 요청(/weather/recommend)에서만 쓴다
    return os.getenv("REROUTE_WEATHER_LIVE") == "1" and external.allowed()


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
    ask: bool = False  # 야외인지 묻기 전. 예보는 질문에만 쓰고 이동 보류나 다른 추천에는 쓰지 않는다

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


def start(session, item_id: str, area: str, now: datetime, ask: bool = False):
    item = _item(session, item_id)
    if not item or as_utc(item.at) <= now:
        raise ValueError("앞으로 시작할 약속이나 입장 일정을 선택해 주세요.")
    if area not in open_meteo.AREAS:
        raise ValueError("예보 지역을 목록에서 선택해 주세요.")
    watches = session.setdefault("weather_watches", {})
    if item_id in watches:
        if watches[item_id].area == area and watches[item_id].ask == ask:
            return
        stop(session, item_id)
    # 기존 장소와 야외 여부는 보존한다. 알림을 켠 일정만 별도 지역으로 조회한다.
    if not ask:
        item.weather_area = area
    watches[item_id] = Watch(uuid4().hex, area, ask=ask)


def answer(session, item_id: str, is_outdoor: bool):
    if not (item := _item(session, item_id)):
        raise ValueError("일정을 찾지 못했어요.")
    item.outdoor = is_outdoor
    watch = session.get("weather_watches", {}).get(item_id)
    stop(session, item_id)
    if is_outdoor and watch:
        start(session, item_id, watch.area, clock())


OUTDOOR = re.compile("해변|해수욕장|바닷가|해안|산책|등산|오름|올레|둘레길|트레킹|공원|정원|수목원|휴양림|폭포|캠핑|피크닉|야외")
INDOOR = re.compile("실내|박물관|미술관|갤러리|전시|카페|식당|맛집|호텔|숙소|온라인|회의|아쿠아|영화|공항")
JEJU = {"제주 애월", "제주시", "서귀포", "제주 성산"}
NEAR_KM = 40  # 이보다 멀면 다른 지역 예보라 자동으로 고르지 않는다


def outdoor(item) -> bool:
    """야외라고 저장됐거나 이름이 분명한 일정만. 애매하면 unclear."""
    if (known := getattr(item, "outdoor", None)) is not None:
        return known is True
    name = getattr(item, "name", None) or ""
    return bool(OUTDOOR.search(name)) and not INDOOR.search(name)


def unclear(item) -> bool:
    """실내인지 야외인지 모르는 일정. 위험 예보가 있을 때 루티가 한 번 묻고, 답은 item.outdoor에 남는다."""
    return (getattr(item, "outdoor", None) is None and not outdoor(item)
            and not INDOOR.search(getattr(item, "name", None) or ""))


def _named(area: str, text: str) -> bool:
    """글자가 우연히 겹친 다른 곳(서울 성산동, '나하나')은 그 지역으로 보지 않는다."""
    if area == "제주 성산":  # 성산은 전국에 있어서 제주라는 근거가 있어야 한다
        return bool(re.search(r"성산\s*(?:읍|포|일출봉)", text)
                    or re.search("제주|서귀포", text) and re.search("(?<![가-힣])성산(?!동|구|로|대교)", text))
    end = r"(?=시|\s|$)" if area == "일본 나하" else ""
    return bool(re.search(f"(?<![가-힣]){area.split()[-1]}{end}", text))


def area_for(item) -> str | None:
    """저장된 좌표에서 가까운 예보 지역, 좌표가 없으면 이름·장소에 적힌 지역. 없으면 고르지 않는다."""
    if at := routes.point(item):
        def km(center):
            return 111 * math.hypot(center[0] - at["latitude"],
                                    (center[1] - at["longitude"]) * math.cos(math.radians(center[0])))
        area = min(open_meteo.AREAS, key=lambda a: km(open_meteo.AREAS[a]))
        return area if km(open_meteo.AREAS[area]) <= NEAR_KM else None
    text = getattr(item, "location", None) or ""
    if not getattr(item, "relocated", False):  # 메일로 장소가 바뀐 일정은 이름에 예전 지명이 남아 있을 수 있다
        text += f" {getattr(item, 'name', None) or ''}"
    found = [a for a in open_meteo.AREAS if _named(a, text)]
    if len({"제주" if a in JEJU else a for a in found}) != 1:
        return None  # 적힌 곳이 없거나 서로 다른 도시다. 짐작하지 않는다
    # '서귀포시 성산읍'처럼 둘 다 있으면 더 좁은 이름(제주 성산)을 쓴다
    return min(found, key=lambda a: " " not in a)


def _placed(item) -> bool:
    """어디인지 적혀 있다. 지역을 알아내지 못했어도 '장소 없음'이 아니다. 항공편은 두 도시에 걸친다."""
    return bool(item.type == "flight" or routes.point(item) or (getattr(item, "location", None) or "").strip()
                or any(_named(a, getattr(item, "name", None) or "") for a in open_meteo.AREAS))


def _day_area(state, item) -> str | None:
    """장소가 없는 일정은 같은 날 다른 일정이 모두 한 지역일 때만 그 지역으로 본다. 묻는 데만 쓰고 화면에 기준 지역을 적는다."""
    def days(i):  # 자정을 넘기는 항공편은 출발일과 도착일 모두에 걸친다
        found = {as_utc(v).astimezone(ZoneInfo(state.tz)).date().isoformat()
                 for k in ("at", "depart", "arrive", "pickup_at", "checkin_until") if (v := getattr(i, k, None))}
        return found | {str(v) for v in [getattr(i, "operating_date", None)] if v}
    if _placed(item):
        return None
    # 어디인지 모르는 곳(None)이 하나라도 있으면 한 지역이라고 보지 않는다
    found = {None if i.type == "flight" else getattr(i, "weather_area", None) or area_for(i)
             for i in state.items if i.id != item.id and i.status != "cancelled" and days(i) & days(item)
             and (_placed(i) or outdoor(i))}
    return found.pop() if len(found) == 1 else None


def _real(session) -> bool:
    """예제의 고정 날짜에는 실제 예보를 붙이지 않는다."""
    return session.get("clock") in ("live", "gmail") or session.get("scenario_id") == "weather-live"


def asks(session, now) -> list[str]:
    """루티가 지역을 물을 일정: 야외인데 어느 지역인지 모른다."""
    if not _real(session):
        return []
    # 위치를 아는데 예보하지 않는 지역이면 묻지 않는다. 다른 지역을 고르게 하면 틀린 예보가 된다
    return [item.id for item in session["state"].items
            if item.id not in session.get("weather_watches", {}) and _item(session, item.id) and as_utc(item.at) > now
            and outdoor(item) and not area_for(item) and not routes.point(item)]


def auto(session) -> bool:
    """실내가 분명한 일정만 빼고 묻지 않고 감시한다. 켜고 끄는 설정은 없다."""
    if session.get("finished_at") or not _real(session) or not enabled():
        return False
    now, added = clock(), False
    list(_active(session, now))  # 지났거나 장소가 바뀐 일정의 예전 확인을 먼저 지운다
    for item in session["state"].items:
        watch = session.get("weather_watches", {}).get(item.id)
        if not _item(session, item.id) or watch and not watch.ask:
            continue
        ask = not outdoor(item)
        area = None if ask and not unclear(item) else area_for(item)
        if ask and unclear(item) and not area:
            area = _day_area(session["state"], item)
        if watch and watch.area == area and ask:
            continue
        stop(session, item.id)  # 지역을 짐작한 일정은 날짜나 장소가 바뀌면 다시 본다
        if not area:
            continue
        try:
            start(session, item.id, area, now, ask)
            added = True
        except (ValueError, TypeError):
            continue
    return added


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
        moved = item and not watch.ask and getattr(item, "weather_area", None) != watch.area  # 장소가 바뀌었다
        if not item or as_utc(item.at) <= now or moved:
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
        rows.append({"item_id": item.id, "area": watch.area, "status": status, "unclear": watch.ask,
                     "next_check": watch.due.isoformat() if watch.due else None,
                     "checked": watch.checked.isoformat() if watch.checked else None,
                     "peak_pct": watch.peak if status == "ok" else None,
                     "advice": watch.advice if status == "ok" else None})
    return {"trip_key": session.get("instance_id") or session["state"].trip_id,
            "areas": list(open_meteo.AREAS), "watches": rows, "asks": asks(session, now),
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
            if watch.ask:
                trial = deepcopy(state)
                next(i for i in trial.items if i.id == item.id).weather_area = watch.area
                decision = weather.handle(event, trial)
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
