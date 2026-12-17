"""Gmail 수신과 분리된 단일 감시 작업자. 화면에서는 완성된 캐시만 읽는다."""

import hmac
import logging
import os
import sqlite3
import threading
from datetime import datetime
from queue import Empty, SimpleQueue

import httpx
from fastapi import APIRouter, Header, HTTPException

from reroute import kac, kac_store
from reroute.kac import KST, MIN, Flight, Watch

router = APIRouter()
log = logging.getLogger(__name__)
active = None


def clock():
    return datetime.now(KST)


class Monitor:
    def __init__(self, store, key, limit=5000):
        self.store, self.key, self.limit = store, key, limit
        self.jobs: dict[str, Watch] = {}
        self.cache: dict[str, Watch] = {}
        self.dirty = set()
        self.immediate = set()
        self.queue = SimpleQueue()
        self.wake = threading.Event()
        self.stop = threading.Event()
        self.day = None
        self.used = 0
        self.thread = threading.Thread(target=self.run, name="kac-monitor", daemon=True)

    def register(self, flight, notice=None, at=None, urgent=False, approval=False):
        self.queue.put((flight, notice, at, urgent, approval))
        self.wake.set()

    def _load(self, now):
        data = self.store.call("load", now)
        old = [Watch.model_validate(row) for row in data["watches"]]
        self.jobs = {w.flight.key: w for w in old if w.flight.depart.date() >= now.date()}
        self.cache = self.jobs.copy()
        self.immediate.intersection_update(self.jobs)
        self.used = data["used"]
        self.day = now.date()

    def _update(self, now):
        while True:
            try:
                f, notice, at, urgent, approval = self.queue.get_nowait()
            except Empty:
                return
            if f.depart.date() < now.date():
                continue
            k = f.key
            job = self.jobs.get(k)
            if not job:
                job = Watch(
                    flight=f, due=max(now, f.depart.replace(hour=0, minute=0, second=0, microsecond=0))
                )
            elif job.flight != f:
                continue  # 같은 편의 예정 시각 불일치는 다른 예약의 결과로 검증하지 않는다.
            elif not approval and (not notice or (job.notice_at and at <= job.notice_at)):
                if urgent and not job.urgent and job.due:
                    job = job.model_copy(update={"urgent": True, "due": min(job.due, now + 5 * MIN)})
                    self.jobs[k] = job
                    self.dirty.add(k)
                continue
            job = job.model_copy()
            if notice and (not job.notice_at or at > job.notice_at):
                if notice != job.notice:
                    job.report = None
                    job.conflict_checks = job.failures = 0
                    self.immediate.add(k)
                job.notice, job.notice_at, job.urgent = notice, at, urgent
            if approval and not fresh(job, now):
                self.immediate.add(k)
            if k in self.immediate and f.depart.date() == now.date():
                job.due = now
            self.jobs[k] = job
            self.dirty.add(k)

    def _flush(self, now):
        for k in list(self.dirty):
            job = self.jobs[k]
            self.store.call("save", now, flight_id=k, payload=job.model_dump(mode="json"))
            self.cache[k] = job
            self.dirty.remove(k)

    def tick(self, now):
        if self.day != now.date():
            self._flush(now)
            self._load(now)
        self._update(now)
        self._flush(now)

        # 동시 1개, 호출 사이 최소 1초. 80%부터 일반 슬롯 축소, 90%부터 긴급 건만.
        def priority(w):
            if w.flight.key in self.immediate:
                return 0
            if w.notice or w.urgent or (w.report and w.report.status == "delayed"):
                return 1
            return 2

        due = [
            w for w in self.jobs.values() if w.due and w.due <= now and w.flight.depart.date() == now.date()
        ]
        if not due:
            return
        w = min(due, key=lambda x: (priority(x), x.due)).model_copy()
        if self.used >= self.limit or (self.used >= 0.9 * self.limit and priority(w) == 2):
            # 오늘의 일반 조회를 마친다. 변경 메일·승인 요청은 큐에서 다시 깨울 수 있다.
            w.due = None
        elif (
            self.used >= 0.8 * self.limit
            and priority(w) == 2
            and w.attempted
            and now - w.attempted < 60 * MIN
        ):
            w.due = w.attempted + 60 * MIN
        else:
            reservation = self.store.call("reserve", now, cap=self.limit)
            self.used = reservation["used"]
            if not reservation["reserved"]:
                return
            self.immediate.discard(w.flight.key)
            w.attempted = now
            try:
                w.report = kac.lookup(self.key, w.flight, now)
                w.failures = 0
                if w.compare(w.notice) in ("conflict", "unconfirmed"):
                    w.conflict_checks += 1
                else:
                    w.conflict_checks = 0
            except kac.LookupFailure as exc:
                w.failures += 1
                if exc.code == "22":
                    self.used = self.limit
            w.due = w.next_check(now)
        self.jobs[w.flight.key] = w
        self.dirty.add(w.flight.key)
        self._flush(now)

    def run(self):
        while not self.stop.is_set():
            try:
                self.wake.clear()
                self.tick(clock())
                from reroute.gmail_api import reflect_airport

                reflect_airport()
            except (OSError, sqlite3.Error, httpx.HTTPError, ValueError, TypeError, KeyError):
                log.error("항공편 감시 저장소 또는 처리 오류. 30초 후 재시도합니다.")
                self.stop.wait(30)
                continue
            if self.stop.wait(1):
                return
            if not any(w.due and w.due <= clock() for w in self.jobs.values()):
                self.wake.wait(10)

    def read(self, f):
        job = self.cache.get(f.key)
        return job if job and job.flight == f else None


