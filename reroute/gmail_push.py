"""Gmail watch와 인증된 Pub/Sub 푸시를 연결한다. 단일 서버 프로세스용."""

import base64
import json
import logging
import os
import sqlite3
import threading
import time
from contextlib import closing
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from google.auth.exceptions import GoogleAuthError
from google.auth.transport.requests import Request as GoogleRequest
from google.oauth2 import id_token
from googleapiclient.errors import HttpError
from starlette.concurrency import run_in_threadpool

from reroute.pipeline import gmail

router = APIRouter(prefix="/gmail")
log = logging.getLogger(__name__)
_lock = threading.Lock()
_stop = threading.Event()
_thread: threading.Thread | None = None
_restored = False


def enabled() -> bool:
    from reroute import gmail_watch

    if os.getenv("GMAIL_PUSH_ENABLED") != "1":
        return False
    # Supabase 서버에서 시연 계정도 함께 쓸 때는 두 감지와 시연 주소를 명시해야 한다.
    return not os.getenv("SUPABASE_URL") or (gmail_watch.enabled() and bool(os.getenv("GMAIL_PUSH_EMAIL")))


def _db():
    path = Path(os.getenv("GMAIL_PUSH_DB") or gmail.ROOT / "runs/gmail/push.sqlite3")
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=30)
    db.execute("CREATE TABLE IF NOT EXISTS cursor (id INTEGER PRIMARY KEY, history TEXT, expires INTEGER)")
    db.execute("CREATE TABLE IF NOT EXISTS mail (id TEXT PRIMARY KEY, data TEXT)")
    return db


def _restore(db):
    global _restored
    if not _restored:
        from reroute.gmail_api import receive_push
        receive_push([gmail.Mail.model_validate_json(row[0]) for row in db.execute("SELECT data FROM mail WHERE data IS NOT NULL ORDER BY rowid")])
        _restored = True


RECENT = {"q": "in:inbox newer_than:7d", "maxResults": 20}  # 처음 조회·historyId 만료 때 다시 읽는 범위


def _read(users, mid, senders):
    """메일 한 통. 지워졌거나 못 읽는 메일은 None: 한 통 때문에 동기화 전체가 멈추지 않게(read_gmail과 같은 예외)."""
    try:
        return gmail.read_message(users.messages(), mid, senders)
    except HttpError as exc:
        if exc.resp.status != 404:  # 삭제된 메시지만 건너뛴다. 나머지는 Pub/Sub 재전송으로 다시 시도
            raise
    except (ValueError, TypeError, LookupError, AttributeError, OverflowError):
        log.warning("Gmail message %s skipped: cannot parse", mid)
    return None


def _save_mails(db, mails):
    """None(못 읽은 메일)도 (id, NULL)로 남겨 다시 읽지 않는다."""
    from reroute.gmail_api import receive_push
    fresh = []
    for mid, mail in mails:
        if not db.execute("SELECT 1 FROM mail WHERE id=?", (mid,)).fetchone():
            fresh.append((mid, mail))
    if fresh:
        receive_push([mail for _, mail in fresh if mail and mail.signed])
        db.executemany("INSERT OR IGNORE INTO mail VALUES (?, ?)",
                       [(mid, mail.model_dump_json() if mail and mail.signed else None) for mid, mail in fresh])


def watch_inbox(users):
    return users.watch(userId="me", body={"topicName": os.environ["GMAIL_PUSH_TOPIC"],
                       "labelIds": ["INBOX"], "labelFilterBehavior": "include"}).execute()


def added_since(users, cursor):
    """Gmail이 반환한 마지막 페이지의 커서까지 읽는다. 푸시가 알려준 값으로 건너뛰지 않는다."""
    ids = set()
    token = None
    while True:
        args = {"userId": "me", "startHistoryId": cursor, "historyTypes": ["messageAdded"], "labelId": "INBOX"}
        if token:
            args["pageToken"] = token
        page = users.history().list(**args).execute()
        for change in page.get("history", []):
            ids.update(x["message"]["id"] for x in change.get("messagesAdded", []))
        token = page.get("nextPageToken")
        if not token:
            next_cursor = page["historyId"]
            break
    return ids, next_cursor


