"""동의한 개인 여행의 항공 메일 감지. Supabase 전용 저장소와 서버 암호화."""
import hashlib
import json
import logging
import os
import threading
from time import time

import httpx
from cryptography.fernet import Fernet, InvalidToken
from fastapi import HTTPException
from google.auth.exceptions import GoogleAuthError
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.errors import Error as GmailError
from googleapiclient.errors import HttpError
from httplib2 import HttpLib2Error

from reroute import gmail_api, gmail_push, personal_gmail
from reroute.agent import gmail_priority
from reroute.pipeline import gmail
from reroute.pipeline.notice_chain import linkable
from reroute.tools.flight_match import matching_flights, resolve_flight
from reroute.tools.timeutil import parse_aware
from reroute.types import Event, TripState

log = logging.getLogger(__name__)
_DAY = 86400
_RECOVERY_SECONDS = 300
_wake = threading.Event()
_halt = threading.Event()
_worker = None
_judge = None
# 같은 메일함에서 여러 여행이 watch를 공유한다. 중지와 갱신이 뒤엉키지 않게 한다.
_locks = [threading.Lock() for _ in range(32)]


class Reconnect(Exception):
    """동의 철회, 계정 불일치 또는 접근 만료."""


class StoreError(Exception):
    """저장소 오류 응답의 본문과 요청 정보를 외부에 노출하지 않는다."""


FAILURES = (StoreError, Reconnect, InvalidToken, GoogleAuthError, GmailError, HttpLib2Error, httpx.HTTPError,
            KeyError, ValueError, TypeError, OSError, OverflowError)


def enabled():
    return bool(os.getenv("SUPABASE_URL") and os.getenv("GMAIL_PERSONAL_PUSH_ENABLED") == "1")


def _digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def _mailbox(address):
    return _digest(address.casefold())


def key(store, trip):
    return _digest(f"{store.url}:{store.owner}:{trip}")


def _lock(mailbox):
    return _locks[int(mailbox[:2], 16) % len(_locks)]


def _cipher():
    return Fernet(os.environ["GMAIL_WATCH_KEY"].encode("ascii"))


def _rpc(op, **args):
    try:
        response = httpx.request(
            "POST", os.environ["SUPABASE_URL"].rstrip("/") + "/rest/v1/rpc/gmail_watch_store",
            headers={"apikey": os.environ["SUPABASE_PUBLISHABLE_KEY"]},
            json={"p_token": os.environ["GMAIL_WATCH_DB_TOKEN"], "op": op, "args": args},
            timeout=5, follow_redirects=False,
        )
        response.raise_for_status()
        return response.json() if response.content else None
    except (httpx.HTTPError, ValueError, KeyError):
        raise StoreError() from None


def initialize():
    for name in ("PUSH_TOPIC", "PUSH_SUBSCRIPTION", "PUSH_SERVICE_ACCOUNT", "PUSH_AUDIENCE",
                 "WATCH_DB_TOKEN", "WATCH_KEY", "CLIENT_ID", "CLIENT_SECRET"):
        if not os.getenv("GMAIL_" + name):
            raise RuntimeError(f"GMAIL_{name} is required")
    if not os.getenv("SUPABASE_URL", "").startswith("https://") or not os.getenv(
            "SUPABASE_PUBLISHABLE_KEY", "").startswith("sb_publishable_"):
        raise RuntimeError("개인 Gmail 감지용 Supabase 설정을 확인해 주세요")
    _cipher()


def _seal(data):
    return _cipher().encrypt(json.dumps(data, separators=(",", ":")).encode()).decode("ascii")


def _open(row):
    data = json.loads(_cipher().decrypt(row["sealed"]))
    if data["id"] != row["id"] or data["mailbox"] != row["mailbox"]:
        raise InvalidToken()
    return data