def fresh(job, now):
    return bool(
        job
        and not job.failures
        and job.report
        and job.flight.depart.date() == now.date()
        and job.report.checked <= now < job.report.checked + 3 * MIN
    )


def track(booking, notice=None, at=None, urgent=False):
    if active and (f := Flight.booking(booking)):
        active.register(f, notice, at, urgent)


def view(booking, notice):
    if not active or not (f := Flight.booking(booking)):
        if notice == "cancelled":
            return {
                "airport_check": {
                    "state": "unavailable",
                    "status": None,
                    "arrival": None,
                    "checked": None,
                    "mail_cancelled": True,
                }
            }
        return {}
    w = active.read(f)
    r = w and w.report
    now = clock()
    state = w.compare(notice) if w else "pending"
    if state == "pending" and now.date() == f.depart.date():
        state = "checking"
    if now.date() > f.depart.date() or (
        r and r.status not in ("arrived", "cancelled") and now - r.checked > 15 * MIN
    ):
        state = "stale"
    return {
        "airport_check": {
            "state": state,
            "status": r.status if r else None,
            "checked": r.checked.isoformat() if r else None,
            "arrival": r.arrival.isoformat() if r and r.arrival else None,
            "mail_cancelled": notice == "cancelled",
        }
    }


def approval_check(booking, expected):
    if not active or not (f := Flight.booking(booking)):
        return
    job = active.read(f)
    if f.depart.date() != clock().date():
        raise HTTPException(409, "공항 운항정보는 출발 당일에만 확인할 수 있어요.")
    if not fresh(job, clock()):
        active.register(f, approval=True)
        raise HTTPException(409, "최신 운항정보를 다시 확인하고 있어요. 확인 후 승인해 주세요.")
    if job.compare(expected) != "verified":
        raise HTTPException(409, "공항 정보와 제안의 도착 시각을 다시 확인해 주세요.")


def start():
    global active
    key = os.getenv("KAC_SERVICE_KEY")
    if active or not key or os.getenv("KAC_MONITOR_ENABLED", "1") != "1":
        return
    if os.getenv("KAC_DB_TOKEN") and os.getenv("KAC_SESSION_FILE"):
        raise ValueError("항공 감시 저장소는 하나만 설정하세요.")
    if os.getenv("KAC_DB_TOKEN"):
        store = kac_store.Supabase()
    elif path := os.getenv("KAC_SESSION_FILE"):
        from reroute.kac_session import SessionStore

        store = SessionStore(path)
    else:
        store = kac_store.Local(os.getenv("KAC_DB_PATH", "runs/gmail/kac.sqlite3"))
    active = Monitor(store, key, int(os.getenv("KAC_DAILY_LIMIT", "5000")))
    active.thread.start()


def shutdown():
    global active
    if active:
        active.stop.set()
        active.wake.set()
        active.thread.join(timeout=12)
        active = None


@router.post("/internal/kac/tick", status_code=204)
def tick(x_kac_token: str = Header("")):
    token = os.getenv("KAC_TICK_TOKEN", "")
    if not token or not hmac.compare_digest(token.encode(), x_kac_token.encode()):
        raise HTTPException(403)
    if not active:
        raise HTTPException(503)
    active.wake.set()  # 외부 스케줄러도 일반 호출 한도와 due를 우회할 수 없다.
