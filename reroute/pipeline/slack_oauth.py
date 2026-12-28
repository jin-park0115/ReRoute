"""#161. 여행별 개인 OAuth 연결. 연결 유지를 선택한 여행만 별도의 서버 키로 복구한다."""

import os
import re
import secrets
from time import monotonic
from urllib.parse import urlencode

import httpx
from cryptography.fernet import Fernet

from reroute.pipeline.slack_source import (
    PRODUCTION,
    ReadError,
    _failure,
    _rate_limit,
    deployed,
    live_enabled,
)

ORIGINS = ("https://localhost:5173", "https://127.0.0.1:5173")
SCOPES = ("mpim:read", "mpim:history")
BASE = "https://slack.com/api/"
# 실행 중인 계정용 키. 복구용 키와 분리한다.
_CIPHER = Fernet(Fernet.generate_key())


def allowed_origin(origin):
    return origin == PRODUCTION if deployed() else origin in ORIGINS


def valid_scopes(scopes):
    """Slack이 사용자 토큰에 자동으로 붙이는 identify만 예외로 허용한다."""
    if not isinstance(scopes, str):
        return False
    granted = {scope.strip() for scope in scopes.split(",")}
    return granted - {"identify"} == set(SCOPES)


def _credentials():
    client = os.getenv("SLACK_CLIENT_ID", "").strip()
    secret = os.getenv("SLACK_CLIENT_SECRET", "").strip()
    if not live_enabled() or not client or not secret:
        raise ReadError("서버의 Slack 앱 Client ID와 Client Secret을 확인해 주세요.")
    return client, secret


def _request(method, **kwargs):
    """코드·토큰·Slack 오류 본문은 사용자와 로그에 돌려주지 않는다."""
    try:
        send = httpx.get if method == "users.conversations" else httpx.post
        res = send(BASE + method, timeout=5, follow_redirects=False, **kwargs)
        if res.status_code == 429:
            raise _rate_limit(res.headers.get("Retry-After"))
        if res.status_code != 200:
            raise _failure(str(res.status_code))
        result = res.json()
        if not isinstance(result, dict) or result.get("ok") is not True:
            raise _failure(result.get("error") if isinstance(result, dict) else None)
        return result
    except (httpx.HTTPError, TypeError, ValueError):
        # 복구 시 신원·참여 여부 확인은 네트워크 장애 뒤 다시 시도할 수 있다.
        if method in ("auth.test", "users.conversations"):
            raise ReadError("Slack 연결을 확인하지 못했어요. 잠시 후 다시 확인할게요.", 30) from None
        raise ReadError("Slack 연결에 실패했어요. 잠시 후 다시 시도해 주세요.") from None