def _users(refresh, mailbox):
    response = httpx.post("https://oauth2.googleapis.com/token", data={
        "client_id": os.environ["GMAIL_CLIENT_ID"], "client_secret": os.environ["GMAIL_CLIENT_SECRET"],
        "grant_type": "refresh_token", "refresh_token": refresh,
    }, timeout=8, follow_redirects=False)
    if response.status_code == 400 and response.json().get("error") == "invalid_grant":
        raise Reconnect()
    response.raise_for_status()
    tokens = response.json()
    if "scope" in tokens and gmail.SCOPES[0] not in tokens["scope"].split():
        raise Reconnect()
    users = build("gmail", "v1", credentials=Credentials(tokens["access_token"]),
                  cache_discovery=False, static_discovery=True).users()
    profile = users.getProfile(userId="me").execute()
    if _mailbox(profile["emailAddress"]) != mailbox:
        raise Reconnect()
    return users, profile["historyId"]


def _watch(users):
    response = gmail_push.watch_inbox(users)
    return int(response["expiration"]) / 1000


def enroll(store, trip, refresh):
    row = store.load(trip)
    archive = row.itinerary
    if not store.google_email or row.finished_at or not archive or archive.clock != "gmail":
        raise HTTPException(409, "진행 중인 Gmail 여행에서만 감지를 켤 수 있어요.")
    flights = [{k: i[k] for k in ("id", "type", "flight", "depart", "arrive", "operating_date") if k in i}
               for i in archive.items if i["type"] == "flight" and i.get("flight") and i.get("arrive")
               and i.get("status") != "cancelled"]
    if not flights:
        raise HTTPException(409, "감지할 항공편이 없어요.")
    mailbox, uid = _mailbox(store.google_email), key(store, trip)
    state = TripState(trip_id=archive.trip_id, tz=archive.tz, items=flights, traveler={})
    with _lock(mailbox):
        if store.load(trip).finished_at:
            raise HTTPException(409, "종료된 여행이에요.")
        users, cursor = _users(refresh, mailbox)
        expiry = _watch(users)
        # watch 직전부터 읽어 등록 도중 도착한 메일도 포함한다.
        data = {"pending": [], "id": uid, "mailbox": mailbox, "owner": str(store.owner), "refresh": refresh,
                "watch_until": expiry, "state": state.model_dump(mode="json"), "events": [], "recent": [], "checked": 0}
        previous = _row(uid)
        if previous:
            if previous["mailbox"] != mailbox:
                raise Reconnect()
            prior = _open(previous)
            data["plans"] = prior.get("plans", {})
            data["asks"] = prior.get("asks", [])
            for field in ("events", "pending", "recent"):
                data[field] = prior[field]
            cursor = previous["cursor"]
        if not _rpc("enroll", id=uid, mailbox=mailbox, sealed=_seal(data), cursor=str(cursor),
                    owner=str(store.owner), trip=str(trip), revision=previous and previous["revision"]):
            raise HTTPException(409, "여행 또는 감지 상태가 바뀌었어요. 다시 확인해 주세요.")
    _wake.set()


def signal(address, number):
    """중복·역순 신호는 DB에서 제외한다."""
    if _rpc("signal", mailbox=_mailbox(address), number=str(number)):
        _wake.set()


def _row(uid):
    return _rpc("get", id=uid)


def remove(uid, address):
    with _lock(_mailbox(address) if address else uid):
        row = _rpc("remove", id=uid)
        if not row:
            return
        # 같은 주소의 시연 감지가 사용 중이면 Google의 메일함 단위 watch는 유지한다.
        demo = os.getenv("GMAIL_PUSH_EMAIL")
        if demo and gmail_push.enabled() and row["mailbox"] == _mailbox(demo):
            return
        # 삭제가 먼저다. Google이 응답하지 않아도 이후 수신 신호는 버린다.
        try:
            data = _open(row)
            if data.get("refresh"):
                users, _ = _users(data["refresh"], row["mailbox"])
                users.stop(userId="me").execute()
        except FAILURES:
            log.warning("Gmail watch 원격 중지 미확인. 서버 감지는 해제됨")


