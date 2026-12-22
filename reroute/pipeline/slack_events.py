"""#307. Slack 서명을 검증하고 감지에 동의한 여행에만 그룹 DM 이벤트를 전달한다."""

import hmac
import json
import os
import re
from threading import Lock
from time import time

from fastapi import BackgroundTasks, HTTPException, Request

from reroute.pipeline import slack_source

RECOVERY_SECONDS = 300
_subscriptions = {}
_lock = Lock()


def enabled():
    return bool(slack_source.live_enabled() and os.getenv("SLACK_SIGNING_SECRET", "").strip())


def subscribe(watch):
    channel = watch.channel
    if not (channel.live and channel.account and channel.account.team and enabled()):
        return False
    with _lock:
        _subscriptions[watch] = (channel.account.team, channel.id, watch.signal)
    return True


def unsubscribe(watch):
    with _lock:
        _subscriptions.pop(watch, None)


async def _verified(request):
    if not enabled():
        raise HTTPException(404)
    stamp = request.headers.get("x-slack-request-timestamp", "")
    signature = request.headers.get("x-slack-signature", "")
    if (not re.fullmatch(r"[0-9]{10}", stamp) or abs(time() - int(stamp)) > 300
            or not re.fullmatch(r"v0=[0-9a-f]{64}", signature)):
        raise HTTPException(401)
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > 1024 * 1024:
            raise HTTPException(413)
        body.extend(chunk)
    key = os.environ["SLACK_SIGNING_SECRET"].strip().encode()
    expected = hmac.new(key, b"v0:" + stamp.encode() + b":" + body, "sha256").hexdigest()
    if not hmac.compare_digest(signature, "v0=" + expected):
        raise HTTPException(401)
    try:
        data = json.loads(body)
    except (ValueError, RecursionError):
        raise HTTPException(400) from None
    if not isinstance(data, dict):
        raise HTTPException(400)
    return data


def _message(event):
    """수정은 수정본만, 삭제는 철회할 글의 식별자만 남긴다."""
    subtype = event.get("subtype")
    if subtype == "message_deleted":
        return {"ts": event.get("deleted_ts"), "deleted": True}
    msg = event.get("message") if subtype == "message_changed" else event
    if not isinstance(msg, dict) or msg.get("bot_id") or not msg.get("user"):
        return None
    edited = msg.get("edited") or {}
    if not isinstance(edited, dict) or (subtype == "message_changed" and not edited.get("ts")):
        return None
    return {k: msg[k] for k in ("ts", "text", "user", "thread_ts", "edited", "subtype") if k in msg}


async def receive(request: Request, background: BackgroundTasks):
    data = await _verified(request)
    if data.get("type") == "url_verification" and isinstance(data.get("challenge"), str):
        return {"challenge": data["challenge"]}
    event = data.get("event")
    if (data.get("type") != "event_callback" or not data.get("event_id")
            or not isinstance(event, dict) or event.get("type") != "message"):
        return {"ok": True}
    # 수정·삭제 알림은 channel_type이 생략되기도 한다. OAuth로 확인한 방만 아래에서 대조한다.
    if event.get("channel_type") != "mpim" and not (
        "channel_type" not in event and event.get("subtype") in ("message_changed", "message_deleted")
    ):
        return {"ok": True}
    # Slack의 authorizations에는 같은 방을 볼 수 있는 사용자 중 한 명만 올 수 있다.
    # 여행별로 OAuth에서 확인한 워크스페이스·선택한 방·현재 감지 세대가 모두 맞아야 한다.
    with _lock:
        targets = [(watch, signal) for watch, (team, room, signal) in _subscriptions.items()
                   if team == data.get("team_id") and room == event.get("channel")]
    if targets and (msg := _message(event)) and msg.get("ts"):
        for watch, signal in targets:
            background.add_task(watch.receive, signal, msg)
    return {"ok": True}