class Account:
    """한 여행에서 발급한 일회용 state와 한 명의 사용자 토큰만 허용한다."""

    def __init__(self):
        self.team = self.user = None
        self._pending = None
        self._token = None
        self._allowed = set()
        self._retry_at = 0.0

    @property
    def connected(self):
        return bool(self._token)

    @property
    def pending(self):
        return self._pending is not None and monotonic() < self._pending[1]

    def begin(self, origin):
        if not allowed_origin(origin) or self.connected:
            raise ReadError("ReRoute에서 기존 연결을 해제한 뒤 다시 시도해 주세요.")
        client, _ = _credentials()
        redirect = origin + "/slack-callback.html"
        state = secrets.token_urlsafe(32)
        self._pending = (state, monotonic() + 300, redirect)
        return "https://slack.com/oauth/v2/authorize?" + urlencode({
            "client_id": client, "user_scope": ",".join(SCOPES), "state": state, "redirect_uri": redirect,
        })

    def finish(self, origin, state, code):
        pending = self._pending
        if (not pending or not state.isascii() or not secrets.compare_digest(pending[0], state)
                or not allowed_origin(origin) or pending[2] != origin + "/slack-callback.html"):
            raise ReadError("이 여행에서 시작한 Slack 연결인지 확인해 주세요.")
        self._pending = None
        if monotonic() >= pending[1] or not code:
            raise ReadError("Slack 연결이 취소되었거나 만료됐어요. 다시 연결해 주세요.")
        result = _request("oauth.v2.access", auth=_credentials(), data={"code": code, "redirect_uri": pending[2]})
        user = result.get("authed_user")
        user = user if isinstance(user, dict) else {}
        token = user.get("access_token")
        scopes = user.get("scope")
        if (not isinstance(token, str) or not token or not token.isascii() or token.startswith("xoxb-")
                or any(c.isspace() for c in token) or user.get("token_type", "user") != "user"
                or not valid_scopes(scopes)
                or result.get("access_token") or result.get("bot_user_id")):
            raise ReadError("Slack 앱의 사용자 권한을 mpim:read와 mpim:history 두 개로 설정해 주세요.")
        team = result.get("team")
        if deployed():
            team_id = team.get("id") if isinstance(team, dict) else None
            if not isinstance(team_id, str) or not re.fullmatch(r"T[A-Z0-9]+", team_id):
                raise ReadError("Slack 워크스페이스를 확인할 수 없어요.")
            self.team = team_id
            uid = user.get("id")
            self.user = uid if isinstance(uid, str) and re.fullmatch(r"[UW][A-Z0-9]+", uid) else None
        self._token = _CIPHER.encrypt(token.encode("ascii"))

    def restore(self, saved):
        self.team, self.user = saved.team, saved.user
        self._token = _CIPHER.encrypt(saved.token.encode("ascii"))

    def verify(self, room):
        """복구한 토큰의 실제 사용자와 워크스페이스, 현재 참여 중인 방을 다시 대조한다."""
        result = _request("auth.test", headers={"Authorization": "Bearer " + self._access_token()})
        if (result.get("team_id"), result.get("user_id")) != (self.team, self.user):
            raise ReadError("기존 Slack 계정과 일치하지 않아요. 다시 연결해 주세요.")
        self.groups()
        self.token_for(room)

    def _access_token(self):
        sealed = self._token
        if not sealed:
            raise ReadError("내 Slack 계정을 다시 연결해 주세요.")
        return _CIPHER.decrypt(sealed).decode("ascii")

    def groups(self):
        if not live_enabled() or not self.connected:
            raise ReadError("먼저 내 Slack 계정을 연결해 주세요.")
        if monotonic() < self._retry_at:
            raise _rate_limit(None)
        groups = {}
        params = {"types": "mpim", "exclude_archived": "true", "limit": 200}
        cursors = set()
        while True:
            try:
                page = _request("users.conversations", params=dict(params),
                                headers={"Authorization": "Bearer " + self._access_token()})
            except ReadError as exc:
                if exc.retry:
                    self._retry_at = monotonic() + exc.retry
                raise
            rows = page.get("channels")
            meta = page.get("response_metadata") or {}
            if not isinstance(rows, list) or not isinstance(meta, dict):
                raise ReadError("그룹 DM 목록을 확인할 수 없어요.")
            for row in rows:
                if (not isinstance(row, dict) or row.get("is_mpim") is not True or row.get("is_im")
                        or row.get("is_archived") or row.get("is_member") is False):
                    continue
                cid = row.get("id")
                if isinstance(cid, str) and re.fullmatch(r"[CG][A-Z0-9]+", cid):
                    name = row.get("name")
                    groups[cid] = name if isinstance(name, str) and name else "그룹 DM"
            cursor = meta.get("next_cursor")
            if not cursor:
                break
            if not isinstance(cursor, str) or cursor in cursors or len(cursors) >= 100:
                raise ReadError("목록 조회가 끝나지 않았어요. 다시 시도해 주세요.")
            cursors.add(cursor)
            params["cursor"] = cursor
        self._allowed = set(groups)
        return [{"id": key, "name": value} for key, value in groups.items()]

    def token_for(self, cid):
        if not live_enabled() or not self.connected or cid not in self._allowed:
            raise ReadError("연결한 계정의 그룹 DM 목록에서 한 곳을 선택해 주세요.")
        return self._access_token()

    def clear(self):
        self._token = self._pending = self.team = self.user = None
        self._allowed.clear()
        self._retry_at = 0.0

    def disconnect(self):
        token = self._access_token() if self.connected else None
        self.clear()
        if not token:
            return True
        try:
            result = _request("auth.revoke", headers={"Authorization": "Bearer " + token})
            return result.get("revoked") is True
        except ReadError:
            return False