def snapshot(uid, address, *, plans=None):
    try:
        row = _row(uid)
    except StoreError:
        return {"status": "unavailable"}, []
    if not row:
        return {"status": "off"}, []
    if not address or row["mailbox"] != _mailbox(address):
        return {"status": "reconnect"}, []
    try:
        data = _open(row)
    except InvalidToken:
        return {"status": "reconnect"}, []
    state = "retry" if row["failed"] else "active"
    if not data.get("refresh") or row["expires"] <= time():
        state = "reconnect"
    if plans is not None:
        plans.update(data.get("plans", {}))
    asks = data.get("asks", [])  # 등록 안 된 발신자의 소식. 화면이 사용자에게 묻는다
    events = [Event.model_validate(record) for record in data["events"] + asks]
    return {"status": state, "version": _digest(json.dumps([data["events"], data.get("plans"), *([asks] if asks else [])]))[:16],
            "checked": data["checked"], "until": row["expires"]}, events


def _classify(data, mails):
    """원문은 메모리에서만 판정한다. 화면에는 항공편·운항일과 확인한 시각 구간만 전달한다."""
    state = TripState.model_validate(data["state"])
    asks = data.setdefault("asks", [])
    known = {item["source_record_id"] for item in data["events"] + asks}
    for previous in data["events"]:
        if previous.get("after"):
            state.notified.append({"key": {"flight": previous["flight"], "after": previous["after"]}})
    for mail in sorted(mails, key=lambda item: item.received_at):
        if mail.record_id in known or not mail.signed:
            continue
        try:
            event, _ = gmail.to_event(mail, state)
        except (ValueError, OverflowError):
            continue
        if not event or not (event.type in ("flight_arrival_changed", "flight_cancelled") or linkable(event)):
            continue
        if not gmail_api.accept(event, state):
            continue
        if event.type == "flight_cancelled":
            day = gmail.cancellation_day(mail, event.flight, state.tz)
            matches = matching_flights(state, event, day=day)
            if len(matches) != 1:
                continue
            if day is None:
                # 운항일을 모르면 다른 날의 결항일 수 있어 확정·철회하지 않는다.
                event.type = "flight_change_unclear"
            else:
                event.before = parse_aware(matches[0].arrive)
        if not resolve_flight(state, event):
            continue
        # 직전 시각을 모르는 공지도 남긴다. 읽는 쪽이 앞 공지와 이어 판정한다 (#351)
        event.type = "flight_arrival_changed" if linkable(event) else event.type
        event.body = gmail_priority.evidence(event)
        if not mail.verified:  # 판정·모델에는 쓰지 않는다
            asks.append(event.model_dump(mode="json"))
            known.add(mail.record_id)
            continue
        event.sender = "항공사"
        data["events"].append(event.model_dump(mode="json"))
        known.add(mail.record_id)
        if event.after:
            state.notified.append({"key": {"flight": event.flight, "after": event.after.isoformat()}})
    data["events"] = data["events"][-64:]
    data["asks"] = asks[-16:]


def _candidates(users, added):
    """평상시엔 추가된 ID와 검색 결과의 교집합, 최초·복구 시에는 검색 기간 전체."""
    def fetch(**params):
        return users.messages().list(userId="me", **params).execute()

    return personal_gmail.news_ids(fetch, added)