def _sync(*, renew=False):
    with _lock, closing(_db()) as db, db:
        _restore(db)
        users = gmail.gmail_service()
        row = db.execute("SELECT history, expires FROM cursor WHERE id=1").fetchone()
        if not row or (renew and row[1] < time.time() * 1000 + 24 * 3600 * 1000):
            mailbox = users.getProfile(userId="me").execute()["emailAddress"]
            if mailbox.lower() != os.environ["GMAIL_PUSH_EMAIL"].lower():
                raise RuntimeError("Gmail token does not match GMAIL_PUSH_EMAIL")
            watch = watch_inbox(users)
            if not row:
                # watch 이후 변경은 아래 history 조회가 이어서 처리한다.
                db.execute("INSERT INTO cursor VALUES (1, ?, ?)", (watch["historyId"], int(watch["expiration"])))
                row = (watch["historyId"], int(watch["expiration"]))
                initial = users.messages().list(userId="me", **RECENT).execute()
                senders = gmail.load_senders()
                _save_mails(db, [(m["id"], _read(users, m["id"], senders)) for m in initial.get("messages", [])])
            else:
                db.execute("UPDATE cursor SET expires=? WHERE id=1", (int(watch["expiration"]),))
        ids = set()
        try:
            ids, next_cursor = added_since(users, row[0])
        except HttpError as exc:
            if exc.resp.status != 404:
                raise
            # 오래된 historyId는 만료된다. 처음 조회와 같은 범위(최근 7일, 20통)만 다시 읽는다.
            next_cursor = users.getProfile(userId="me").execute()["historyId"]
            page = users.messages().list(userId="me", **RECENT).execute()
            ids.update(m["id"] for m in page.get("messages", []))
        senders = gmail.load_senders()
        _save_mails(db, [(mid, _read(users, mid, senders)) for mid in ids
                         if not db.execute("SELECT 1 FROM mail WHERE id=?", (mid,)).fetchone()])
        db.execute("UPDATE cursor SET history=? WHERE id=1", (next_cursor,))


def _loop():
    while not _stop.is_set():
        try:
            _sync(renew=True)  # 푸시 누락 복구 및 만료 전 갱신
        except Exception:
            log.exception("Gmail push maintenance failed")
        _stop.wait(300)


def start():
    global _thread
    if enabled() and not (_thread and _thread.is_alive()):
        for name in ("GMAIL_PUSH_TOPIC", "GMAIL_PUSH_AUDIENCE", "GMAIL_PUSH_SERVICE_ACCOUNT", "GMAIL_PUSH_SUBSCRIPTION", "GMAIL_PUSH_EMAIL"):
            if not os.getenv(name):
                raise RuntimeError(f"{name} is required for Gmail push")
        _stop.clear()
        _thread = threading.Thread(target=_loop, daemon=True, name="gmail-watch")
        _thread.start()


def stop():
    _stop.set()
    if _thread:
        _thread.join(timeout=5)


def _verify(auth: str | None):
    if not auth or not auth.startswith("Bearer "):
        raise HTTPException(401, "Missing bearer token")
    try:
        claims = id_token.verify_oauth2_token(auth[7:], GoogleRequest(), os.environ["GMAIL_PUSH_AUDIENCE"])
    except (ValueError, GoogleAuthError):  # 서명·만료·audience 불일치, 공개키 조회 실패
        raise HTTPException(401, "Invalid push token") from None
    if claims.get("email") != os.environ["GMAIL_PUSH_SERVICE_ACCOUNT"] or claims.get("email_verified") is not True:
        raise HTTPException(403, "Unexpected push identity")


@router.post("/push", status_code=204)
async def push(request: Request):
    from reroute import gmail_watch

    personal = gmail_watch.enabled()
    if not personal and not enabled():
        raise HTTPException(404)
    await run_in_threadpool(_verify, request.headers.get("authorization"))
    try:
        envelope = await request.json()
        if envelope["subscription"] != os.environ["GMAIL_PUSH_SUBSCRIPTION"]:
            raise HTTPException(403, "Unexpected subscription")
        data = json.loads(base64.urlsafe_b64decode(envelope["message"]["data"]))
        cursor, address = str(data["historyId"]), data["emailAddress"]
        if not isinstance(address, str) or not address or not (
            0 < len(cursor) <= 20 and cursor.isascii() and cursor.isdecimal() and int(cursor) > 0
        ):
            raise ValueError()
        expected = os.getenv("GMAIL_PUSH_EMAIL")
        if personal:
            # 인증된 신호만 내구성 있게 접수한다. 메일 조회는 워커가 잠금 밖에서 한다.
            await run_in_threadpool(gmail_watch.signal, address, int(cursor))
            # 같은 구독을 쓰는 시연 메일함 알림은 아래 기존 동기화로도 넘긴다
            if not (enabled() and expected and address.lower() == expected.lower()):
                return
        if expected and data["emailAddress"].lower() != expected.lower():
            raise HTTPException(403, "Unexpected mailbox")
    except gmail_watch.StoreError:
        raise HTTPException(503, "감지 신호 저장을 다시 시도해 주세요.") from None
    except (KeyError, ValueError, TypeError):
        raise HTTPException(400, "Invalid push envelope") from None
    # 알림은 깨우기 신호다. 저장한 커서부터 읽고 실패하면 Pub/Sub가 재전송한다.
    await run_in_threadpool(_sync)
