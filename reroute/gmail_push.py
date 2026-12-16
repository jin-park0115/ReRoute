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
    return os.getenv("GMAIL_PUSH_ENABLED") == "1"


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


def _save_mails(db, mails):
    from reroute.gmail_api import receive_push
    fresh = []
    for mid, mail in mails:
        if not db.execute("SELECT 1 FROM mail WHERE id=?", (mid,)).fetchone():
            fresh.append((mid, mail))
    if fresh:
        receive_push([mail for _, mail in fresh if mail.verified])
        db.executemany("INSERT OR IGNORE INTO mail VALUES (?, ?)",
                       [(mid, mail.model_dump_json() if mail.verified else None) for mid, mail in fresh])


def _sync(*, renew=False):
    with _lock, closing(_db()) as db, db:
        _restore(db)
        users = gmail.gmail_service()
        row = db.execute("SELECT history, expires FROM cursor WHERE id=1").fetchone()
        if not row or (renew and row[1] < time.time() * 1000 + 24 * 3600 * 1000):
            mailbox = users.getProfile(userId="me").execute()["emailAddress"]
            if mailbox.lower() != os.environ["GMAIL_PUSH_EMAIL"].lower():
                raise RuntimeError("Gmail token does not match GMAIL_PUSH_EMAIL")
            watch = users.watch(userId="me", body={"topicName": os.environ["GMAIL_PUSH_TOPIC"],
                "labelIds": ["INBOX"], "labelFilterBehavior": "include"}).execute()
            if not row:
                # watch 이후 변경은 아래 history 조회가 이어서 처리한다.
                db.execute("INSERT INTO cursor VALUES (1, ?, ?)", (watch["historyId"], int(watch["expiration"])))
                row = (watch["historyId"], int(watch["expiration"]))
                initial = users.messages().list(userId="me", q="in:inbox newer_than:7d", maxResults=20).execute()
                senders = gmail.load_senders()
                _save_mails(db, [(m["id"], gmail.read_message(users.messages(), m["id"], senders))
                                 for m in initial.get("messages", [])])
            else:
                db.execute("UPDATE cursor SET expires=? WHERE id=1", (int(watch["expiration"]),))
        cursor = row[0]
        ids = set()
        token = None
        try:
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
        except HttpError as exc:
            if exc.resp.status != 404:
                raise
            # 오래된 historyId는 만료된다. 받은편지함 전체를 페이지별로 다시 조회한다.
            next_cursor = users.getProfile(userId="me").execute()["historyId"]
            token = None
            while True:
                args = {"userId": "me", "labelIds": ["INBOX"], "maxResults": 500}
                if token:
                    args["pageToken"] = token
                page = users.messages().list(**args).execute()
                ids.update(m["id"] for m in page.get("messages", []))
                token = page.get("nextPageToken")
                if not token:
                    break
        senders = gmail.load_senders()
        mails = []
        for mid in ids:
            if db.execute("SELECT 1 FROM mail WHERE id=?", (mid,)).fetchone():
                continue
            try:
                mails.append((mid, gmail.read_message(users.messages(), mid, senders)))
            except HttpError as exc:
                if exc.resp.status != 404:  # 삭제된 메시지는 건너뛴다.
                    raise
        _save_mails(db, mails)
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
    if not enabled():
        raise HTTPException(404)
    await run_in_threadpool(_verify, request.headers.get("authorization"))
    try:
        envelope = await request.json()
        if envelope["subscription"] != os.environ["GMAIL_PUSH_SUBSCRIPTION"]:
            raise HTTPException(403, "Unexpected subscription")
        data = json.loads(base64.urlsafe_b64decode(envelope["message"]["data"]))
        if not isinstance(data["historyId"], (str, int)) or not data["emailAddress"]:
            raise ValueError()
        expected = os.getenv("GMAIL_PUSH_EMAIL")
        if expected and data["emailAddress"].lower() != expected.lower():
            raise HTTPException(403, "Unexpected mailbox")
    except (KeyError, ValueError, TypeError):
        raise HTTPException(400, "Invalid push envelope") from None
    # 알림은 깨우기 신호다. 저장한 커서부터 읽고 실패하면 Pub/Sub가 재전송한다.
    await run_in_threadpool(_sync)