def _sync(row, data):
    users, baseline = _users(data["refresh"], row["mailbox"])
    if data["watch_until"] < time() + _DAY:
        data["watch_until"] = _watch(users)
    cursor = row["cursor"]
    ids = list(data["pending"])
    last_recovery = data.get("last_recovery")
    recover = last_recovery is None or time() - last_recovery >= _RECOVERY_SECONDS
    # 저장할 때 이번 Push 신호가 소비되므로 대기열이 있어도 새 이력을 먼저 반영한다.
    try:
        added, cursor = gmail_push.added_since(users, cursor)
    except HttpError as exc:
        if exc.resp.status != 404:
            raise
        cursor = baseline
        added = set()
        recover = True
    # 일반 푸시나 남은 묶음 처리가 검색 색인 지연 복구를 미루지 않게 한다.
    if recover:
        matches = _candidates(users, None)
        ids[:0] = [mid for mid in matches if mid in added]
        ids.extend(matches)
        # 최근 128개만 기억하면 129번째부터 매 복구 때 같은 메일이 다시 처리된다.
        current = {personal_gmail.record_id(data["owner"], mid) for mid in matches}
        data["recent"] = [rid for rid in data["recent"] if rid in current]
        data["last_recovery"] = int(time())
    elif added:
        ids[:0] = _candidates(users, added)
    seen = set(data["recent"])
    data["pending"] = [mid for mid in dict.fromkeys(ids)
                       if personal_gmail.record_id(data["owner"], mid) not in seen]
    if data["pending"]:
        senders = gmail.load_senders()
        mails = []
        for mid in data["pending"][:personal_gmail.NEWS_BATCH]:
            rid = personal_gmail.record_id(data["owner"], mid)
            try:
                email = gmail_push._read(users, mid, senders)
            except HttpError as exc:
                if exc.resp.status != 404:
                    raise
                email = None
            if email:
                email.record_id = rid
                mails.append(email)
            data["recent"].append(rid)
        del data["pending"][:personal_gmail.NEWS_BATCH]
        _classify(data, mails)
    data["checked"] = int(time())
    return str(cursor)


def check(uid):
    row = _rpc("claim", id=uid)
    if not row:
        return
    with _lock(row["mailbox"]):
        # 대기하는 동안 다른 요청이 감지를 중지하거나 다시 등록했을 수 있다.
        if (_row(uid) or {}).get("revision") != row["revision"]:
            return
        try:
            data = _open(row)
        except InvalidToken:
            log.warning("Gmail 감지 키와 저장소를 확인해 주세요")
            return
        known = {e["source_record_id"] for e in data["events"]}
        cursor = row["cursor"]
        failed = False
        try:
            cursor = _sync(row, data)
        except FAILURES as exc:
            data = _open(row)  # 부분 조회로 커서나 중복 목록이 전진하지 않게 한다.
            if isinstance(exc, Reconnect) or (isinstance(exc, HttpError) and exc.resp.status == 401):
                data.pop("refresh", None)
            else:
                failed = True
                log.warning("Gmail 감지 일시 실패. 같은 커서에서 다시 확인합니다")
        else:
            ids = {e["source_record_id"] for e in data["events"]}
            if _judge and ids - known:
                try:
                    _judge(row, data, known)
                except (*FAILURES, HTTPException, RuntimeError, AttributeError):
                    # 모델·일정 복원 오류가 Gmail 조회 커서를 되돌리거나 감지 스레드를 멈추지 않게 한다.
                    log.warning("Gmail 변경은 보존하고 우선 조치 판단만 보류합니다")
            data["plans"] = {k: v for k, v in data.get("plans", {}).items() if k in ids}
        if failed:
            delay = 60
        else:
            remaining = data.get("last_recovery", 0) + _RECOVERY_SECONDS - int(time())
            delay = max(1, min(5 if data["pending"] else _RECOVERY_SECONDS, remaining))
        _rpc("save", id=uid, revision=row["revision"], sealed=_seal(data), cursor=cursor,
             signal=row["signal"], failed=failed, paused="refresh" not in data, delay=delay)


def drain():
    for uid in _rpc("due"):
        if _halt.is_set():
            return
        check(uid)


def _loop():
    while not _halt.is_set():
        _wake.clear()
        try:
            drain()
        except FAILURES:
            log.warning("개인 Gmail 감지 저장소를 확인해 주세요")
        _wake.wait(10)


def start(judge=None):
    global _worker, _judge
    _judge = judge
    if enabled() and not (_worker and _worker.is_alive()):
        initialize()
        _halt.clear()
        _worker = threading.Thread(target=_loop, daemon=True, name="personal-gmail-watch")
        _worker.start()


def stop():
    _halt.set()
    _wake.set()
    if _worker:
        _worker.join(timeout=5)
