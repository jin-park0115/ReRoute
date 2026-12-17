"""#188 단일 서버 저장소의 RLS 범위, 재시작, 버전 경합을 검증한다."""

import json
import time
from datetime import datetime, timedelta

import httpx
import pytest

from reroute.kac import KST
from reroute.kac_session import SCENARIO, SessionStore

NOW = datetime(2026, 12, 17, 15, tzinfo=KST)


@pytest.fixture
def cloud(tmp_path, monkeypatch):
    path = tmp_path / "session.json"
    monkeypatch.setenv("SUPABASE_URL", "https://example.supabase.co")
    monkeypatch.setenv("SUPABASE_PUBLISHABLE_KEY", "sb_publishable_example")
    rows = []

    def auth(url, **kw):
        assert url.endswith(("/signup", "grant_type=refresh_token"))
        return httpx.Response(
            200,
            request=httpx.Request("POST", url),
            json={
                "access_token": "test",
                "refresh_token": "refresh",
                "expires_at": int(time.time()) + 3600,
                "user": {"id": "worker", "is_anonymous": True},
            },
        )

    def request(method, url, headers, params, json, **kwargs):
        assert url.endswith("/rest/v1/trip_memory")
        assert headers["Authorization"] == "Bearer test"
        if method == "POST":
            assert json["scenario_id"] == SCENARIO
            rows.append({**json, "id": str(len(rows)), "revision": 0, "user_id": "worker"})
            result = rows[-1:]
        else:
            assert params["scenario_id"] == "eq." + SCENARIO
            if method == "PATCH":
                row = rows[int(params["id"][3:])]
                result = []
                if params["revision"] == f"eq.{row['revision']}":
                    row.update(json)
                    result = [row]
            else:
                result = rows
        return httpx.Response(200, request=httpx.Request(method, url), json=result)

    monkeypatch.setattr(httpx, "post", auth)
    monkeypatch.setattr(httpx, "request", request)
    store = SessionStore(path)
    store.provision()
    return store, rows


def test_restore_budget_and_reuse_old_rows(cloud):
    store, rows = cloud
    store.provision()
    assert len(rows) == 1
    store.call("load", NOW)
    store.call("save", NOW, flight_id="20261217-KE1209-GMP-CJU", payload={"status": "delayed"})
    assert store.call("reserve", NOW, cap=1)["reserved"]
    restart = SessionStore(store.path)
    assert restart.call("load", NOW) == {"used": 1, "watches": [{"status": "delayed"}]}
    assert not restart.call("reserve", NOW + timedelta(minutes=1), cap=1)["reserved"]
    tomorrow = NOW + timedelta(days=1)
    assert restart.call("load", tomorrow) == {"used": 0, "watches": []}
    assert "KE1209" not in str(rows)
    restart.call("save", tomorrow, flight_id="20261218-KE1207-GMP-CJU", payload={"status": "scheduled"})
    assert len(rows) == 2


def test_stale_budget_cannot_authorize_another_call(cloud):
    store, _ = cloud
    other = SessionStore(store.path)
    for s in (store, other):
        s.call("load", NOW)
    store.call("reserve", NOW, cap=1)
    with pytest.raises(ValueError, match="버전"):
        other.call("reserve", NOW, cap=1)
    assert not other.call("reserve", NOW, cap=1)["reserved"]


def test_renewal_and_owner_isolation(cloud):
    store, rows = cloud
    stored = json.loads(store.path.read_text())
    store.path.write_text(json.dumps({**stored, "expires": 0}))
    store.call("load", NOW)
    assert json.loads(store.path.read_text())["expires"] > time.time()
    rows[0]["user_id"] = "someone-else"
    with pytest.raises(ValueError, match="소유자"):
        store.call("load", NOW)
