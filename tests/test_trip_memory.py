"""Supabase 요청 경계만 대체한다. 사용자 상태, 카드, 추천·삭제는 실제 경로를 지난다."""

import base64
import hashlib
import json
from collections import OrderedDict
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import httpx
import pytest
from fastapi.testclient import TestClient

from reroute import api, gmail_api, trip_memory
from reroute.agent import chat, tools_read, user_events
from reroute.agent.chat import interpret
from reroute.types import Event, Item


@pytest.fixture
def db(monkeypatch, gmail_inbox):
    monkeypatch.setenv("SUPABASE_URL", "https://example.supabase.co")
    monkeypatch.setenv("SUPABASE_PUBLISHABLE_KEY", "sb_publishable_test")
    monkeypatch.setenv("REROUTE_MODE", "cached")
    monkeypatch.setattr(trip_memory, "_active", OrderedDict())
    owners = {"Bearer A": str(uuid4()), "Bearer B": str(uuid4())}
    rows = {}
    reviews = {}
    completed = set()
    preferences = {}
    flags = {"fail": False, "conflict": False, "reviews": reviews}

    def stamp():  # DB 트리거 stamp_trip: 저장할 때마다 바뀐다
        flags["saves"] = flags.get("saves", 0) + 1
        return f"2026-12-22T00:00:00.{flags['saves']:06d}+00:00"

    def request(method, url, *, headers, params=None, json=None, **kwargs):
        assert headers["apikey"] == "sb_publishable_test"
        if url.endswith("/rest/v1/rpc/save_slack_plans"):
            assert method == "POST" and "Authorization" not in headers
            assert set(json) == {"p_trip", "p_owner", "p_key", "p_plans"}
            row = rows.get(json["p_trip"])
            if flags["fail"]:
                raise httpx.ConnectError("private failure")
            if (not row or row["user_id"] != json["p_owner"] or row.get("finished_at")
                    or row.get("slack_plan_writer") != hashlib.sha256(json["p_key"].encode()).hexdigest()):
                return httpx.Response(200, json=False)
            row.update(slack_plans=json["p_plans"], updated_at=stamp())
            flags["plan_writes"] = flags.get("plan_writes", 0) + 1
            return httpx.Response(200, json=True)
        owner = owners.get(headers["Authorization"])
        if not owner:
            return httpx.Response(401)
        if url.endswith("/auth/v1/user"):
            return httpx.Response(200, json={"id": owner, "is_anonymous": False,
                                             "email": headers["Authorization"][-1] + "@example.test",
                                             "email_confirmed_at": "2026-12-21T01:00:00Z",
                                             "app_metadata": {"provider": "google"}, **flags.get("auth", {})})
        if url.endswith("/rest/v1/rpc/reserve_chat_llm_call"):
            if flags.get("no_budget_table"):  # 마이그레이션 전 DB
                return httpx.Response(404)
            ok = flags.setdefault("budget", 0) < api.DAILY_LLM_CALLS
            flags["budget"] += ok
            return httpx.Response(200, json=ok)
        if url.endswith("/rest/v1/rpc/save_travel_onboarding"):
            assert method == "POST" and set(json) == {"p_trip", "p_revision", "p_memory", "p_shared_revision", "p_shared"}
            if flags["fail"]:
                raise httpx.ConnectError("private failure")
            row = rows[json["p_trip"]]
            current = preferences.get(owner, {"revision": -1, "options": {}})
            if (flags["conflict"] or row["user_id"] != owner or row["revision"] != json["p_revision"]
                    or (json["p_shared"] and current["revision"] != json["p_shared_revision"])):
                return httpx.Response(412)
            if json["p_shared"]:
                preferences[owner] = {"user_id": owner, "revision": current["revision"] + 1,
                                      "options": {**current["options"], **json["p_shared"]}}
            row.update(memory=json["p_memory"], revision=row["revision"] + 1, updated_at=stamp())
            completed.add(owner)
            return httpx.Response(200, json=[row])
        if url.endswith("/rest/v1/user_onboarding"):
            if method == "POST":
                assert json == {"onboarding_done": True} and "resolution=ignore-duplicates" in headers["Prefer"]
                if flags["fail"]:
                    raise httpx.ConnectError("private failure")
                completed.add(owner)
            else:
                assert params["user_id"] == f"eq.{owner}"
            return httpx.Response(200, json=[{"user_id": owner, "onboarding_done": True}] if owner in completed else [])
        if url.endswith("/rest/v1/booking_review"):
            assert method == "GET" and params["user_id"] == f"eq.{owner}"
            if flags.get("read_error"):
                return httpx.Response(503)
            return httpx.Response(200, json=[r for r in reviews.values()
                                             if r["user_id"] == owner and params["trip_id"] == "eq." + r["trip_id"]])
        if url.endswith("/rest/v1/travel_preferences"):
            if method == "POST":
                if owner in preferences:
                    return httpx.Response(409)
                preferences[owner] = dict(user_id=owner, revision=0, **json)
            else:
                assert params["user_id"] == f"eq.{owner}"
                if method == "PATCH":
                    if owner not in preferences or params["revision"] != f"eq.{preferences[owner]['revision']}":
                        return httpx.Response(200, json=[])
                    preferences[owner].update(json)
            return httpx.Response(200, json=[preferences[owner]] if owner in preferences else [])
        if url.endswith("/rest/v1/rpc/create_trip_with_history"):
            assert method == "POST" and set(json) == {"p_reviews", "p_memory", "p_previous", "p_itinerary"}
            if flags["fail"]:
                raise httpx.ConnectError("private failure")
            uid = str(uuid4())
            prev = json["p_previous"]
            assert not prev or rows[prev]["user_id"] == owner
            for review in json["p_reviews"]:
                assert set(review) == {"source", "source_record_id", "picked"}
                for target in (uid, prev) if prev else (uid,):
                    key = (owner, target, review["source"], review["source_record_id"])
                    reviews[key] = dict(user_id=owner, trip_id=target, **review)
            rows[uid] = {"id": uid, "user_id": owner, "revision": 0, "scenario_id": "custom", "memory": json["p_memory"]}
            rows[uid].update(itinerary=json["p_itinerary"], updated_at=stamp())
            return httpx.Response(200, json=[rows[uid]])
        assert url.endswith("/rest/v1/trip_memory")
        if method == "POST":
            if flags["fail"]:
                raise httpx.ConnectError("private failure")
            uid = str(uuid4())
            rows[uid] = dict(id=uid, user_id=owner, revision=0, updated_at=stamp(), **json)
            return httpx.Response(201, json=[rows[uid]])
        if method == "GET" and "select" in params:
            assert params["user_id"] == f"eq.{owner}" and params["scenario_id"] == "neq.kac-monitor-v1"
            if params["select"] == "id,revision,chat_log,user_id,scenario_id,memory":
                assert params["chat_log"] == 'cs.[{"resume":{}}]' and params["finished_at"] == "is.null"
                if flags.get("turn_read_error"):
                    return httpx.Response(503)
                return httpx.Response(200, json=[{key: r[key] for key in params["select"].split(",")}
                                                for r in rows.values() if r["user_id"] == owner
                                                and params.get("id") != "neq." + r["id"] and not r.get("finished_at")
                                                and any("resume" in msg for msg in r.get("chat_log", []))])
            if params["select"] == "memory":  # 온보딩을 끝낸 최근 여행
                assert params["memory->>onboarded"] == "eq.true" and params["order"].startswith("updated_at.desc")
                done = [r for r in rows.values() if r["user_id"] == owner and r["memory"].get("onboarded")]
                done.sort(key=lambda r: r["updated_at"], reverse=True)
                return httpx.Response(200, json=[{"memory": deepcopy(r["memory"])} for r in done[:params["limit"]]])
            return httpx.Response(200, json=[{"id": r["id"], "scenario_id": r["scenario_id"],
                                                  "finished_at": r.get("finished_at"), "label": (r.get("itinerary") or {}).get("label"),
                                                  **{k: (r.get("itinerary") or {}).get(k) for k in ("hidden", "start", "tz", "items")}}
                                             for r in rows.values() if r["user_id"] == owner])
        row = rows.get(params["id"].removeprefix("eq."))
        assert params["user_id"] == f"eq.{owner}"
        if not row or row["user_id"] != owner:
            return httpx.Response(200, json=[])
        if method == "GET" and flags.get("fail_turn_reads") == row["id"]:
            raise httpx.ReadTimeout("turn cleanup read unavailable")
        if method == "PATCH":
            if set(json) == {"revision", "chat_log"} and flags.get("fail_turn_writes"):
                flags["fail_turn_writes"] -= 1
                raise httpx.ConnectError("turn cleanup write unavailable")
            if flags["fail"] or (flags.get("turn_write_error") and set(json) == {"revision", "chat_log"}):
                raise httpx.ConnectError("private failure")
            if (race := flags.get("race")) and "itinerary" in json:  # 읽고 쓰는 사이에 다른 화면이나 다른 서버가 먼저 저장
                race(row)
            if (flags["conflict"] or params["revision"] != f"eq.{row['revision']}"
                    or params.get("updated_at", f"eq.{row.get('updated_at')}") != f"eq.{row.get('updated_at')}"):
                return httpx.Response(200, json=[])
            if set(json) == {"itinerary"}:  # 버전을 올리지 않는 저장은 알린 메일 기록만 바꾼다
                old, new = (deepcopy(i) for i in (row["itinerary"], json["itinerary"]))
                for i in (old, new):
                    (i.get("bookings") or {}).pop("told", None)
                assert {**old, "bookings": old.get("bookings") or {"sources": {}, "declined": []}} == new
            elif set(json) != {"slack_plan_writer"}:
                assert json["revision"] == row["revision"] + 1
            row.update(json, updated_at=stamp())
            if set(json) == {"revision", "chat_log"} and flags.pop("lose_turn_response", False):
                raise httpx.ReadTimeout("no response after turn cleanup")
        return httpx.Response(200, json=[row])

    monkeypatch.setattr(httpx, "request", request)
    # 테스트용 모델은 첫 소식에만 사용한다. 챗봇은 유료 호출 없이 규칙으로 해석한다.
    monkeypatch.setattr(chat, "interpret", lambda t, state, mode, now, reserve=None: (chat.by_rules(t, state, now), "rules", 0))
    return rows, flags


def start(user="A", scenario="S5"):
    # https: Gmail 세션 쿠키는 Secure라 https에서만 돌려보낸다
    c = TestClient(api.app, base_url="https://testserver", headers={"Authorization": f"Bearer {user}"})
    r = c.post("/reset", json={"scenario_id": scenario})
    assert r.status_code == 200, r.text
    c.headers["X-Trip-Id"] = r.json()["instance_id"]
    return c


def gmail(c, token):
    """화면처럼 토큰을 서버 세션에 한 번 넘기고 이후엔 쿠키만 보낸다. None이면 연결 끊기"""
    r = c.delete("/gmail/session") if token is None else c.post("/gmail/session", json={"token": token})
    assert r.status_code == 200, r.text


def trip(c):
    r = c.get("/trip")
    assert r.status_code == 200, r.text
    return r.json()


@pytest.mark.parametrize("origin", ["https://reroute-demo.vercel.app", "https://rerroute.duckdns.org"])
def test_slack_public_oauth_per_user_trip_and_workspace(db, monkeypatch, origin):
    for key, value in {"REROUTE_PUBLIC": "1", "RENDER_EXTERNAL_URL": "https://example.onrender.com",
                       "REROUTE_SLACK_LIVE": "1", "REROUTE_SLACK_ORIGIN": "https://reroute-demo.vercel.app",
                       "SLACK_CLIENT_ID": "123.456", "SLACK_CLIENT_SECRET": "fixture-secret"}.items():
        monkeypatch.setenv(key, value)
    calls = []

    def slack(method, **kwargs):
        calls.append(method)
        if method == "oauth.v2.access":
            assert kwargs["data"]["redirect_uri"] == origin + "/slack-callback.html"
            code = kwargs["data"]["code"]
            return {"team": {"id": "T" + code}, "authed_user": {
                "access_token": "fixture-" + code, "scope": "mpim:history,mpim:read"}}
        assert method == "users.conversations" and kwargs["params"]["types"] == "mpim"
        return {"channels": [{"is_mpim": True, "id": "G" + kwargs["headers"]["Authorization"][-1]}]}

    monkeypatch.setattr(api.slack_oauth, "_request", slack)
    a, b, other = start("A"), start("B"), start("A")
    path = "/slack/oauth/start"
    assert a.post(path).status_code == 403
    assert a.post(path, headers={"Origin": "https://127.0.0.1:5173"}).status_code == 403
    assert TestClient(api.app).post(path, headers={"Origin": origin}).status_code == 401
    for client in (a, b, other):
        client.headers["Origin"] = origin
    assert b.post(path, headers={"X-Trip-Id": a.headers["X-Trip-Id"]}).status_code >= 400
    for client, code in ((a, "A"), (b, "B")):
        result = client.post(path)
        assert result.status_code == 200, result.text
        params = parse_qs(urlsplit(result.json()["url"]).query)
        assert params["redirect_uri"] == [origin + "/slack-callback.html"]
        assert params["user_scope"] == ["mpim:read,mpim:history"] and "scope" not in params
        data = {"code": code, "state": params["state"][0]}
        finish = "/slack/oauth/finish"
        assert other.post(finish, json=data).status_code == 412
        assert client.post(finish, json=data).json() == {"connected": True}
        assert client.post(finish, json=data).status_code == 412
        assert client.post("/slack/groups").json() == [{"id": "G" + code, "name": "그룹 DM"}]
    assert other.post("/slack/groups").status_code == 412
    watch = "/slack/watch"
    assert not a.post(watch, json={"action": "select", "value": "GB"}).json()["trip"]["slack"]["ticket"]
    result = a.post(watch, json={"action": "select", "value": "https://app.slack.com/client/TA/GA"})
    ticket = result.json()["trip"]["slack"]["ticket"]
    assert ticket and a.post(watch, json={"action": "start", "value": ticket}).status_code == 412
    assert calls == ["oauth.v2.access", "users.conversations"] * 2
    assert "fixture-" not in str(db[0]) and "fixture-" not in str(trip(a))
    # 브라우저는 같은 사이트의 GET에 Origin을 붙이지 않는다. 조회만 열고 나머지 확인은 그대로 둔다
    del a.headers["Origin"]
    assert a.get(watch).status_code == 200
    assert a.get(watch, headers={"Origin": "https://evil.example"}).status_code == 403
    assert a.get(watch, headers={"Authorization": ""}).status_code == 401
    assert b.get(watch, headers={"X-Trip-Id": a.headers["X-Trip-Id"]}).status_code >= 400
    assert a.post(watch, json={"action": "start", "value": ticket, "consent": True}).status_code == 403
    assert a.post("/slack/groups").status_code == 403
    a.headers["Origin"] = origin
    monkeypatch.delenv("REROUTE_SLACK_ORIGIN")
    assert a.post(path).status_code == 403


def reject(c, pid):
    return c.post("/reject", json={"proposal_id": pid, "reason": "cost_over", "chosen_instead": "ALT-LIMO"})


@pytest.mark.parametrize("bag", [True, False])
@pytest.mark.parametrize("restart", [True, False])
def test_baggage_question_survives_restart_and_answer_is_trip_only(db, bag, restart):
    rows, _ = db
    c = start(scenario="S3")
    original = trip(c)
    if restart:
        trip_memory._active.clear()
    opened = trip(c)
    assert opened["steps"] == original["steps"]
    assert opened["notified"] == original["notified"]
    assert "위탁 수하물" in opened["steps"][0]["reason"]
    assert "msg-ke1207" not in str(rows[c.headers["X-Trip-Id"]]["itinerary"])
    reply = {"text": "수하물 있어" if bag else "수하물 없어"}
    response = c.post("/chat", json=reply)
    assert response.is_success
    result = response.json()["trip"]
    assert result["traveler"]["checked_bag"] is bag
    assert result["steps"][-1]["decision"] == ("intervene" if bag else "resume_silent")
    assert len(result["proposals"]) == int(bag)
    assert "checked_bag" in result["overrides"] and "checked_bag" not in result["shared"]
    c.post("/chat", json=reply)
    assert trip(c)["proposals"] == result["proposals"]
    trip_memory._active.clear()
    restored = trip(c)
    assert restored["traveler"]["checked_bag"] is bag
    assert len(restored["proposals"]) == int(bag)
    assert all(not n["event_id"].startswith("Q-") for n in restored["notified"])
    c.post("/chat", json={"text": "수하물 없어" if bag else "수하물 있어"})
    assert trip(c)["traveler"]["checked_bag"] is bag
    assert trip(c)["proposals"] == restored["proposals"]


@pytest.mark.parametrize("change", ["correction", "cancelled", "other_flight", "unverified"])
def test_baggage_question_expires_only_for_matching_new_notice(db, change):
    c = start(scenario="S3")
    session, = trip_memory._active.values()
    original = session["events"]["EVT-301"]
    event = original.model_copy(update={
        "event_id": "NEW", "source_record_id": "NEW", "occurred_at": original.occurred_at + timedelta(minutes=5),
        "type": "flight_arrival_changed" if change == "correction" else "flight_cancelled",
        "flight": "KE9999" if change == "other_flight" else original.flight,
        "sender_verified": change != "unverified", "after": original.before if change == "correction" else None,
    })
    api._process(session, event)
    assert c.post("/chat", json={"text": "오늘 일정 알려줘"}).is_success
    for _ in range(2):
        trip_memory._active.clear()
        current = trip(c)
        if change in ("other_flight", "unverified"):
            assert "위탁 수하물" in current["steps"][0]["reason"]
            break
        assert not current["proposals"]
        c.post("/chat", json={"text": "수하물 있어"})
        assert trip(c)["traveler"]["checked_bag"] is None
        assert not trip(c)["proposals"]


@pytest.mark.parametrize("mismatch", ["booking", "event", "arrival"])
def test_baggage_question_rejects_replaced_booking_or_event(db, mismatch):
    rows, _ = db
    c = start(scenario="S3")
    itinerary = rows[c.headers["X-Trip-Id"]]["itinerary"]
    ref = itinerary["baggage_question"]
    if mismatch == "booking":
        ref["flight_id"] = "FLT-2"
    elif mismatch == "event":
        ref["event_id"] = "EVT-999"
    else:
        ref["change"]["after"] = "2027-05-24T10:15:00Z"
    trip_memory._active.clear()
    assert not trip(c)["steps"]
    c.post("/chat", json={"text": "수하물 있어"})
    assert trip(c)["traveler"]["checked_bag"] is None and not trip(c)["proposals"]


def test_baggage_question_restored_proposal_can_be_approved_once(db):
    c = start(scenario="S3")
    trip_memory._active.clear()
    trip(c)
    assert c.post("/chat", json={"text": "수하물 있어"}).is_success
    proposal, = trip(c)["proposals"]
    assert proposal["source_event_id"] == "EVT-301"
    assert c.post("/approve", json={"proposal_id": proposal["proposal_id"]}).is_success
    trip_memory._active.clear()
    restored = trip(c)
    assert restored["proposals"] == [{**proposal, "status": "approved"}]
    assert not restored["steps"]
    assert not c.post("/approve", json={"proposal_id": proposal["proposal_id"]}).is_success


def test_baggage_question_does_not_cross_users_or_trips(db):
    pending = start(scenario="S3")
    another = start(scenario="S1")
    other_user = start("B", scenario="S3")
    assert other_user.post("/chat", json={"text": "수하물 없어"}).is_success
    trip_memory._active.clear()
    for c in (another, other_user):
        before = trip(c)
        c.post("/chat", json={"text": "수하물 있어"})
        assert trip(c)["proposals"] == before["proposals"]
        assert trip(c)["traveler"]["checked_bag"] == before["traveler"]["checked_bag"]
    assert trip(pending)["traveler"]["checked_bag"] is None
    assert pending.post("/chat", json={"text": "수하물 있어"}).is_success
    assert len(trip(pending)["proposals"]) == 1
    assert trip(other_user)["traveler"]["checked_bag"] is False


@pytest.mark.parametrize("auth", [
    {"is_anonymous": True},
    {"app_metadata": {"provider": "email"}, "user_metadata": {"provider": "google"}},
    {"app_metadata": {}},
    {"app_metadata": None},
])
def test_personal_trips_require_google_before_read_or_write(db, auth):
    rows, flags = db
    client = start()
    before = len(rows)
    flags["auth"] = auth
    assert client.get("/trips").status_code == 401
    assert client.get("/trip").status_code == 401
    assert client.post("/reset", json={"scenario_id": "S1"}).status_code == 401
    assert len(rows) == before


def test_identity_and_trip_boundaries(db):
    guest = TestClient(api.app)
    assert guest.get("/trip").status_code == 401
    assert guest.post("/reset", headers={"Authorization": "Bearer fake"}).status_code == 401
    a, b = start(), start("B")
    pid = trip(a)["proposals"][0]["proposal_id"]
    assert b.post("/approve", json={"proposal_id": pid}).status_code == 404
    assert reject(b, pid).status_code == 404
    assert b.post("/approve").status_code == 404
    card = a.post("/chat", json={"text": "예산 45000원으로 변경"}).json()["card"]["card_id"]
    assert b.post("/chat/confirm", json={"card_id": card}).status_code == 404
    assert not trip(b)["chat"]
    assert a.post("/chat/confirm", json={"card_id": card}).status_code == 200
    assert trip(b)["options"]["max_extra_cost"] == 50000
    assert a.post("/reset", json={"scenario_id": "S5"}).status_code == 200
    assert a.post("/approve", json={"proposal_id": pid}).status_code == 404
    assert trip(b)["proposals"][0]["status"] == "pending_approval"
    b.headers["X-Trip-Id"] = a.headers["X-Trip-Id"]
    assert b.get("/trip").status_code == 404
    assert b.delete("/memory").status_code == 404
    assert b.post("/reset", json={"scenario_id": "S5"}).status_code == 404
    assert reject(b, pid).status_code == 404


@pytest.mark.parametrize("onboarded", [True, False])
def test_rejected_proposal_stays_closed_after_restart(db, onboarded):
    c = start()
    if onboarded:
        assert c.post("/onboarding/done").is_success
    pid = trip(c)["proposals"][0]["proposal_id"]
    assert reject(c, pid).is_success
    before = trip(c)
    trip_memory._active.clear()
    restored = trip(c)
    assert restored["proposals"] == before["proposals"]
    assert restored["proposals"][0]["status"] == "rejected"
    assert restored["preferences_log"][0]["proposal_id"] == pid
    assert c.post("/approve", json={"proposal_id": pid}).status_code == 409
    assert reject(c, pid).status_code == 409
    assert trip(c)["preferences_log"] == before["preferences_log"]


def test_s5_persistence_is_idempotent_and_deletable(db):
    rows, _ = db
    c = start()
    card = c.post("/chat", json={"text": "예산 45000원으로 변경"}).json()["card"]["card_id"]
    assert c.post("/chat/confirm", json={"card_id": card}).is_success
    for count in (1, 2):
        p = trip(c)["proposals"][0]
        assert p["alternative_id"] == "ALT-TAXI"
        pid = p["proposal_id"]
        assert reject(c, pid).is_success
        assert reject(c, pid).status_code == 409
        assert len(trip(c)["preferences_log"]) == count
        trip_memory._active.clear()  # 서버 재시작은 새 추천 요청이 아니다.
        assert reject(c, pid).status_code == 412
        assert trip(c)["options"]["max_extra_cost"] == 45000
        assert reject(c, pid).status_code == 409
        assert trip(c)["proposals"][0]["status"] == "rejected"
        # 같은 조건으로 다시 비교하려면 사용자가 직접 시연을 다시 시작한다.
        assert c.post("/reset", json={"scenario_id": "S5"}).is_success
        assert reject(c, pid).status_code == 404
    assert trip(c)["proposals"][0]["alternative_id"] == "ALT-LIMO"
    assert len(trip(c)["chat"]) == 3 and trip(c)["chat"][1]["historical_card"]
    assert trip(start())["preferences_log"] == []
    assert trip(c)["preferences_log"][-1]["count"] == 2
    data = c.delete("/memory").json()
    assert data["options"]["max_extra_cost"] == 45000
    assert data["proposals"][0]["alternative_id"] == "ALT-TAXI"
    saved = rows[c.headers["X-Trip-Id"]]["memory"]
    assert set(saved) == {"rejections", "options", "cleared", "overrides", "overrides_version", "onboarded"}
    assert saved["overrides_version"] == 2
    assert saved["overrides"] == ["max_extra_cost"]
    assert not saved["rejections"] and len(saved["cleared"]) == 2
    trip_memory._active.clear()
    assert trip(c)["proposals"][0]["alternative_id"] == "ALT-TAXI"
    assert reject(c, pid).status_code == 404
    assert trip(c)["preferences_log"] == []


def test_failed_save_never_publishes_a_change(db):
    _, flags = db
    c = start()
    pid = trip(c)["proposals"][0]["proposal_id"]
    for key, status in (("fail", 503), ("conflict", 412)):
        flags[key] = True
        result = reject(c, pid)
        assert result.status_code == status and "private failure" not in result.text
        assert trip(c)["proposals"][0]["status"] == "pending_approval"
        assert not trip(c)["preferences_log"]
        flags[key] = False
    assert reject(c, pid).is_success


def test_same_record_id_different_trips(db, monkeypatch):
    original = tools_read._RECORDS
    a, b = start(), start("B")

    def probe(text, *args, **kwargs):
        before = tools_read._RECORDS.get("same", {}).get("body", "-")
        tools_read._RECORDS["same"] = {"body": text}
        return {"reply": before, "action": None, "card": None, "llm_calls": 0}

    monkeypatch.setattr(chat, "reply", probe)
    for c, message, expected in [(a, "one", "-"), (b, "two", "-"), (a, "three", "one"), (b, "four", "two")]:
        assert c.post("/chat", json={"text": message}).json()["reply"] == expected
        assert tools_read._RECORDS is original


def test_incomplete_config_never_uses_shared_session(db, monkeypatch):
    monkeypatch.delenv("SUPABASE_URL")
    assert TestClient(api.app).get("/trip").status_code == 503


def test_options_apply_together_and_invalidate_old_card(db):
    c = start()
    old = trip(c)["proposals"][0]["proposal_id"]
    card = c.post("/chat", json={"text": "승인해줘"}).json()["card"]["card_id"]
    assert c.post("/options", json={"max_extra_cost": 10000, "max_transfers": 7}).status_code == 422
    assert trip(c)["options"]["max_extra_cost"] == 50000
    saved = c.post("/options", json={"max_extra_cost": 10000, "max_transfers": 0}).json()
    assert saved["proposals"][0]["alternative_id"] == "ALT-LIMO"
    assert c.post("/chat/confirm", json={"card_id": card}).status_code == 404
    assert c.post("/approve", json={"proposal_id": old}).status_code == 404
    trip_memory._active.clear()
    restored = trip(c)
    assert restored["options"]["max_transfers"] == 0
    assert restored["proposals"][0]["alternative_id"] == "ALT-LIMO"


def test_clear_keeps_approval_and_budget(db):
    c = start()
    assert reject(c, trip(c)["proposals"][0]["proposal_id"]).is_success
    reset = c.post("/reset", json={"scenario_id": "S5"}).json()
    pid = reset["proposals"][0]["proposal_id"]
    assert c.post("/approve", json={"proposal_id": pid}).is_success
    result = c.delete("/memory").json()
    assert not result["preferences_log"]
    assert result["proposals"][0]["status"] == "approved"
    assert result["options"]["max_extra_cost"] == 50000


def test_restored_schedule_rebuilds_approval_and_preserves_vendor_deadline(db):
    rows, flags = db
    c = start()
    old = trip(c)["proposals"][0]["proposal_id"]
    pending = c.post("/chat", json={"text": "택시로 해줘"}).json()["card"]
    item = {"name": "카페", "at": "2027-05-25T10:00"}
    flags["conflict"] = True
    assert c.post("/items", json=item).status_code == 412
    assert all(i["id"] != "USR-1" for i in trip(c)["items"])
    flags["conflict"] = False
    assert c.post("/items", json=item).is_success
    before = trip(c)
    row = rows[c.headers["X-Trip-Id"]]
    assert pending["card_id"] not in str(row) and "택시로 해줘" not in str(row["itinerary"])
    trip_memory._active.clear()
    restored = trip(c)
    assert restored["items"] == before["items"] and restored["schedule_log"] == before["schedule_log"]
    assert restored["chat"][1]["historical_card"] and "card" not in restored["chat"][1]
    assert c.post("/chat/confirm", json={"card_id": pending["card_id"]}).status_code == 404
    assert c.post("/approve", json={"proposal_id": old}).status_code == 404
    pid = restored["proposals"][0]["proposal_id"]
    approved = c.post("/approve", json={"proposal_id": pid})
    assert approved.status_code == 200, approved.json().get("reason")
    before = trip(c)
    assert any(i.get("reply_deadline") and i.get("vendor_proposal_id") == pid for i in before["items"])
    trip_memory._active.clear()
    restored = trip(c)
    assert restored["items"] == before["items"] and restored["proposals"] == before["proposals"]
    assert c.post("/approve", json={"proposal_id": pid}).status_code == 409
    assert c.delete("/items/USR-1").is_success
    trip_memory._active.clear()
    assert next(i for i in trip(c)["items"] if i["id"] == "USR-1")["status"] == "cancelled"
    assert c.post("/reset", json={"scenario_id": "S5"}).is_success
    trip_memory._active.clear()
    # #199 이후 동일 여행 ID의 초기화는 승인한 요청을 다시 실행하지 않는다.
    reopened = trip(c)
    assert reopened["schedule_log"][-1]["after"] is None
    assert reopened["proposals"] == before["proposals"]
    assert next(i for i in reopened["items"] if i["type"] == "rental")["vendor_proposal_id"] == pid


def test_chat_edit_and_simulated_request_restore_without_actionable_cards(db):
    rows, flags = db
    c = start()
    original = trip(c)
    card = c.post("/chat", json={"text": "약속 30분 늦춰줘"}).json()["card"]
    flags["fail"] = True
    assert c.post("/chat/confirm", json={"card_id": card["card_id"]}).status_code == 503
    assert trip(c)["items"] == original["items"]
    flags["fail"] = False
    assert c.post("/chat/confirm", json={"card_id": card["card_id"]}).is_success
    card = c.post("/chat", json={"text": "렌터카 픽업 내일 10시로 바꿔줘"}).json()["card"]
    assert c.post("/chat/confirm", json={"card_id": card["card_id"]}).is_success
    edited = trip(c)
    assert edited["items"] != original["items"]
    saved = rows[c.headers["X-Trip-Id"]]["memory"]
    assert card["action"]["text"] not in str(saved) and "약속 30분" not in str(saved)
    assert card["action"]["text"] not in str(rows[c.headers["X-Trip-Id"]]["itinerary"])
    trip_memory._active.clear()
    restored = trip(c)
    assert restored["items"] == edited["items"]
    assert [m["id"] for m in restored["chat"]] == [m["id"] for m in edited["chat"]]
    assert all("card" not in m for m in restored["chat"])
    assert restored["vendor_requests"][0]["at"] == edited["vendor_requests"][0]["at"]
    assert restored["vendor_requests"][0]["simulated"]


def test_restore_recalculates_delay_and_rejects_malformed_saved_times(db):
    rows, _ = db
    c = start()
    assert c.post("/onboarding/done").is_success
    saved = rows[c.headers["X-Trip-Id"]]["itinerary"]
    saved["delay"] = {"reported_at": "2027-05-24T20:00:00+09:00", "minutes": 60,
                      "arrival": "2027-05-24T21:45:00+09:00"}
    trip_memory._active.clear()
    assert set(trip(c)["delay_impact"]) == {"at_risk", "unconfirmed"}
    saved["items"][0]["arrive"] = "bad time"
    trip_memory._active.clear()
    assert c.get("/trip").status_code == 503


def test_demo_reply_bound_to_saved_request_and_owner(db):
    _, flags = db
    a, b = start(), start("B")
    pid = trip(a)["proposals"][0]["proposal_id"]
    assert a.post("/approve", json={"proposal_id": pid}).is_success
    car = next(i for i in trip(a)["items"] if i["type"] == "rental")
    body = {"request_id": car["demo_request_id"], "outcome": "declined"}
    assert b.post("/chat/demo-reply", json=body).status_code == 404
    trip_memory._active.clear()
    assert trip(a)["items"]
    flags["conflict"] = True
    assert a.post("/chat/demo-reply", json=body).status_code == 412
    flags["conflict"] = False
    assert not trip(a)["chat"]
    response = a.post("/chat/demo-reply", json=body)
    assert response.is_success and "차선책" in response.json()["reply"]
    trip_memory._active.clear()
    restored = trip(a)
    assert next(i for i in restored["items"] if i["id"] == car["id"])["vendor_status"] == "declined"
    assert a.post("/chat/demo-reply", json=body).status_code == 404


def test_restore_blocks_deleted_duplicates_and_bad_rows(db):
    rows, _ = db
    c = start()
    pid = trip(c)["proposals"][0]["proposal_id"]
    assert reject(c, pid).is_success
    row = rows[c.headers["X-Trip-Id"]]
    saved = row["memory"]["rejections"][0]
    assert c.delete("/memory").is_success
    row["memory"]["rejections"] = [saved, saved]
    trip_memory._active.clear()
    assert not trip(c)["preferences_log"]
    row["memory"]["options"]["unknown"] = "unexpected"
    trip_memory._active.clear()
    assert c.get("/trip").status_code == 503


def test_recommendation_recovers_when_budget_becomes_sufficient(db):
    c = start()
    saved = c.post("/options", json={"max_extra_cost": 0}).json()
    assert not any(p["status"] == "pending_approval" for p in saved["proposals"])
    trip_memory._active.clear()
    assert not trip(c)["proposals"]
    saved = c.post("/options", json={"max_extra_cost": 50000}).json()
    assert any(p["status"] == "pending_approval" and p["alternative_id"] == "ALT-TAXI" for p in saved["proposals"])


def test_onboarding_settings_and_items_are_private(db):
    a, b = start(), start("B")
    old = trip(a)["proposals"][0]["proposal_id"]
    answers = {"decide_style": "pick", "buffer_min": 30, "can_drive": False, "max_extra_cost": 10000}
    for name, value in answers.items():
        result = a.post("/options", json={"name": name, "value": value})
        assert result.is_success and result.json()["traveler"][name] == value
    current = a.post("/onboarding/done").json()
    assert current["onboarded"] and current["proposals"][0]["alternative_id"] == "ALT-LIMO"
    assert a.post("/approve", json={"proposal_id": old}).status_code == 404
    assert a.post("/items", json={"name": "카페", "at": "2027-05-25T10:00"}).is_success
    assert any(i["id"] == "USR-1" for i in trip(a)["items"])
    other = trip(b)
    assert not other["onboarded"] and other["proposals"][0]["alternative_id"] == "ALT-TAXI"
    assert not any(i["id"] == "USR-1" for i in other["items"])
    assert b.delete("/items/USR-1").status_code == 400
    assert a.post("/options", json={"must_keep": ["USR-1"]}).is_success
    trip_memory._active.clear()
    restored = trip(a)
    assert answers.items() <= restored["traveler"].items()
    assert restored["steps"][0]["personalized"]["decide_style"] == "pick"
    assert "USR-1" in restored["traveler"]["must_keep"]
    assert restored["onboarded"] and any(i["id"] == "USR-1" for i in restored["items"])


def test_onboarding_is_once_per_account_and_options_are_per_trip(db):
    a, other, b = start(), start(), start("B")
    settings = {"decide_style": "pick", "buffer_min": 0, "can_drive": False, "max_extra_cost": 45000,
                "max_transfers": 0, "checked_bag": False, "heavy_luggage": True, "preferred_transport": "taxi",
                "allow_flight_change": False}
    assert a.post("/options", json=settings).is_success
    assert a.post("/onboarding/done").is_success
    assert a.post("/onboarding/done").is_success
    assert trip(other)["onboarded"] and trip(other)["traveler"]["max_extra_cost"] == 50000
    trip_memory._active.clear()
    restored = trip(a)
    assert restored["onboarded"] and settings.items() <= restored["traveler"].items()
    assert not trip(b)["onboarded"]
    assert trip(start())["onboarded"]


def onboard(c, options):
    return c.post("/onboarding/done", json={"options": options})


def share(c, options):
    """설정 화면의 '모든 여행' 취향 저장."""
    now = trip(c)
    return c.post("/preferences", json={"options": {**now["shared"], **options}, "revision": now["shared_revision"]})


def test_first_onboarding_answers_start_every_new_trip(db):
    a, other = start(), start()
    answers = {"max_extra_cost": 10000, "checked_bag": False, "place_interests": ["art", "cafe"]}
    assert not trip(a)["onboarded"]
    done = onboard(a, answers).json()
    common = {"max_extra_cost": 10000, "checked_bag": False}
    assert done["onboarded"] and done["shared"] == common and not done["overrides"]
    assert all(done["traveler"][k] == v for k, v in answers.items())
    trip_memory._active.clear()
    assert trip(a)["onboarded"] and all(trip(a)["traveler"][k] == v for k, v in answers.items())
    for c in (other, start()):  # 이미 있던 여행도, 새로 연 여행도 다시 묻지 않는다
        assert trip(c)["onboarded"] and common.items() <= trip(c)["traveler"].items()
    # 다시 고른 취향은 그 여행에만 남는다
    again = onboard(a, {"max_extra_cost": 45000, "place_interests": ["sea"]}).json()
    assert again["traveler"]["max_extra_cost"] == 45000 and again["overrides"] == ["max_extra_cost"]
    assert again["shared"] == common
    made = a.post("/trips", json={"title": "부산"}).json()
    assert made["onboarded"] and common.items() <= made["traveler"].items() and not made["overrides"]
    assert made["traveler"]["place_interests"] == ["sea"]  # 관심사는 최근 여행에서 이어받는다
    real = start()
    real.headers["X-Trip-Id"] = made["instance_id"]  # 실제 여행에는 예시 장소를 추천하지도 넣지도 않는다
    when = "2030-05-25T10:00"
    assert real.get("/places/recommendations", params={"at": when}).status_code == 503
    assert real.post("/items", json={"name": "애월 식당", "at": when, "place_id": "AEWOL-REST"}).status_code == 400
    for bad in (["bar"], ["art", "art"], "art"):
        assert onboard(a, {"place_interests": bad}).status_code == 422


def test_account_onboarded_only_in_its_trip_is_not_asked_again(db):
    """12/22~24에는 완료와 답을 여행에만 저장했다. 그 계정도 다시 묻지 않고 지난 답으로 시작한다."""
    rows, _ = db
    a = start()
    memory = rows[a.headers["X-Trip-Id"]]["memory"]
    memory.update(onboarded=True, overrides=["max_extra_cost"])
    memory["options"].update(max_extra_cost=10000, place_interests=["cafe"])
    trip_memory._active.clear()
    made = a.post("/trips", json={"title": "부산"}).json()
    assert made["onboarded"] and not made["shared"]
    assert made["traveler"]["max_extra_cost"] == 10000 and made["traveler"]["place_interests"] == ["cafe"]
    assert share(a, {"max_extra_cost": 30000}).is_success  # 설정의 '모든 여행' 값이 생기면 그 값이 먼저다
    assert a.post("/trips", json={"title": "강릉"}).json()["traveler"]["max_extra_cost"] == 30000
    rows.clear()  # 여행을 모두 지워도 다시 묻지 않는다
    trip_memory._active.clear()
    assert trip(start())["onboarded"] and not trip(start("B"))["onboarded"]


def test_trip_saved_before_per_trip_onboarding_follows_account(db, monkeypatch):
    rows, _ = db
    a = start()
    assert trip(a)["onboarded"] is False
    row = rows[a.headers["X-Trip-Id"]]
    row["memory"].pop("onboarded")
    row["memory"]["options"]["place_interests"] = ["photo", "cafe"]  # 없어진 종류가 있어도 여행은 열린다
    trip_memory._active.clear()
    assert trip(a)["onboarded"] is False and trip(a)["traveler"]["place_interests"] == ["cafe"]
    monkeypatch.setattr(trip_memory.Store, "onboarded", lambda self: True)
    trip_memory._active.clear()
    assert trip(a)["onboarded"] is True


def test_both_screens_inherit_and_trip_overrides_survive_restart(db):
    a, b = start(), start("B")
    common = {"decide_style": "pick", "buffer_min": 0, "max_extra_cost": 45000, "allow_flight_change": False,
              "preferred_transport": "taxi", "checked_bag": False, "heavy_luggage": False}
    assert share(a, common).is_success
    assert trip(a)["shared"] == common and trip(a)["overrides"] == []
    assert common.items() <= trip(a)["traveler"].items()
    assert not trip(b)["shared"]
    local = {"max_extra_cost": 10000, "decide_style": "compare", "buffer_min": 30,
             "preferred_transport": "limousine", "checked_bag": True, "heavy_luggage": True,
             "allow_flight_change": True, "max_transfers": 0, "can_drive": False, "must_keep": []}
    assert a.post("/options", json=local).is_success
    other = start(scenario="S1")
    assert common.items() <= trip(other)["traveler"].items()
    assert not trip(other)["overrides"]
    assert trip(other)["traveler"]["max_transfers"] == 1 and "can_drive" not in trip(other)["traveler"]
    trip_memory._active.clear()
    restored = trip(a)
    assert restored["shared"] == common and set(restored["overrides"]) == set(common)
    assert local.items() <= restored["traveler"].items()
    assert common.items() <= trip(other)["traveler"].items()
    assert common.items() <= trip(start())["traveler"].items()
    assert a.delete("/options/max_extra_cost").json()["traveler"]["max_extra_cost"] == 45000
    for name in ("checked_bag", "heavy_luggage", "preferred_transport"):
        assert a.delete(f"/options/{name}").json()["traveler"][name] == common[name]
    assert a.delete("/options/max_transfers").status_code == 422
    trip_memory._active.clear()
    assert trip(a)["traveler"]["max_extra_cost"] == 45000
    assert trip(a)["traveler"]["buffer_min"] == 30
    assert trip(a)["traveler"]["preferred_transport"] == "taxi"
    assert trip(a)["traveler"]["checked_bag"] is False
    assert trip(a)["traveler"]["heavy_luggage"] is False


def test_second_screen_only_preserves_explicit_unknown_and_rejects_invalid_defaults(db):
    a = start()
    for invalid in ({"checked_bag": None}, {"checked_bag": 1}, {"heavy_luggage": 0}, {"preferred_transport": "car"}):
        assert onboard(a, invalid).status_code == 422 and share(a, invalid).status_code == 422
    assert a.post("/options", json={"checked_bag": None, "preferred_transport": "public"}).is_success
    defaults = {"checked_bag": True, "heavy_luggage": True, "preferred_transport": "taxi"}
    assert share(a, defaults).is_success
    trip_memory._active.clear()
    assert trip(a)["traveler"]["checked_bag"] is None
    assert trip(a)["traveler"]["preferred_transport"] == "public"
    assert defaults.items() <= trip(start())["traveler"].items()
    assert a.delete("/options/checked_bag").json()["traveler"]["checked_bag"] is True


def test_skipped_cards_and_shared_edits_respect_older_trips(db):
    a, other = start(), start()
    assert share(a, {"buffer_min": 0, "allow_flight_change": False}).is_success
    assert trip(other)["traveler"]["allow_flight_change"] is False
    assert a.post("/options", json={"max_extra_cost": 50000}).is_success
    assert share(other, {"max_extra_cost": 10000, "allow_flight_change": True}).is_success
    assert share(a, {"preferred_transport": "public"}).is_success
    assert share(a, {}).is_success
    assert trip(a)["traveler"]["max_extra_cost"] == 50000
    assert trip(a)["traveler"]["allow_flight_change"] is True
    assert trip(a)["shared"] == {"buffer_min": 0, "allow_flight_change": True, "max_extra_cost": 10000,
                                 "preferred_transport": "public"}
    assert trip(other)["traveler"]["preferred_transport"] == "public"
    assert trip(start())["proposals"][0]["alternative_id"] == "ALT-LIMO"
    assert a.post("/preferences", json={"options": {"decide_style": "pick"}, "revision": 0}).status_code == 412
    assert share(a, {"can_drive": True}).status_code == 422
    assert share(a, {"max_transfers": 2}).status_code == 422
    assert "decide_style" not in trip(a)["shared"]


@pytest.mark.parametrize("overrides", [[], ["max_extra_cost"]])
def test_four_preference_upgrade_preserves_trip_until_released(db, overrides):
    rows, _ = db
    old = start()
    assert share(old, {"max_extra_cost": 45000, "buffer_min": 15}).is_success
    row = rows[old.headers["X-Trip-Id"]]
    bags = {"checked_bag": False, "heavy_luggage": False, "preferred_transport": "taxi"}
    # 공통 취향 4개 시절에는 짐과 이동 수단을 options에만 저장했다.
    row["memory"] = {"options": {**bags, "max_extra_cost": 30000, "buffer_min": 15},
                     "overrides": overrides, "rejections": [], "cleared": []}
    revision = row["revision"]
    trip_memory._active.clear()
    restored = trip(old)
    assert {key: restored["traveler"].get(key) for key in bags} == bags
    assert set(restored["overrides"]) == set(overrides) | bags.keys()
    assert restored["traveler"]["max_extra_cost"] == (30000 if overrides else 45000)
    assert row["revision"] == revision  # 조회만으로 DB를 변경하지 않는다.
    assert trip(start())["shared"] == {"max_extra_cost": 45000, "buffer_min": 15}

    # 다른 여행에서 직접 재선택한 공통값보다 기존 여행의 저장값이 우선한다.
    new = start()
    common = {"checked_bag": True, "heavy_luggage": True, "preferred_transport": "limousine"}
    assert share(new, common).is_success
    trip_memory._active.clear()
    assert bags.items() <= trip(old)["traveler"].items()
    assert common.items() <= trip(new)["traveler"].items()
    assert not trip(new)["overrides"]
    assert not trip(start("B"))["shared"]

    # 다른 항목을 저장해도 해제된 값은 다시 여행별 지정으로 바뀌지 않는다.
    assert old.delete("/options/preferred_transport").json()["traveler"]["preferred_transport"] == "limousine"
    assert old.post("/options", json={"max_transfers": 0}).is_success
    trip_memory._active.clear()
    assert trip(old)["traveler"]["checked_bag"] is False
    assert trip(old)["traveler"]["heavy_luggage"] is False
    assert "preferred_transport" not in trip(old)["overrides"]
    assert share(new, {"preferred_transport": "public"}).is_success
    trip_memory._active.clear()
    assert trip(old)["traveler"]["preferred_transport"] == "public"


def test_four_preference_upgrade_only_preserves_present_fields(db):
    rows, _ = db
    a = start()
    rows[a.headers["X-Trip-Id"]]["memory"] = {"options": {"checked_bag": None}, "overrides": []}
    assert share(start(), {"checked_bag": True, "preferred_transport": "taxi"}).is_success
    trip_memory._active.clear()
    restored = trip(a)
    assert restored["overrides"] == ["checked_bag"]
    assert restored["traveler"]["checked_bag"] is None
    assert restored["traveler"]["preferred_transport"] == "taxi"


def test_first_pick_reason_uses_only_what_the_traveler_chose(db):
    def why(c):
        return trip(c)["steps"][0]["shown"].get("why")

    a = start()
    assert why(a) is None
    assert onboard(a, {"preferred_transport": "taxi", "max_extra_cost": 10000}).is_success
    saved = why(a)
    assert saved["title"] == "택시가 편하다고 하셨지만, 1만 원 한도를 넘어서 리무진 버스를 추천해요."
    trip_memory._active.clear()
    assert why(a) == saved  # 다시 열어도 같다
    assert why(start()) == saved  # 처음 온보딩에서 고른 취향은 새 여행도 물려받는다
    assert why(start("B")) is None
    assert a.post("/options", json={"preferred_transport": "limousine"}).is_success
    assert why(a)["title"] == "리무진이 좋다고 하셔서 리무진 버스를 추천해요."


def test_unversioned_seven_preference_trip_keeps_its_explicit_list():
    saved = trip_memory.Memory(options={"checked_bag": False, "heavy_luggage": True, "preferred_transport": "taxi"},
                               overrides=["preferred_transport"])
    assert saved.explicit_keys() == {"preferred_transport"}


def test_legacy_memory_keeps_own_options_without_promoting_them(db):
    rows, _ = db
    a = start()
    memory = rows[a.headers["X-Trip-Id"]]["memory"]
    memory.pop("overrides")
    memory.pop("overrides_version")
    memory["options"].update(max_extra_cost=35000, buffer_min=0)
    trip_memory._active.clear()
    assert trip(a)["shared"] == {}
    assert share(start(), {"max_extra_cost": 10000, "buffer_min": 30}).is_success
    assert trip(a)["traveler"]["max_extra_cost"] == 35000
    assert trip(a)["traveler"]["buffer_min"] == 0
    assert trip(start())["traveler"]["max_extra_cost"] == 10000


def test_failed_onboarding_does_not_publish_partial_preferences(db):
    _, flags = db
    a = start()
    for flag, status in (("fail", 503), ("conflict", 412)):
        flags[flag] = True
        assert onboard(a, {"max_extra_cost": 10000, "checked_bag": False}).status_code == status
        flags[flag] = False
        assert not trip(a)["onboarded"] and not trip(a)["shared"]
        assert trip(a)["traveler"]["checked_bag"] and trip(a)["traveler"]["max_extra_cost"] == 50000


@pytest.fixture
def personal_inbox(monkeypatch, db):
    """두 계정의 Gmail 메시지 ID가 같아도 섞이지 않아야 한다."""
    calls = []
    client = httpx.Client

    def respond(req):
        assert req.method == "GET" and req.url.host == "gmail.googleapis.com"
        account = req.headers["Authorization"].removeprefix("Bearer fake-")
        path = req.url.path.removeprefix("/gmail/v1/users/me/")
        calls.append((account, path))
        if account == "expired":
            return httpx.Response(401, text="private error")
        if account == "down":
            return httpx.Response(503, text="private error")
        if path == "profile":
            return httpx.Response(200, json={"emailAddress": account.lower() + "@example.test"})
        if path == "messages":
            ids = ["delay"] if "delay" in db[1] else ["one", "unsigned"]
            if "rental" in db[1]:
                ids.append("rental")
            if "extra" in db[1]:
                ids.insert(0, "extra")
            return httpx.Response(200, json={"messages": [{"id": mid} for mid in ids]})
        assert req.url.params["format"] == "raw"
        msg = EmailMessage()
        msg["From"] = "air@example.test"
        msg["Date"] = "Mon, 21 Dec 2026 09:00:00 +0900"
        msg["Subject"] = "항공권 예약 확정"
        if path in ("messages/one", "messages/rental"):
            msg["Authentication-Results"] = "mx.google.com; dkim=pass header.i=@example.test"
        msg.set_content("편명: RR901 김포(GMP) → 제주(CJU)\n출발: 2027년 1월 15일 09:30\n"
                        "도착: 2027년 1월 15일 10:40\nprivate body")
        if path in ("messages/delay", "messages/extra"):
            msg["Authentication-Results"] = "mx.google.com; dkim=pass header.i=@example.test"
            msg.replace_header("Subject", "항공편 변경")
            msg.set_content(db[1][path.split("/")[1]] + "\nprivate body")
        if path == "messages/rental":
            msg.replace_header("Subject", "렌터카 예약 확정")
            msg.set_content("지점: 새렌터카\n인수: 2027년 1월 15일 11:40\n" + db[1]["rental"])
        return httpx.Response(200, json={"raw": base64.urlsafe_b64encode(msg.as_bytes()).decode(),
                                         "internalDate": db[1].get("received", "1797811200000")})

    monkeypatch.setattr(httpx, "Client", lambda **kw: client(transport=httpx.MockTransport(respond), **kw))
    monkeypatch.setattr(api.personal_gmail.gmail, "load_senders", lambda: {"air@example.test": {"label": "항공사"}})
    monkeypatch.setattr(gmail_api, "received", lambda: pytest.fail("공용 수신함 조회"))
    monkeypatch.setattr(gmail_api, "booking_cards", lambda *a: pytest.fail("공용 카드 조회"))
    monkeypatch.setattr(gmail_api.monitor, "track", lambda *args: None)
    monkeypatch.setattr(gmail_api, "_airport", lambda s: [])
    return calls


def test_personal_gmail_verifies_owner_before_listing(db, personal_inbox):
    a = start()
    assert TestClient(api.app).get("/bookings").status_code == 401
    assert a.get("/bookings").status_code == 403
    assert not personal_inbox
    for token in ("fake-B", "fake-expired"):
        gmail(a, token)
        for response in (a.get("/bookings"), a.post("/trip", json={"selected": {}})):
            assert response.status_code == 403
            assert "private error" not in response.text
    assert all(path == "profile" for _, path in personal_inbox)
    db[1]["auth"] = {"email_confirmed_at": None}
    gmail(a, "fake-A")
    assert a.get("/bookings").status_code == 403


def test_gmail_reconnect_only_resets_own_poll(db, personal_inbox, monkeypatch):
    monkeypatch.setattr(api, "monotonic", lambda: 100)
    a, b = start(), start("B")
    for client, account in ((a, "A"), (b, "B")):
        gmail(client, "fake-" + account)
        card, = client.get("/bookings").json()["cards"]
        created = client.post("/trip", json={"selected": {card["id"]: {}}}).json()
        client.headers["X-Trip-Id"] = created["instance_id"]
        trip(client)
    db[1]["delay"] = "2027년 1월 15일 RR901편 도착 시각 10:40에서 12:40으로 변경"
    personal_inbox.clear()
    gmail(a, "fake-A")
    assert "notice" in trip(a)["gmail_monitor"]
    assert "notice" not in trip(b)["gmail_monitor"]
    gmail(a, "fake-A")
    assert "notice" in trip(a)["gmail_monitor"]
    assert personal_inbox.count(("A", "messages/delay")) == 1
    assert ("B", "messages") not in personal_inbox


@pytest.fixture
def asked(db, personal_inbox, monkeypatch):
    """등록 안 된 발신자의 변경 메일을 받은 여행. ask(본문) → 질문. official(본문)은 등록 항공사의 다음 메일."""
    monkeypatch.setattr(api, "monotonic", lambda: 100)
    a = start()
    gmail(a, "fake-A")
    card, = a.get("/bookings").json()["cards"]
    a.headers["X-Trip-Id"] = a.post("/trip", json={"selected": {card["id"]: {}}}).json()["instance_id"]
    a.before = trip(a)

    def senders(known):
        monkeypatch.setattr(api.personal_gmail.gmail, "load_senders",
                            lambda: {"air@example.test": {"label": "항공사"}} if known else {})

    def ask(text):
        senders(False)
        db[1]["delay"] = "2027년 1월 15일 " + text
        gmail(a, "fake-A")
        return trip(a)

    def official(text):
        senders(True)
        db[1].update(extra="2027년 1월 15일 " + text, received="1797811260000")
        gmail(a, "fake-A")
        return trip(a)

    a.ask, a.official = ask, official
    a.answer = lambda **body: a.post("/gmail/flight-check", json={
        "id": trip(a)["gmail_monitor"]["unverified"][0]["id"], **body})
    return a


DELAYED = "RR901편 도착 시각 10:40에서 12:40으로 변경"


def test_unregistered_sender_only_asks_until_answered(asked, db):
    after = asked.ask(DELAYED)
    row, = after["gmail_monitor"]["unverified"]
    assert (row["flight"], row["kind"], row["after"][11:16]) == ("RR901", "delay", "12:40")
    assert "notice" not in after["gmail_monitor"] and "private body" not in str(after)
    assert (after["items"], after["steps"]) == (asked.before["items"], asked.before["steps"])
    del db[1]["delay"]
    card, = asked.get("/bookings").json()["cards"]
    assert (card["status"], card["reason"]) == ("check", "발신자 미확인 · 예약한 곳에서 확인해 주세요.")


def test_confirmed_mail_is_calculated_but_itinerary_waits_for_approval(asked):
    asked.ask(DELAYED)
    r = asked.answer(answer="yes")
    assert r.status_code == 200 and "12:40" in r.json()["reply"], r.text
    now = r.json()["trip"]
    notice = now["gmail_monitor"]["notice"]
    assert notice["user_confirmed"] and notice["after"][11:16] == "12:40"
    # 수하물 시간을 몰라 보류한 계산을 '늦는 일정 없음'이라고 하지 않는다
    assert notice["unknown"] and "늦는 일정은 없어요" not in r.json()["reply"]
    assert "unverified" not in now["gmail_monitor"] and now["items"] == asked.before["items"]
    # 서버를 다시 켜도 답을 기억한다: 다시 묻지 않고 같은 소식을 보여 준다
    trip_memory._active.clear()
    trip(asked)  # 첫 조회는 여행만 되살리고 다음 조회부터 메일을 읽는다
    gmail(asked, "fake-A")
    again = trip(asked)["gmail_monitor"]
    assert again["notice"]["user_confirmed"] and again["notice"]["after"] == notice["after"] and "unverified" not in again


def test_denied_mail_stays_out_even_after_restart(asked, personal_inbox):
    asked.ask(DELAYED)
    r = asked.answer(answer="no")
    assert r.status_code == 200 and "gmail_monitor" in r.json()["trip"]
    trip_memory._active.clear()
    trip(asked)  # 첫 조회는 여행만 되살리고 다음 조회부터 메일을 읽는다
    gmail(asked, "fake-A")
    monitor = trip(asked)["gmail_monitor"]
    assert ("A", "messages/delay") in personal_inbox[-1:]
    assert "notice" not in monitor and "unverified" not in monitor


def test_time_from_airline_app_replaces_the_mail(asked):
    asked.ask(DELAYED)
    assert asked.answer(answer="yes", after="2027-01-15T10:40").status_code == 422
    assert asked.answer(answer="yes", after="2027-01-18T10:40").status_code == 422
    r = asked.answer(answer="yes", after="2027-01-15T13:10")
    assert r.json()["trip"]["gmail_monitor"]["notice"]["after"][11:16] == "13:10"
    assert asked.post("/gmail/flight-check", json={"id": "mail-none", "answer": "yes"}).status_code == 409


@pytest.mark.parametrize(("text", "after", "mine"), [
    (DELAYED, "12:40", None),  # 같은 시각이면 근거만 공식 메일로 바뀐다
    ("RR901편 도착 시각 10:40에서 11:30으로 변경", "11:30", None),  # 다르면 공식 메일이 이긴다
    ("RR901편 도착 시각 12:40에서 13:20으로 변경", "13:20", None),  # 확인한 시각에서 이어지는 공지
])
def test_official_mail_wins_over_confirmed_one(asked, text, after, mine):
    asked.ask(DELAYED)
    asked.answer(answer="yes")
    notice = asked.official(text)["gmail_monitor"]["notice"]
    assert (notice.get("after", "")[11:16], notice.get("user_confirmed")) == (after, mine)


def test_official_delay_clears_wrongly_confirmed_cancellation(asked):
    assert asked.ask("RR901편이 결항되었습니다")["gmail_monitor"]["unverified"][0]["kind"] == "cancelled"
    assert asked.answer(answer="yes").json()["trip"]["gmail_monitor"]["notice"]["cancelled"]
    notice = asked.official(DELAYED)["gmail_monitor"]["notice"]
    assert notice["after"][11:16] == "12:40" and not notice.get("cancelled")


def test_routie_takes_yes_and_asks_twice_for_cancellation(asked):
    def say(text):
        r = asked.post("/chat", json={"text": text})
        assert r.status_code == 200, r.text
        return r.json()["trip"]["gmail_monitor"]
    asked.ask("RR901편이 결항되었습니다")
    assert "notice" not in say("맞아")
    assert say("결항 맞아")["notice"]["cancelled"]


def test_routie_yes_applies_delay_and_no_dismisses(asked):
    asked.ask(DELAYED)
    r = asked.post("/chat", json={"text": "맞아요"}).json()
    assert r["trip"]["gmail_monitor"]["notice"]["user_confirmed"] and r["llm_calls"] == 0


ARROW = "운항편: RR 901 (1월 15일)\n제주 도착 예정 10:40 → 12:40\n예약번호: ZX9Q1A\n연락처 010-1234-5678"
_LINES = ARROW.split("\n")
AI_DELAY = {"kind": "time_change", "flight": {"value": "RR 901", "quote": _LINES[0]},
            "date": {"value": "1월 15일", "quote": _LINES[0]},
            "before": {"value": "10:40", "quote": _LINES[1]}, "after": {"value": "12:40", "quote": _LINES[1]}}


@pytest.fixture
def ai(monkeypatch):
    """실제 Gmail을 읽는 모델의 각본. replies를 차례로 답하고, seen에는 모델이 본 글이 남는다."""
    fake = SimpleNamespace(replies=[], seen=[])

    def answer(messages):
        fake.seen.append(messages[-1].content)
        reply = fake.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply

    model = SimpleNamespace(with_structured_output=lambda *a, **k: SimpleNamespace(invoke=answer))
    monkeypatch.setattr(api, "_gmail_mode", lambda key: "replay")
    monkeypatch.setattr(api.agent, "make_model", lambda *a, **k: model)
    monkeypatch.setattr(api, "_NOTICES", {})
    monkeypatch.setattr(api, "_NOTICE_FAILS", {})
    monkeypatch.setitem(api._USED, "calls", 0)
    return fake


def test_ai_reads_mail_rules_missed_but_unregistered_sender_is_still_asked(asked, ai):
    ai.replies = [AI_DELAY]
    row, = asked.ask(ARROW)["gmail_monitor"]["unverified"]
    assert (row["kind"], row["after"][11:16]) == ("delay", "12:40")
    assert "ZX9Q1A" not in ai.seen[0] and "010-1234" not in ai.seen[0] and "private body" not in ai.seen[0]
    notice = asked.answer(answer="yes").json()["trip"]["gmail_monitor"]["notice"]
    assert notice["user_confirmed"] and len(ai.seen) == 1 and api._used_today() == 1


def test_ai_read_mail_from_registered_airline_is_notice(asked, ai):
    ai.replies = [AI_DELAY]
    notice = asked.official(ARROW)["gmail_monitor"]["notice"]
    assert notice["after"][11:16] == "12:40" and not notice.get("user_confirmed")


def test_ai_invented_time_is_not_used(asked, ai):
    ai.replies = [{**AI_DELAY, "after": {"value": "13:40", "quote": "제주 도착 예정 10:40 → 13:40"}}]
    row, = asked.ask(ARROW)["gmail_monitor"]["unverified"]
    assert row["kind"] == "unclear" and "after" not in row  # 시각은 사용자에게 묻는다


@pytest.mark.parametrize("text", [
    "RR902편 (1월 15일)\n제주 도착 예정 10:40 → 12:40",  # 내 항공편이 아니다
    "RR901편 도착 시각 10:40에서 12:40으로 변경",  # 규칙이 읽는다
])
def test_ai_is_not_called_for_other_flights_or_rule_read_mail(asked, ai, text):
    asked.ask(text)
    assert not ai.seen


def test_ai_error_keeps_mail_for_next_poll_and_budget_falls_back_to_rules(asked, ai, monkeypatch):
    ai.replies = [TimeoutError(), AI_DELAY]
    assert "unverified" not in asked.ask(ARROW)["gmail_monitor"]
    monkeypatch.setitem(api._USED, "calls", api.DAILY_LLM_CALLS - 1)
    assert asked.ask(ARROW)["gmail_monitor"]["unverified"]
    monkeypatch.setattr(api, "_NOTICES", {})
    mail = api.gmail.Mail(record_id="m", sender="", verified=False, signed=True, subject="", text=ARROW, received_at=datetime.now(UTC))
    assert api._read_notices([mail], {"state": api.load_trip_state().model_copy(update={"items": [Item(id="f", type="flight", flight="RR901", arrive="2027-01-15T10:40:00+09:00")]})}) == [mail] and mail.notice is None and len(ai.seen) == 2


def test_personal_gmail_period_isolation_create_restore(db, personal_inbox):
    a, b = start(), start("B")
    gmail(a, "fake-A")
    gmail(b, "fake-B")
    period = {"start": "2027-01-14", "end": "2027-01-16"}

    def card(client, dates):
        response = client.get("/bookings", params=dates)
        assert response.status_code == 200, response.text
        assert response.headers["cache-control"] == "no-store"
        assert "private body" not in response.text
        only, = response.json()["cards"]
        return only

    picked = card(a, period)
    assert picked["status"] == "sure" and picked["title"] == "RR901"
    assert card(a, dict(period, start="2027-01-16"))["status"] == "excluded"
    assert card(b, period)["id"] != picked["id"]
    body = {"selected": {picked["id"]: {}}, **period}
    assert b.post("/trip", json=body).status_code in (412, 422)
    created = a.post("/trip", json=body)
    assert created.status_code == 200, created.text
    a.headers["X-Trip-Id"] = created.json()["instance_id"]
    trip_memory._active.clear()
    gmail(a, None)
    assert trip(a)["instance_id"] == created.json()["instance_id"]
    personal_inbox.clear()
    gmail(a, "fake-A")
    trip(a)
    trip(a)
    assert personal_inbox.count(("A", "messages")) == 1
    assert "private body" not in str(db) and "fake-A" not in str(db)


@pytest.mark.parametrize("deadline", [None, "18:30"])
def test_personal_gmail_jeju_has_no_demo_operations_after_restore(db, personal_inbox, deadline):
    rows, flags = db
    flags["rental"] = f"인수 마감: {deadline}" if deadline else ""
    c = start()
    assert "gmail_monitor" not in trip(c)
    gmail(c, "fake-A")
    dates = {"start": "2027-01-15", "end": "2027-01-16"}
    cards = c.get("/bookings", params=dates).json()["cards"]
    assert {card["kind"] for card in cards} == {"flight", "rental"}
    selected = {card["id"]: {} for card in cards}
    created = c.post("/trip", json={"selected": selected, **dates}).json()
    uid = c.headers["X-Trip-Id"] = created["instance_id"]
    saved = rows[uid]["itinerary"]
    assert not saved["legs"] and not saved["plan"]
    trip_memory._active.clear()
    gmail(c, None)
    restored = trip(c)
    assert restored["gmail_monitor"]["error"] == "reconnect"
    for data in (created, saved, restored):
        flight, car = (next(i for i in data["items"] if i["type"] == kind) for kind in ("flight", "rental"))
        assert flight["flight"] == "RR901" and flight["arrival_airport"] == "CJU"
        assert flight["arrive"].startswith("2027-01-15T10:40")
        assert "baggage_min_checked" not in flight and "baggage_min_none" not in flight
        assert car["name"] == "새렌터카" and car["pickup_at"].startswith("2027-01-15T11:40")
        assert car["location"] == "새렌터카"
        assert car.get("closes") == deadline and not car.get("opens") and not car.get("duration_min")
        assert not {flight["id"], car["id"]} & {"FLT-1", "CAR-1"}
    missing = restored["gmail_monitor"]["missing"]
    assert ("렌터카 영업 마감" in missing) == (deadline is None)
    assert "공항 수하물 소요 시간" in missing and "공항에서 렌터카까지 이동 시간" in missing
    session = next(s for s in trip_memory._active.values() if s["instance_id"] == uid)
    assert not session["state"].legs and not session["state"].alternatives
    event = Event(event_id="EVT-NEW", source_record_id="news", source="email", sender_verified=True,
                  type="flight_arrival_changed", trip_id=restored["trip_id"], tz=restored["tz"],
                  occurred_at=datetime.fromisoformat("2027-01-15T08:30:00+09:00"), flight="RR901",
                  before=datetime.fromisoformat(flight["arrive"]), after=datetime.fromisoformat("2027-01-15T11:10:00+09:00"))
    decision = api._process(session, event)
    assert decision.decision == "hold" and "확인 필요" in decision.reason and not decision.proposal


def test_personal_gmail_delay_alerts_what_is_surely_late_without_baggage_time(db, personal_inbox):
    """실제 예약 메일에는 짐 찾는 시간이 없다. 그래도 새 도착 시각만으로 늦는 렌터카는 알림·일정·챗봇에 나온다."""
    _, flags = db
    flags["rental"] = ""
    c = start()
    gmail(c, "fake-A")
    dates = {"start": "2027-01-15", "end": "2027-01-16"}
    selected = {card["id"]: {} for card in c.get("/bookings", params=dates).json()["cards"]}
    created = c.post("/trip", json={"selected": selected, **dates}).json()
    c.headers["X-Trip-Id"] = created["instance_id"]
    car = next(i for i in created["items"] if i["type"] == "rental")  # 11:40 픽업
    flags.pop("rental")
    flags["delay"] = "2027년 1월 15일 RR901편 도착 시각 10:40에서 12:40으로 변경"
    view = trip(c)
    step = view["steps"][-1]
    assert step["decision"] == "intervene" and step["llm_calls"] == 0 and not view["proposals"]
    assert step["shown"]["impact"]["at_risk"] == [car["id"]] and step["shown"]["impact"]["unconfirmed"]
    assert "새렌터카(픽업 11:40): 공항에서 나오면 빨라야 12:40(이동 시간 제외)이라 1시간 늦어요" in step["reason"]
    assert view["gmail_monitor"]["notice"]["priority"]  # 메일의 우선 조치 안내도 그대로다
    reply = c.post("/chat", json={"text": "렌터카 상태 알려줘"}).json()["reply"]
    assert "확인할 일정은 새렌터카(픽업 시각 초과)" in reply and "나머지 일정은 영향을 아직 확인하지 못했어요" in reply
    # 이동 대안은 공항에서 나오는 시각을 알아야 낸다. 물어봐도 답할 수 없는 것을 권하지 않는다
    assert "이동 대안을 물어봐" not in reply and "업체나 약속 상대에게 먼저 연락" in reply
    for text in ("렌터카 괜찮아?", "내 일정에 문제 있어?", "항공편 늦어졌어?"):  # 자료만 찾아 주고 늦는다는 말을 빠뜨리지 않는다
        assert "확인할 일정은 새렌터카(픽업 시각 초과)" in c.post("/chat", json={"text": text}).json()["reply"], text


def _delayed(db, rental=False):
    """RR901이 10:40 → 12:40으로 늦어진 개인 Gmail 여행. rental: 11:40 픽업 렌터카도 있다."""
    _, flags = db
    if rental:
        flags["rental"] = ""
    c = start()
    gmail(c, "fake-A")
    dates = {"start": "2027-01-15", "end": "2027-01-16"}
    selected = {card["id"]: {} for card in c.get("/bookings", params=dates).json()["cards"]}
    created = c.post("/trip", json={"selected": selected, **dates}).json()
    c.headers["X-Trip-Id"] = created["instance_id"]
    flags.pop("rental", None)
    flags["delay"] = "2027년 1월 15일 RR901편 도착 시각 10:40에서 12:40으로 변경"
    trip(c)
    return c, {i["type"]: i["id"] for i in created["items"]}


def _add(c, name, at):
    r = c.post("/items", json={"name": name, "at": f"2027-01-15T{at}:00+09:00"})
    assert r.status_code == 200, r.text
    return next(i["id"] for i in r.json()["trip"]["items"] if i.get("name") == name)


def _risk(c):
    return trip(c)["steps"][-1]["shown"]["impact"]


@pytest.mark.parametrize("rental", [False, True])
def test_item_added_after_the_delay_joins_the_risk_and_the_answer(db, personal_inbox, rental):
    c, ids = _delayed(db, rental)
    assert not rental or _risk(c)["at_risk"] == [ids["rental"]]
    lunch = _add(c, "점심", "12:10")
    late = ([ids["rental"]] if rental else []) + [lunch]
    assert sorted(_risk(c)["at_risk"]) == sorted(late)
    assert sorted(trip(c)["gmail_monitor"]["notice"]["at_risk"]) == sorted(late)
    reply = c.post("/chat", json={"text": "내 일정에 문제 있어?"}).json()["reply"]
    assert "점심" in reply and (not rental or "새렌터카" in reply)
    # 채팅으로 옮겨도 여전히 늦으면 계속 알리고, 제때로 옮기면 뺀다
    card = c.post("/chat", json={"text": "점심 12시 20분으로 바꿔줘"}).json()["card"]
    assert c.post("/chat/confirm", json={"card_id": card["card_id"], "ok": True}).status_code == 200
    assert lunch in _risk(c)["at_risk"]
    assert "점심" in c.post("/chat", json={"text": "내 일정에 문제 있어?"}).json()["reply"]
    card = c.post("/chat", json={"text": "점심 15시로 바꿔줘"}).json()["card"]
    assert c.post("/chat/confirm", json={"card_id": card["card_id"], "ok": True}).status_code == 200
    assert lunch not in ((_risk(c) or {}).get("at_risk") or [])
    assert "영향 있는 일정: 점심" not in c.post("/chat", json={"text": "내 일정에 문제 있어?"}).json()["reply"]


def test_removed_item_leaves_the_risk_and_the_answer(db, personal_inbox):
    c, _ = _delayed(db)
    lunch = _add(c, "점심", "12:10")
    assert c.delete(f"/items/{lunch}").status_code == 200
    assert not (_risk(c) or {}).get("at_risk")
    reply = c.post("/chat", json={"text": "내 일정에 문제 있어?"}).json()["reply"]
    assert "점심" not in reply and "10:40에서 12:40" in reply


def test_late_only_with_an_assumed_stay_is_not_called_certain(db, personal_inbox):
    """12:50 카페에 얼마나 머무는지는 모른다. 60분으로 보면 13:30 약속에 늦지만 확정은 아니다."""
    c, _ = _delayed(db)
    lunch = _add(c, "점심", "12:10")
    r = c.post("/items", json={"name": "미술관", "at": "2027-01-15T13:20:00+09:00"})
    message = r.json()["message"]
    assert "미술관(시작 13:20): 앞 일정에 60분 머문다고 보면 13:40(이동 시간 제외)이라 20분 늦을 것으로 예상돼요" in message
    step = trip(c)["steps"][-1]
    assert step["shown"]["impact"]["at_risk"] == [lunch]  # 확실히 늦는 것만
    assert "늦을 것으로 예상돼요" in step["reason"]


@pytest.mark.parametrize("seed", range(12))
def test_every_change_after_a_delay_keeps_screen_and_chat_in_step(db, personal_inbox, seed):
    """지연 뒤 추가·이동·삭제·설정을 섞어도 화면의 위험과 채팅 답이 지금 일정으로 새로 계산한 값과 같다."""
    from random import Random

    from reroute.tools import calc
    rng = Random(seed)
    c, _ = _delayed(db, rental=seed % 2 == 0)
    if seed % 3 == 0:  # 정정으로 도착이 다시 바뀐 뒤에도 같아야 한다
        assert c.post("/options", json={"checked_bag": True}).status_code == 200
    mine = {}
    for n in range(7):
        kind = rng.choice(["add", "add", "move", "remove", "option"]) if mine else "add"
        at = f"{rng.choice([11, 12, 13, 14, 16, 18])}:{rng.choice(['00', '10', '30'])}"
        if kind == "add":
            r = c.post("/items", json={"name": f"모임{n}", "at": f"2027-01-15T{at}:00+09:00"})
            if r.status_code == 200:
                mine[f"모임{n}"] = next(i["id"] for i in r.json()["trip"]["items"] if i.get("name") == f"모임{n}")
        elif kind == "move":
            hour, minute = at.split(":")
            name = rng.choice(sorted(mine))
            card = c.post("/chat", json={"text": f"{name} {hour}시 {minute}분으로 바꿔줘"}).json()["card"]
            if card:
                c.post("/chat/confirm", json={"card_id": card["card_id"], "ok": True})
        elif kind == "remove":
            assert c.delete(f"/items/{mine.pop(rng.choice(sorted(mine)))}").status_code == 200
        else:
            assert c.post("/options", json={"max_extra_cost": rng.choice([10000, 50000])}).status_code == 200
        view = trip(c)
        session = next(s for s in trip_memory._active.values() if s["instance_id"] == view["instance_id"])
        step = view["steps"][-1]
        event = Event.model_validate({**step["event"], "sender_verified": True})
        want = calc.propagate_delay(session["state"], event)
        where = (seed, n, kind, at)
        assert (step["shown"]["impact"] or {}).get("at_risk", []) == want.at_risk, where
        assert view["gmail_monitor"]["notice"]["at_risk"] == want.at_risk, where
        reply = c.post("/chat", json={"text": "내 일정에 문제 있어?"}).json()["reply"]
        named = {i.id for i in session["state"].items if i.id in want.at_risk and i.display_name in reply}
        assert named == set(want.at_risk), (where, reply)


def test_personal_gmail_delay_is_mentioned_even_when_nothing_is_surely_late(db, personal_inbox):
    """확실히 늦는 일정이 없어도 도착이 바뀐 사실과 아직 모른다는 말은 한다."""
    _, flags = db
    c = start()
    gmail(c, "fake-A")
    card, = c.get("/bookings").json()["cards"]
    c.headers["X-Trip-Id"] = c.post("/trip", json={"selected": {card["id"]: {}}}).json()["instance_id"]
    flags["delay"] = "2027년 1월 15일 RR901편 도착 시각 10:40에서 12:40으로 변경"
    assert trip(c)["steps"][-1]["decision"] == "hold"
    for text in ("내 일정에 문제 있어?", "항공편 늦어졌어?"):
        reply = c.post("/chat", json={"text": text}).json()["reply"]
        assert "10:40에서 12:40" in reply and "영향을 아직 확인하지 못했어요" in reply, text


def test_personal_gmail_cancellation_is_mentioned_when_asked_about_the_trip(db, personal_inbox):
    _, flags = db
    c = start()
    gmail(c, "fake-A")
    card, = c.get("/bookings").json()["cards"]
    c.headers["X-Trip-Id"] = c.post("/trip", json={"selected": {card["id"]: {}}}).json()["instance_id"]
    flags["delay"] = "2027년 1월 15일 RR901편 결항되었습니다"
    assert trip(c)["steps"][-1]["decision"] == "hold"
    assert "RR901편 결항 소식을 받았어요" in c.post("/chat", json={"text": "내 일정에 문제 있어?"}).json()["reply"]


@pytest.mark.parametrize(("account", "error"), [("expired", "reconnect"), ("B", "reconnect"), ("down", "unavailable")])
def test_personal_gmail_monitor_error_stays_in_request(db, personal_inbox, account, error, monkeypatch):
    monkeypatch.setattr(api, "monotonic", lambda: 100)
    c = start()
    gmail(c, "fake-A")
    card, = c.get("/bookings").json()["cards"]
    created = c.post("/trip", json={"selected": {card["id"]: {}}}).json()
    c.headers["X-Trip-Id"] = created["instance_id"]
    gmail(c, "fake-" + account)
    failed = trip(c)
    assert failed["gmail_monitor"]["error"] == error and failed["items"] == created["items"]
    assert "private error" not in str(failed)
    db[1]["delay"] = "2027년 1월 15일 RR901편 도착 시각 10:40에서 12:40으로 변경"
    gmail(c, "fake-A")
    count = personal_inbox.count(("A", "messages"))
    monitor = trip(c)["gmail_monitor"]
    assert "error" not in monitor and not monitor.get("checking")
    assert monitor["notice"]["after"].endswith("12:40:00+09:00")
    trip(c)
    assert personal_inbox.count(("A", "messages")) == count + 1
    assert "gmail_monitor" not in str(db[0])


def test_delay_mails_before_the_trip_stay_one_flight_with_the_latest_time(db, personal_inbox, monkeypatch):
    """여행을 만들기 전에 받은 지연 공지 6통과 정정 1통. 항공편은 한 편이고 도착은 마지막 정정 시각이다."""
    from reroute.agent import booking_extract as bx
    from reroute.pipeline import gmail as mailbox

    def moved(before, after):
        return f"2027년 1월 15일 RR901편 제주 도착 예정 시각이 {before}에서 {after}으로 변경되었습니다."

    rows = [("리루트항공 예약이 확정되었습니다 (RR901)", ("편명: RR901 김포(GMP) → 제주(CJU)\n"
             "출발: 2027년 1월 15일 09:30\n도착: 2027년 1월 15일 10:40"), "10:40"),
            ("RR901 추가 지연 안내 · 제주공항 강풍", moved("10:50", "13:10"), "13:10"),
            ("RR901 flight delay update",
             "Flight RR901 arrival in Jeju on January 15, 2027 has changed from 10:50 to 13:10.", "13:10"),
            ("RR901 출발 지연 안내 (+10분)", moved("10:40", "10:50"), "10:50"),
            ("RR901 장시간 지연 및 대체편 안내", moved("13:10", "20:40"), "20:40"),
            ("RR901 추가 지연 안내 · 재발송", moved("10:50", "13:10"), "13:10"),
            ("RR901 추가 지연 · 야간 도착 안내", moved("20:40", "22:30"), "22:30"),
            ("RR901 운항 시각 정정 · 제주 20:40 도착", moved("22:30", "20:40"), "20:40")]
    mails = [mailbox.Mail(record_id=f"mail-late-{i}", sender="항공사", verified=True, signed=True, subject=subject,
                          text=text, received_at=datetime.fromisoformat(f"2026-12-21T14:0{i}:00+09:00"))
             for i, (subject, text, _) in enumerate(rows)]

    def ai(mail):  # 실제로 있었던 오독: 공지의 새 도착 시각을 항공권으로 읽는다
        def v(value):
            return bx.Value(value=value, quote=next(line for line in mail.text.splitlines() if value in line))
        return bx.Reading(kind="flight", flight=v("RR901"), title=v("RR901"), time=v(rows[mails.index(mail)][2]),
                          date=v("January 15, 2027" if "Flight" in mail.text else "2027년 1월 15일"),
                          location=v("제주(CJU)" if "CJU" in mail.text else "Jeju" if "Jeju" in mail.text else "제주"))

    monkeypatch.setattr(api, "_booking_ai", lambda: ai)
    monkeypatch.setattr(api.personal_gmail, "_AI_READ", {})
    monkeypatch.setattr(api.personal_gmail, "inbox", lambda request, store, news=None: [
        m for m in mails if not news or m.record_id not in news.seen])
    c, period = start(), {"start": "2027-01-15", "end": "2027-01-16"}
    gmail(c, "fake-A")
    card, = c.get("/bookings", params=period).json()["cards"]
    made = c.post("/trip", json={"selected": {card["id"]: {}}, **period})
    assert made.is_success, made.text
    c.headers["X-Trip-Id"] = made.json()["instance_id"]
    opened = trip(c)
    assert [i["arrive"][11:16] for i in opened["items"] if i["type"] == "flight"] == ["10:40"]
    assert opened["gmail_monitor"]["notice"]["after"] == "2027-01-15T20:40:00+09:00"


def test_gmail_token_stays_on_server_behind_httponly_cookie(db, personal_inbox, monkeypatch):
    from reroute import gmail_session

    a, b = start(), start("B")
    now = [1000.0]
    monkeypatch.setattr(gmail_session, "time", lambda: now[0])
    opened = a.post("/gmail/session", json={"token": "fake-A"})
    cookie = opened.headers["set-cookie"].lower()
    assert all(flag in cookie for flag in ("httponly", "secure", "samesite=strict", "max-age=3300"))
    assert "fake-A" not in opened.text and "fake-a" not in cookie
    assert opened.json()["expires_at"] == (1000 + 55 * 60) * 1000
    assert a.get("/bookings").status_code == 200

    # 다른 계정이 같은 쿠키를 들고 와도 쓰지 못한다
    b.cookies.set(gmail_session.COOKIE, a.cookies[gmail_session.COOKIE])
    assert b.get("/gmail/session").json()["expires_at"] == 0
    assert b.get("/bookings").status_code == 403

    # 다른 사이트에서 쿠키를 실은 변경 요청은 거절
    assert a.post("/gmail/session", json={"token": "x"}, headers={"Origin": "https://evil.example"}).status_code == 403
    assert a.post("/gmail/session", json={"token": "fake-A"}, headers={"Origin": "https://reroute-demo.vercel.app"}).status_code == 200

    # 처음 연 때부터 55분: 조회해도 늘지 않고, 지나면 끊긴다
    until = a.get("/gmail/session").json()["expires_at"]
    now[0] += 54 * 60
    assert a.get("/gmail/session").json()["expires_at"] == until
    now[0] += 2 * 60
    assert a.get("/gmail/session").json()["expires_at"] == 0
    assert a.get("/bookings").status_code == 403

    # 로그아웃하면 지운다. 지운 쿠키의 복사본도 다시 쓰지 못한다
    gmail(a, "fake-A")
    sid = a.cookies[gmail_session.COOKIE]
    gmail(a, None)
    assert gmail_session.COOKIE not in a.cookies
    assert a.get("/bookings").status_code == 403
    a.cookies.set(gmail_session.COOKIE, sid)
    assert a.get("/gmail/session").json()["expires_at"] == 0


def test_booking_record_is_saved_with_the_trip_and_survives_restart(db, personal_inbox):
    """예약 카드에 답한 내용과 값의 출처는 여행과 함께 저장된다(#209 4단계). 다른 계정의 여행에는 섞이지 않는다."""
    from reroute.pipeline.booking_sync import Notice

    rows, flags = db
    flags["rental"] = ""
    c = start()
    gmail(c, "fake-A")
    dates = {"start": "2027-01-15", "end": "2027-01-16"}
    selected = {card["id"]: {} for card in c.get("/bookings", params=dates).json()["cards"]}
    created = c.post("/trip", json={"selected": selected, **dates}).json()
    uid = c.headers["X-Trip-Id"] = created["instance_id"]
    assert "bookings" not in rows[uid]["itinerary"]
    car = next(i for i in created["items"] if i["type"] == "rental")

    def session():
        return next(s for s in trip_memory._active.values() if s["instance_id"] == uid)

    def news(hour, sent, event_id):
        at = datetime.fromisoformat(f"2027-01-15T{hour}:00+09:00")
        return Notice("time_change", "rental", car["name"], datetime.fromisoformat(f"2026-12-22T{sent}:00+09:00"), event_id,
                      at, reservation_id="SECRET-77", item_id=car["id"])

    def answer(notice, ok):
        api._booking_sync(session(), [notice])
        (card_id,) = session()["booking_suggestions"]
        response = c.post("/chat/confirm", json={"card_id": card_id, "ok": ok})
        assert response.status_code == 200, response.text

    accepted, declined = news("13:00", "11:00", "EVT-YES"), news("15:00", "12:00", "EVT-NO")
    answer(accepted, True)
    answer(declined, False)
    record = rows[uid]["itinerary"]["bookings"]
    assert record["sources"][car["id"]]["event_id"] == "EVT-YES" and len(record["declined"]) == 1
    assert "SECRET-77" not in str(rows)

    trip_memory._active.clear()  # 서버 재시작
    assert next(i for i in trip(c)["items"] if i["id"] == car["id"])["pickup_at"].startswith("2027-01-15T13:00")
    api._booking_sync(session(), [news("12:30", "10:00", "EVT-OLDER"), accepted, declined])
    assert not session()["booking_suggestions"]

    b = start("B")
    trip(b)
    assert all("bookings" not in (row["itinerary"] or {}) for key, row in rows.items() if key != uid)


@pytest.mark.parametrize("failure", [None, "fail", "conflict"])
def test_unread_mail_notice_from_get_is_not_repeated_after_restart(db, personal_inbox, failure):
    """조회만 하고 서버가 다시 켜져도 같은 안내를 되풀이하지 않는다. 여행 버전은 그대로라 떠 있던 카드 승인을 막지 않는다."""
    rows, flags = db
    c = start()
    gmail(c, "fake-A")
    dates = {"start": "2027-01-15", "end": "2027-01-16"}
    selected = {card["id"]: {} for card in c.get("/bookings", params=dates).json()["cards"]}
    uid = c.headers["X-Trip-Id"] = c.post("/trip", json={"selected": selected, **dates}).json()["instance_id"]
    flags.update(delay="RR901편 일정이 바뀌었습니다. 첨부 파일을 확인하세요.",
                 received=str(int((datetime.now().timestamp() + 60) * 1000)))
    before = deepcopy(rows[uid])

    def told(view):
        return [m["text"] for m in view["chat"] if "자동으로 읽지 못했어요" in m["text"]]

    def poll():
        for s in trip_memory._active.values():
            s["gmail_next_poll"] = 0
        return c.get("/trip")

    if failure:  # 기록을 못 남겨도 조회는 되고, 다음 조회 때 다시 남긴다
        flags[failure] = True
        response = poll()
        assert response.status_code == 200 and len(told(response.json())) == 1
        assert "bookings" not in rows[uid]["itinerary"]
        flags[failure] = False
    response = poll()
    assert len(told(response.json())) == 1
    assert rows[uid]["revision"] == before["revision"] == int(response.headers["X-Trip-Revision"])
    saved = rows[uid]["itinerary"]
    assert len(saved["bookings"]["told"]) == 1 and "첨부 파일" not in str(rows)
    assert {k: v for k, v in saved.items() if k != "bookings"} == before["itinerary"]
    assert rows[uid]["memory"] == before["memory"]

    trip_memory._active.clear()  # 조회 직후 재시작
    trip(c)
    assert not told(poll().json()) and not told(poll().json())
    # 조회 전에 화면이 받은 버전으로도 쓰기가 된다
    c.headers["X-Trip-Revision"] = str(before["revision"])
    assert c.post("/chat", json={"text": "안녕"}).status_code == 200


@pytest.fixture
def unread(db, personal_inbox):
    """판독 불가 메일 한 통을 받은 개인 Gmail 여행. poll()은 조회 한 번의 안내 목록을 돌려준다."""
    rows, flags = db
    c = start()
    gmail(c, "fake-A")
    dates = {"start": "2027-01-15", "end": "2027-01-16"}
    selected = {card["id"]: {} for card in c.get("/bookings", params=dates).json()["cards"]}
    uid = c.headers["X-Trip-Id"] = c.post("/trip", json={"selected": selected, **dates}).json()["instance_id"]
    flags.update(delay="RR901편 일정이 바뀌었습니다. 첨부 파일을 확인하세요.",
                 received=str(int((datetime.now().timestamp() + 60) * 1000)))

    def poll():
        for s in trip_memory._active.values():
            s["gmail_next_poll"] = 0
        response = c.get("/trip")
        assert response.status_code == 200
        return [m["text"] for m in response.json()["chat"] if "자동으로 읽지 못했어요" in m["text"]]

    return rows[uid], flags, poll


def test_unread_mail_notice_is_not_repeated_after_another_screen_saved(unread):
    """기록 저장이 모두 실패하고 여행 버전까지 바뀌어 세션을 버려도, 이미 띄운 안내는 되풀이하지 않는다."""
    row, flags, poll = unread
    flags["conflict"] = True
    assert len(poll()) == 1 and "bookings" not in row["itinerary"]
    flags["conflict"] = False
    row["revision"] += 1
    assert not poll() and len(row["itinerary"]["bookings"]["told"]) == 1
    trip_memory._active.clear()  # 그 뒤 재시작
    assert not poll() and not poll()


def test_unread_mail_notice_is_merged_into_the_row_another_screen_saved(unread):
    row, flags, poll = unread

    def other(row):
        flags.pop("race")
        row["revision"] += 1
        row["itinerary"] = {**row["itinerary"], "label": "다른 화면에서 바꾼 이름", "named": True,
                            "bookings": {"sources": {}, "declined": ["D1"], "told": ["OTHER"]}}

    flags["race"], revision = other, row["revision"]
    assert len(poll()) == 1
    saved = row["itinerary"]
    assert row["revision"] == revision + 1 and saved["label"] == "다른 화면에서 바꾼 이름"
    assert saved["bookings"]["declined"] == ["D1"]
    assert saved["bookings"]["told"][0] == "OTHER" and len(saved["bookings"]["told"]) == 2
    trip_memory._active.clear()  # 다음 조회 전에 재시작
    assert not poll()


def _other_server_told(flags, told="OTHER"):
    """같은 여행 버전에서 다른 서버가 다른 메일의 안내 기록을 먼저 남긴다(버전은 그대로, 저장 시각만 바뀐다)."""
    def other(row):
        flags.pop("race")
        bookings = row["itinerary"].get("bookings") or {"sources": {}, "declined": []}
        row["itinerary"] = {**row["itinerary"], "bookings": {**bookings, "told": [*bookings.get("told", []), told]}}
        row["updated_at"] = "2026-12-22T00:00:01+00:00"
    return other


def test_two_servers_telling_different_mail_at_the_same_revision_keep_both(unread):
    """상재 #348 리뷰: 알린 기록은 버전을 올리지 않아, 버전만 비교하면 나중 저장이 먼저 것을 지웠다."""
    row, flags, poll = unread
    flags["race"], revision = _other_server_told(flags), row["revision"]
    assert len(poll()) == 1
    told = row["itinerary"]["bookings"]["told"]
    assert told[0] == "OTHER" and len(told) == 2 and row["revision"] == revision
    trip_memory._active.clear()
    assert not poll()


@pytest.mark.parametrize("when", ["before", "during"])
def test_a_user_change_keeps_what_another_server_told(unread, when):
    """일정·대화 저장은 이 서버의 기록을 통째로 쓴다. 요청 전이든 요청 도중이든 다른 서버가 남긴 기록은 지우지 않는다."""
    row, flags, poll = unread
    assert len(poll()) == 1
    other, revision = _other_server_told(flags), row["revision"]
    if when == "before":
        flags["race"] = None
        other(row)
    else:
        flags["race"] = other
    c = TestClient(api.app, base_url="https://testserver", headers={"Authorization": "Bearer A", "X-Trip-Id": row["id"]})
    text = "숙소 예약 확인했어"
    assert c.post("/chat", json={"text": text}).status_code == 200
    told = row["itinerary"]["bookings"]["told"]
    assert "OTHER" in told and len(told) == 2 and row["revision"] == revision + 1
    assert text in str(row["chat_log"])
    trip_memory._active.clear()
    assert not poll()


def _servers_keep_telling(flags, times, last="OTHER"):
    """저장을 시도할 때마다 같은 버전에서 다른 서버가 안내 기록을 하나씩 먼저 남긴다. 마지막 것은 last."""
    left = [*(f"OTHER{n}" for n in range(1, times)), last]

    def other(row):
        if not left:
            return
        bookings = row["itinerary"].get("bookings") or {"sources": {}, "declined": []}
        row["itinerary"] = {**row["itinerary"], "bookings": {**bookings, "told": [*bookings.get("told", []), left.pop(0)]}}
        row["updated_at"] = f"2026-12-22T00:00:01.{len(left):06d}+00:00"
    flags["race"] = other
    return left


@pytest.mark.parametrize("times", [1, 2, 3, 4])
def test_a_user_change_keeps_every_notice_when_saves_keep_colliding(unread, times):
    """상재 #348 리뷰: 세 번 연속 겹치면 마지막 저장이 버전만 비교해 다른 서버의 기록을 지웠다."""
    row, flags, poll = unread
    before = deepcopy(row["itinerary"])
    assert len(poll()) == 1
    mail = row["itinerary"]["bookings"]["told"][0]  # 다른 서버가 이 메일을 먼저 알린 상황으로 되돌린다
    row["itinerary"], revision = before, row["revision"]
    for s in trip_memory._active.values():
        s.pop("booking_told", None)
    left = _servers_keep_telling(flags, times, last=mail)
    c = TestClient(api.app, base_url="https://testserver", headers={"Authorization": "Bearer A", "X-Trip-Id": row["id"]})
    text = "숙소 예약 확인했어"
    assert c.post("/chat", json={"text": text}).status_code == 200
    assert not left and row["revision"] == revision + 1 and text in str(row["chat_log"])
    assert {*(f"OTHER{n}" for n in range(1, times)), mail} <= set(row["itinerary"]["bookings"]["told"])
    trip_memory._active.clear()  # 재시작 뒤 첫 조회는 메일을 읽기만 하고, 안내는 두 번째에 뜰 수 있다
    assert not poll() and not poll()


def test_a_user_change_is_held_rather_than_erasing_notices(unread):
    """계속 겹치면 다른 서버의 기록을 덮지 않고 다시 열어 달라고 한다. 다시 보내면 저장된다."""
    row, flags, poll = unread
    assert len(poll()) == 1
    left, revision = _servers_keep_telling(flags, 50), row["revision"]
    c = TestClient(api.app, base_url="https://testserver", headers={"Authorization": "Bearer A", "X-Trip-Id": row["id"]})
    text = "숙소 예약 확인했어"
    assert c.post("/chat", json={"text": text}).status_code == 412
    told = row["itinerary"]["bookings"]["told"]
    assert left and len(told) == 1 + 50 - len(left) and row["revision"] == revision and text not in str(row.get("chat_log"))
    flags["race"] = None
    assert c.post("/chat", json={"text": text}).status_code == 200
    assert set(told) <= set(row["itinerary"]["bookings"]["told"]) and str(row["chat_log"]).count(text) == 1


def test_another_servers_notice_is_not_repeated_here(unread):
    """같은 버전의 다른 서버가 이미 알린 메일이면, 이 서버는 다시 읽어도 알리지 않는다."""
    row, _, poll = unread
    here = trip_memory._active
    before = deepcopy(here)
    assert len(poll()) == 1 and row["itinerary"]["bookings"]["told"]
    here.clear()
    here.update(before)  # 안내 전 상태로 남아 있던 서버
    assert not poll()


def test_ending_the_trip_leaves_no_told_record(unread):
    """종료하면 기록을 지운다. 그 사이 다른 서버가 남긴 기록도 되살리지 않는다."""
    row, flags, poll = unread
    poll()
    flags["race"] = _other_server_told(flags)
    c = TestClient(api.app, base_url="https://testserver", headers={"Authorization": "Bearer A", "X-Trip-Id": row["id"]})
    assert c.post("/trip/finish").status_code == 200
    assert row["finished_at"] and not (row["itinerary"].get("bookings") or {}).get("told")


def test_a_real_conflict_still_stops_a_user_change(unread):
    row, flags, poll = unread
    poll()

    def other(row):
        flags.pop("race")
        row.update(revision=row["revision"] + 1, updated_at="2026-12-22T00:00:01+00:00")

    flags["race"] = other
    before = deepcopy(row["itinerary"])
    c = TestClient(api.app, base_url="https://testserver", headers={"Authorization": "Bearer A", "X-Trip-Id": row["id"]})
    assert c.post("/chat", json={"text": "안녕"}).status_code == 412
    assert row["itinerary"] == before


@pytest.mark.parametrize("change", [{"finished_at": "2027-01-17T00:00:00+00:00"}, {"itinerary": None}])
def test_unread_mail_notice_is_not_written_to_a_finished_trip(unread, change):
    row, flags, poll = unread

    def finish(row):
        flags.pop("race")
        row.update(revision=row["revision"] + 1, **change)
        flags["seen"] = deepcopy(row)

    flags["race"] = finish
    assert len(poll()) == 1 and row == flags["seen"]


def test_unread_mail_notice_retry_is_limited(unread):
    row, flags, poll = unread
    tries = []

    def busy(row):
        tries.append(1)
        row["revision"] += 1

    flags["race"] = busy
    assert len(poll()) == 1 and len(tries) == 3 and "bookings" not in row["itinerary"]


def test_gmail_session_survives_server_restart(db, personal_inbox, monkeypatch):
    """배포·Render 잠들기로 서버가 다시 시작해도 남은 55분 동안은 끊기지 않는다(메모리에 두면 끊겼다)."""
    from cryptography.fernet import Fernet

    from reroute import gmail_session

    monkeypatch.setenv("GMAIL_WATCH_KEY", Fernet.generate_key().decode())
    gmail_session._fernet.cache_clear()
    a = start()
    until = a.post("/gmail/session", json={"token": "fake-A"}).json()["expires_at"]
    value = a.cookies[gmail_session.COOKIE]
    assert "fake-A" not in value  # 쿠키에는 암호문만
    gmail_session._CLOSED.clear()  # 재시작: 프로세스 메모리가 비고 키를 환경변수에서 다시 읽어도
    gmail_session._fernet.cache_clear()
    assert a.get("/gmail/session").json()["expires_at"] == until
    assert a.get("/bookings").status_code == 200
    # 다른 키로 만든 쿠키나 망가진 값은 받지 않는다
    assert "=" not in value and '"' not in value  # 따옴표 없이 그대로 오가는 값
    other = Fernet(Fernet.generate_key()).encrypt(gmail_session._fernet().decrypt(value + "=" * (-len(value) % 4))).decode().rstrip("=")
    for bad in (other, value[:20] + ("A" if value[20] != "A" else "B") + value[21:], "garbage"):
        a.cookies.clear()
        a.cookies.set(gmail_session.COOKIE, bad)
        assert a.get("/gmail/session").json()["expires_at"] == 0
    gmail_session._fernet.cache_clear()


@pytest.fixture
def booking_fixture(monkeypatch):
    """기존 예약 선택·복원 검사는 네트워크 경계에 예제 카드만 공급한다."""
    def bookings(request, store, period, ai=None):
        return api._bookings(None)
    monkeypatch.setattr(api.personal_gmail, "bookings", bookings)


def test_reviews_restore_only_in_the_selected_trip(db, booking_fixture):
    rows, flags = db
    a, b, other = start(), start("B"), start()
    cards = a.get("/bookings").json()["cards"]
    assert len(cards) == 5
    selected = {c["id"]: {} for c in cards if c["status"] == "sure"}
    hotel = next(c for c in cards if c["kind"] == "hotel")
    selected[hotel["id"]] = {"title": "비공개 숙소"}
    created = a.post("/trip", json={"selected": selected})
    assert created.is_success, created.text
    assert "비공개 숙소" in str(rows[created.json()["instance_id"]]["itinerary"])
    assert "비공개 숙소" not in str(flags)
    assert len(a.get("/bookings").json()["cards"]) == 4
    a.headers["X-Trip-Id"] = created.json()["instance_id"]
    assert len(trip(a)["items"]) == 4
    trip_memory._active.clear()
    assert "비공개 숙소" in str(trip(a)["items"])
    restored = a.get("/bookings").json()
    assert len(restored["cards"]) == 4 and set(restored["picked"]) == set(selected)
    for c in (other, b):
        assert len(c.get("/bookings").json()["cards"]) == 5
    b.headers["X-Trip-Id"] = a.headers["X-Trip-Id"]
    assert b.get("/bookings").status_code == 404
    assert TestClient(api.app).get("/bookings").status_code == 401


def test_review_failure_keeps_previous_session(db, booking_fixture):
    rows, flags = db
    a = start()
    cards = a.get("/bookings").json()["cards"]
    flags["fail"] = True
    assert a.post("/onboarding/done").status_code == 503
    assert not trip(a)["onboarded"]
    failed = a.post("/trip", json={"selected": {cards[0]["id"]: {}}})
    assert failed.status_code == 503 and "private failure" not in failed.text
    assert len(rows) == 1 and not flags["reviews"]
    assert len(a.get("/bookings").json()["cards"]) == 5
    flags["read_error"] = True
    assert a.get("/bookings").status_code == 503


def test_checked_uncertain_card_and_stale_selection(db, booking_fixture):
    a = start()
    cards = a.get("/bookings").json()["cards"]
    choice = next(c["id"] for c in cards if c["status"] == "check")
    assert a.post("/trip", json={"selected": {choice: {}}}).is_success
    assert a.get("/bookings").json()["picked"] == [choice]
    assert a.post("/trip", json={"selected": {cards[0]["id"]: {}}}).status_code == 412


def test_created_booking_trip_keeps_answers_given_while_preparing(db, booking_fixture):
    a, b = start(), start("B")
    original = a.headers["X-Trip-Id"]
    answers = {"max_extra_cost": 45000, "buffer_min": 15, "preferred_transport": "taxi", "checked_bag": False,
               "heavy_luggage": False, "place_interests": ["cafe"]}
    assert onboard(a, answers).is_success
    assert reject(a, trip(a)["proposals"][0]["proposal_id"]).is_success
    assert a.post("/options", json={"preferred_transport": "limousine", "checked_bag": True}).is_success
    hotel = next(c for c in a.get("/bookings").json()["cards"] if c["kind"] == "hotel")
    selection = {"selected": {hotel["id"]: {"deadline": "22:00"}}}
    result = a.post("/trip", json=selection)
    assert result.is_success, result.text
    new = result.json()
    assert new["scenario_id"] == "custom" and new["instance_id"] != original
    assert new["onboarded"]
    changed = {**answers, "preferred_transport": "limousine", "checked_bag": True}
    assert all(new["traveler"][k] == v for k, v in changed.items())
    again = a.post("/trip", json=selection).json()  # 같은 준비 화면에서 또 만들어도 다시 묻지 않고 처음 답으로 시작한다
    assert again["onboarded"] and all(again["traveler"][k] == v for k, v in answers.items())
    assert not new["preferences_log"] and not new["proposals"] and not new["chat"]
    assert len(trip(a)["preferences_log"]) == 1
    a.headers["X-Trip-Id"] = new["instance_id"]
    assert trip(a)["items"][0]["checkin_until"].endswith("22:00:00+09:00")
    assert a.post("/options", json={"max_extra_cost": 20000}).is_success
    assert trip(b)["traveler"]["max_extra_cost"] == 50000
    b.headers["X-Trip-Id"] = new["instance_id"]
    assert b.post("/trip", json=selection).status_code == 404
    assert b.get("/trip").status_code == 404
    trip_memory._active.clear()
    restored = trip(a)
    assert restored["items"] == new["items"] and restored["trip_id"] == new["trip_id"]
    assert restored["traveler"]["max_extra_cost"] == 20000
    assert restored["onboarded"] and not restored["chat"]
    assert b.get("/trip").status_code == 404
    assert restored["items"][0]["checkin_until"].endswith("22:00:00+09:00")
    a.headers["X-Trip-Id"] = original
    assert trip(a)["traveler"]["max_extra_cost"] == 45000


def test_reset_releases_only_own_previous_custom_trip(db, booking_fixture):
    from threading import Event

    from reroute.pipeline.slack_watch import Watch

    a, b = start(), start("B")
    hotel = next(c for c in a.get("/bookings").json()["cards"] if c["kind"] == "hotel")
    previous = a.post("/trip", json={"selected": {hotel["id"]: {"deadline": "22:00"}}}).json()["instance_id"]
    session = next(s for s in trip_memory._active.values() if s["instance_id"] == previous)
    worker = session["slack_watch"] = Watch()
    signal = worker.signal = Event()
    worker.account._pending = ("pending", 0, "callback")
    body = {"scenario_id": "S5", "previous_trip_id": previous}
    assert b.post("/reset", json=body).is_success and not signal.is_set()
    assert a.post("/reset", json=body).is_success and signal.is_set()
    assert "slack_watch" not in session and worker.account._pending is None


def test_slack_start_is_scoped_to_user_and_trip(db, monkeypatch):
    monkeypatch.delenv("REROUTE_SLACK_LIVE", raising=False)
    rows, _ = db
    a, b, second = start(), start("B"), start()
    url = "/slack/watch"
    ready = a.post(url, json={"action": "select", "value": "#제주여행"}).json()["trip"]["slack"]
    confirm = {"action": "start", "value": ready["ticket"]}
    for other in (b, second):
        assert other.post(url, json=confirm).status_code == 412
        assert other.get(url).json()["channel"] is None
    try:
        assert a.post(url, json=confirm).is_success
        assert a.get(url).json()["active"]
        assert not b.get(url).json()["active"]
        assert not second.get(url).json()["active"]
        assert ready["ticket"] not in str(rows) and "제주여행" not in str(rows)
        assert a.post("/reset", json={"scenario_id": "S5"}).is_success
        assert not a.get(url).json()["active"]
    finally:
        trip_memory.stop_watches()


def test_slack_confirmation_is_bound_to_one_users_trip(db, monkeypatch):
    from threading import Event

    from reroute.pipeline import slack_source, slack_watch

    rows, _ = db
    monkeypatch.delenv("REROUTE_SLACK_LIVE", raising=False)
    a, b, second = start(), start("B"), start()
    current = next(s for s in trip_memory._active.values() if s["instance_id"] == a.headers["X-Trip-Id"])
    watch = current["slack_watch"] = slack_watch.Watch()
    watch.channel = slack_source.Channel("C123", "제주여행")
    watch.signal = Event()
    watch.generation = "test"
    watch.changes = [{"item_id": "APT-1", "item": "저녁", "event_id": "m-1",
                      "change": "changed", "after": "2027-05-24T20:00:00+09:00", "status": "confirmed"}]
    watch.proofs = {"m-1": {"source": "C123/m-1", "alias": "동행자A", "quote": "8시",
                            "at": current["scenario_time"]}}
    try:
        card = trip(a)["slack"]["notices"][0]["card"]["card_id"]
        for other in (second, b):
            assert other.post("/chat/confirm", json={"card_id": card, "ok": True}).status_code == 404
            assert not trip(other)["schedule_log"]
        # 같은 사용자가 second 여행을 열었으므로 첫 카드도 다시 검토해야 한다.
        assert a.post("/chat/confirm", json={"card_id": card, "ok": True}).status_code == 404
        fresh = trip(a)["slack"]["notices"][0]["card"]["card_id"]
        assert fresh != card and a.post("/chat/confirm", json={"card_id": fresh, "ok": True}).is_success
        assert len(trip(a)["schedule_log"]) == 1
        assert "Slack 20:00 / 앱 20:00" in trip(a)["slack"]["notices"][0]["summary"]
        assert card not in str(rows) and "C123/m-1" not in str(rows)
    finally:
        trip_memory.stop_watches()


def test_slack_oauth_isolated_by_user_and_trip(db, monkeypatch):
    from urllib.parse import parse_qs, urlsplit

    rows, _ = db
    monkeypatch.setenv("REROUTE_SLACK_LIVE", "1")
    monkeypatch.delenv("REROUTE_PUBLIC", raising=False)
    monkeypatch.delenv("RENDER_EXTERNAL_URL", raising=False)
    monkeypatch.setenv("SLACK_CLIENT_ID", "fixture")
    monkeypatch.setenv("SLACK_CLIENT_SECRET", "test-only")
    a, b, second = [
        TestClient(api.app, client=("127.0.0.1", 5173), headers={**client.headers, "origin": "https://127.0.0.1:5173"})
        for client in (start(), start("B"), start())
    ]
    url = a.post("/slack/oauth/start").json()["url"]
    state = parse_qs(urlsplit(url).query)["state"][0]
    body = {"state": state, "code": "fixture-code"}
    monkeypatch.setattr(httpx, "post", lambda *a, **kw: httpx.Response(200, json={
        "ok": True, "authed_user": {"access_token": "xoxp-only-here", "scope": "mpim:read,mpim:history"}}))
    for other in (b, second):
        assert other.post("/slack/oauth/finish", json=body).status_code == 412
    assert a.post("/slack/oauth/finish", json=body).is_success
    assert a.get("/slack/watch").json()["connected"]
    for other in (b, second):
        assert other.post("/slack/groups").status_code == 412
        assert not other.get("/slack/watch").json()["connected"]
    assert "xoxp-only-here" not in str(rows) + a.get("/trip").text
    assert state not in str(rows)


def test_undo_is_not_repeatable_after_restore(db):
    c = start()
    original = trip(c)
    for text in ("약속 30분 늦춰줘", "마지막 일정 변경 되돌리기"):
        card = c.post("/chat", json={"text": text}).json()["card"]
        assert c.post("/chat/confirm", json={"card_id": card["card_id"]}).is_success
        trip_memory._active.clear()
        restored = trip(c)
    assert restored["schedule_log"][-1]["undo"]
    assert restored["schedule_log"][-1]["after"] == next(i["at"] for i in original["items"] if i["id"] == "APT-1")
    assert not c.post("/chat", json={"text": "되돌려줘"}).json()["card"]


def test_history_switch_and_restore_without_replaying_chat(db, monkeypatch):
    rows, _ = db
    a, b = start(), start("B")
    jeju = a.headers["X-Trip-Id"]
    response = a.post("/chat", json={"text": "약속 30분 늦춰줘"})
    card = response.json()["card"]
    assert a.post("/chat/confirm", json={"card_id": card["card_id"]}).is_success
    assert a.post("/items", json={"name": "전시", "at": "2027-05-25T10:00"}).is_success
    assert a.delete("/items/USR-1").is_success
    before = trip(a)
    created = a.post("/trips", json={"title": "일본 여행"}).json()
    assert not created["items"] and not created["chat"] and not created["traveler"]["must_keep"]
    japan = created["instance_id"]
    a.headers["X-Trip-Id"] = japan
    assert a.post("/chat", json={"text": "일본 여행 예산 알려줘"}).is_success
    assert {r["id"] for r in a.get("/trips").json()} == {jeju, japan}
    assert "일본" not in b.get("/trips").text
    b.headers["X-Trip-Id"] = japan
    assert b.get("/trip").status_code == b.delete("/chat").status_code == 404
    assert b.post("/trip/finish").status_code == b.post("/chat", json={"text": "테스트"}).status_code == 404
    assert b.post("/items", json={"name": "수정", "at": "2027-05-25T11:00"}).status_code == 404
    trip_memory._active.clear()
    monkeypatch.setattr(api.agent, "run", lambda *a, **kw: pytest.fail("복원 중 에이전트 호출"))
    monkeypatch.setattr(chat, "reply", lambda *a, **kw: pytest.fail("복원 중 대화 실행"))
    assert trip(a)["chat"][0]["text"] == "일본 여행 예산 알려줘"
    assert a.delete("/chat").is_success and not trip(a)["chat"]
    a.headers["X-Trip-Id"] = jeju
    restored = trip(a)
    assert [r["id"] for r in before["chat"]] == [r["id"] for r in restored["chat"]]
    assert restored["items"] == before["items"]
    assert next(i for i in restored["items"] if i["id"] == "USR-1")["status"] == "cancelled"
    assert "21:15" in next(i for i in restored["items"] if i["id"] == "APT-1")["at"]
    assert card["card_id"] not in str(rows)
    assert a.post("/chat/confirm", json={"card_id": card["card_id"]}).status_code == 404


def test_preference_priority_explicit_zero_false_and_reset(db):
    a, second, b = start(), start(), start("B")
    common = {"preferred_transport": "public", "buffer_min": 15, "heavy_luggage": True}
    assert a.post("/preferences", json={"revision": -1, "options": {"must_keep": []}}).status_code == 422
    assert a.post("/preferences", json={"revision": -1, "options": common}).is_success
    assert not trip(b)["shared"]
    assert common.items() <= trip(second)["traveler"].items()
    local = {"preferred_transport": "taxi", "buffer_min": 0, "heavy_luggage": False}
    assert a.post("/options", json=local).is_success
    common["buffer_min"] = 30
    assert a.post("/preferences", json={"revision": 0, "options": common}).is_success
    assert second.post("/preferences", json={"revision": 0, "options": {}}).status_code == 412
    trip_memory._active.clear()
    assert local.items() <= trip(a)["traveler"].items()
    assert common.items() <= trip(second)["traveler"].items()
    assert common.items() <= a.post("/trips", json={"title": "도쿄"}).json()["traveler"].items()
    assert a.delete("/options/preferred_transport").json()["traveler"]["preferred_transport"] == "public"
    assert a.post("/preferences", json={"revision": 1, "options": {}}).is_success
    assert not trip(second)["shared"]
    assert trip(a)["traveler"]["buffer_min"] == 0 and trip(a)["traveler"]["heavy_luggage"] is False
    assert trip(a)["traveler"].get("preferred_transport", "any") == "any"


def test_chat_retry_stale_tab_failure_and_redaction(db):
    rows, flags = db
    a = start()
    headers = {"X-Trip-Revision": a.get("/trip").headers["X-Trip-Revision"]}
    payload = {"text": "인증번호 125625", "request_id": str(uuid4())}
    flags["fail"] = True
    assert a.post("/chat", headers=headers, json=payload).status_code == 503
    flags["fail"] = False
    assert not trip(a)["chat"]
    assert a.post("/chat", headers=headers, json=payload).is_success
    assert "125625" not in str(rows)
    trip_memory._active.clear()
    retried = a.post("/chat", headers=headers, json=payload)
    assert retried.is_success and len(retried.json()["trip"]["chat"]) == 2
    assert a.post("/options", headers=headers, json={"max_extra_cost": 1}).status_code == 412
    assert a.delete("/chat", headers=headers).status_code == 412
    assert trip(a)["options"]["max_extra_cost"] == 50000


def test_finished_trip_is_read_only_and_keeps_common(db):
    from datetime import datetime, timedelta

    rows, _ = db
    a = start()
    assert a.post("/preferences", json={"revision": -1, "options": {"buffer_min": 15}}).is_success
    assert a.post("/chat", json={"text": "예산 알려줘"}).is_success
    assert a.post("/trip/finish").is_success
    restored = trip(a)
    assert all(s["instance_id"] != a.headers["X-Trip-Id"] for s in trip_memory._active.values())
    end = rows[a.headers["X-Trip-Id"]]["finished_at"]
    assert datetime.fromisoformat(restored["expires_at"]) - datetime.fromisoformat(end) == timedelta(days=30)
    assert a.post("/trip/finish").status_code == a.post("/chat", json={"text": "다시"}).status_code == 412
    assert a.delete("/items/APT-1").status_code == 412
    assert a.delete("/chat").is_success and not trip(a)["chat"]
    assert trip(start())["shared"] == {"buffer_min": 15}


def test_deleted_trip_disappears_at_once_but_row_stays(db):
    rows, _ = db
    a, other, b = start(), start(), start("B")
    gone, kept = a.headers["X-Trip-Id"], other.headers["X-Trip-Id"]
    b.headers["X-Trip-Id"] = gone
    assert b.delete("/trip").status_code == 404 and not rows[gone].get("finished_at")  # 남의 여행
    assert a.delete("/trip", headers={"X-Trip-Revision": "99"}).status_code == 412  # 다른 화면에서 바뀜
    assert a.delete("/trip").json() == {"deleted": True}
    assert rows[gone]["finished_at"] and rows[gone]["itinerary"]["items"]  # 행과 일정은 남는다
    listed = other.get("/trips").json()
    assert [r["id"] for r in listed] == [kept] and "hidden" not in listed[0]
    assert a.get("/trip").status_code == a.delete("/trip").status_code == a.delete("/chat").status_code == 404
    trip_memory._active.clear()  # 서버를 다시 켜도 되살아나지 않는다
    assert a.get("/trip").status_code == 404
    assert other.delete("/trip").is_success and rows[kept]["itinerary"]["items"]  # 열지 않은 여행도 목록에서 바로 삭제
    done = start()
    assert done.post("/trip/finish").is_success and done.delete("/trip").status_code == 412  # 종료한 여행은 읽기 전용


def test_trip_date_is_the_travel_day_never_the_day_it_was_made(db):
    rows, _ = db
    a = start()
    example = a.headers["X-Trip-Id"]

    def listed(uid):
        row = next(r for r in a.get("/trips").json() if r["id"] == uid)
        assert set(row) == {"id", "scenario_id", "finished_at", "label"}  # 날짜 계산에 쓴 일정은 화면에 보내지 않는다
        return row["label"]

    def make(**period):
        made = a.post("/trips", json={"title": "부산 여행", **period})
        if made.is_success:
            a.headers["X-Trip-Id"] = made.json()["instance_id"]
        return a.headers["X-Trip-Id"], made

    undecided, done = make()  # 아직 안 정했어요
    assert done.json()["label"] == listed(undecided) == "부산 여행 · 날짜 미정"
    assert a.post("/items", json={"name": "전시", "at": "2027-03-05T10:00"}).is_success
    assert listed(undecided) == "부산 여행 · 2027.03.05"  # 일정이 생기면 첫 일정 날짜
    assert a.delete("/items/USR-1").is_success and listed(undecided) == "부산 여행 · 날짜 미정"

    picked, done = make(start="2027-01-15", end="2027-01-17")
    assert done.json()["label"] == listed(picked) == "부산 여행 · 2027.01.15"
    assert a.post("/items", json={"name": "전시", "at": "2027-01-16T10:00"}).is_success
    trip_memory._active.clear()  # 서버를 다시 켜도 고른 기간이 먼저다
    assert trip(a)["label"] == listed(picked) == "부산 여행 · 2027.01.15"
    assert make(start="2027-01-17", end="2027-01-15")[1].status_code == 422
    assert a.post("/onboarding/done", json={"options": {}}).json()["label"] == "부산 여행 · 2027.01.15"  # 취향을 다시 골라도 그대로
    b = start("B")  # 예전 화면은 온보딩 끝에서 기간을 함께 보낸다
    b.headers["X-Trip-Id"] = b.post("/trips", json={"title": "부산 여행"}).json()["instance_id"]
    done = b.post("/onboarding/done", json={"options": {"buffer_min": 15}, "start": "2027-01-15", "end": "2027-01-17"})
    assert done.json()["label"] == "부산 여행 · 2027.01.15"
    trip_memory._active.clear()
    assert trip(b)["label"] == "부산 여행 · 2027.01.15" and trip(b)["shared"] == {"buffer_min": 15}

    old = rows[undecided]["itinerary"]
    old["label"] = "부산 여행 · 2026.12.21"  # 예전 서버가 만든 날을 붙여 저장한 여행: 열지 않아도 바로잡힌다
    assert listed(undecided) == "부산 여행 · 날짜 미정"

    a.headers["X-Trip-Id"] = example  # 예제 여행은 일정 날짜가 정해져 있다
    trip(a)
    assert a.post("/onboarding/done", json={"start": "2027-01-15", "end": "2027-01-17"}).json()["label"].endswith(" · 2027.05.24")


def test_legacy_trip_freezes_latest_shared_taste_on_finish(db, monkeypatch):
    rows, _ = db
    a, other = start(), start()
    row = rows[a.headers["X-Trip-Id"]]
    row.pop("itinerary")
    assert other.post("/preferences", json={"revision": -1, "options": {"buffer_min": 15}}).is_success
    trip_memory._active.clear()
    monkeypatch.setattr(api.agent, "run", lambda *a, **kw: pytest.fail("예전 여행 복원 중 모델 실행"))
    assert trip(a)["traveler"]["buffer_min"] == 15
    assert a.post("/trip/finish").is_success
    assert row["itinerary"]["items"]
    assert other.post("/preferences", json={"revision": 0, "options": {"buffer_min": 30}}).is_success
    assert trip(a)["traveler"]["buffer_min"] == 15
    assert trip(other)["traveler"]["buffer_min"] == 30


def test_custom_trip_keeps_own_must_keep_without_sample_luggage(db):
    a = start()
    created = a.post("/trips", json={"title": "도쿄"}).json()
    a.headers["X-Trip-Id"] = created["instance_id"]
    assert a.post("/items", json={"name": "전시", "at": "2027-05-25T10:00"}).is_success
    assert a.post("/options", json={"must_keep": ["USR-1"]}).is_success
    trip_memory._active.clear()
    restored = trip(a)
    assert restored["items"][0]["name"] == "전시"
    assert restored["traveler"]["must_keep"] == ["USR-1"]
    assert restored["traveler"]["checked_bag"] is None
    assert restored["traveler"]["heavy_luggage"] is False


def test_repeated_slack_chat_command_does_not_reread_external_messages(db, monkeypatch):
    rows, _ = db
    a = start()
    calls = []
    monkeypatch.setattr(api, "_check_slack_access", lambda request: None)
    monkeypatch.setattr(api.slack_watch, "command", lambda text: ("status", ""))
    monkeypatch.setattr(api.slack_watch, "control", lambda *args: calls.append(1) or "외부 대화 세부 정보")
    payload = {"text": "감지 상태", "request_id": str(uuid4())}
    for _ in range(2):
        assert a.post("/chat", json=payload).is_success
    assert calls == [1] and "외부 대화 세부 정보" not in str(rows)


def test_rejected_source_stays_closed_after_restore_and_forget(db):
    c = start()
    original = trip(c)["proposals"][0]
    pid = original["proposal_id"]
    assert reject(c, pid).is_success
    for forget in (False, True):
        if forget:
            assert c.delete("/memory").is_success
        trip_memory._active.clear()
        restored = trip(c)
        assert restored["proposals"] == [{**original, "status": "rejected"}]
        assert c.post("/approve", json={"proposal_id": pid}).status_code == 409
        assert not any(p["status"] == "pending_approval" for p in trip(c)["proposals"])


def test_switch_invalidates_open_cards_only_for_owner(db):
    a, b = start(), start("B")
    text = {"text": "예산 45000원으로 변경"}
    ca, cb = [client.post("/chat", json=text).json()["card"]["card_id"] for client in (a, b)]
    jeju = a.headers["X-Trip-Id"]
    japan = a.post("/trips", json={"title": "일본 여행"}).json()["instance_id"]
    a.headers["X-Trip-Id"] = japan
    assert not trip(a)["chat"]
    jp_card = a.post("/chat", json=text).json()["card"]["card_id"]
    a.headers["X-Trip-Id"] = jeju
    last = trip(a)["chat"][-1]
    assert last["historical_card"] and "card" not in last
    assert a.post("/chat/confirm", json={"card_id": ca}).status_code == 404
    assert trip(a)["options"]["max_extra_cost"] == 50000
    a.headers["X-Trip-Id"] = japan
    assert trip(a)["chat"][-1]["historical_card"]
    assert a.post("/chat/confirm", json={"card_id": jp_card}).status_code == 404
    assert b.post("/chat/confirm", json={"card_id": cb}).is_success


def test_approved_request_accepts_matching_reply_after_restore(db):
    c = start()
    assert "approved_ride" not in trip(c)
    pid = trip(c)["proposals"][0]["proposal_id"]
    assert c.post("/approve", json={"proposal_id": pid}).is_success
    before = trip(c)
    trip_memory._active.clear()
    restored = trip(c)
    assert restored["proposals"] == before["proposals"]
    assert restored["approved_ride"] == before["approved_ride"]
    ride = restored["approved_ride"]
    assert ride["proposal_id"] == pid and ride["alternative_id"] == restored["proposals"][0]["alternative_id"]
    assert "20:50" in ride["depart"] and "09:00" in ride["pickup"]["CAR-1"]
    assert not restored["steps"] and not restored.get("cards")
    assert restored["items"] == before["items"]
    car = next(i for i in restored["items"] if i["type"] == "rental")
    assert car["vendor_proposal_id"] == pid
    state = next(iter(trip_memory._active.values()))["state"]
    reply = Event(event_id="reply", source_record_id="reply", source="vendor_reply", type="vendor_reply",
                  item=car["id"], trip_id=state.trip_id, tz=state.tz, sender_verified=True,
                  body="5월 25일 09:00 픽업 가능합니다.", proposal_id=pid,
                  occurred_at=datetime.fromisoformat(car["vendor_requested_at"]) + timedelta(minutes=1))
    assert user_events.handle(reply.model_copy(update={"proposal_id": "other"}), state).decision == "hold"
    assert user_events.handle(reply, state).decision in ("intervene", "resume_resolved")
    assert next(i for i in state.items if i.id == car["id"]).vendor_status == "confirmed"
    assert user_events.handle(reply, state).decision == "silent_duplicate"


@pytest.mark.parametrize("scenario", ["S28", "S31", "S32"])
def test_restored_weather_blocks_search_without_replaying_alerts(db, monkeypatch, scenario):
    from reroute.agent import indoor_chat

    c = start(scenario=scenario)
    assert c.post("/chat", json={"text": "오늘 일정 알려줘"}).is_success
    before = trip(c)
    trip_memory._active.clear()
    restored = trip(c)
    assert not restored["steps"] and [m["id"] for m in restored["chat"]] == [m["id"] for m in before["chat"]]
    session, = trip_memory._active.values()
    state = session["state"]
    if scenario != "S31":
        notice = state.notified[-1]
        assert notice["restricted_items"] == ["APT-1"]
        assert notice["issued_at"] == "2027-05-25T09:00:00+09:00"
    if scenario != "S28":
        assert state.weather_pending["제주 애월"]["items"] == ["APT-1" if scenario == "S31" else "TKT-1"]
    monkeypatch.setattr(indoor_chat, "_records", lambda *a, **kw: pytest.fail("이동 보류 중 장소 검색"))
    out = c.post("/chat", json={"text": "애월 해안 산책 실내 대안 보여줘"}).json()
    assert out["card"]["choices"] == ["앱 일정에서 제외"]
    assert "보류" in out["reply"] and trip(c)["items"] == before["items"]


@pytest.mark.parametrize("minute, issued", [(5, "09:00"), (35, "09:30")])
def test_restored_weather_uses_only_observed_forecasts(db, minute, issued):
    rows, _ = db
    c = start(scenario="S30")
    itinerary = rows[c.headers["X-Trip-Id"]]["itinerary"]
    itinerary["scenario_time"] = datetime.fromisoformat(itinerary["scenario_time"]).replace(minute=minute).isoformat()
    trip_memory._active.clear()
    assert not trip(c)["steps"]
    session, = trip_memory._active.values()
    assert session["state"].notified[-1]["issued_at"][11:16] == issued


def test_restored_weather_is_scoped_to_user_and_trip(db):
    storm = start(scenario="S28")
    other_trip = start(scenario="S25")
    other_user = start("B", scenario="S25")
    trip_memory._active.clear()
    for c in (other_trip, storm, other_user):
        trip(c)
        choices = c.post("/chat", json={"text": "애월 해안 산책 실내 대안 보여줘"}).json()["card"]["choices"]
        if c is storm:
            assert choices == ["앱 일정에서 제외"]
        else:
            assert any("공예 체험관" in label for label in choices)
            assert any("늦추기" in label for label in choices)


def test_restored_weather_recheck_allows_search_then_blocks_stale_approval(db, monkeypatch):
    import json

    from reroute.agent import indoor_chat
    from reroute.tools import weather

    c = start(scenario="S28")
    trip_memory._active.clear()
    before = trip(c)
    places = json.loads(indoor_chat.SAMPLE.read_text(encoding="utf8"))
    monkeypatch.setattr(indoor_chat, "_records", lambda *a, **kw: places)

    def update(scenario, minute, *, missing=False):
        session, = trip_memory._active.values()
        _, (event,) = api.load_scenario_inputs(scenario)
        event.forecast["issued_at"] = event.occurred_at.replace(minute=minute).isoformat()
        if missing:
            event.forecast["hourly"]["metrics"][0] = None
            event.body = weather.Forecast.parse(event.forecast).text(event.tz)
        return weather.handle(event, session["state"]).decision

    assert update("S29", 2, missing=True) == "hold"
    assert update("S29", 1) == "silent_duplicate"
    ask = {"text": "애월 해안 산책 실내 대안 보여줘"}
    assert c.post("/chat", json=ask).json()["card"]["choices"] == ["앱 일정에서 제외"]
    assert update("S29", 3) == "silent_no_impact"
    card = c.post("/chat", json=ask).json()["card"]
    assert "공예 체험관" in card["choices"][1]
    selected = c.post("/chat", json={"text": "두 번째 걸로"}).json()["card"]
    assert update("S28", 4) == "intervene"
    assert c.post("/chat/confirm", json={"card_id": selected["card_id"], "ok": True}).status_code == 409
    assert trip(c)["items"] == before["items"]


@pytest.mark.parametrize("choice", ["두 번째 걸로", "시간만 늦춰줘"])
def test_weather_edit_survives_reopen_without_replaying_card(db, choice):
    c = start(scenario="S25")
    original = trip(c)
    old = c.post("/chat", json={"text": "실내 대안 보여줘"}).json()["card"]
    card = c.post("/chat", json={"text": choice}).json()["card"]
    assert c.post("/chat/confirm", json={"card_id": old["card_id"], "ok": True}).status_code == 404
    assert trip(c)["items"] == original["items"]
    action = {"card_id": card["card_id"], "ok": True}
    assert c.post("/chat/confirm", json=action).is_success
    before = trip(c)
    assert c.post("/chat/confirm", json=action).status_code == 404
    trip_memory._active.clear()
    restored = trip(c)
    assert restored["schedule_log"] == before["schedule_log"]
    items = {i["id"]: i for i in restored["items"]}
    assert "14:00" in items["TKT-1"]["at"]
    for item in original["items"]:
        if item["id"] != "APT-1":
            assert items[item["id"]].get("name") == item.get("name")
            assert items[item["id"]].get("at") == item.get("at")
    apt = items["APT-1"]
    if choice.startswith("두"):
        assert "10:30" in apt["at"] and "공예 체험관" in apt["name"] and not apt["outdoor"]
        assert not apt.get("place_coords")
    else:
        assert "12:00" in apt["at"] and "애월 해안 산책" in apt["name"]
    assert c.post("/chat/confirm", json=action).status_code == 404


def _map_trip(c, title="제주 여행", name="한림공원"):
    c.headers["X-Trip-Id"] = c.post("/trips", json={"title": title}).json()["instance_id"]
    added = c.post("/items", json={"name": name, "at": "2028-05-25T10:00"})
    assert added.is_success
    return {"item_ids": [added.json()["trip"]["items"][0]["id"]]}


def test_map_results_are_transient_and_private(db, monkeypatch):
    coords = {"latitude": 33.39, "longitude": 126.23}
    calls = []
    monkeypatch.setattr(api.routes, "allowed", lambda: True)
    monkeypatch.setattr(api.routes, "taxi_places", lambda q, **kw: calls.append(q) or [("한림공원 · 제주 제주시 한림읍", coords)])
    c = start()
    url = "/trip/locations"
    assert c.post(url, json={"item_ids": ["H1"]}).status_code == 412
    search = _map_trip(c)
    item_id = search["item_ids"][0]
    before = c.get("/trip")
    other = start("B")
    other.headers["X-Trip-Id"] = c.headers["X-Trip-Id"]
    assert other.post(url, json=search).status_code == 404
    assert c.post(url, json={**search, "query": "다른 장소"}).status_code == 422
    reply = c.post(url, json=search)
    assert reply.status_code == 200, reply.text
    place = reply.json()["locations"][item_id]
    assert place["automatic"] and place["choices"][0]["point"] == coords
    assert reply.headers["X-Trip-Revision"] == before.headers["X-Trip-Revision"]
    assert reply.headers["Cache-Control"] == "no-store"
    assert not trip(c)["items"][0].get("place_coords")
    assert "한림읍" not in str(db[0])
    trip_memory._active.clear()
    assert not trip(c)["items"][0].get("coords")
    assert c.post(url, json=search).is_success
    assert calls == ["제주 한림공원"] * 2


def test_saved_trip_with_airport_written_as_text_is_fixed_on_reopen(db, personal_inbox, monkeypatch):
    """"CJU 제주"로 저장된 여행은 공항 핀도 여행 이름도 없고, 지역을 몰라 다른 장소도 찾지 않았다."""
    calls = []
    monkeypatch.setattr(api.routes, "allowed", lambda: True)
    monkeypatch.setattr(api.routes, "geocode", lambda text: None)
    monkeypatch.setattr(api.routes, "taxi_places", lambda q, **kw: calls.append(q) or [])
    rows, flags = db
    flags["rental"] = ""
    c = start()
    gmail(c, "fake-A")
    dates = {"start": "2027-01-15", "end": "2027-01-16"}
    made = c.post("/trip", json={"selected": {k["id"]: {} for k in c.get("/bookings", params=dates).json()["cards"]}, **dates}).json()
    uid = c.headers["X-Trip-Id"] = made["instance_id"]
    saved = next(i for i in rows[uid]["itinerary"]["items"] if i["type"] == "flight")
    saved["location"] = "CJU 제주"
    del saved["arrival_airport"]
    trip_memory._active.clear()
    opened = trip(c)
    flight, car = (next(i for i in opened["items"] if i["type"] == kind) for kind in ("flight", "rental"))
    assert (flight["location"], flight["arrival_airport"]) == ("CJU", "CJU")
    assert opened["label"].startswith("제주 여행")
    assert c.post("/trip/locations", json={"item_ids": [car["id"]]}).is_success
    assert calls == ["제주 새렌터카"]


def test_overseas_trip_gets_search_link_only(db, monkeypatch):
    monkeypatch.setattr(api.routes, "taxi_places", lambda q, **kw: pytest.fail("해외 주소를 국내 API로 보내면 안 됨"))
    c = start()
    body = _map_trip(c, "도쿄 여행", "도쿄타워")
    locations = c.post("/trip/locations", json=body).json()["locations"]
    assert locations[body["item_ids"][0]] == {"maps_query": "도쿄타워"}


def test_map_ignores_result_after_item_removed(db, monkeypatch):
    c = start()
    body = _map_trip(c)

    def delayed(t):
        assert c.delete("/items/" + t.item_id).is_success
        return {"maps_query": "한림공원"}

    monkeypatch.setattr(api.map_places, "lookup", delayed)
    assert c.post("/trip/locations", json=body).json() == {"locations": {}}
    assert not any(i.get("place_coords") for i in trip(c)["items"])


@pytest.mark.parametrize("coords,valid", [
    ({"latitude": 33.41, "longitude": 126.35}, True),
    ({"latitude": 34, "longitude": 135}, True),
    ({"latitude": 33.41}, False), ({"latitude": True, "longitude": 126}, False),
    ({"latitude": "33.41", "longitude": 126.35}, False), ({"latitude": 33, "longitude": 181}, False),
    ({"latitude": 33, "longitude": 126, "unexpected": "extra"}, False),
    ({"latitude": 0, "longitude": 0}, False), ({"latitude": 33.46, "longitude": 126.32}, False),
    ([33, 126], False), (None, False),
])
def test_reopen_checks_place_coords_for_map_and_route(db, coords, valid):
    rows, _ = db
    c = start(scenario="S25")
    saved = rows[c.headers["X-Trip-Id"]]["itinerary"]
    row = next(i for i in saved["items"] if i["id"] == "APT-1")
    row["place_coords"] = coords
    trip_memory._active.clear()
    apt = next(i for i in trip(c)["items"] if i["id"] == "APT-1")
    expected = coords if valid else None
    assert apt["name"] == row["name"] and apt["at"] == row["at"]
    assert apt.get("place_coords") == apt.get("coords") == expected


@pytest.mark.parametrize("invalid_coords", [False, True])
def test_last_place_can_be_undone_after_reopen(db, invalid_coords):
    c = start(scenario="S25")
    original = trip(c)
    c.post("/chat", json={"text": "실내 대안 보여줘"})
    card = c.post("/chat", json={"text": "두 번째 걸로"}).json()["card"]
    assert c.post("/chat/confirm", json={"card_id": card["card_id"], "ok": True}).is_success
    if invalid_coords:
        saved = db[0][c.headers["X-Trip-Id"]]["itinerary"]
        saved["schedule_log"][-1]["before_place"]["place_coords"] = {"latitude": 33.41}
    trip_memory._active.clear()
    changed = trip(c)
    assert "before_place" not in changed["schedule_log"][-1]
    preview = c.post("/chat", json={"text": "되돌려줘"}).json()
    assert preview["card"] and preview["trip"]["items"] == changed["items"]
    assert c.post("/chat/confirm", json={"card_id": preview["card"]["card_id"], "ok": True}).is_success
    trip_memory._active.clear()
    restored = trip(c)
    assert restored["schedule_log"][-1]["undo"]
    for old in original["items"]:
        current = next(i for i in restored["items"] if i["id"] == old["id"])
        for field in ("name", "at", "location", "outdoor", "weather_area", "place_coords"):
            assert current.get(field) == old.get(field)
    assert not c.post("/chat", json={"text": "되돌려줘"}).json()["card"]


def test_user_trip_uses_current_local_day_after_restore(db):
    rows, _ = db
    c = start()
    new = c.post("/trips", json={"title": "일본 여행"}).json()["instance_id"]
    c.headers["X-Trip-Id"] = new
    itinerary = rows[new]["itinerary"]
    tz = ZoneInfo(itinerary["tz"])
    today = datetime.now(tz)
    itinerary["scenario_time"] = (today - timedelta(days=3)).isoformat()
    trip_memory._active.clear()
    trip(c)
    card = c.post("/chat", json={"text": "내일 오후 3시 카페 약속 추가해 줘"}).json()["card"]
    at = datetime.fromisoformat(card["action"]["item"]["at"])
    assert at.date() == today.date() + timedelta(days=1) and at.hour == 15


def test_restored_ordinal_rechecks_same_options(db):
    c = start(scenario="S1")
    text = {"text": "렌터카 픽업 20시 30분으로 바꿔줘"}
    assert "①" in c.post("/chat", json=text).json()["reply"]
    trip_memory._active.clear()
    assert "①" in trip(c)["chat"][-1]["text"]
    pick = {"text": "첫 번째 걸로"}
    answer = c.post("/chat", json=pick).json()
    assert not answer["llm_calls"] and answer["card"]["action"]["type"] == "vendor_request"
    trip_memory._active.clear()
    assert trip(c)["chat"][-1]["card"]["action"] == answer["card"]["action"]


def test_turn_restart_half_and_sequence_each_confirmation(db):
    c = start()

    def say(text):
        return c.post("/chat", json={"text": text}).json()

    def reopen():
        trip_memory._active.clear()
        return trip(c)["chat"][-1]

    assert "오전" in say("내일 10시 카페 추가하고 내일 5시 산책 추가해줘")["reply"]
    reopen()
    assert "산책" in say("오전")["reply"]
    reopen()
    first = say("오후")["card"]
    assert "10:00" in first["action"]["item"]["at"]
    assert first["card_id"] not in str(db[0]) and "_next" not in str(db[0])
    fresh = reopen()["card"]
    assert fresh["card_id"] != first["card_id"] and not trip(c)["schedule_log"]
    assert c.post("/chat/confirm", json={"card_id": first["card_id"]}).status_code == 404
    assert c.post("/chat/confirm", json={"card_id": fresh["card_id"]}).is_success
    second = reopen()["card"]
    assert "17:00" in second["action"]["item"]["at"] and len(trip(c)["schedule_log"]) == 1
    assert c.post("/chat/confirm", json={"card_id": second["card_id"]}).is_success
    assert not reopen().get("card") and len(trip(c)["schedule_log"]) == 2
    assert c.post("/chat/confirm", json={"card_id": second["card_id"]}).status_code == 404


def test_turn_restart_cold_reply_and_cancel(db):
    c = start()
    assert "오전" in c.post("/chat", json={"text": "내일 10시 카페 추가해줘"}).json()["reply"]
    trip_memory._active.clear()
    reply = c.post("/chat", json={"text": "오후"})
    assert reply.is_success and "22:00" in reply.json()["card"]["action"]["item"]["at"]
    trip_memory._active.clear()
    card = trip(c)["chat"][-1]["card"]
    assert c.post("/chat/confirm", json={"card_id": card["card_id"], "ok": False}).is_success
    trip_memory._active.clear()
    assert not trip(c)["chat"][-1].get("card") and not trip(c)["schedule_log"]


def test_turn_restart_edit_and_storage_conflict(db):
    c = start()
    c.post("/chat", json={"text": "저녁 약속 30분 늦춰줘"})
    trip_memory._active.clear()
    msg = trip(c)["chat"][-1]
    assert not msg.get("historical_card") and "resume" not in msg
    card = msg["card"]
    db[1]["conflict"] = True
    assert c.post("/chat/confirm", json={"card_id": card["card_id"]}).status_code == 412
    db[1]["conflict"] = False
    trip_memory._active.clear()
    retry = trip(c)["chat"][-1]["card"]
    assert retry["action"] == card["action"]
    assert c.post("/chat/confirm", json={"card_id": retry["card_id"]}).is_success
    trip_memory._active.clear()
    assert len(trip(c)["schedule_log"]) == 1 and not trip(c)["chat"][-1].get("card")


@pytest.mark.parametrize("change", ["expired", "invalid", "legacy", "tampered", "updated", "copied"])
def test_turn_restart_skips_stale_state_without_losing_history(db, change):
    c = start()
    c.post("/chat", json={"text": "저녁 약속 30분 늦추고 내일 오후 5시 산책 추가해줘"})
    row = db[0][c.headers["X-Trip-Id"]]
    last = row["chat_log"][-1]
    assert "resume" in last
    if change == "expired":
        last["at"] = (datetime.now(UTC) - timedelta(minutes=31)).isoformat()
    elif change == "invalid":
        last["resume"] = {"version": 99}
    elif change == "legacy":
        last.pop("resume")
    elif change == "tampered":
        last["resume"]["following"]["title"] = "다른 일정"
    elif change == "updated":
        assert c.post("/items", json={"name": "아침", "at": "2027-05-25T08:00"}).is_success
    else:
        c = start("B")
        db[0][c.headers["X-Trip-Id"]]["chat_log"] = deepcopy(row["chat_log"])
    trip_memory._active.clear()
    msg = trip(c)["chat"][-1]
    assert msg["historical_card"] and msg["text"] == last["text"] and "card" not in msg and "resume" not in msg


@pytest.mark.parametrize("end", ["finish", "delete", "switch"])
def test_turn_restart_does_not_reopen_closed_turn(db, end):
    c = start()
    c.post("/chat", json={"text": "예산 45000원으로 변경"})
    row = db[0][c.headers["X-Trip-Id"]]
    assert "resume" in row["chat_log"][-1]
    if end == "finish":
        assert c.post("/trip/finish").is_success
    elif end == "delete":
        assert c.delete("/chat").is_success
    else:
        other = start()
        assert not trip(other)["chat"]
    assert all("resume" not in msg for msg in row["chat_log"])
    trip_memory._active.clear()
    assert not any(m.get("card") for m in trip(c)["chat"])


@pytest.mark.parametrize("case", ["cold", "conflict", "offline", "lost_response", "new_turn"])
def test_turn_switch_retires_only_the_original_message(db, monkeypatch, case):
    c = start()
    ids = [c.post("/trips", json={"title": name}).json()["instance_id"] for name in ("여행 A", "여행 B")]
    c.headers["X-Trip-Id"] = ids[0]
    trip(c)
    card = c.post("/chat", json={"text": "예산 45000원으로 변경"}).json()["card"]
    row = db[0][ids[0]]
    original = deepcopy(row["chat_log"][-1])
    save = trip_memory.Store.save
    attempts = []

    def race(store, before, changes):
        if str(before.id) == ids[0] and set(changes) == {"chat_log"}:
            attempts.append(before.revision)
            if len(attempts) == 1:
                if case == "lost_response":
                    save(store, before, changes)
                if case in ("conflict", "new_turn"):
                    row["revision"] += 1
                    if case == "new_turn":
                        row["chat_log"][-1]["id"] = str(uuid4())
                    raise trip_memory.HTTPException(412)
                if case in ("offline", "lost_response"):
                    raise trip_memory.HTTPException(503)
        return save(store, before, changes)

    if case == "cold":
        trip_memory._active.clear()
    monkeypatch.setattr(trip_memory.Store, "save", race)
    c.headers["X-Trip-Id"] = ids[1]
    assert not trip(c)["chat"]
    if case == "new_turn":
        assert len(attempts) == 1 and row["chat_log"][-1]["id"] != original["id"]
        assert "resume" in row["chat_log"][-1]
        return
    assert len(attempts) == (2 if case in ("offline", "conflict") else 1)
    trip_memory._active.clear()
    c.headers["X-Trip-Id"] = ids[0]
    last = trip(c)["chat"][-1]
    assert last["historical_card"] and last["text"] == original["text"] and "card" not in last
    assert "resume" not in row["chat_log"][-1]
    assert c.post("/chat/confirm", json={"card_id": card["card_id"]}).status_code == 404


@pytest.mark.parametrize("failure,status", [("fail", 503), ("conflict", 412)])
def test_turn_switch_does_not_report_success_before_saved(db, failure, status):
    a, b = start(), start()
    trip(a)
    a.post("/chat", json={"text": "예산 45000원으로 변경"})
    db[1][failure] = True
    assert b.get("/trip").status_code == status
    db[1][failure] = False
    assert not trip(b)["chat"]
    trip_memory._active.clear()
    assert not trip(a)["chat"][-1].get("card")


@pytest.mark.parametrize("kind", ["empty", "booking", "demo"])
@pytest.mark.parametrize("failure", ["turn_read_error", "turn_write_error", "conflict"])
def test_created_trip_retries_turn_cleanup_without_creating_twice(db, booking_fixture, kind, failure):
    rows, flags = db
    c = start()
    previous = c.headers["X-Trip-Id"]
    card = c.post("/chat", json={"text": "예산 45000원으로 변경"}).json()["card"]
    flags[failure] = True
    if kind == "empty":
        created = c.post("/trips", json={"title": "여행 B"})
    elif kind == "booking":
        cards = c.get("/bookings").json()["cards"]
        created = c.post("/trip", json={"selected": {r["id"]: {} for r in cards if r["status"] == "sure"}})
    else:
        del c.headers["X-Trip-Id"]
        created = c.post("/reset", json={"scenario_id": "S5"})
    assert created.is_success, created.text
    uid = created.json()["instance_id"]
    assert set(rows) == {previous, uid} and "resume" in rows[previous]["chat_log"][-1]
    flags[failure] = False
    c.headers["X-Trip-Id"] = uid
    assert trip(c)["instance_id"] == uid and len(rows) == 2
    assert "resume" not in rows[previous]["chat_log"][-1]
    c.headers["X-Trip-Id"] = previous
    assert trip(c)["chat"][-1]["historical_card"]
    assert c.post("/chat/confirm", json={"card_id": card["card_id"]}).status_code == 404


def test_created_trip_retry_keeps_a_newer_turn_from_another_tab(db):
    rows, flags = db
    c = start()
    row = rows[c.headers["X-Trip-Id"]]
    c.post("/chat", json={"text": "예산 45000원으로 변경"})
    flags["turn_write_error"] = True
    new_trip = c.post("/trips", json={"title": "여행 B"}).json()["instance_id"]
    flags["turn_write_error"] = False
    row["revision"] += 1
    newer = row["chat_log"][-1]
    newer["id"] = newer["resume"]["message"] = str(uuid4())
    c.headers["X-Trip-Id"] = new_trip
    assert trip(c)["instance_id"] == new_trip
    assert row["chat_log"][-1].get("resume") == newer["resume"]


@pytest.mark.parametrize("case", ["conflict", "later_revision", "different_log", "different_memory", "different_item"])
@pytest.mark.parametrize("defer_read", [False, True])
def test_turn_cleanup_does_not_accept_another_writers_save(db, monkeypatch, case, defer_read):
    a, b = start(), start()
    trip(a)
    a.post("/chat", json={"text": "예산 45000원으로 변경"})
    uid = a.headers["X-Trip-Id"]
    row = db[0][uid]
    old = next(s for s in trip_memory._active.values() if s["instance_id"] == uid)
    revision = old["revision"]
    save = trip_memory.Store.save

    def race(store, before, changes):
        if str(before.id) != uid or set(changes) != {"chat_log"}:
            return save(store, before, changes)
        # 다른 탭도 같은 대화를 닫았다. 마지막 메시지 ID만으로는 우리 저장인지 알 수 없다.
        save(store, before, changes)
        if case == "later_revision":
            row["revision"] += 1
        elif case == "different_log":
            row["chat_log"][-1]["text"] = "다른 화면에서 확인했어요."
        elif case == "different_memory":
            row["memory"]["options"]["max_extra_cost"] = 37000
        elif case == "different_item":
            row["itinerary"]["items"][0]["name"] = "다른 화면에서 바꾼 일정"
        if defer_read:
            db[1]["fail_turn_reads"] = uid
        raise trip_memory.HTTPException(412 if case == "conflict" else 503)

    monkeypatch.setattr(trip_memory.Store, "save", race)
    if defer_read:
        assert b.get("/trip").status_code == 503
        db[1].pop("fail_turn_reads")
    trip(b)
    assert row["revision"] > revision and "resume" not in row["chat_log"][-1]
    trip(a)
    assert old["revision"] == revision
    assert next(s for s in trip_memory._active.values() if s["instance_id"] == uid)["revision"] == row["revision"]


def test_turn_cleanup_failed_before_commit_keeps_original_request(db):
    a, b = start(), start()
    trip(a)
    card = a.post("/chat", json={"text": "예산 45000원으로 변경"}).json()["card"]
    row = db[0][a.headers["X-Trip-Id"]]
    revision = row["revision"]
    db[1]["fail_turn_writes"] = 3
    assert b.get("/trip").status_code == 503
    assert row["revision"] == revision and "resume" in row["chat_log"][-1]
    assert trip(a)["chat"][-1]["card"]["card_id"] == card["card_id"]
    trip(b)
    assert row["revision"] == revision + 1
    assert trip(a)["chat"][-1]["historical_card"]


def test_turn_cleanup_never_adopts_another_tabs_revision(db):
    a, b = start(), start()
    trip(a)
    a.post("/chat", json={"text": "예산 45000원으로 변경"})
    row = db[0][a.headers["X-Trip-Id"]]
    row["revision"] += 1
    row["memory"]["options"]["max_extra_cost"] = 37000
    row["memory"]["overrides"] = ["max_extra_cost"]
    trip(b)
    assert "resume" not in row["chat_log"][-1]
    assert trip(a)["options"]["max_extra_cost"] == 37000


def test_failed_trip_creation_keeps_the_current_turn(db):
    a = start()
    card = a.post("/chat", json={"text": "예산 45000원으로 변경"}).json()["card"]
    db[1]["fail"] = True
    assert a.post("/trips", json={"title": "여행 B"}).status_code == 503
    assert set(db[0]) == {a.headers["X-Trip-Id"]}
    db[1]["fail"] = False
    assert trip(a)["chat"][-1]["card"]["card_id"] == card["card_id"]
    trip_memory._active.clear()
    assert trip(a)["chat"][-1]["card"]["action"] == card["action"]


def test_turn_restart_changed_choices_invalidate_restored_card(db, monkeypatch):
    c = start(scenario="S1")
    assert "①" in c.post("/chat", json={"text": "렌터카 픽업 20시 30분으로 바꿔줘"}).json()["reply"]
    trip_memory._active.clear()
    card = trip(c)["chat"][-1]["card"]
    monkeypatch.setattr(chat.resolve, "for_change", lambda *args, **kwargs: (None, []))
    assert c.post("/chat/confirm", json={"card_id": card["card_id"]}).status_code == 404
    assert not c.post("/chat", json={"text": "첫 번째 걸로"}).json()["card"]


def test_turn_restart_preview(db):
    c = start(scenario="S1")
    c.post("/chat", json={"text": "약속 40분 미루면 호텔까지 갈 수 있을까?"})
    trip_memory._active.clear()
    response = c.post("/chat", json={"text": "그럼 10분만 미루면?"})
    assert response.is_success and "20:55" in response.json()["reply"]


def test_turn_restart_personal_trip_retries_without_model_or_extra_approval(db, monkeypatch):
    c = start()
    c.headers["X-Trip-Id"] = c.post("/trips", json={"title": "내 여행"}).json()["instance_id"]
    request = {"text": "내일 10시 카페 추가해줘", "request_id": str(uuid4())}
    assert "오전" in c.post("/chat", json=request).json()["reply"]
    trip_memory._active.clear()
    monkeypatch.setattr(chat, "interpret", lambda *a, **kw: pytest.fail("복원 중 다시 해석함"))
    assert c.post("/chat", json=request).json()["llm_calls"] == 0
    assert len(trip(c)["chat"]) == 2
    answer = c.post("/chat", json={"text": "오후"}).json()
    assert "22:00" in answer["card"]["action"]["item"]["at"]
    trip_memory._active.clear()
    card = trip(c)["chat"][-1]["card"]
    assert c.post("/chat/confirm", json={"card_id": card["card_id"]}).is_success
    trip_memory._active.clear()
    assert [i["name"] for i in trip(c)["items"]] == ["카페"]


def test_turn_restart_does_not_copy_sensitive_text(db):
    c = start()
    c.post("/chat", json={"text": "내일 10시 비밀번호 추가해줘"})
    log = db[0][c.headers["X-Trip-Id"]]["chat_log"]
    assert "비밀번호" not in str(log) and "resume" not in str(log)
    trip_memory._active.clear()
    assert not trip(c)["chat"][-1].get("card")


def test_turn_restart_options_expire_after_reopening(db, monkeypatch):
    c = start()
    original = c.post("/chat", json={"text": "예산 45000원으로 변경"}).json()["card"]
    trip_memory._active.clear()
    card = trip(c)["chat"][-1]["card"]
    assert original["action"] == card["action"] and original["card_id"] != card["card_id"]
    monkeypatch.setattr(api.chat_resume, "TTL", timedelta())
    assert c.post("/chat/confirm", json={"card_id": card["card_id"]}).status_code == 404
    assert trip(c)["options"]["max_extra_cost"] == 50000


def test_turn_restart_same_half_choices_and_no_next_day_reinterpretation(db, monkeypatch):
    c = start()
    response = c.post("/chat", json={"text": "내일 10시 카페 추가해줘"}).json()
    trip_memory._active.clear()
    trip(c)
    assert next(iter(trip_memory._active.values()))["chat_options"] == response["options"]
    now = api._now
    monkeypatch.setattr(api, "_now", lambda s: now(s) + timedelta(days=1))
    assert not c.post("/chat", json={"text": "오후"}).json()["card"]


def test_old_booking_shows_reselection_without_changing_current_trip(db, booking_fixture):
    rows, _ = db
    c = start()
    current = trip(c)["instance_id"]
    hotel = next(card for card in c.get("/bookings").json()["cards"] if card["kind"] == "hotel")
    body = {"selected": {hotel["id"]: {"deadline": "22:00"}}}
    old = c.post("/trip", json=body).json()["instance_id"]
    rows[old].pop("itinerary")
    trip_memory._active.clear()
    entry = next(row for row in c.get("/trips").json() if row["id"] == old)
    assert entry["needs_reselection"]
    assert c.get("/trip", headers={"X-Trip-Id": old}).status_code == 410
    assert trip(c)["instance_id"] == current
    headers = {"X-Trip-Id": old}
    assert hotel["id"] in c.get("/bookings", headers=headers).json()["picked"]
    assert start("B").post("/trip", json=body, headers=headers).status_code == 404
    new = c.post("/trip", json=body, headers=headers)
    assert new.is_success and new.json()["instance_id"] not in (current, old)
    assert "itinerary" not in rows[old] and trip(c)["instance_id"] == current


def test_legacy_rejection_without_source_is_not_replayed_on_later_save(db):
    rows, _ = db
    c = start()
    assert reject(c, trip(c)["proposals"][0]["proposal_id"]).is_success
    rows[c.headers["X-Trip-Id"]]["itinerary"].pop("settled")
    trip_memory._active.clear()
    assert not trip(c)["proposals"]
    assert c.post("/chat", json={"text": "예산 알려줘"}).is_success
    trip_memory._active.clear()
    assert not trip(c)["proposals"]


def test_gmail_booking_trip_reconnects_without_reopening_settled_news(db, booking_fixture, monkeypatch):
    rows, _ = db
    c = start()
    cards = c.get("/bookings").json()["cards"]
    hotel = next(card for card in cards if card["kind"] == "hotel")
    monkeypatch.setattr(gmail_api, "trip_enabled", lambda: True)
    monkeypatch.setattr(gmail_api, "booking_cards", lambda mode, period=None: (cards, []))
    monkeypatch.setattr(gmail_api, "received", list)
    data = c.post("/trip", json={"selected": {hotel["id"]: {"deadline": "22:00"}}}).json()
    uid = c.headers["X-Trip-Id"] = data["instance_id"]
    assert rows[uid]["itinerary"]["clock"] == "gmail"
    rows[uid]["itinerary"]["settled"] = [{"proposal_id": "old", "status": "rejected",
                                          "alternative_id": "ALT-TAXI", "source_event_id": "EVT-MAIL-OLD"}]
    mail = Event(event_id="EVT-MAIL-OLD", source_record_id="mail-old", source="email",
                 type="flight_arrival_changed", trip_id=data["trip_id"], tz=data["tz"],
                 occurred_at=datetime.now(ZoneInfo(data["tz"])))
    monkeypatch.setattr(gmail_api, "news", lambda s, **kwargs: [mail])
    monkeypatch.setattr(api, "_process", lambda *a: pytest.fail("끝난 사건을 다시 처리함"))
    trip_memory._active.clear()
    assert trip(c)["proposals"][0]["status"] == "rejected"
    restored = next(s for s in trip_memory._active.values() if s["instance_id"] == uid)
    assert restored["gmail_seen"] == {"mail-old"}


def test_live_taxi_from_saved_flight_and_direct_appointment_without_mail(db, monkeypatch):
    """수집기가 저장한 도착편과 직접 입력한 약속으로 견적을 승인하고 재시작한다."""
    from reroute.pipeline import routes

    rows, _ = db
    monkeypatch.setenv("REROUTE_PUBLIC", "1")
    monkeypatch.setenv("REROUTE_KAKAO_REST_KEY", "fake-key")
    monkeypatch.setattr(api, "_now", lambda s: datetime.fromisoformat("2027-05-24T17:50:00+09:00"))
    monkeypatch.setattr(gmail_api, "received", lambda: pytest.fail("메일 조회 금지"))
    monkeypatch.setattr(routes, "taxi_places", lambda q: [(q, {"latitude": 33.48, "longitude": 126.53})])
    monkeypatch.setattr(routes, "taxi_summary", lambda *a, **kw: {"duration": 1200, "fare": {"taxi": 7000, "toll": 0}})
    c = start()
    uid = c.post("/trips", json={"title": "제주"}).json()["instance_id"]
    c.headers["X-Trip-Id"] = uid
    archive = rows[uid]["itinerary"]
    assert archive["clock"] == "live"
    archive["items"] = [{"id": "AIR-1", "type": "flight", "status": "booked", "revision": 1, "flight": "RR901",
                         "arrive": "2027-05-24T18:00:00+09:00", "destination": "CJU",
                         "baggage_min_checked": 20, "baggage_min_none": 10}]
    archive["plan"] = ["AIR-1"]
    trip_memory._active.clear()
    assert trip(c)["taxi_airports"] == {"AIR-1": "CJU"}
    assert c.post("/options", json={"checked_bag": True}).is_success
    assert c.post("/items", json={"name": "제주 식당", "at": "2027-05-24T20:00:00+09:00"}).is_success
    result = c.post("/chat", json={"text": "공항에서 약속까지 택시비 얼마야?"})
    for action in ("장소 검색", "예상 요금 조회", "다시 확인하고 저장"):
        assert result.is_success, result.text
        card = result.json()["trip"]["chat"][-1]["card"]
        assert action in card["buttons"]
        assert "airport_taxi" not in rows[uid]["itinerary"]
        result = c.post("/chat/confirm", json={"card_id": card["card_id"], "ok": True})
    assert result.is_success and rows[uid]["itinerary"]["airport_taxi"]["cost"] == 7000
    trip_memory._active.clear()
    assert trip(c)["airport_taxi"]["cost"] == 7000
    assert "7,000원" in c.post("/chat", json={"text": "저장한 택시 견적 보여줘"}).json()["reply"]
    assert "airport_taxi" not in trip(start("B"))


@pytest.mark.parametrize("delayed", [False, True])
def test_airport_taxi_only_restores_approved_receipt_in_its_trip(db, booking_fixture, monkeypatch, delayed):
    from reroute.pipeline import routes

    rows, _ = db
    c = start()
    cards = c.get("/bookings").json()["cards"]
    flight, hotel = (next(card for card in cards if card["kind"] == kind) for kind in ("flight", "hotel"))

    def booking(mails, state):
        # 이 테스트는 수하물 소요 시간까지 확인된 항공편에서 견적 승인을 검증한다.
        flight = next(i for i in state.items if i.type == "flight")
        flight.arrival_airport = "CJU"
        flight.baggage_min_checked, flight.baggage_min_none = 20, 10

    monkeypatch.setattr(gmail_api, "trip_enabled", lambda: True)
    monkeypatch.setattr(gmail_api, "booking_cards", lambda mode, period=None: (cards, []))
    monkeypatch.setattr(gmail_api, "trip_booking", booking)
    monkeypatch.setattr(gmail_api, "received", list)
    monkeypatch.setattr(gmail_api, "news", lambda s, **kwargs: [])
    monkeypatch.setattr(api, "_now", lambda s: datetime.fromisoformat("2027-05-24T17:50:00+09:00"))
    monkeypatch.setenv("REROUTE_KAKAO_REST_KEY", "fake-key")
    monkeypatch.setattr(routes, "taxi_summary", lambda *a, **kw: {"duration": 1200, "fare": {"taxi": 7000, "toll": 0}})
    selected = {flight["id"]: {}, hotel["id"]: {"deadline": "23:59"}}
    data = c.post("/trip", json={"selected": selected}).json()
    c.headers["X-Trip-Id"] = data["instance_id"]
    row = rows[data["instance_id"]]
    assert c.post("/options", json={"checked_bag": True}).is_success
    assert c.post("/preferences", json={"revision": -1, "options": {"max_extra_cost": 10000}}).is_success
    body = {"trip_id": data["trip_id"], "flight_id": next(iter(data["taxi_airports"])), "airport": "CJU",
            "destination_id": next(i["id"] for i in data["items"] if i["type"] == "hotel"),
            "destination": {"latitude": 33.48765, "longitude": 126.54321}, "confirmed": True}
    ref = c.post("/airport-taxi", json=body).json()["quote_id"]
    assert "airport_taxi" not in row["itinerary"] and ref not in str(row)
    other = start(scenario="S5")
    assert c.post("/airport-taxi", json={"quote_id": ref}).status_code == 409
    trip(c)
    ref = c.post("/airport-taxi", json=body).json()["quote_id"]
    # 다른 탭에서 공통 예산을 줄였으면 예전 견적을 그대로 저장할 수 없다.
    assert other.post("/preferences", json={"revision": 0, "options": {"max_extra_cost": 5000}}).is_success
    held = c.post("/airport-taxi", json={"quote_id": ref})
    assert held.status_code == 409 and held.json()["status"] == "excluded"
    assert c.post("/options", json={"max_extra_cost": 10000}).is_success

    def active():
        return next(s for s in trip_memory._active.values() if s["instance_id"] == data["instance_id"])

    def delay(minutes):
        state = active()["state"]
        item = next(i for i in state.items if i.id == body["flight_id"])
        arrival = datetime.fromisoformat(item.arrive)
        state.notified.append({"event_id": "delay", "revision": 1,
                               "occurred_at": (arrival + timedelta(minutes=minutes)).isoformat(), "key": {
            "trip_id": state.trip_id, "flight": item.flight, "flight_date": arrival.date().isoformat(),
            "after": (arrival + timedelta(minutes=minutes)).isoformat()}})

    if delayed:
        delay(60)
    ref = c.post("/airport-taxi", json=body).json()["quote_id"]
    done = c.post("/airport-taxi", json={"quote_id": ref}).json()
    assert done["status"] == "approved" and done["estimate"]["cost"] == 7000
    assert all(value not in str(row) for value in (ref, "33.48765", "126.54321", "fake-key"))
    trip_memory._active.clear()
    assert trip(c)["airport_taxi"] == done["estimate"]
    if delayed:
        assert not active()["state"].notified
        assert "notified" not in row["itinerary"]
        revision = row["revision"]
        delay(30)
        assert trip(c)["airport_taxi"] == done["estimate"] and row["revision"] == revision
        assert c.post("/airport-taxi", json=body).json()["estimate"]["depart"] == done["estimate"]["depart"]
        delay(90)
        assert "바뀌었어요" in trip(c)["airport_taxi_notice"]
        trip_memory._active.clear()
        assert "바뀌었어요" in trip(c)["airport_taxi_notice"]
        active()["cancelled_arrivals"] = {body["flight_id"]}
        assert "결항" in trip(c)["airport_taxi_notice"]
        trip_memory._active.clear()
        assert "결항" in trip(c)["airport_taxi_notice"]
        assert c.post("/airport-taxi", json=body).status_code == 409
        row["itinerary"].pop("taxi_arrival")
        trip_memory._active.clear()
        assert "확인할 수 없어요" in trip(c)["airport_taxi_notice"]
        trip_memory._active.clear()
        assert "바뀌었어요" not in trip(c)["airport_taxi_notice"]
    assert "airport_taxi" not in trip(other)
    # 이전 버전의 Gmail 여행에서 직접 고른 교통편 기록은 유지하고, 예제 운임은 복원하지 않는다.
    row["memory"]["rejections"] = [{"proposal_id": f"PRP-{uuid4().hex}", "reason": "cost_over",
                                    "chosen": "ALT-LIMO", "at": "2027-05-24T17:45:00+09:00"}]
    trip_memory._active.clear()
    assert trip(c)["preferences_log"][0]["chosen"] == "ALT-LIMO"
    assert not next(s for s in trip_memory._active.values() if s["instance_id"] == data["instance_id"])["state"].alternatives


def test_authenticated_trip_weather_panel_follows_watch_and_correction(db, monkeypatch):
    from datetime import UTC, datetime, timedelta

    from reroute import weather_monitor as wm
    from reroute.pipeline import open_meteo as meteo
    from reroute.tools.weather import Forecast, option_check

    monkeypatch.setenv("REROUTE_WEATHER_LIVE", "1")
    for key in ("CI", "REROUTE_PUBLIC", "RENDER_EXTERNAL_URL"):
        monkeypatch.delenv(key, raising=False)
    a, b = start(), start("B")
    before = trip(a)
    item = next(i for i in before["items"] if i["type"] == "appointment")
    now = datetime.fromisoformat(item["at"]).astimezone(UTC).replace(minute=0) - timedelta(hours=2)
    pct = 80
    monkeypatch.setattr(wm, "clock", lambda: now)
    monkeypatch.setattr(api, "_S", {})
    monkeypatch.setattr(api, "_weather", wm.Monitor(api._LOCK, api._weather_sessions, api._process))
    monkeypatch.setattr(meteo, "fetch", lambda area: Forecast(area, now, {
        now.replace(minute=0) + timedelta(hours=h): pct for h in range(1, 10)
    }))
    initial = trip(a)
    assert "제주 애월" in initial["weather"]["areas"] and not initial["weather"]["watches"]
    assert initial["instance_id"] == before["instance_id"] and initial["options"] == before["options"]
    assert initial["label"] == before["label"] and initial["expires_at"] is None
    watch = {"action": "start", "item_id": item["id"], "area": "제주 애월"}
    watch["trip_key"] = initial["weather"]["trip_key"]
    assert watch["trip_key"] == initial["instance_id"]
    assert b.post("/weather/watch", json=watch).status_code == 412
    assert a.post("/weather/watch", json=watch).is_success
    rows, _ = db
    saved = rows[watch["trip_key"]]["itinerary"]
    assert [(i["id"], i["weather_area"]) for i in saved["items"] if "weather_area" in i] == [(item["id"], "제주 애월")]
    for pct in (80, 20, 90):
        api._weather.tick()
        current = trip(a)
        assert current["weather"] == a.get("/weather/watch").json()
        assert current["steps"] == before["steps"] and current["proposals"] == before["proposals"]
        row, = current["weather"]["watches"]
        assert row["peak_pct"] == pct and bool(row["advice"]) == (pct >= 60)
        assert not trip(b)["weather"]["watches"] and not trip(b)["weather"]["history"]
        now += meteo.INTERVAL
    # 새 프로세스에서는 감지 대상과 지역만 복원한다. 이전 예보나 추천을 재사용하지 않는다.
    assert rows[watch["trip_key"]]["itinerary"] == saved
    assert all(key not in str(saved) for key in ("weather_log", "weather_watches", "peak_pct", "advice", "token"))
    trip_memory._active.clear()
    monkeypatch.setattr(api, "_weather", wm.Monitor(api._LOCK, api._weather_sessions, api._process))
    restored = trip(a)["weather"]
    row, = restored["watches"]
    assert (row["item_id"], row["area"], row["status"]) == (item["id"], "제주 애월", "checking")
    assert not restored["history"] and row["advice"] is None and row["checked"] is None

    def travel_blocked():
        state = next(s["state"] for s in trip_memory._active.values() if s["instance_id"] == watch["trip_key"])
        watched = next(i for i in state.items if i.id == item["id"])
        return option_check(state, watched, datetime.fromisoformat(watched.at), now)[1]

    assert travel_blocked()
    assert not trip(b)["weather"]["watches"]
    pct = 10
    api._weather.tick()
    assert trip(a)["weather"]["watches"][0]["peak_pct"] == 10
    assert not travel_blocked()
    assert len(trip(a)["weather"]["history"]) == 1
    assert a.post("/trip/finish").is_success
    assert "weather_area" not in str(rows[watch["trip_key"]]["itinerary"])
    trip_memory._active.clear()
    finished = trip(a)
    assert finished["expires_at"] and "weather" not in finished
    assert not list(trip_memory.weather_sessions())
    assert a.post("/weather/watch", json=watch).status_code == 412


def test_public_chat_live_budget(db, monkeypatch):
    from unittest.mock import Mock

    _, flags = db
    monkeypatch.setenv("REROUTE_CHAT_AGENT", "0")  # 루티 에이전트를 끈 서버의 기존 해석 경로
    monkeypatch.setattr(chat, "interpret", interpret)
    monkeypatch.setenv("RENDER_EXTERNAL_URL", "https://example.onrender.com")
    monkeypatch.setenv("REROUTE_MODE", "replay")
    monkeypatch.setenv("OPENAI_API_KEY", "test-only")
    monkeypatch.setenv("LLM_MODEL", "test-model")
    monkeypatch.setenv("LLM_MODEL_LARGE", "test-model")
    monkeypatch.setenv("REROUTE_CHAT_LIVE", "1")
    monkeypatch.setattr(chat.agent.config, "MODEL_SMALL", "test-model")
    monkeypatch.setattr(chat.agent.config, "MODEL_LARGE", "test-model")
    monkeypatch.setattr(chat.agent, "local_model", lambda: None)
    monkeypatch.setattr(api, "_USED", {"day": None, "calls": 0})
    a, b = start(), start("B")
    flags["budget"] = api.DAILY_LLM_CALLS - 1
    model = Mock()
    invoke = model.with_structured_output.return_value.invoke
    invoke.return_value = chat.Intent(kind="unclear")
    make = Mock(return_value=model)
    monkeypatch.setattr(chat.agent, "make_model", make)
    body = {"text": "내 일정 알려줘", "request_id": str(uuid4())}
    # 규칙으로 끝나는 말은 한도를 쓰지 않는다
    assert a.post("/chat", json={"text": "예산 3만 원으로"}).json()["llm_calls"] == 0
    assert flags["budget"] == api.DAILY_LLM_CALLS - 1
    result = a.post("/chat", json=body).json()
    assert result["by"] == "ai" and result["llm_calls"] == 1
    assert result["trip"]["mode"] == "cached"  # 후속 이벤트는 계속 녹화 재생
    make.assert_called_once_with("replay", ambiguous=False, timeout=chat.CHAT_TIMEOUT, max_retries=0)
    assert a.post("/chat", json=body).json()["llm_calls"] == 0  # 같은 요청 다시 보내기
    # 서버가 재시작해 메모리 카운터가 0이어도 DB 한도(100)에서 막힌다
    api._USED["calls"] = 0
    assert b.post("/chat", json=body).json()["by"] == "rules"
    assert flags["budget"] == api.DAILY_LLM_CALLS and invoke.call_count == 1
    # 제공자 오류: 500 대신 규칙으로 답하고 1회는 한도에 남는다
    flags["budget"] = 0
    invoke.side_effect = ConnectionError("provider down")
    failed = a.post("/chat", json={"text": "내일 일정 좀 정리해줘"})
    assert failed.status_code == 200 and failed.json()["by"] == "rules"
    assert flags["budget"] == 1
    # 마이그레이션 전 DB: 한도를 확인할 수 없으면 모델을 부르지 않는다
    flags["no_budget_table"] = True
    calls = invoke.call_count
    assert a.post("/chat", json={"text": "내일 일정 좀 정리해줘"}).json()["by"] == "rules"
    assert invoke.call_count == calls
    # 끄면 예전처럼 녹화 재생
    flags["no_budget_table"] = False
    monkeypatch.setenv("REROUTE_CHAT_LIVE", "0")
    a.post("/chat", json={"text": body["text"]}).raise_for_status()
    make.assert_called_with("cached", ambiguous=False)


def test_place_tastes_and_place_id_survive_restore(db, monkeypatch):
    # 상재 리뷰(#303): 다시 열어도 장소 취향과 고른 장소가 남아 같은 곳을 또 추천·추가하지 않는다
    monkeypatch.setenv("REROUTE_MODE", "cached")
    c = start(scenario="S1")
    for name, value in (("pace", "slow"), ("place_budget", "low"), ("place_interests", ["sea"])):
        assert c.post("/options", json={"name": name, "value": value}).status_code == 200
    r = c.post("/items", json={"name": "x", "at": "2027-05-25T10:00", "place_id": "HAMDEOK-BEACH"})
    assert r.status_code == 200, r.text
    trip_memory._active.clear()
    opened = trip(c)
    assert {k: opened["traveler"].get(k) for k in ("pace", "place_budget", "place_interests")} \
        == {"pace": "slow", "place_budget": "low", "place_interests": ["sea"]}
    assert [i.get("place_id") for i in opened["items"] if i["id"].startswith("USR-")] == ["HAMDEOK-BEACH"]
    recs = c.get("/places/recommendations", params={"at": "2027-05-25T16:30", "category": "sea"}).json()
    assert "HAMDEOK-BEACH" not in [p["id"] for p in recs["places"]]
    dup = c.post("/items", json={"name": "x", "at": "2027-05-25T16:30", "place_id": "HAMDEOK-BEACH"})
    assert (dup.status_code, dup.json()) == (400, {"error": "함덕해수욕장은 이미 일정에 있어요."})


def test_public_owner_chat_runs_routie(db, monkeypatch):
    """공개 서버의 기본은 cached지만, 로그인한 여행의 채팅은 루티 에이전트가 답한다."""
    from test_routie import _call, _model

    from reroute.agent import routie

    _, flags = db
    monkeypatch.setenv("RENDER_EXTERNAL_URL", "https://example.onrender.com")
    monkeypatch.setenv("REROUTE_MODE", "replay")
    monkeypatch.setenv("OPENAI_API_KEY", "test-only")
    monkeypatch.setenv("LLM_MODEL", "test-model")
    monkeypatch.setenv("LLM_MODEL_LARGE", "test-model")
    monkeypatch.setenv("REROUTE_CHAT_LIVE", "1")
    monkeypatch.setattr(chat.agent.config, "MODEL_SMALL", "test-model")
    monkeypatch.setattr(chat.agent.config, "MODEL_LARGE", "test-model")
    monkeypatch.setattr(api, "_USED", {"day": None, "calls": 0})
    modes = []

    def make(mode):
        modes.append(mode)
        return _model(_call("get_trip_status"), _call("RoutieReply", {"result_ids": ["R1"]}, "2"))

    monkeypatch.setattr(routie, "make_model", make)
    a = start()
    flags["budget"] = 0
    out = a.post("/chat", json={"text": "내 일정이 전부 괜찮은지 한 번에 살펴봐 줘"}).json()
    assert out["by"] == "agent" and out["agent"]["tools"] == ["get_trip_status"], out
    assert modes == ["replay"] and out["trip"]["mode"] == "cached"  # 채팅만 실제 모델, 후속 이벤트는 녹화 재생
    assert flags["budget"] == 2  # 모델을 부를 때마다 계정별 한도 1회
    # 한도가 끝나면 모델을 부르지 않고 규칙으로 답한다
    flags["budget"] = api.DAILY_LLM_CALLS
    limited = a.post("/chat", json={"text": "내 일정이 전부 괜찮은지 다시 살펴봐 줘"}).json()
    assert limited["by"] == "rules" and limited["agent"]["fallback"] == "limit"
    assert flags["budget"] == api.DAILY_LLM_CALLS
    # 도중에 한도가 끝나도 넘겨 부르지 않는다
    flags["budget"] = api.DAILY_LLM_CALLS - 1
    partial = a.post("/chat", json={"text": "내 일정이 전부 괜찮은지 또 살펴봐 줘"}).json()
    assert partial["agent"]["fallback"] == "limit" and partial["agent"]["llm_calls"] == 1
    assert flags["budget"] == api.DAILY_LLM_CALLS
    # 실제 채팅을 끈 서버에서는 에이전트도 돌지 않는다
    monkeypatch.setenv("REROUTE_CHAT_LIVE", "0")
    built = len(modes)
    assert "agent" not in a.post("/chat", json={"text": "예산 3만 원으로"}).json()
    assert len(modes) == built


@pytest.fixture
def background_mail(monkeypatch, personal_inbox, db):
    """브라우저·실메일 없이 등록→Pub/Sub→재시작→여행 복원을 확인한다."""
    from types import SimpleNamespace

    from cryptography.fernet import Fernet

    from reroute import gmail_push, gmail_watch

    for key in ("PUSH_TOPIC", "PUSH_SUBSCRIPTION", "PUSH_SERVICE_ACCOUNT", "PUSH_AUDIENCE", "CLIENT_ID", "CLIENT_SECRET"):
        monkeypatch.setenv("GMAIL_" + key, "test-" + key)
    monkeypatch.setenv("GMAIL_PERSONAL_PUSH_ENABLED", "1")
    monkeypatch.setenv("GMAIL_WATCH_DB_TOKEN", "db-only")
    monkeypatch.setenv("GMAIL_WATCH_KEY", Fernet.generate_key().decode())
    monkeypatch.setattr(gmail_watch, "_judge", api._background_gmail)
    monkeypatch.setattr(gmail_watch, "_halt", gmail_watch.threading.Event())
    gmail_watch.initialize()
    monkeypatch.setattr(gmail_push.id_token, "verify_oauth2_token", lambda *_: {
        "email": "test-PUSH_SERVICE_ACCOUNT", "email_verified": True})
    monkeypatch.setattr(gmail_push, "_sync", lambda: pytest.fail("공용 수신함 접근"))
    status = SimpleNamespace(now=1800000000, cursor=100, ids=[], mails={}, called=[], rows={}, stopped=0)
    monkeypatch.setattr(gmail_watch, "time", lambda: status.now)

    request = httpx.request

    def rpc(method, url, **kwargs):
        if not url.endswith("/rpc/gmail_watch_store"):
            return request(method, url, **kwargs)
        assert method == "POST" and url == "https://example.supabase.co/rest/v1/rpc/gmail_watch_store"
        assert kwargs["headers"] == {"apikey": "sb_publishable_test"} and not kwargs["follow_redirects"]
        body = kwargs["json"]
        assert body["p_token"] == "db-only"
        for secret in ("private-refresh", "private body", "a@example.test", "RR901"):
            assert secret not in str(body)
        if getattr(status, "down", False):
            return httpx.Response(503, text="db-only", request=httpx.Request(method, url))
        result = store(body["op"], body["args"])
        return httpx.Response(200, json=result, request=httpx.Request(method, url))

    def store(op, args):
        rows, now = status.rows, status.now
        for uid in list(rows):
            if rows[uid]["expires"] <= now:
                del rows[uid]
        uid = args.get("id")
        row = rows.get(uid)
        if op == "get":
            return row
        if op == "enroll":
            rows[uid] = dict(args, failed=False, due=0, paused=False, expires=now+604800,
                             signal=args["cursor"], revision=str(uuid4()))
            return True
        if op == "signal":
            for r in rows.values():
                if (not r["paused"] and r["mailbox"] == args["mailbox"]
                        and int(args["number"]) > max(int(r["signal"]), int(r["cursor"]))):
                    r.update(signal=args["number"], due=0)
            return True
        if op == "due":
            return [key for key, r in rows.items() if r["due"] <= now and not r["paused"]]
        if op == "claim":
            if row and row["due"] <= now and not row["paused"]:
                row.update(revision=str(uuid4()), due=now+120)
                trip_row = db[0][row["trip"]]
                return dict(row, itinerary=trip_row["itinerary"], memory=trip_row["memory"], shared={})
            return None
        if op == "save":
            if not row or row["revision"] != args["revision"]:
                return False
            due = 0 if row["signal"] != args["signal"] else now + args["delay"]
            row.update(args, signal=row["signal"], due=due, revision=str(uuid4()))
            return True
        assert op == "remove"
        if row:
            del rows[uid]
            if not any(r["mailbox"] == row["mailbox"] for r in rows.values()):
                return row

    monkeypatch.setattr(httpx, "request", rpc)

    def call(value):
        return SimpleNamespace(execute=lambda: value)

    class Users:
        def getProfile(self, userId):
            return call({"historyId": str(status.cursor), "emailAddress": "a@example.test"})

        def watch(self, **kw):
            status.called.append("watch")
            return call({"expiration": str((status.now + 604800) * 1000), "historyId": str(status.cursor)})

        def stop(self, **kw):
            status.stopped += 1
            return call({})

        def messages(self):
            return self

        def list(self, **kw):
            assert kw["maxResults"] in (8, 100) and "지연" in kw["q"]
            start_at = int(kw.get("pageToken", 0))
            stop_at = start_at + min(kw["maxResults"], getattr(status, "page_size", 100))
            page = {"messages": [{"id": i} for i in status.ids[::-1][start_at:stop_at]]}
            if stop_at < len(status.ids):
                page["nextPageToken"] = str(stop_at)
            return call(page)

        def get(self, id, **kw):
            status.called.append(id)
            return call(status.mails[id])

        def history(self):
            def history(**kw):
                status.called.append(kw["startHistoryId"])
                if getattr(status, "fail", False):
                    raise OSError("private failure")
                if getattr(status, "expired", False):
                    raise gmail_push.HttpError(SimpleNamespace(status=404, reason="gone"), b"")
                return call({"history": [{"messagesAdded": [{"message": {"id": i}} for i in status.ids]}],
                             "historyId": str(status.cursor)})
            return SimpleNamespace(list=history)

    def refresh(url, *, data, **kw):
        assert url == "https://oauth2.googleapis.com/token"
        if getattr(status, "revoked", False):
            return httpx.Response(400, json={"error": "invalid_grant"})
        assert data["refresh_token"] == "private-refresh"
        return httpx.Response(200, json={"access_token": "access", "scope": gmail_watch.gmail.SCOPES[0]},
                              request=httpx.Request("POST", url))

    monkeypatch.setattr(gmail_watch.httpx, "post", refresh)
    monkeypatch.setattr(gmail_watch, "build", lambda *a, **kw: SimpleNamespace(users=Users))
    status.headers = {"X-Gmail-Consent": "flight-watch-v1", "X-Gmail-Refresh": "private-refresh"}

    def create(account="A"):
        client = start(account)
        gmail(client, "fake-" + account)
        card, = client.get("/bookings").json()["cards"]
        new = client.post("/trip", json={"selected": {card["id"]: {}}}).json()
        client.headers["X-Trip-Id"] = new["instance_id"]
        gmail(client, None)
        return client

    def add(mid, text, trusted=True):
        message = EmailMessage()
        message["From"] = "air@example.test"
        message["Date"] = "Fri, 15 Jan 2027 09:00:00 +0900"
        message["Subject"] = "항공사 변경 소식"
        if trusted:
            message["Authentication-Results"] = "mx.google.com; dkim=pass header.i=@example.test"
        message.set_content(text + "\nprivate body")
        status.cursor += 1
        status.ids.append(mid)
        status.mails[mid] = {"raw": base64.urlsafe_b64encode(message.as_bytes()).decode(),
                             "internalDate": str((1800000000 + status.cursor) * 1000)}

    def signal(address="a@example.test", subscription="test-PUSH_SUBSCRIPTION", cursor=None):
        body = json.dumps({"emailAddress": address, "historyId": cursor or status.cursor}).encode()
        return TestClient(api.app).post("/gmail/push", headers={"Authorization": "Bearer signed"},
            json={"subscription": subscription, "message": {"data": base64.b64encode(body).decode()}})

    status.add, status.create, status.signal = add, create, signal
    status.client = create()
    return status


def test_offline_gmail_push_reaches_only_selected_trip(background_mail, db):
    from reroute import gmail_watch as watch

    g = background_mail
    c, other, stranger = g.client, g.create(), g.create("B")
    assert c.post("/gmail/watch").status_code == 400
    assert stranger.post("/gmail/watch", headers=g.headers).status_code == 403
    assert not g.called
    assert c.post("/gmail/watch", headers=g.headers).is_success
    watch.drain()
    trip_memory._active.clear()
    g.add("delayed", "2027년 1월 15일 RR901편 도착 시각 10:40에서 12:40으로 변경")
    g.add("wrongday", "2027년 1월 18일 RR901편 도착 시각 10:40에서 13:00으로 변경")
    g.add("unsigned", "2027년 1월 15일 RR901편 결항되었습니다", False)
    assert g.signal(subscription="bad").status_code == 403
    assert g.signal(address="b@example.test").status_code == 204
    watch.drain()
    assert "delayed" not in g.called
    assert g.signal().status_code == 204
    watch.drain()
    # 서버가 탭 없이 판정하고, 재시작 후에도 원문과 토큰 없이 복원한다.
    row, = g.rows.values()
    record, = watch._open(row)["events"]
    assert record["type"] == "flight_arrival_changed" and record["after"].endswith("12:40:00+09:00")
    assert "private body" not in str(record)
    assert not trip_memory._active
    watch.initialize()
    after = trip(c)
    assert after["gmail_monitor"]["watch"]["status"] == "active"
    assert "error" not in after["gmail_monitor"]
    assert [s["event"]["type"] for s in after["steps"]] == ["flight_arrival_changed"]
    assert not trip(other)["steps"] and not trip(stranger)["steps"]
    g.signal()
    g.signal(cursor=100)
    watch.drain()
    assert g.called.count("delayed") == 1 and len(trip(c)["steps"]) == 1
    g.add("cancelled", "2027년 1월 15일 RR901편 결항되었습니다")
    g.signal()
    watch.drain()
    assert trip(c)["steps"][-1]["event"]["type"] == "flight_cancelled"
    for value in ("private-refresh", "private body", "a@example.test"):
        assert value not in str(g.rows)
        assert value not in str(after) and value not in str(db[0])
    assert c.delete("/gmail/watch").is_success
    assert g.stopped == 1
    assert c.get("/gmail/watch").json()["status"] == "off"
    assert watch._row(row["id"]) is None


def test_watch_asks_about_unregistered_sender_without_reload(background_mail, monkeypatch):
    """서버 감지: 등록 안 된 발신자의 소식도 화면이 보는 버전을 바꾸고, 다음 조회에서 묻는다."""
    from reroute import gmail_watch as watch

    g = background_mail
    c = g.client
    before = trip(c)
    assert c.post("/gmail/watch", headers=g.headers).is_success
    watch.drain()
    version = c.get("/gmail/watch").json()["version"]
    monkeypatch.setattr(api.personal_gmail.gmail, "load_senders", dict)
    monkeypatch.setattr(watch, "_judge", lambda *a: pytest.fail("미확인 메일로 모델 판단"))
    g.add("fake", "2027년 1월 15일 RR901편 도착 시각 10:40에서 12:40으로 변경")
    g.add("unsigned", "2027년 1월 15일 RR901편 도착 시각 10:40에서 13:40으로 변경", trusted=False)
    g.signal()
    watch.drain()
    row, = g.rows.values()
    assert not watch._open(row)["events"] and "private body" not in str(watch._open(row)["asks"])
    assert c.get("/gmail/watch").json()["version"] != version
    after = trip(c)
    asked, = after["gmail_monitor"]["unverified"]
    assert asked["after"][11:16] == "12:40" and "notice" not in after["gmail_monitor"]
    assert (after["items"], after["steps"]) == (before["items"], before["steps"])
    r = c.post("/gmail/flight-check", json={"id": asked["id"], "answer": "yes"})
    assert r.json()["trip"]["gmail_monitor"]["notice"]["user_confirmed"], r.text
    trip_memory._active.clear()  # 재시작해도 답을 기억하고 다시 묻지 않는다
    again = trip(c)["gmail_monitor"]
    assert again["notice"]["user_confirmed"] and "unverified" not in again


@pytest.mark.parametrize("another_push", [False, True])
def test_offline_gmail_recovers_late_index_despite_frequent_push(background_mail, monkeypatch, another_push):
    from reroute import gmail_watch as watch

    g = background_mail
    start_at = g.now
    recoveries = []
    search = watch._candidates

    def candidates(users, added):
        if added is None:
            recoveries.append(g.now - start_at)
        # 첫 푸시 때 변경 이력에는 있지만 검색 색인에는 없는 메일이다.
        return [mid for mid in search(users, added) if mid != "late" or g.now > start_at + 120]

    def changes(users, cursor):
        return set(g.ids[int(cursor) - 100:]), str(g.cursor)

    monkeypatch.setattr(watch, "_candidates", candidates)
    monkeypatch.setattr(watch.gmail_push, "added_since", changes)
    assert g.client.post("/gmail/watch", headers=g.headers).is_success
    watch.drain()
    row, = g.rows.values()
    g.now += 120
    g.add("late", "2027년 1월 15일 RR901편 도착 시각 10:40에서 11:40으로 변경")
    assert g.signal().status_code == 204
    watch.drain()
    assert row["cursor"] == "101" and "late" not in g.called
    g.now += 120
    g.add("other", "다른 소식")
    assert g.signal().status_code == 204
    watch.drain()
    assert recoveries == [0] and not watch._open(row)["events"]
    if another_push:
        g.now += 120
        g.add("more", "또 다른 소식")
        assert g.signal().status_code == 204
    else:
        assert row["due"] == start_at + 300
        g.now += 60
    watch.drain()
    assert recoveries == [0, 360 if another_push else 300]
    event, = watch._open(row)["events"]
    assert event["after"].endswith("11:40:00+09:00")
    g.now += 300
    watch.drain()
    assert g.called.count("late") == 1 and len(watch._open(row)["events"]) == 1


def test_offline_gmail_remove_keeps_shared_demo_watch(background_mail, monkeypatch):
    g = background_mail
    monkeypatch.setenv("GMAIL_PUSH_ENABLED", "1")
    monkeypatch.setenv("GMAIL_PUSH_EMAIL", "A@example.test")
    assert g.client.post("/gmail/watch", headers=g.headers).is_success
    assert g.client.delete("/gmail/watch").is_success
    assert not g.rows and g.stopped == 0


def test_tab_gmail_reads_unseen_news_across_pages(background_mail, monkeypatch):
    """탭에서 누락 복구 도중 실패해도 다음 조회 때 같은 묶음부터 다시 읽는다."""
    g = background_mail
    gmail(g.client, "fake-A")
    now = [1000]
    monkeypatch.setattr(api, "monotonic", lambda: now[0])
    g.add("first", "2027년 1월 15일 RR901편 도착 시각 10:40에서 11:40으로 변경")
    for i in range(7):
        g.add(f"unsigned{i}", "다른 소식", trusted=False)
    g.add("last", "2027년 1월 15일 RR901편 도착 시각 11:40에서 13:10으로 변경")
    reads = []
    failed = False

    def get(client, path, **params):
        nonlocal failed
        if path == "profile":
            return {"emailAddress": "a@example.test"}
        if path == "messages":
            assert params["q"] == api.personal_gmail._NEWS
            if "pageToken" not in params:
                return {"messages": [{"id": i} for i in g.ids[::-1][:5]], "nextPageToken": "second"}
            assert params["pageToken"] == "second"
            return {"messages": [{"id": i} for i in g.ids[::-1][4:]]}
        mid = path.split("/")[1]
        reads.append(mid)
        if mid == "first" and not failed:
            failed = True
            raise httpx.ReadTimeout("다시 시도")
        return g.mails[mid]

    monkeypatch.setattr(api.personal_gmail, "_get", get)
    first = trip(g.client)
    assert reads == g.ids[::-1][:8]
    assert first["gmail_monitor"]["notice"] == {"flight": "RR901", "unclear": True}
    now[0] += 61
    assert trip(g.client)["gmail_monitor"]["error"] == "unavailable"
    now[0] += 61
    assert trip(g.client)["gmail_monitor"]["notice"]["after"].endswith("13:10:00+09:00")
    now[0] += 61
    trip(g.client)
    assert reads == [*reversed(g.ids), "first"]
    # 새 메일과 서버 재시작 뒤의 복구 모두 확인한다.
    g.add("latest", "2027년 1월 15일 RR901편 도착 시각 13:10에서 14:10으로 변경")
    now[0] += 61
    assert trip(g.client)["gmail_monitor"]["notice"]["after"].endswith("14:10:00+09:00")
    assert reads[-1:] == ["latest"]
    trip_memory._active.clear()
    trip(g.client)
    now[0] += 61
    assert trip(g.client)["gmail_monitor"]["notice"] == {"flight": "RR901", "unclear": True}
    now[0] += 61
    assert trip(g.client)["gmail_monitor"]["notice"]["after"].endswith("14:10:00+09:00")


def test_tab_gmail_prioritizes_latest_delay_after_restart(background_mail, monkeypatch):
    g = background_mail
    gmail(g.client, "fake-A")
    for i in range(40):
        g.add(f"other{i}", "무관한 변경 공지")
    g.add("latest", "2027년 1월 15일 RR901편 도착 시각 10:40에서 20:40으로 변경")
    reads = []

    def get(client, path, **params):
        if path == "profile":
            return {"emailAddress": "a@example.test"}
        if path == "messages":
            return {"messages": [{"id": i} for i in reversed(g.ids)]}
        mid = path.split("/")[1]
        reads.append(mid)
        return g.mails[mid]

    monkeypatch.setattr(api.personal_gmail, "_get", get)
    for restart in (False, True):
        if restart:
            trip_memory._active.clear()
            trip(g.client)  # 저장된 여행을 먼저 복원한 뒤 조회 차례가 온다.
            reads.clear()
        assert trip(g.client)["gmail_monitor"]["notice"]["after"].endswith("20:40:00+09:00")
        assert reads == g.ids[::-1][:8]


def test_offline_gmail_push_preempts_pending_batch(background_mail, monkeypatch):
    from reroute import gmail_watch as watch

    g = background_mail
    for i in range(12):
        g.add(f"other{i}", "무관한 변경 공지")
    assert g.client.post("/gmail/watch", headers=g.headers).is_success
    monkeypatch.setattr(watch.gmail_push, "added_since",
                        lambda users, cursor: (set(g.ids[int(cursor) - 100:]), str(g.cursor)))
    watch.drain()
    row, = g.rows.values()
    assert len(watch._open(row)["pending"]) == 4
    g.add("latest", "2027년 1월 15일 RR901편 도착 시각 10:40에서 20:40으로 변경")
    assert g.signal().is_success
    g.now += 5
    watch.drain()
    assert trip(g.client)["gmail_monitor"]["notice"]["after"].endswith("20:40:00+09:00")
    assert [mid for mid in g.called if mid in g.ids] == [*g.ids[:8], "latest", *g.ids[8:12]]
    assert row["cursor"] == str(g.cursor) and not watch._open(row)["pending"]


@pytest.mark.parametrize("expired", [False, True])
def test_offline_gmail_recovery_pages_past_eight_messages(background_mail, expired, monkeypatch):
    """최초 조회와 이력 만료 모두 이전 페이지의 지연을 놓치지 않는다."""
    from reroute import gmail_watch as watch

    g = background_mail
    g.page_size = 4
    assert g.client.post("/gmail/watch", headers=g.headers).is_success
    if expired:
        watch.drain()
        g.expired = True
    g.add("first", "2027년 1월 15일 RR901편 도착 시각 10:40에서 11:40으로 변경")
    for i in range(7):
        g.add(f"other{i}", "다른 소식")
    g.add("last", "2027년 1월 15일 RR901편 도착 시각 11:40에서 13:10으로 변경")
    # 최초 감지 전에 받은 메일은 변경 이력에 없다.
    if not expired:
        monkeypatch.setattr(watch.gmail_push, "added_since", lambda users, cursor: (set(), str(g.cursor)))
    g.signal()
    watch.drain()
    assert len([m for m in g.called if m in g.ids]) == 8
    g.now += 5
    watch.drain()
    assert trip(g.client)["gmail_monitor"]["notice"]["after"].endswith("13:10:00+09:00")
    g.now += 300
    watch.drain()
    assert [m for m in g.called if m in g.ids] == g.ids


def test_offline_gmail_recovery_does_not_repeat_large_inbox(background_mail, monkeypatch):
    """처리한 128통보다 많은 결과가 있어도 다음 복구 때 앞부분을 또 읽지 않는다."""
    from reroute import gmail_watch as watch

    g = background_mail
    assert g.client.post("/gmail/watch", headers=g.headers).is_success
    for i in range(129):
        g.add(f"other{i}", "여행과 무관한 소식")
    monkeypatch.setattr(watch.gmail_push, "added_since", lambda users, cursor: (set(), str(g.cursor)))
    for _ in range(17):
        watch.drain()
        g.now += 5
    g.now += 300
    watch.drain()
    assert [m for m in g.called if m in g.ids] == g.ids


def test_gmail_search_handles_page_overlap_and_stalled_cursor():
    def fetch(**params):
        if not params.get("pageToken"):
            return {"messages": [{"id": "new"}, {"id": "new"}], "nextPageToken": "next"}
        return {"messages": [{"id": "old"}, {"id": "other"}], "nextPageToken": "next"}

    assert api.personal_gmail.news_ids(fetch, {"new", "old"}) == ["old", "new"]
    with pytest.raises(ValueError, match="페이지"):
        api.personal_gmail.news_ids(fetch)


def test_offline_gmail_missed_notification_retry_and_revoke(background_mail):
    from reroute import gmail_watch as watch

    g = background_mail
    assert g.client.post("/gmail/watch", headers=g.headers).is_success
    watch.drain()
    g.add("late", "2027년 1월 15일 RR901편 도착 시각 10:40에서 11:40으로 변경")
    g.now += 299
    watch.drain()
    assert "late" not in g.called
    g.now += 1
    g.fail = True
    watch.drain()
    assert g.client.get("/gmail/watch").json()["status"] == "retry"
    g.fail, g.expired = False, True
    g.now += 60
    watch.drain()
    assert g.called[-2:] == ["100", "late"]
    assert len(trip(g.client)["steps"]) == 1
    g.revoked = True
    g.now += 301
    watch.drain()
    assert g.client.get("/gmail/watch").json()["status"] == "reconnect"
    row, = g.rows.values()
    assert "refresh" not in watch._open(row)
    g.now += 7 * 86400
    watch.drain()
    assert watch._row(row["id"]) is None


def test_offline_gmail_stop_one_trip_keeps_other_watch(background_mail):
    from reroute import gmail_watch as watch

    g = background_mail
    other = g.create()
    for c in (g.client, other):
        assert c.post("/gmail/watch", headers=g.headers).is_success
    watch.drain()
    assert g.client.post("/trip/finish").is_success
    assert not g.stopped and other.get("/gmail/watch").json()["status"] == "active"
    g.now += 6 * 86400 + 10
    watch.drain()
    assert g.called.count("watch") == 3
    assert other.delete("/gmail/watch").is_success and g.stopped == 1

def test_offline_gmail_burst_is_drained_in_order(background_mail):
    from reroute import gmail_watch as watch

    g = background_mail
    assert g.client.post("/gmail/watch", headers=g.headers).is_success
    watch.drain()
    g.add("first", "2027년 1월 15일 RR901편 도착 시각 10:40에서 11:40으로 변경")
    for i in range(8):
        g.add(f"noise{i}", "일정 변경 메일")
    g.add("last", "2027년 1월 15일 RR901편 도착 시각 11:40에서 12:40으로 변경")
    g.signal()
    watch.drain()
    assert "first" in g.called and "last" not in g.called
    g.now += 10
    watch.drain()
    result = trip(g.client)
    assert result["gmail_monitor"]["notice"]["after"].endswith("12:40:00+09:00")
    assert len(result["steps"]) == 2
    assert g.called.index("first") < g.called.index("last")

def test_signed_push_wakes_background_worker_without_open_tab(background_mail, monkeypatch):
    import threading

    from reroute import gmail_watch as watch

    g = background_mail
    finished = threading.Event()
    sync = watch.check

    def checked(uid):
        sync(uid)
        finished.set()

    monkeypatch.setattr(watch, "check", checked)
    assert g.client.post("/gmail/watch", headers=g.headers).is_success
    trip_memory._active.clear()
    watch.start()
    try:
        assert finished.wait(4)
        finished.clear()
        g.add("changed", "2027년 1월 15일 RR901편 도착 시각 10:40에서 11:20으로 변경")
        assert g.signal().status_code == 204
        assert finished.wait(4)
        row, = g.rows.values()
        event, = watch._open(row)["events"]
        assert event["after"].endswith("11:20:00+09:00")
        assert not trip_memory._active
    finally:
        watch.stop()


def test_offline_gmail_storage_failure_is_not_a_success(background_mail):
    g = background_mail
    assert g.client.post("/gmail/watch", headers=g.headers).is_success
    g.down = True
    assert g.signal().status_code == 503
    assert g.client.get("/gmail/watch").json() == {"status": "unavailable"}
    assert trip(g.client)["gmail_monitor"]["watch"]["status"] == "unavailable"
    response = g.client.delete("/gmail/watch")
    assert response.status_code == 503 and "db-only" not in response.text
    assert g.rows and not g.stopped


def test_offline_gmail_push_during_sync_and_late_save(background_mail, monkeypatch):
    from reroute import gmail_watch as watch

    g = background_mail
    assert g.client.post("/gmail/watch", headers=g.headers).is_success
    original = watch._sync

    def sync(row, data):
        result = original(row, data)
        g.add("new", "2027년 1월 15일 RR901편 도착 시각 10:40에서 12:40으로 변경")
        assert g.signal().status_code == 204
        return result

    monkeypatch.setattr(watch, "_sync", sync)
    watch.drain()
    monkeypatch.setattr(watch, "_sync", original)
    watch.drain()
    assert g.called.count("new") == 1
    row, = g.rows.values()
    g.now += 301
    started = watch._rpc("claim", id=row["id"])
    assert g.client.delete("/gmail/watch").is_success
    assert g.client.post("/gmail/watch", headers=g.headers).is_success
    assert not watch._rpc("save", id=started["id"], revision=started["revision"], delay=300)
    assert not watch._open(watch._row(row["id"]))["events"]

def _priority_model(monkeypatch, evidence, choice=1, *, use_tools=True):
    from conftest import ScriptedModel, _call

    messages = []

    class InspectModel(ScriptedModel):
        def _generate(self, history, *args, **kwargs):
            messages.append(str(history))
            return super()._generate(history, *args, **kwargs)

    def model(mode, **kw):
        assert mode == "replay" and kw["cache"] is False and kw["max_retries"] == 0
        script = [_call("read_email"), _call("get_trip_state", i="2"), _call("check_options", i="3")]
        answer = _call("FlightPriority", {"choice": choice, "evidence": evidence}, i="4")
        return InspectModel(messages=iter([*(script if use_tools else []), answer]))

    monkeypatch.setenv("REROUTE_GMAIL_LIVE", "1")
    monkeypatch.setattr(api, "_gmail_mode", lambda _: "replay")
    monkeypatch.setattr(api, "_USED", {"day": None, "calls": 0})
    monkeypatch.setattr(api.agent, "make_model", model)
    return messages


def test_offline_gmail_deep_agent_picks_one_conflict(background_mail, db, monkeypatch):
    from reroute import gmail_watch as watch

    g = background_mail
    c = g.client
    assert c.post("/gmail/watch", headers=g.headers).is_success
    watch.drain()
    # 감지를 켠 뒤 추가한 일정도 최신 저장본에서 읽는다.
    archive = db[0][c.headers["X-Trip-Id"]]["itinerary"]
    archive["items"].extend([
        {"id": "CAR-1", "type": "rental", "name": "private rental", "pickup_at": "2027-01-15T11:40:00+09:00"},
        {"id": "USR-2", "type": "appointment", "name": "private lunch", "at": "2027-01-15T12:10:00+09:00"},
    ])
    trip_memory._active.clear()
    calls = _priority_model(monkeypatch, "10:40에서 12:40", 2)
    g.add("delayed", "2027년 1월 15일 RR901편 도착 시각 10:40에서 12:40으로 변경")
    g.signal()
    watch.drain()
    row, = g.rows.values()
    payload = watch._open(row)
    assert payload.get("plans"), payload["events"]
    plan, = payload["plans"].values()
    assert plan["choice"] == 2 and plan["status"] == "chosen", plan
    assert plan["tools"] == ["read_email", "get_trip_state", "check_options"]
    assert plan["calls"] == len(calls) == api._used_today() == 4
    assert not trip_memory._active
    assert all(text not in str(calls) for text in ("private", "RR901", "@example.test", "USR-2"))
    assert "11:40" in calls[-1] and "12:10" in calls[-1]
    after = trip(c)
    assert "12:10 약속" in after["gmail_monitor"]["notice"]["priority"]
    step, = after["steps"]
    assert step["gmail_priority"]["origin"] == "watch" and step["llm_calls"] == 0
    assert not step["proposal_status"]
    trip_memory._active.clear()
    archive["items"][-1]["at"] = "2027-01-15T14:00:00+09:00"
    assert "이전 판단을 보류" in trip(c)["gmail_monitor"]["notice"]["priority"]
    assert len(calls) == 4


def test_gmail_checking_until_first_poll_after_restart(background_mail):
    c = background_mail.client
    gmail(c, "fake-A")
    trip_memory._active.clear()
    first = trip(c)["gmail_monitor"]
    assert first["checking"] and "notice" not in first
    checked = trip(c)["gmail_monitor"]
    assert not checked.get("checking") and not checked.get("error") and "notice" not in checked


def test_gmail_return_notice_keeps_outbound_warnings(background_mail, db, monkeypatch):
    from reroute import gmail_watch as watch

    monkeypatch.setenv("REROUTE_GMAIL_LIVE", "0")
    g = background_mail
    c = g.client
    archive = db[0][c.headers["X-Trip-Id"]]["itinerary"]
    archive["items"].extend([
        {"id": "USR-1", "type": "appointment", "name": "약속", "at": "2027-01-15T19:00:00+09:00"},
        {"id": "BOOK-return", "type": "flight", "flight": "RR902", "name": "귀국편",
         "depart": "2027-01-17T09:30:00+09:00", "arrive": "2027-01-17T10:40:00+09:00"},
        {"id": "USR-2", "type": "ticket", "name": "공연", "at": "2027-01-17T12:10:00+09:00"},
    ])
    trip_memory._active.clear()
    assert c.post("/gmail/watch", headers=g.headers).is_success

    def change(mid, day, flight, before, after):
        g.add(mid, f"2027년 1월 {day}일 {flight}편 도착 시각 {before}에서 {after}으로 변경")
        assert g.signal().status_code == 204
        watch.drain()
        return trip(c)["gmail_monitor"]

    assert change("out", 15, "RR901", "10:40", "20:40")["notice"]["warnings"] == {"USR-1": "약속 시각 초과"}
    monitor = change("back", 17, "RR902", "10:40", "12:40")
    assert monitor["notice"]["flight"] == "RR902"
    assert monitor["notice"]["warnings"] == {"USR-1": "약속 시각 초과", "USR-2": "입장 시각 초과"}
    assert {n["flight"]: list(n["warnings"]) for n in monitor["notices"]} == {"RR901": ["USR-1"], "RR902": ["USR-2"]}
    session = next(iter(trip_memory._active.values()))
    answer = chat.status_text(session["state"], "USR-1", api._chat_news(session))
    assert "RR901" in answer and "약속 시각 초과" in answer and "RR902" not in answer
    trip_memory._active.clear()
    assert trip(c)["gmail_monitor"]["notice"]["warnings"] == monitor["notice"]["warnings"]
    fixed = change("fixed", 15, "RR901", "20:40", "10:40")
    assert fixed["notice"]["warnings"] == {"USR-2": "입장 시각 초과"}


@pytest.mark.parametrize("round_trip", [False, True])
def test_chat_reports_unchecked_lunch_on_its_own_flight(background_mail, db, monkeypatch, round_trip):
    from reroute import gmail_watch as watch

    monkeypatch.setenv("REROUTE_GMAIL_LIVE", "0")
    g = background_mail
    c = g.client
    items = db[0][c.headers["X-Trip-Id"]]["itinerary"]["items"]
    time = "13:10" if round_trip else "12:56"
    items.append({"id": "lunch", "type": "appointment", "name": "점심", "at": f"2027-01-15T{time}:00+09:00"})
    if round_trip:
        items.extend([
            {"id": "back", "type": "flight", "flight": "RR902", "name": "귀국편",
             "depart": "2027-01-17T09:30:00+09:00", "arrive": "2027-01-17T10:40:00+09:00"},
            {"id": "show", "type": "ticket", "name": "공연", "at": "2027-01-17T12:10:00+09:00"},
        ])
    else:
        items.append({"id": "car", "type": "rental", "name": "렌터카", "pickup_at": "2027-01-15T11:40:00+09:00"})
    trip_memory._active.clear()
    assert c.post("/gmail/watch", headers=g.headers).is_success
    for day, flight in ([(15, "RR901"), (17, "RR902")] if round_trip else [(15, "RR901")]):
        g.add(flight, f"2027년 1월 {day}일 {flight}편 도착 시각 10:40에서 12:40으로 변경")
        assert g.signal().status_code == 204
        watch.drain()
        trip(c)
    session = next(iter(trip_memory._active.values()))
    news = api._chat_news(session)
    answer = chat.status_text(session["state"], "lunch", news)
    assert "RR901" in answer and "RR902" not in answer
    assert "아직 확인하지 못했어요" in answer and "점심: 예약대로" not in answer
    if round_trip:
        show = chat.status_text(session["state"], "show", news)
        assert "RR902" in show and "입장 시각 초과" in show and "제시간에 도착할 수 있을지" not in show
    else:
        assert "픽업 시각 초과" in answer


def test_personal_gmail_same_day_return_keeps_missed_lunch(background_mail, db, monkeypatch):
    from reroute import gmail_watch as watch

    monkeypatch.setenv("REROUTE_GMAIL_LIVE", "0")
    g = background_mail
    c = g.client
    items = db[0][c.headers["X-Trip-Id"]]["itinerary"]["items"]
    items.extend([
        {"id": "lunch", "type": "appointment", "name": "점심", "at": "2027-01-15T11:40:00+09:00"},
        {"id": "back", "type": "flight", "flight": "RR902", "name": "귀국편",
         "depart": "2027-01-15T20:00:00+09:00", "arrive": "2027-01-15T21:10:00+09:00"},
        {"id": "late", "type": "appointment", "name": "귀가", "at": "2027-01-15T21:30:00+09:00"},
    ])
    trip_memory._active.clear()
    assert c.post("/gmail/watch", headers=g.headers).is_success
    g.add("RR901", "2027년 1월 15일 RR901편 도착 시각 10:40에서 12:40으로 변경")
    assert g.signal().status_code == 204
    watch.drain()
    trip(c)
    session = next(iter(trip_memory._active.values()))
    assert not session["state"].legs
    news = api._chat_news(session)
    answer = chat.status_text(session["state"], "lunch", news)
    assert "RR901" in answer and "약속 시각 초과" in answer and "점심: 예약대로" not in answer
    assert not api.gmail_priority.related(session["state"], news, "late")


def test_gmail_push_delay_crosses_midnight(background_mail, db, monkeypatch):
    from reroute import gmail_watch as watch

    monkeypatch.setenv("REROUTE_GMAIL_LIVE", "0")
    g = background_mail
    c = g.client
    archive = db[0][c.headers["X-Trip-Id"]]["itinerary"]
    archive["items"].append({"id": "USR-1", "type": "appointment", "name": "약속", "at": "2027-01-16T00:10:00+09:00"})
    trip_memory._active.clear()
    assert c.post("/gmail/watch", headers=g.headers).is_success
    for mid, before, after in [("first", "10:40", "20:40"), ("later", "20:40", "00:30")]:
        g.add(mid, f"2027년 1월 15일 RR901편 도착 시각 {before}에서 {after}으로 변경")
        assert g.signal().status_code == 204
        watch.drain()
        notice = trip(c)["gmail_monitor"]["notice"]
    assert notice["after"] == "2027-01-16T00:30:00+09:00"
    assert notice["warnings"] == {"USR-1": "약속 시각 초과"}
    assert "01/16 00:10 약속" in notice["priority"]


def test_gmail_rechecks_confirmed_pickup_after_another_delay(background_mail, db, monkeypatch):
    from reroute import gmail_watch as watch

    monkeypatch.setenv("REROUTE_GMAIL_LIVE", "0")
    g = background_mail
    c = g.client
    archive = db[0][c.headers["X-Trip-Id"]]["itinerary"]
    archive["items"].append({"id": "CAR-1", "type": "rental", "name": "렌터카",
                             "status": "rescheduled", "vendor_status": "confirmed",
                             "pickup_at": "2027-01-15T22:30:00+09:00"})
    trip_memory._active.clear()
    assert c.post("/gmail/watch", headers=g.headers).is_success

    def change(mid, before, after):
        g.add(mid, f"2027년 1월 15일 RR901편 도착 시각 {before}에서 {after}으로 변경")
        assert g.signal().status_code == 204
        watch.drain()
        return trip(c)["gmail_monitor"]["notice"]

    assert not change("first", "10:40", "20:40")["warnings"]
    late = change("later", "20:40", "23:30")
    assert late["warnings"] == {"CAR-1": "픽업 시각 초과"}
    assert "22:30 렌터카" in late["priority"]
    trip_memory._active.clear()
    assert trip(c)["gmail_monitor"]["notice"]["warnings"] == late["warnings"]
    assert change("equal", "23:30", "22:30")["warnings"] == {"CAR-1": "도착과 동시 · 이동 확인"}
    assert not change("fixed", "22:30", "20:40")["warnings"]


def test_offline_gmail_correction_keeps_only_remaining_conflicts(background_mail, db, monkeypatch):
    from reroute import gmail_watch as watch

    monkeypatch.setenv("REROUTE_GMAIL_LIVE", "0")
    g = background_mail
    c = g.client
    archive = db[0][c.headers["X-Trip-Id"]]["itinerary"]
    archive["items"].extend([
        {"id": "CAR-1", "type": "rental", "name": "렌터카", "pickup_at": "2027-01-15T11:40:00+09:00"},
        {"id": "USR-1", "type": "appointment", "name": "저녁 약속", "at": "2027-01-15T19:00:00+09:00"},
        {"id": "HTL-1", "type": "hotel", "name": "숙소", "checkin_until": "2027-01-15T22:00:00+09:00"},
    ])
    trip_memory._active.clear()
    assert c.post("/gmail/watch", headers=g.headers).is_success

    def change(before, after, mid):
        g.add(mid, f"2027년 1월 15일 RR901편 도착 시각 {before}에서 {after}으로 변경")
        assert g.signal().status_code == 204
        watch.drain()
        result = trip(c)
        notice = result["gmail_monitor"]["notice"]
        assert notice["after"].endswith(f"{after}:00+09:00")
        assert notice["before"].endswith("10:40:00+09:00")  # 홈의 늦어짐·앞당겨짐은 직전 공지가 아니라 예약 시각 기준
        return notice.get("priority", "")

    assert "19:00 약속" in change("10:40", "20:40", "first")
    assert "22:00 숙소" in change("20:40", "22:30", "later")
    priority = change("22:30", "20:40", "corrected")
    assert "11:40 렌터카" in priority and "19:00 약속" in priority
    assert "22:00 숙소" not in priority
    warnings = {"CAR-1": "픽업 시각 초과", "USR-1": "약속 시각 초과", "HTL-1": "마감까지 80분 · 이동 확인"}
    assert trip(c)["gmail_monitor"]["notice"]["warnings"] == warnings
    trip_memory._active.clear()
    restored = trip(c)
    notice = restored["gmail_monitor"]["notice"]
    assert notice["priority"] == priority and notice["warnings"] == warnings
    assert next(i for i in restored["items"] if i["id"] == "CAR-1")["pickup_at"].endswith("11:40:00+09:00")
    session = next(iter(trip_memory._active.values()))
    answer = chat.status_text(session["state"], "USR-1", notice)
    assert "약속 시각 초과" in answer and "마감까지 80분" in answer
    change("20:40", "19:00", "equal")
    assert trip(c)["gmail_monitor"]["notice"]["warnings"]["USR-1"] == "도착과 동시 · 이동 확인"
    assert not change("19:00", "10:40", "on-time")
    assert not trip(c)["gmail_monitor"]["notice"]["warnings"]


def _add_gmail_appointment(c, db):
    # 확인 안내만으로 끝나는 경우와 실제로 조정할 일정이 있는 경우를 구분한다.
    archive = db[0][c.headers["X-Trip-Id"]]["itinerary"]
    archive["items"].append({"id": "USR-1", "type": "appointment", "name": "점심",
                             "at": "2027-01-15T12:10:00+09:00"})
    trip_memory._active.clear()


def test_offline_gmail_cancel_without_schedule_skips_model(background_mail, monkeypatch):
    from reroute import gmail_watch as watch

    g = background_mail
    assert g.client.post("/gmail/watch", headers=g.headers).is_success
    calls = _priority_model(monkeypatch, "결항")
    g.add("cancelled", "2027년 1월 15일 RR901편 결항되었습니다")
    g.signal()
    watch.drain()
    view = trip(g.client)
    assert "대체편" in view["gmail_monitor"]["notice"]["priority"]
    assert view["steps"][0]["gmail_priority"]["status"] == "verify"
    assert not calls and api._used_today() == 0


@pytest.mark.parametrize(("proof", "choice", "tools", "status"), [
    ("결항", 1, True, "chosen"), ("지연", 1, True, "unverified"),
    ("결항", 7, True, "unverified"), ("결항", 1, False, "unverified"), ("결항", 0, True, "hold"),
])
def test_offline_gmail_cancel_priority(background_mail, db, monkeypatch, proof, choice, tools, status):
    from reroute import gmail_watch as watch

    g = background_mail
    assert g.client.post("/gmail/watch", headers=g.headers).is_success
    _add_gmail_appointment(g.client, db)
    calls = _priority_model(monkeypatch, proof, choice, use_tools=tools)
    g.add("cancelled", "2027년 1월 15일 RR901편 결항되었습니다")
    g.signal()
    watch.drain()
    view = trip(g.client)
    step, = view["steps"]
    assert step["decision"] == "hold" and not step["proposal_status"]
    assert step["gmail_priority"]["status"] == status
    priority = view["gmail_monitor"]["notice"]["priority"]
    assert view["gmail_monitor"]["notice"]["warnings"] == {"USR-1": "결항 · 예약 확인"}
    # 지나는 일정은 늘 코드가 알리고, '먼저 할 일'은 검증된 모델 선택일 때만 말한다
    assert "12:10 약속" in priority and ("이에요" in priority) == (status == "chosen")
    assert len(calls) == (4 if tools else 1)
    g.add("repeat", "2027년 1월 15일 RR901편 결항되었습니다")
    g.signal()
    watch.drain()
    assert len(calls) == (4 if tools else 1)

@pytest.mark.parametrize("mode", ["enabled", "budget", "cached", "disabled", "timeout"])
def test_personal_gmail_priority_in_open_tab(background_mail, db, monkeypatch, mode):
    _add_gmail_appointment(background_mail.client, db)
    trip(background_mail.client)  # 저장된 여행을 연 뒤 탭에서 새 메일을 조회한다.
    c = background_mail.client
    gmail(c, "fake-A")
    db[1]["delay"] = "2027년 1월 15일 RR901편 도착 시각 10:40에서 12:40으로 변경"
    calls = _priority_model(monkeypatch, "10:40에서 12:40")
    if mode == "budget":
        monkeypatch.setattr(api, "DAILY_LLM_CALLS", 1)
    if mode == "cached":
        monkeypatch.setattr(api, "_gmail_mode", lambda _: "cached")
    if mode == "disabled":
        monkeypatch.delenv("REROUTE_GMAIL_LIVE")
    if mode == "timeout":
        def timeout(*args, **kwargs):
            raise TimeoutError("private error")

        monkeypatch.setattr(api.agent, "make_model", timeout)
    result = trip(c)
    step, = result["steps"]
    notice = result["gmail_monitor"]["notice"]
    assert "12:40" in notice["after"] and not step["proposal_status"]
    assert "12:10 약속" in notice["priority"]  # 모델이 없거나 실패해도 이미 지나는 일정은 알린다
    if mode == "enabled":
        assert step["gmail_priority"]["origin"] == "tab" and "이에요" in notice["priority"]
    else:
        assert "이에요" not in notice["priority"] and "정하지 못했어요" not in notice["priority"]
    assert "private" not in str(result)
    trip(c)
    assert len(calls) == api._used_today() == (4 if mode == "enabled" else 0)


def test_gmail_corrected_wording_replaces_the_earlier_delay(background_mail):
    """'변경' 대신 '정정'이라고 쓴 항공사 메일도 최신 도착 시각으로 읽는다."""
    from reroute import gmail_watch as watch

    g = background_mail
    assert g.client.post("/gmail/watch", headers=g.headers).is_success
    watch.drain()
    for name, text in (("late", "10:40에서 22:30으로 변경되었습니다"), ("fixed", "22:30에서 20:40으로 정정되었습니다")):
        g.add(name, f"2027년 1월 15일 RR901편 도착 시각이 {text}")
        g.signal()
        watch.drain()
    assert trip(g.client)["gmail_monitor"]["notice"]["after"].endswith("20:40:00+09:00")
    assert "정정" in api.personal_gmail._NEWS  # 이 말만 있는 메일도 찾아온다


def _changes(g, *rows):
    for name, before, after in rows:
        g.add(name, f"2027년 1월 15일 RR901편 도착 시각 {before}에서 {after}으로 변경")


REVERSED = [("c", "20:40", "22:30"), ("d", "22:30", "20:40"), ("b", "13:10", "20:40"), ("a", "10:40", "13:10")]


@pytest.mark.parametrize("together", [True, False])
@pytest.mark.parametrize("restart", [True, False])
def test_reversed_gmail_notices_settle_on_the_linked_time(background_mail, together, restart):
    """#351 앞 공지가 나중에 와도 마지막으로 처리한 13:10이 아니라 이어진 20:40이 남는다."""
    from reroute import gmail_watch as watch

    g = background_mail
    c = g.client
    assert c.post("/gmail/watch", headers=g.headers).is_success
    watch.drain()
    for row in [REVERSED] if together else [[r] for r in REVERSED]:
        _changes(g, *row)
        g.signal()
        watch.drain()
        if restart:
            trip_memory._active.clear()
        result = trip(c)
        if row[-1][0] != "a":  # 직전 시각을 모르는 동안에는 정시로 안심시키지 않는다
            assert result["gmail_monitor"]["notice"] == {"flight": "RR901", "unclear": True}
    notice = result["gmail_monitor"]["notice"]
    assert notice["after"].endswith("20:40:00+09:00") and "unclear" not in notice
    assert trip(c)["gmail_monitor"]["notice"] == notice


def test_withdrawn_offer_keeps_its_mail_in_the_chain_after_restart(background_mail, db, monkeypatch):
    """철회된 제안의 공지를 건너뛰면 뒤 공지가 이어지지 않아, 재시작 뒤 지금 추천까지 사라졌다."""
    from reroute import gmail_watch as watch
    from reroute.pipeline import routes

    ride = {"minutes": 50, "fare": 39200, "basis": "출발 시각 예측", "provider": "카카오내비"}
    monkeypatch.setattr(routes, "leg_for_mode", lambda *a, **k: ride if a[4] == "taxi" else None)
    g = background_mail
    c = g.client
    db[0][c.headers["X-Trip-Id"]]["itinerary"]["items"] += [
        {"id": "USR-1", "type": "appointment", "name": "저녁", "at": "2027-01-15T19:00:00+09:00"},
        {"id": "H-1", "type": "hotel", "name": "숙소", "location": "서귀포시", "checkin_until": "2027-01-15T22:00:00+09:00",
         "place_coords": {"latitude": 33.24, "longitude": 126.41}}]
    trip_memory._active.clear()
    assert c.post("/gmail/watch", headers=g.headers).is_success
    watch.drain()
    _changes(g, ("a", "10:40", "13:10"), ("b", "13:10", "20:40"), ("c", "20:40", "22:30"), ("d", "22:30", "20:40"))
    g.signal()
    watch.drain()

    def now():
        result = trip(c)
        notice = result["gmail_monitor"]["notice"]
        return [p["status"] for p in result["proposals"]], notice.get("after", "")[11:16], result["proposals"][-1]["source_event_id"]

    before = now()
    assert before[:2] == (["withdrawn", "pending_approval"], "20:40")
    assert c.post("/chat", json={"text": "비행기 어떻게 됐어?"}).is_success  # 철회된 제안이 여행과 함께 저장된다
    trip_memory._active.clear()
    assert now() == before
    # 약속을 바꾸면 같은 소식의 추천을 다시 만들고 앞 추천은 철회로 남는다. 최신 공지까지 끝난 일로 보면 22:30으로 돌아간다.
    card = c.post("/chat", json={"text": "저녁 약속 30분 미뤄줘"}).json()["card"]
    assert c.post("/chat/confirm", json={"card_id": card["card_id"], "ok": True}).is_success
    edited = now()
    assert edited == (["withdrawn", "withdrawn", "pending_approval"], "20:40", before[2])
    for _ in range(2):
        trip_memory._active.clear()
        assert now() == edited
        assert now() == edited  # 다음 조회에서 같은 추천을 또 만들지 않는다
    # 거절한 뒤에는 앞의 철회 기록 때문에 추천을 되살리지 않는다
    assert c.post("/reject", json={"proposal_id": trip(c)["proposals"][-1]["proposal_id"]}).is_success
    trip_memory._active.clear()
    assert "pending_approval" not in now()[0]


def test_old_duplicate_does_not_clear_an_ambiguous_delay(background_mail):
    from reroute import gmail_watch as watch

    g = background_mail
    c = g.client
    assert c.post("/gmail/watch", headers=g.headers).is_success
    first, again = ("a", "10:40", "20:40"), ("b", "20:40", "22:30")
    for row, unclear in [(first, False), (again, False), (("c", "22:30", "20:40"), False),
                         (("b2", *again[1:]), True), (("a2", *first[1:]), True), (("d", "22:30", "21:30"), False)]:
        _changes(g, row)
        g.signal()
        watch.drain()
        notice = trip(c)["gmail_monitor"]["notice"]
        assert notice.get("unclear", False) == unclear, row
        session = next(s for s in trip_memory._active.values() if s["instance_id"] == c.headers["X-Trip-Id"])
        assert bool(session["gmail_chains"].unclear) == unclear, row  # 승인 차단도 같이 유지한다
    assert notice["after"].endswith("21:30:00+09:00")


def test_reversed_gmail_notices_from_tab_reading(background_mail, monkeypatch):
    """백그라운드 감지 없이 탭이 읽어도 같은 결과다."""
    g = background_mail
    c = g.client
    _changes(g, *REVERSED)
    mails = []
    for mid in g.ids:
        mail = api.personal_gmail.gmail.parse_mail(base64.urlsafe_b64decode(g.mails[mid]["raw"]),
                                                   {"air@example.test": {"label": "항공사"}})
        mails.append(mail.model_copy(update={
            "record_id": mid, "received_at": datetime.fromtimestamp(int(g.mails[mid]["internalDate"]) / 1000, api.UTC)}))
    monkeypatch.setattr(api.personal_gmail, "inbox", lambda *a, **k: mails)
    monkeypatch.setattr(api.trip_memory, "reserve_gmail_poll", lambda *a, **k: api.personal_gmail.NewsPoll(frozenset()))
    assert trip(c)["gmail_monitor"]["notice"]["after"].endswith("20:40:00+09:00")
    before = len(trip(c)["steps"])
    assert len(trip(c)["steps"]) == before  # 다시 읽어도 같은 공지를 또 알리지 않는다


def test_reversed_gmail_notices_plan_uses_the_linked_time(background_mail, db, monkeypatch):
    from reroute import gmail_watch as watch

    g = background_mail
    c = g.client
    archive = db[0][c.headers["X-Trip-Id"]]["itinerary"]
    archive["items"].append({"id": "USR-1", "type": "appointment", "name": "저녁", "at": "2027-01-15T19:00:00+09:00"})
    archive["items"].append({"id": "CAR-1", "type": "rental", "name": "렌터카", "pickup_at": "2027-01-15T11:40:00+09:00"})
    trip_memory._active.clear()
    assert c.post("/gmail/watch", headers=g.headers).is_success
    watch.drain()
    calls = _priority_model(monkeypatch, "13:10에서 20:40")
    for row in [("b", "13:10", "20:40"), ("a", "10:40", "13:10")]:
        _changes(g, row)
        g.signal()
        watch.drain()
        if row[0] == "b":
            assert not calls  # 이어지기 전에는 모델에 묻지 않는다
    row, = g.rows.values()
    assert list(watch._open(row)["plans"]) == [api.personal_gmail.record_id(watch._open(row)["owner"], "b")]
    assert "19:00 약속" in trip(c)["gmail_monitor"]["notice"]["priority"]


def test_approval_waits_while_flight_notices_conflict(db):
    c = start()
    pid = trip(c)["proposals"][0]["proposal_id"]
    session = next(iter(trip_memory._active.values()))
    chains = session["gmail_chains"] = api.notice_chain.Chains()
    chains.unclear.add(next(i.id for i in session["state"].items if i.type == "flight"))
    for wanted in (pid, "first_proposal"):
        blocked = c.post("/approve", json={"proposal_id": wanted})
        assert blocked.status_code == 409 and "도착 시각" in blocked.text
    assert trip(c)["proposals"][0]["status"] == "pending_approval"
    next(iter(trip_memory._active.values()))["gmail_chains"].unclear.clear()
    approved = c.post("/approve", json={"proposal_id": pid})
    assert approved.is_success, approved.text


def test_gmail_notice_gap_asks_and_departure_change_does_not_block(background_mail):
    from reroute import gmail_watch as watch

    g = background_mail
    c = g.client
    assert c.post("/gmail/watch", headers=g.headers).is_success
    g.add("departure", "2027년 1월 15일 RR901편 출발 시각 09:30에서 11:30으로 변경")
    _changes(g, ("a", "10:40", "13:10"))
    g.add("otherday", "2027년 1월 18일 RR901편 도착 시각 15:00에서 18:00으로 변경")
    g.signal()
    watch.drain()
    assert trip(c)["gmail_monitor"]["notice"]["after"].endswith("13:10:00+09:00")
    _changes(g, ("gap", "15:00", "18:00"))
    g.signal()
    watch.drain()
    assert trip(c)["gmail_monitor"]["notice"]["unclear"]
    g.add("cancelled", "2027년 1월 15일 RR901편 결항되었습니다")
    g.signal()
    watch.drain()
    assert trip(c)["gmail_monitor"]["notice"]["cancelled"]


def _round_trip_delay():
    from reroute.tools.loader import load_scenario_inputs
    from reroute.types import Item

    state, events = load_scenario_inputs("S1")
    state.items.append(Item(id="BOOK-return", type="flight", flight="KE1208",
                            depart="2027-05-27T14:00:00+09:00", arrive="2027-05-27T15:00:00+09:00"))
    event = events[0].model_copy(update={"after": events[0].before.replace(hour=23, minute=30),
                                         "body": "제주 도착 18:00에서 23:30으로 변경"})
    return state, event


@pytest.mark.parametrize("linked", [True, False])
def test_gmail_priority_round_trip_keeps_later_stops(linked):
    state, event = _round_trip_delay()
    if not linked:
        # 개인 Gmail 예약은 예제 구간 없이 별도 ID로 만들어진다.
        state.legs = []
        state.items = [i for i in state.items if i.type != "rental"]
        for item in state.items:
            item.id = "BOOK-" + item.id
    context = api.gmail_priority.inputs(event, state, {"pass": True})
    missed = [context["schedule"][i - 1]["kind"] for i in context["options"]]
    assert missed == (["rental"] if linked else []) + ["appointment", "hotel"]


def test_confirmed_pickup_uses_current_shuttle_and_ignores_old_risks():
    state, event = _round_trip_delay()
    flight = api.resolve_flight(state, event)
    car = next(i for i in state.items if i.type == "rental")
    car.status, car.vendor_status, car.open_24h = "rescheduled", "confirmed", True
    car.pickup_at = "2027-05-24T22:30:00+09:00"
    news = {"after": "2027-05-24T20:40:00+09:00", "at_risk": [car.id]}
    assert car.id not in api.gmail_priority.warnings(state, flight, news)
    # 도착 자체는 픽업 전이어도 셔틀을 타고 가면 확정 시각을 넘긴다.
    news = {"after": "2027-05-24T22:29:00+09:00", "at_risk": []}
    assert api.gmail_priority.warnings(state, flight, news)[car.id] == "조정 필요"
    car.status = "cancelled"
    assert car.id not in api.gmail_priority.warnings(state, flight, news)


@pytest.mark.parametrize("own_notice", [False, True, "delayed", "cancelled", "unclear"])
def test_connection_warning_does_not_claim_on_schedule(own_notice):
    state, event = _round_trip_delay()
    state.legs = []
    flight = api.resolve_flight(state, event)
    other = state.items[-1]
    other.depart = "2027-05-24T23:05:00+09:00"
    other.arrive = "2027-05-25T00:15:00+09:00"
    news = {"flight_id": flight.id, "flight": flight.flight, "before": flight.arrive,
            "after": event.after.isoformat(), "at_risk": [], "unknown": True}
    news["warnings"] = api.gmail_priority.warnings(state, flight, news)
    if own_notice:
        own = {"flight_id": other.id, "flight": other.flight, "before": other.arrive,
               "after": other.arrive, "at_risk": []}
        if own_notice == "delayed":
            own["after"] = "2027-05-25T03:15:00+09:00"
        elif own_notice in ("cancelled", "unclear"):
            own[own_notice] = True
            own.pop("after")
        news = {**own, "flights": [own, news]}
    answer = api.chat.status_text(state, other.id, news)
    if own_notice in ("cancelled", "unclear"):
        assert "KE1208" in answer and ("결항" if own_notice == "cancelled" else "확인 중") in answer
        return
    if own_notice == "delayed":
        assert "KE1208" in answer and "03:15" in answer and "KE1207" in answer and "23:30" in answer
    assert "연결편 출발 시각 초과" in answer and "항공사" in answer and "예약대로" not in answer


def test_gmail_priority_midnight_and_ticket():
    from datetime import timedelta

    from reroute.types import Item

    state, event = _round_trip_delay()
    flight = api.resolve_flight(state, event)
    event = event.model_copy(update={"after": event.after + timedelta(hours=1), "body": "도착 18:00에서 00:30으로 변경"})
    state.items.extend([
        Item(id="ticket", type="ticket", at="2027-05-24T23:50:00+09:00"),
        Item(id="next", type="appointment", at="2027-05-25T00:10:00+09:00"),
        Item(id="near", type="appointment", at="2027-05-25T00:35:00+09:00"),
        Item(id="later", type="appointment", at="2027-05-25T17:10:00+09:00"),
    ])
    news = {"after": event.after.isoformat(), "unknown": True, "at_risk": []}
    warnings = api.gmail_priority.warnings(state, flight, news)
    assert warnings["next"] == "약속 시각 초과"
    assert warnings["ticket"] == "입장 시각 초과"
    assert warnings["near"] == "약속까지 5분 · 이동 확인"
    assert "later" not in warnings
    context = api.gmail_priority.inputs(event, state, {"pass": True})
    advice = api.gmail_priority.advice(context, None)
    assert "05/25 00:10 약속" in advice and "23:50 입장권" in advice
    assert "17:10" not in str(context["schedule"])


@pytest.mark.parametrize("linked", [True, False])
def test_short_unknown_transfer_and_pickup(linked):
    state, event = _round_trip_delay()
    flight = api.resolve_flight(state, event)
    car = next(i for i in state.items if i.id == "CAR-1")
    car.pickup_at = "2027-05-24T23:35:00+09:00"
    other = state.items[-1]
    other.depart = "2027-05-24T23:40:00+09:00"
    other.arrive = "2027-05-25T00:45:00+09:00"
    if linked:
        state.legs.append({"from": flight.id, "to": other.id})
    else:
        state.legs = []
    news = {"after": event.after.isoformat(), "unknown": True, "at_risk": []}
    warnings = api.gmail_priority.warnings(state, flight, news)
    assert warnings[car.id] == "픽업까지 5분 · 이동 확인"
    assert warnings[other.id] == "연결편 출발까지 10분 · 이동 확인"


@pytest.mark.parametrize("linked", [True, False])
def test_gmail_priority_same_day_stops_at_next_flight(linked):
    from reroute.types import Item

    state, event = _round_trip_delay()
    other = state.items[-1]
    other.depart = "2027-05-24T23:05:00+09:00"
    other.arrive = "2027-05-25T00:15:00+09:00"
    state.items.append(Item(id="other", type="appointment", at="2027-05-24T23:25:00+09:00"))
    if linked:
        state.legs.extend([{"from": "HTL-1", "to": other.id}, {"from": other.id, "to": "other"},
                           {"from": "APT-1", "to": "CAR-1"}])
    else:
        state.legs = []
    context = api.gmail_priority.inputs(event, state, {"pass": True})
    assert [row["time"] for row in context["schedule"]] == ["19:00", "20:45", "23:00", "23:05"]


@pytest.mark.parametrize("base_calls", [0, 2])
def test_gmail_priority_paid_tab_counts_each_call_once(monkeypatch, base_calls):
    from reroute.types import Decision

    state, event = _round_trip_delay()
    calls = _priority_model(monkeypatch, "18:00에서 23:30")
    s = {"state": state, "mode": "replay", "gmail": True, "steps": []}
    monkeypatch.setattr(api, "_decide", lambda *_: Decision(decision="hold", reason="확인", llm_calls=base_calls))
    d = api._process(s, event, personal=True)
    assert len(calls) == 4
    assert d.llm_calls == s["steps"][0]["llm_calls"] == base_calls + 4
    assert api._used_today() == base_calls + 4


def test_gmail_priority_respects_remaining_budget_after_decision(monkeypatch):
    from reroute.types import Decision

    state, event = _round_trip_delay()
    calls = _priority_model(monkeypatch, "18:00에서 23:30")
    s = {"state": state, "mode": "replay", "gmail": True, "steps": []}
    monkeypatch.setattr(api, "DAILY_LLM_CALLS", 3)
    monkeypatch.setattr(api, "_decide", lambda *_: Decision(decision="hold", reason="확인", llm_calls=2))
    d = api._process(s, event, personal=True)
    assert not calls and d.llm_calls == api._used_today() == 2
    assert s["steps"][0]["gmail_priority"]["status"] == "budget"


@pytest.mark.parametrize("saved", [True, False])
def test_gmail_priority_does_not_compete_with_proposal(monkeypatch, saved):
    from reroute.types import Decision, Proposal

    state, event = _round_trip_delay()
    calls = _priority_model(monkeypatch, "18:00에서 23:30")
    s = {"state": state, "mode": "replay", "gmail": True, "steps": []}
    context = api.gmail_priority.inputs(event, state, {"pass": True})
    plan = {"context": api.gmail_priority.fingerprint(context), "choice": 1, "status": "chosen",
            "calls": 4, "tools": []} if saved else None
    proposal = Proposal(proposal_id="PRP-test", alternative_id="ALT-TAXI", source_event_id=event.event_id)
    monkeypatch.setattr(api, "_decide", lambda *_: Decision(
        decision="intervene", reason="약속까지 택시 이동", proposal=proposal, llm_calls=2))
    d = api._process(s, event, personal=True, saved_plan=plan)
    assert d.reason == "약속까지 택시 이동"
    assert not calls and api._used_today() == d.llm_calls == 2
    assert event.source_record_id not in s.get("gmail_priorities", {})
    assert "gmail_priority" not in s["steps"][0]


@pytest.mark.parametrize("bag", [False, True, None])
def test_gmail_priority_verify_without_model(monkeypatch, bag):
    state, event = _round_trip_delay()
    state.items = [state.items[0]]
    state.traveler["checked_bag"] = bag
    calls = _priority_model(monkeypatch, "18:00에서 23:30")
    context = api.gmail_priority.inputs(event, state, {"pass": True})
    plan = api._gmail_priority(context)
    assert not calls and plan["calls"] == api._used_today() == 0
    advice = api.gmail_priority.advice(context, plan)
    assert "공항" in advice and ("짐을 찾고" in advice) == (bag is True)


def test_gmail_priority_lists_missed_schedule_without_model():
    """모델이 없거나 실패해도 새 도착 시각으로 이미 지나는 일정을 시각 순으로 모두 알린다(20:40 도착 사례)."""
    from reroute.agent import gmail_priority as gp

    context = {"notice": {"type": "flight_arrival_changed", "evidence": "13:10에서 20:40"},
               "schedule": [{"kind": "appointment", "time": "19:00", "essential": False, "missed": True},
                            {"kind": "rental", "time": "11:40", "essential": False, "missed": True},
                            {"kind": "hotel", "time": "22:00", "essential": False, "missed": False}],
               "options": [1, 2], "checked_bag": None, "buffer_min": None}
    for plan in (None, {"context": gp.fingerprint(context), "choice": 0, "status": "failed"}):
        text = gp.advice(context, plan)
        assert text.index("11:40 렌터카") < text.index("19:00 약속") and "22:00" not in text
        assert "렌터카 업체에" in text and "동행자에게" in text and "이에요" not in text
    chosen = gp.advice(context, {"context": gp.fingerprint(context), "choice": 1, "status": "chosen"})
    assert chosen.startswith("도착 전에 이미 시작되거나 마감되는 일정은 19:00 약속이에요.") and "함께 확인할 일정: 11:40 렌터카" in chosen


def _planning_trip():
    c = start()
    uid = c.post("/trips", json={"title": "기획 중"}).json()["instance_id"]
    c.headers["X-Trip-Id"] = uid
    session = next(s for s in trip_memory._active.values() if s["instance_id"] == uid)
    watch = session["slack_watch"] = api.slack_watch.Watch()
    watch.channel = api.slack_source.Channel("C_PRIVATE", "비공개")
    watch.generation = uuid4().hex
    _bind_writer(session)
    return c, uid, session


def _bind_writer(session):
    store = trip_memory.Store("https://example.supabase.co", "sb_publishable_test", "Bearer A")
    watch = session["slack_watch"]
    watch.archive, watch.write_plans = store.open_plans(store.load(UUID(session["instance_id"])))
    watch.persisted = watch.archive


def _plan_message(session, text, minute=0, who="동행자-aaaa"):
    watch = session["slack_watch"]
    state = session["state"]
    at = datetime(2026, 12, 21, 14, minute, tzinfo=ZoneInfo("Asia/Seoul"))
    event = Event(event_id=f"SLK-{minute}", source="slack", source_record_id=f"C_PRIVATE/{minute}",
                  trip_id=state.trip_id, type="channel_message", occurred_at=at, channel="C_PRIVATE",
                  author=who, text=text)
    watch._apply(state, [event], at)


def _kept(c):
    """화면에는 동의가 붙은 기획만 보인다. 저장·복원은 숨은 기록까지 서버가 여행에 되살린 값으로 확인한다."""
    trip(c)
    session = next(s for s in trip_memory._active.values() if s["instance_id"] == c.headers["X-Trip-Id"])
    return [p.display() for p in api.slack_watch.saved_plans(session)]


def test_slack_plans_poll_restart_and_isolation(db, monkeypatch):
    monkeypatch.delenv("REROUTE_LOCAL_SLACK", raising=False)
    rows, _ = db
    c, uid, session = _planning_trip()
    other, other_id, other_session = _planning_trip()
    other_session["state"].trip_id = session["state"].trip_id
    _plan_message(session, "저녁 7시에 흑돼지 먹자 진짜 맛있대")
    _plan_message(session, "좋아", 1, "동행자-bbbb")
    _plan_message(session, "싫어", 2, "동행자-cccc")
    _plan_message(session, "첫날 서핑 예정", 3)
    _plan_message(session, "1월 15일에 제주 가자", 4)
    _plan_message(session, "1월 15일에 제주 가자", 4)
    _plan_message(other_session, "좋아", 5, "동행자-dddd")
    assert not other.get("/slack/watch").json()["plans"] and not _kept(other)
    assert "slack_plans" not in rows[other_id]["itinerary"]
    assert start("B").get("/trip", headers={"X-Trip-Id": uid}).status_code >= 400
    response = c.get("/slack/watch", headers={"X-Trip-Revision": "0"})
    assert response.headers["X-Trip-Revision"] == "0"
    plans = response.json()["plans"]
    kept = _kept(c)
    assert len(plans) == 1 and len(kept) == 3  # 아무도 동의하지 않은 두 건은 저장만 하고 보이지 않는다
    assert {k: v for k, v in plans[0].items() if k != "guide"} == kept[0] == {
        "summary": "날짜 미정 19:00 · 저녁 · 흑돼지", "who": "동행자-aaaa",
        "at": "2026-12-21T14:00:00+09:00", "agreed": ["동행자-bbbb"], "objected": ["동행자-cccc"]}
    assert response.json()["notices"] == []
    stored = rows[uid]["slack_plans"]
    assert len(stored) == 3 and stored[0]["day"] is None
    assert stored[1]["day_label"] == "1일차" and stored[2]["day"] == "2027-01-15"
    assert set(stored[0]) == {"summary", "who", "at", "agreed", "objected", "event_id", "day", "day_label", "time", "topic",
                              "vote_at"}
    assert stored[0]["vote_at"] == {"동행자-bbbb": "2026-12-21T14:01:00+09:00", "동행자-cccc": "2026-12-21T14:02:00+09:00"}
    assert not any(word in json.dumps(rows[uid], ensure_ascii=False) for word in ("먹자", "맛있대", "C_PRIVATE", "싫어"))
    assert c.get("/slack/watch").headers["X-Trip-Revision"] == "0"
    assert c.get("/slack/watch", headers={"X-Trip-Revision": "99"}).is_success
    trip_memory._active.clear()
    restored = trip(c)
    assert restored["slack"]["plans"] == plans and _kept(c) == kept
    assert not restored["slack"]["active"] and not restored["slack"]["connected"]
    assert not restored["items"] and not restored["slack"]["notices"]
    assert rows[uid]["revision"] == 0
    # 여행 설정의 선호 기억 삭제는 거절 이력만 지운다.
    assert c.delete("/memory").is_success
    trip_memory._active.clear()
    assert trip(c)["slack"]["plans"] == plans


def _reconnect_plans(c, uid):
    assert c.post("/slack/watch", json={"action": "disconnect"}).is_success
    trip_memory._active.clear()
    trip(c)
    restored = next(s for s in trip_memory._active.values() if s["instance_id"] == uid)
    watch = restored["slack_watch"] = api.slack_watch.Watch()
    watch.channel = api.slack_source.Channel("C_PRIVATE", "비공개")
    watch.generation = uuid4().hex
    _bind_writer(restored)
    return restored


def test_slack_plan_reconnect_keeps_unseen_votes(db, monkeypatch):
    monkeypatch.delenv("REROUTE_LOCAL_SLACK", raising=False)
    rows, flags = db
    c, uid, session = _planning_trip()
    root = "저녁 7시에 흑돼지 먹자"
    _plan_message(session, root)
    _plan_message(session, "좋아", 1, "동행자-bbbb")
    _plan_message(session, "싫어", 2, "동행자-cccc")
    before = rows[uid]["slack_plans"]
    writes = flags["plan_writes"]
    restored = _reconnect_plans(c, uid)
    _plan_message(restored, root)
    plan, = c.get("/slack/watch").json()["plans"]
    assert plan["agreed"] == ["동행자-bbbb"] and plan["objected"] == ["동행자-cccc"]
    assert rows[uid]["slack_plans"] == before and flags["plan_writes"] == writes
    _plan_message(restored, "좋아", 3, "동행자-cccc")
    _plan_message(restored, "싫어", 4, "동행자-dddd")
    trip_memory._active.clear()
    plan, = trip(c)["slack"]["plans"]
    assert plan["agreed"] == ["동행자-bbbb", "동행자-cccc"] and plan["objected"] == ["동행자-dddd"]


def test_slack_plan_legacy_vote_only_changes_after_reconnect(db, monkeypatch):
    monkeypatch.delenv("REROUTE_LOCAL_SLACK", raising=False)
    rows, flags = db
    c, uid, session = _planning_trip()
    root, who = "저녁 7시에 흑돼지 먹자", "동행자-bbbb"
    _plan_message(session, root)
    _plan_message(session, "싫어", 2, who)
    del rows[uid]["slack_plans"][0]["vote_at"]  # #335에서 저장한 기록
    writes = flags["plan_writes"]
    restored = _reconnect_plans(c, uid)
    watch = restored["slack_watch"]
    watch.archive_at = datetime.fromisoformat("2026-12-21T14:03:00+09:00")
    _plan_message(restored, root)
    _plan_message(restored, "좋아", 1, who)
    assert api.slack_watch.saved_plans(restored)[0].objected == [who]
    assert flags["plan_writes"] == writes
    _plan_message(restored, "좋아", 4, who)
    assert rows[uid]["slack_plans"][0]["agreed"] == [who]
    assert rows[uid]["slack_plans"][0]["vote_at"][who] == "2026-12-21T14:04:00+09:00"


def test_slack_plan_reconnect_ignores_older_vote_per_person(db, monkeypatch):
    monkeypatch.delenv("REROUTE_LOCAL_SLACK", raising=False)
    rows, flags = db
    c, uid, session = _planning_trip()
    root = "저녁 7시에 흑돼지 먹자"
    who, other = "동행자-bbbb", "동행자-cccc"
    _plan_message(session, root)
    _plan_message(session, "좋아", 1, who)
    _plan_message(session, "싫어", 2, who)
    _plan_message(session, "좋아", 5, other)
    writes = flags["plan_writes"]
    restored = _reconnect_plans(c, uid)
    _plan_message(restored, root)
    _plan_message(restored, "좋아", 1, who)
    plan, = c.get("/slack/watch").json()["plans"]
    assert plan["objected"] == [who] and plan["agreed"] == [other]
    assert flags["plan_writes"] == writes
    # 같은 반대가 반복돼도 마지막 시각은 갱신한다. 다른 사람의 더 늦은 답글은 영향을 주지 않는다.
    _plan_message(restored, "싫어", 4, who)
    assert rows[uid]["slack_plans"][0]["vote_at"][who] == "2026-12-21T14:04:00+09:00"
    restored = _reconnect_plans(c, uid)
    _plan_message(restored, root)
    _plan_message(restored, "좋아", 3, who)
    assert rows[uid]["slack_plans"][0]["objected"] == [who]
    _plan_message(restored, "좋아", 6, who)
    trip_memory._active.clear()
    plan, = trip(c)["slack"]["plans"]
    assert not plan["objected"] and set(plan["agreed"]) == {who, other}
    assert "vote_at" not in plan


@pytest.mark.parametrize("action", ["stop", "disconnect"])
@pytest.mark.parametrize("recovered", [True, False])
def test_slack_plan_last_retry_on_stop(db, action, recovered):
    rows, _ = db
    c, uid, session = _planning_trip()
    watch = session["slack_watch"]
    write = watch.write_plans
    attempts = []

    def flaky(plans):
        attempts.append(plans)
        return len(attempts) > 1 and recovered and write(plans)

    watch.write_plans = flaky
    _plan_message(session, "저녁 7시에 흑돼지 먹자")
    assert watch.save_failed
    result = c.post("/slack/watch", json={"action": action}).json()
    assert len(attempts) == 2 and attempts[0] == attempts[1]
    assert watch.write_plans is None and rows[uid]["slack_plan_writer"] is None
    assert bool(rows[uid].get("slack_plans")) == recovered
    assert ("저장하지 못했어요" in result["reply"]) == (not recovered)
    if action == "stop" and not recovered:
        error = c.get("/slack/watch").json()["error"]
        assert "저장하지 못했어요" in error and "다시 시도할게요" not in error


def test_slack_plans_retry_and_preserve_other_data(db):
    rows, flags = db
    c, uid, session = _planning_trip()
    previous = rows[uid]["itinerary"].copy()
    flags["fail"] = True
    _plan_message(session, "첫날 저녁 7시에 흑돼지 먹자")
    assert "저장" in c.get("/slack/watch").json()["error"]
    assert rows[uid]["itinerary"] == previous
    flags["fail"] = False
    _plan_message(session, "첫날 저녁 7시에 흑돼지 먹자")
    plans = _kept(c)
    assert len(plans) == 1 and flags["plan_writes"] == 1
    assert rows[uid]["itinerary"] == previous
    assert c.post("/slack/watch", json={"action": "disconnect"}).is_success
    assert rows[uid]["slack_plan_writer"] is None
    trip_memory._active.clear()
    assert _kept(c) == plans


def test_slack_detection_saves_before_first_get_and_skips_malformed_rows(db):
    rows, flags = db
    c, uid, session = _planning_trip()
    _plan_message(session, "저녁 7시에 흑돼지 먹자")
    session["slack_watch"].plans.append({"who": "잘못된 기록"})
    assert c.get("/slack/watch").is_success and len(_kept(c)) == 1
    _plan_message(session, "1월 15일에 제주 가자", 1)
    trip_memory._active.clear()  # 감지 직후, 다음 요청 전 재시작
    assert flags["plan_writes"] == 2 and len(rows[uid]["slack_plans"]) == 2
    rows[uid]["slack_plans"].insert(1, {"topic": "비정상"})
    assert len(_kept(c)) == 2
    assert c.get("/slack/watch").is_success and len(_kept(c)) == 2
    assert flags["plan_writes"] == 2


def test_slack_plan_does_not_expire_pending_card(db):
    rows, _ = db
    c, uid, session = _planning_trip()
    card = c.post("/chat", json={"text": "예산 45000원으로 변경"}).json()["card"]["card_id"]
    revision = str(rows[uid]["revision"])
    _plan_message(session, "첫날 저녁 7시에 흑돼지 먹자")
    assert c.get("/slack/watch").is_success and _kept(c)
    headers = {"X-Trip-Revision": revision}
    assert c.post("/chat/confirm", json={"card_id": card}, headers=headers).is_success
    assert trip(c)["options"]["max_extra_cost"] == 45000
    assert len(rows[uid]["slack_plans"]) == 1
    assert c.post("/chat/confirm", json={"card_id": card}, headers=headers).status_code == 412


@pytest.mark.parametrize("push", [True, False])
def test_slack_start_saves_without_a_followup_request(db, monkeypatch, push):
    from types import SimpleNamespace

    from reroute.pipeline import slack

    rows, flags = db
    monkeypatch.delenv("REROUTE_SLACK_LIVE", raising=False)
    monkeypatch.setattr(api.slack_watch, "Thread", lambda **kw: SimpleNamespace(start=lambda: None))
    c = start()
    uid = c.post("/trips", json={"title": "기획 중"}).json()["instance_id"]
    c.headers["X-Trip-Id"] = uid
    url = "/slack/watch"
    ticket = c.post(url, json={"action": "select", "value": "#제주여행"}).json()["trip"]["slack"]["ticket"]
    assert c.post(url, json={"action": "start", "value": ticket}).is_success
    session = next(s for s in trip_memory._active.values() if s["instance_id"] == uid)
    watch = session["slack_watch"]
    revision = rows[uid]["revision"]
    msg = {"user": "UA", "ts": str(watch.started_at.timestamp() + 1), "text": "첫날 저녁 7시에 흑돼지 먹자"}
    if push:
        watch.push = True
        monkeypatch.setattr(watch.account, "token_for", lambda _: "fixture")
        watch.receive(watch.signal, msg)
        watch.receive(watch.signal, msg)
    else:
        events = slack.to_events([msg], watch.channel.id, watch.latest)
        monkeypatch.setattr(api.slack_source, "read", lambda *a, **kw: (events, {"ts": msg["ts"]}))
        watch._poll(watch.signal, watch.channel, watch.latest, watch.started_at, watch.since)
    trip_memory._active.clear()
    assert rows[uid]["revision"] == revision and flags["plan_writes"] == 1
    assert "먹자" not in str(rows[uid])
    assert _kept(c)[0]["summary"] == "1일차 19:00 · 저녁 · 흑돼지"


def test_replayed_proposal_does_not_undo_newer_objection(db, monkeypatch):
    monkeypatch.delenv("REROUTE_LOCAL_SLACK", raising=False)
    rows, flags = db
    c, uid, session = _planning_trip()
    root = "흑돼지 먹자"
    repeat = "오후 7시에 흑돼지 먹자"
    who = "동행자-bbbb"
    _plan_message(session, root)
    _plan_message(session, repeat, 40, who)
    _plan_message(session, "싫어", 41, who)
    before = rows[uid]["slack_plans"][0]
    assert before["objected"] == [who] and before["time"] == "19:00"
    writes = flags["plan_writes"]
    restored = _reconnect_plans(c, uid)
    _plan_message(restored, root)
    _plan_message(restored, repeat, 40, who)
    assert rows[uid]["slack_plans"][0] == before
    assert flags["plan_writes"] == writes
    assert c.get("/slack/watch").json()["plans"] == []
    _plan_message(restored, repeat, 42, who)
    plan, = c.get("/slack/watch").json()["plans"]
    assert plan["agreed"] == [who] and not plan["objected"]


def test_slack_repeated_plan_keeps_votes_after_reconnect_and_root_deletion(db, monkeypatch):
    monkeypatch.delenv("REROUTE_LOCAL_SLACK", raising=False)
    rows, _ = db
    c, uid, session = _planning_trip()
    root = "흑돼지 먹자"
    _plan_message(session, root)
    _plan_message(session, "오후 7시에 흑돼지 먹자", 40, "동행자-bbbb")  # 다시 말하며 시각을 채운다
    _plan_message(session, "좋아", 41, "동행자-cccc")
    before, = rows[uid]["slack_plans"]
    assert before["time"] == "19:00" and before["agreed"] == ["동행자-bbbb", "동행자-cccc"]
    assert not {"again", "answers", "root", "thread"} & set(before)
    trip_memory._active.clear()
    trip(c)
    restored = next(s for s in trip_memory._active.values() if s["instance_id"] == uid)
    watch = restored["slack_watch"] = api.slack_watch.Watch()
    watch.channel = api.slack_source.Channel("C_PRIVATE", "비공개")
    watch.generation = uuid4().hex
    _bind_writer(restored)
    _plan_message(restored, root)  # 원글만 다시 읽어도 채운 시각과 의견이 남는다
    assert rows[uid]["slack_plans"] == [before]
    watch._delete("C_PRIVATE/0")
    assert not rows[uid]["slack_plans"] and not _kept(c)


def test_slack_plan_candidates_of_dated_trip_are_not_saved(db, monkeypatch):
    from reroute.gates import trip_plan

    monkeypatch.delenv("REROUTE_LOCAL_SLACK", raising=False)
    rows, flags = db
    _, uid, session = _planning_trip()
    row = {"event_id": "SLK-1", "at": "2026-12-21T14:00:00+09:00", "who": "동행자-aaaa", "thread": None, "root": "r",
           "day": None, "day_label": None, "time": "19:00", "topic": "저녁", "agreed": ["동행자-bbbb"], "objected": []}
    session["slack_watch"].plans = [{**row, "dated": True}]
    session["slack_watch"]._persist()
    assert not rows[uid].get("slack_plans") and not flags.get("plan_writes")
    assert len(api.slack_watch.saved_plans(session)) == 1  # 감지 중에는 화면에서 볼 수 있다
    assert trip_plan.validated([row])


def test_slack_new_writer_excludes_old_watcher(db):
    rows, _ = db
    _, uid, session = _planning_trip()
    _plan_message(session, "첫날 저녁 7시에 흑돼지 먹자")
    old = session["slack_watch"].write_plans
    _bind_writer(session)
    assert not old([])
    assert len(rows[uid]["slack_plans"]) == 1


def test_slack_plans_demo_reset_deletes_archive(db):
    rows, _ = db
    c = start()
    uid = c.headers["X-Trip-Id"]
    rows[uid]["slack_plans"] = [{
        "event_id": "SLK-1", "day": None, "day_label": None, "time": "19:00", "topic": "저녁",
        "who": "동행자A", "at": "2026-12-21T14:00:00+09:00", "agreed": [], "objected": [],
        "summary": "저장된 문장은 그대로 쓰지 않음",
    }]
    trip_memory._active.clear()
    assert _kept(c)[0]["summary"] == "날짜 미정 19:00 · 저녁"
    assert c.post("/reset", json={"scenario_id": "S5"}).is_success
    assert not rows[uid]["slack_plans"]
    trip_memory._active.clear()
    assert not trip(c).get("slack", {}).get("plans") and not _kept(c)


def test_slack_plans_reopen_does_not_attach_replies_or_keep_raw_text(db, monkeypatch):
    from reroute.gates import channel_filter

    rows, _ = db
    c, uid, session = _planning_trip()
    _plan_message(session, "저녁 7시 흑돼지 먹자 맛있대")
    assert len(_kept(c)) == 1 and not trip(c)["slack"]["plans"]
    trip_memory._active.clear()
    trip(c)
    restored = next(s for s in trip_memory._active.values() if s["instance_id"] == uid)
    watch = restored["slack_watch"] = api.slack_watch.Watch()
    watch.channel = api.slack_source.Channel("C_PRIVATE", "비공개")
    watch.generation = uuid4().hex
    _bind_writer(restored)
    seen = []
    original = channel_filter.handle

    def record(event, state):
        seen.extend(channel_filter.recent(event, state))
        return original(event, state)

    monkeypatch.setattr(channel_filter, "handle", record)
    _plan_message(restored, "좋아", 1, "동행자-bbbb")
    assert not seen
    assert _kept(c)[0]["agreed"] == []
    _plan_message(restored, "저녁 7시 흑돼지 먹자 맛있대")
    _plan_message(restored, "좋아", 2, "동행자-bbbb")
    assert trip(c)["slack"]["plans"][0]["agreed"] == ["동행자-bbbb"]
    _plan_message(restored, "싫어", 3, "동행자-bbbb")
    plans = _kept(c)
    assert len(plans) == 1 and plans[0]["objected"] == ["동행자-bbbb"] and not plans[0]["agreed"]
    assert "맛있대" not in json.dumps(rows[uid], ensure_ascii=False)

@pytest.fixture
def slack_link(db, monkeypatch):
    """OAuth·Slack·복구 RPC 경계만 대체한다. 커서와 답글은 실제 Slack 변환기를 거친다."""
    from cryptography.fernet import Fernet

    from reroute.pipeline import slack

    rows, flags = db
    origin = api.slack_source.PRODUCTION[1]
    for key, value in {"REROUTE_PUBLIC": "1", "REROUTE_SLACK_LIVE": "1", "REROUTE_SLACK_ORIGIN": origin,
                       "SLACK_CLIENT_ID": "123.456", "SLACK_CLIENT_SECRET": "fixture-secret",
                       "SLACK_RECOVERY_KEY": Fernet.generate_key().decode(), "SLACK_RECOVERY_DB_TOKEN": "test-only",
                       "REROUTE_SLACK_HOME_TEAM_ID": "T1"}.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(api.slack_watch, "Thread", lambda **kw: SimpleNamespace(start=lambda: None))
    monkeypatch.setattr(api.slack_events, "enabled", lambda: False)
    calls, stored, posts, replies = [], {}, [], []
    identity = {"team_id": "T1", "user_id": "U1"}
    groups = [{"is_mpim": True, "id": "G1"}]
    original = httpx.request

    def request(method, url, **kwargs):
        if not url.endswith("/rpc/slack_recovery"):
            result = original(method, url, **kwargs)
            if method == "PATCH" and flags.get("lost_trip") and "itinerary" in kwargs["json"]:
                raise httpx.ReadTimeout("no response after trip commit")
            for uid, (writer, _) in list(stored.items()):
                if rows[uid].get("finished_at") or writer != rows[uid].get("slack_plan_writer"):
                    del stored[uid]
            return result
        body = kwargs["json"]
        assert body["p_token"] == "test-only"
        op, args = body["op"], body["args"]
        uid = args["trip"]
        row = rows[uid]
        calls.append(op)
        if op == "enroll" or (op == "get" and calls[-2:-1] == ["enroll"]):
            assert kwargs["timeout"] == 3
        if flags.get("offline") == op:
            raise httpx.ConnectError("private failure")
        if op in ("active", "checkpoint"):
            assert "Authorization" not in kwargs["headers"]
            valid = (uid in stored and args["owner"] == row["user_id"] and not row.get("finished_at")
                     and hashlib.sha256(args["key"].encode()).hexdigest() == row["slack_plan_writer"])
            if op == "active" or not valid:
                return httpx.Response(200, json=bool(valid))
        else:
            assert args["owner"] == row["user_id"] and not row.get("finished_at")
            assert kwargs["headers"]["Authorization"] == "Bearer A"
            assert args["writer"] == row["slack_plan_writer"]
            if op == "get":
                return httpx.Response(200, json={"sealed": stored.get(uid, (None, None))[1]})
            assert op == "enroll"
        stored[uid] = (row["slack_plan_writer"], args["sealed"])
        if op == "checkpoint" and flags.get("lost_checkpoint"):
            raise httpx.ReadTimeout("no response after checkpoint commit")
        if op == "enroll" and flags.get("lost_response"):
            raise httpx.ReadTimeout("no response after commit")
        return httpx.Response(200, json=True)

    def oauth(method, **kwargs):
        calls.append(method)
        if method == "oauth.v2.access":
            return {"team": {"id": "T1"}, "authed_user": {"id": "U1", "access_token": "fixture-slack-private",
                                                         "scope": "mpim:history,mpim:read"}}
        assert kwargs["headers"]["Authorization"] == "Bearer fixture-slack-private"
        if method == "auth.test":
            return identity
        if method == "auth.revoke":
            return {"revoked": True}
        assert method == "users.conversations"
        return {"channels": groups}

    def fetch(room, token, oldest, **kwargs):
        assert room == "G1" and token == "fixture-slack-private"
        calls.append("history")
        return [p for p in posts if float(p["ts"]) > float(oldest)]

    monkeypatch.setattr(httpx, "request", request)
    monkeypatch.setattr(api.slack_oauth, "_request", oauth)
    monkeypatch.setattr(slack, "fetch", fetch)
    monkeypatch.setattr(slack, "fetch_replies", lambda *a, **kw: replies)
    c = start()
    uid = c.post("/trips", json={"title": "기획 중"}).json()["instance_id"]
    c.headers.update({"X-Trip-Id": uid, "Origin": origin})
    url = c.post("/slack/oauth/start").json()["url"]
    state = parse_qs(urlsplit(url).query)["state"][0]
    assert c.post("/slack/oauth/finish", json={"state": state, "code": "test"}).is_success
    assert c.post("/slack/groups").is_success
    ready = c.post("/slack/watch", json={"action": "select", "value": "G1"}).json()["trip"]["slack"]
    assert ready["can_remember"] and not ready["remembered"]

    def watch():
        return next(s for s in trip_memory._active.values() if s["instance_id"] == uid)["slack_watch"]

    def poll():
        w = watch()
        return w._read(w.signal, w.channel, w.latest, w.started_at, w.since)

    def restart():
        trip_memory.stop_watches()
        trip_memory._active.clear()

    def begin(remember=True, **kw):
        return c.post("/slack/watch", json={"action": "start", "value": ready["ticket"],
                                             "consent": True, "remember": remember, **kw})

    return SimpleNamespace(c=c, uid=uid, begin=begin, watch=watch, poll=poll, restart=restart, posts=posts,
                           replies=replies, calls=calls, stored=stored, groups=groups, identity=identity)


@pytest.mark.parametrize("remember", [False, True])
@pytest.mark.parametrize("case", ["ok", "lost_response", "last_write", "lost_reads", "direct_return", "created"])
def test_turn_switch_preserves_running_slack_and_pending_agreement(slack_link, db, remember, case):
    t = slack_link
    assert t.begin(remember=remember, lookback="24h").is_success
    watch = t.watch()
    day = (watch.started_at.astimezone(ZoneInfo("Asia/Seoul")) + timedelta(days=1)).replace(
        hour=10, minute=0, second=0, microsecond=0)
    assert t.c.post("/items", json={"name": "저녁 약속", "at": day.replace(hour=19).isoformat()}).is_success
    for i, text in enumerate(("저녁 약속 한 시간 미루자", "좋아")):
        t.posts.append({"ts": f"{day.timestamp() + i:.6f}", "text": text, "user": ("UA", "UB")[i]})
    assert t.poll()
    before = trip(t.c)["slack"]
    assert any(n.get("card") and "20:00" in n["summary"] for n in before["notices"])
    budget = t.c.post("/chat", json={"text": "예산 45000원으로 변경"}).json()["card"]
    row = db[0][t.uid]
    revision = row["revision"]
    flags = db[1]
    flags["lose_turn_response"] = case != "ok"
    if case == "lost_reads":
        flags["fail_turn_reads"] = t.uid
    if case in ("last_write", "direct_return", "created"):
        flags["fail_turn_writes"] = 2
    if case == "created":
        created = t.c.post("/trips", json={"title": "새 여행"})
        assert created.is_success
        t.c.headers["X-Trip-Id"] = created.json()["instance_id"]
    else:
        t.c.headers["X-Trip-Id"] = next(uid for uid in db[0] if uid != t.uid)
        if case in ("last_write", "lost_reads", "direct_return"):
            assert t.c.get("/trip").status_code == 503
            flags.pop("fail_turn_reads", None)
    if case != "direct_return":
        trip(t.c)
    assert "lose_turn_response" not in flags
    assert row["revision"] == revision + 1 and "resume" not in row["chat_log"][-1]
    t.c.headers["X-Trip-Id"] = t.uid
    restored = trip(t.c)
    panel = restored["slack"]
    assert panel["active"] and panel["connected"] and panel["remembered"] == remember
    assert t.watch() is watch and panel["channel_id"] == before["channel_id"]
    fresh, = [n["card"]["card_id"] for n in panel["notices"] if n.get("card") and "20:00" in n["summary"]]
    assert restored["chat"][-1]["historical_card"]
    assert t.c.post("/chat/confirm", json={"card_id": budget["card_id"]}).status_code == 404
    assert t.c.post("/chat/confirm", json={"card_id": fresh, "ok": True}).is_success
    assert any("20:00" in i.get("at", "") for i in trip(t.c)["items"])


def test_slack_recovery_keeps_floor_and_pairs_old_root_with_new_reply(slack_link, db):
    t = slack_link
    day = (datetime.now(UTC) - timedelta(days=9)).date().isoformat()
    assert t.begin(lookback=day).is_success
    initial = t.watch()
    since, started = initial.since, initial.started_at
    stamp = f"{started.timestamp() - 120:.6f}"
    t.posts.append({"ts": stamp, "text": "첫날 저녁 7시에 흑돼지 먹자", "user": "UA"})
    assert t.poll()
    assert len(db[0][t.uid]["slack_plans"]) == 1
    assert not db[0][t.uid]["slack_plans"][0]["agreed"]
    old_cursor = initial.cursor
    t.restart()
    t.posts[0].update(reply_count=1)
    t.replies.append({"ts": f"{started.timestamp() + 2:.6f}", "thread_ts": stamp, "text": "좋아", "user": "UB"})
    assert trip(t.c)["slack"]["remembered"]
    assert t.watch().cursor == old_cursor and t.watch().since == since and t.watch().started_at == started
    assert t.poll()
    assert t.watch().count == 1
    assert len(trip(t.c)["slack"]["plans"][0]["agreed"]) == 1
    assert t.calls.count("auth.test") == 1 and t.calls.count("oauth.v2.access") == 1
    t.restart()
    restored = trip(t.c)
    assert t.poll() and t.watch().count == 0
    assert len(restored["slack"]["plans"]) == 1
    assert "fixture-slack-private" not in str([restored, t.stored, db[0]])
    assert "먹자" not in str([restored, t.stored, db[0]])
    assert "G1" not in str(db[0][t.uid].get("slack_plans"))


@pytest.mark.parametrize("action", ["stop", "disconnect", "finish", "reset", "chat"])
def test_slack_recovery_cleared_on_explicit_stop(slack_link, action):
    t = slack_link
    assert t.begin().is_success and t.stored
    if action == "finish":
        response = t.c.post("/trip/finish")
    elif action == "reset":
        t.c.headers.pop("X-Trip-Id")
        response = t.c.post("/reset", json={"scenario_id": "S5", "previous_trip_id": t.uid})
        t.c.headers["X-Trip-Id"] = t.uid
    elif action == "chat":
        response = t.c.post("/chat", json={"text": "슬랙 감지 중지"})
    else:
        response = t.c.post("/slack/watch", json={"action": action})
    assert response.is_success, response.text
    assert not t.stored
    t.restart()
    assert not (trip(t.c).get("slack") or {}).get("active")


@pytest.mark.parametrize("wrong", ["team_id", "user_id", "room"])
def test_slack_recovery_checks_membership_before_reading(slack_link, wrong):
    t = slack_link
    assert t.begin().is_success
    t.restart()
    if wrong == "room":
        t.groups.clear()
    else:
        t.identity[wrong] += "2"
    trip(t.c)
    assert t.poll() is None
    status = t.c.get("/slack/watch").json()
    assert status["error"] and not status["active"] and not status["connected"]
    assert "history" not in t.calls
    assert t.c.post("/slack/watch", json={"action": "disconnect"}).is_success and not t.stored


def test_slack_recovery_only_explicit_and_configured(slack_link, monkeypatch):
    t = slack_link
    assert t.begin(consent=False).status_code == 412
    monkeypatch.delenv("SLACK_RECOVERY_KEY")
    assert t.begin().status_code == 412
    assert t.begin(remember=False).is_success and not t.stored
    t.restart()
    assert not (trip(t.c).get("slack") or {}).get("active")


def test_slack_recovery_store_outage_and_key_rotation(slack_link, db, monkeypatch):
    from cryptography.fernet import Fernet

    t = slack_link
    db[1]["offline"] = "enroll"
    assert t.begin().status_code == 503
    assert not t.watch().signal and not t.stored
    assert t.calls[-2:] == ["enroll", "get"]
    db[1]["offline"] = "checkpoint"
    assert t.begin().is_success
    initial = t.stored[t.uid]
    assert t.poll() and t.watch().status()["checkpoint_failed"]
    assert t.stored[t.uid] == initial
    db[1]["offline"] = "get"
    assert t.poll() and not t.watch().status()["checkpoint_failed"]
    assert t.stored[t.uid] != initial
    before_restart = len(t.calls)
    t.restart()
    assert trip(t.c)["slack"]["recovery_error"]
    db[1].pop("offline")
    assert trip(t.c)["slack"]["remembered"]
    t.restart()
    monkeypatch.setenv("SLACK_RECOVERY_KEY", Fernet.generate_key().decode())
    assert trip(t.c)["slack"]["recovery_error"]
    assert "history" not in t.calls[before_restart:]
    assert t.c.post("/slack/watch", json={"action": "disconnect"}).is_success
    assert not t.stored

def test_slack_recovery_status_first_and_missed_messages(slack_link):
    t = slack_link
    assert t.begin().is_success
    start_ts = t.watch().started_at.timestamp()
    t.posts.extend({"ts": f"{start_ts + offset:.6f}", "text": "안녕", "user": "UA"} for offset in [-1, 1])
    assert t.poll() and t.watch().count == 1
    t.restart()
    t.posts.append({"ts": f"{start_ts + 2:.6f}", "text": "내일 저녁 7시에 흑돼지 먹자", "user": "UB"})
    assert t.c.get("/slack/watch").json()["remembered"]
    assert t.poll() and t.watch().count == 1
    assert t.poll() and t.watch().count == 1
    assert t.calls.count("get") == 1
    assert t.watch().cursor["ts"] == t.posts[-1]["ts"]


def test_slack_recovery_denies_foreign_owner_and_trip(slack_link, db):
    t = slack_link
    assert t.begin().is_success
    t.restart()
    assert t.c.get("/trip", headers={"Authorization": "Bearer B"}).status_code == 404
    assert "get" not in t.calls
    other = start()
    second = other.headers["X-Trip-Id"]
    assert not (trip(other).get("slack") or {}).get("active")
    db[0][second]["slack_plan_writer"] = t.stored[t.uid][0]
    t.stored[second] = t.stored[t.uid]
    assert trip(other)["slack"]["recovery_error"]
    assert "history" not in t.calls


def test_slack_recovery_expiry_stops_before_next_read(slack_link):
    t = slack_link
    assert t.begin().is_success
    t.watch().recovery.expires = datetime.now(UTC) - timedelta(seconds=1)
    assert t.poll() is None
    assert "history" not in t.calls
    assert not t.watch().signal and not t.watch().account.connected


def test_slack_recovery_plan_failure_does_not_skip_messages(slack_link, db):
    t = slack_link
    assert t.begin().is_success
    old = t.stored[t.uid]
    t.posts.append({"ts": f"{t.watch().started_at.timestamp() + 1:.6f}", "user": "UA",
                    "text": "첫날 저녁 7시에 흑돼지 먹자"})
    db[1]["fail"] = True
    assert t.poll() and t.watch().save_failed
    assert t.stored[t.uid] == old
    db[1]["fail"] = False
    assert t.poll() and not t.watch().save_failed
    assert t.stored[t.uid] != old and len(db[0][t.uid]["slack_plans"]) == 1

def test_slack_recovery_retries_verification_before_subscribing(slack_link, monkeypatch):
    t = slack_link
    assert t.begin().is_success
    t.restart()
    monkeypatch.setattr(api.slack_events, "enabled", lambda: True)
    original = api.slack_oauth._request

    def timeout(*a, **kw):
        raise api.slack_source.ReadError("일시 장애", 30)

    monkeypatch.setattr(api.slack_oauth, "_request", timeout)
    assert trip(t.c)["slack"]["active"]
    assert t.poll() == 30
    assert t.watch().verifying and not t.watch().push and "history" not in t.calls
    monkeypatch.setattr(api.slack_oauth, "_request", original)
    try:
        assert t.poll() and t.watch().push and not t.watch().verifying
        assert t.calls[-4:-1] == ["auth.test", "users.conversations", "history"]
    finally:
        t.restart()


def test_slack_recovery_old_worker_stops_before_next_read(slack_link):
    t = slack_link
    assert t.begin().is_success and t.poll()
    old = t.watch()
    signal = old.signal
    trip_memory._active.clear()  # 다른 프로세스에서 여행을 열어도 기존 작업자는 여전히 살아 있다.
    assert trip(t.c)["slack"]["remembered"] and t.watch() is not old
    assert t.c.post("/trip/finish").is_success and not t.stored
    reads = t.calls.count("history")
    for _ in range(2):
        old._read(signal, old.channel, old.latest, old.started_at, old.since)
    assert t.calls.count("history") == reads
    assert signal.is_set() and old.signal is None and not old.account.connected


def test_slack_recovery_outage_pauses_read_until_authorized(slack_link, db):
    t = slack_link
    assert t.begin().is_success
    db[1]["offline"] = "active"
    assert t.poll() and t.watch().signal and "history" not in t.calls
    db[1].pop("offline")
    assert t.poll() and t.calls.count("history") == 1


def test_slack_recovery_lost_enroll_response_checks_saved_registration(slack_link, db):
    t = slack_link
    db[1]["lost_response"] = True
    assert t.begin().is_success and t.watch().signal
    assert t.calls.count("enroll") == 1 and "get" in t.calls
    t.restart()
    assert trip(t.c)["slack"]["remembered"] and t.poll()
    assert t.calls.count("history") == 1


def test_slack_recovery_repeated_plan_keeps_original_and_agreement(slack_link, db):
    t = slack_link
    assert t.begin(lookback="24h").is_success
    start = t.watch().started_at.timestamp()
    for age, msg, user in [(50, "첫날 저녁 7시에 흑돼지 먹자", "UA"), (5, "첫날 저녁 7시에 흑돼지 먹자", "UA"),
                           (4, "좋아", "UB")]:
        t.posts.append({"ts": f"{start - age * 60:.6f}", "text": msg, "user": user})
    assert t.poll()
    before = deepcopy(db[0][t.uid]["slack_plans"])
    assert len(before) == 1 and before[0]["agreed"]
    t.restart()
    assert trip(t.c)["slack"]["remembered"] and t.poll()
    assert db[0][t.uid]["slack_plans"] == before and not t.watch().count


@pytest.mark.parametrize("lines,reply,expected,decline", [
    (["저녁 9시로 미루자", "저녁 약속 8시로 바꿨어"], "ㅇㅋ", "20:00", False),
    (["저녁 9시로 미루자", "좋아", "원래대로 하자", "좋아"], None, None, False),
    (["저녁 9시로 미루자", "좋아"], None, "21:00", False),
    (["저녁 9시로 미루자", "좋아"], "ㅇㅋ", None, True),
])
def test_slack_recovery_rebuilds_only_pending_cards(slack_link, lines, reply, expected, decline, monkeypatch):
    from reroute.pipeline import slack_cards
    from reroute.tools.loader import load_trip_state

    t = slack_link
    assert t.begin(lookback="24h").is_success
    now = t.watch().started_at.astimezone(ZoneInfo("Asia/Seoul"))
    morning = (now + timedelta(days=1)).replace(hour=10, minute=0, second=0)
    dinner = next(i for i in load_trip_state().items if i.id == "APT-1")
    dinner.at = morning.replace(hour=19).isoformat()

    class Later(datetime):
        @classmethod
        def now(cls, tz=None):
            return (morning + timedelta(minutes=55)).astimezone(tz)

    # 30분 답글 유효 기간이 지나도 이미 합의한 일정은 사라지지 않는다.
    if not reply and expected:
        monkeypatch.setattr(api.slack_watch, "datetime", Later)

    def read_cards():
        w = t.watch()
        w.latest.items = [dinner]
        assert t.poll()
        session = {"slack_watch": w, "state": w.latest}
        notices = slack_cards.panel(session, morning)["notices"]
        return session, [n for n in notices if n.get("card")]

    for i, line in enumerate(lines):
        t.posts.append({"ts": f"{morning.timestamp() + i:.6f}", "text": line, "user": ("UA", "UB")[i % 2]})
    session, before = read_cards()
    if decline:
        assert slack_cards.confirm(session, before[0]["card"]["card_id"], False, morning)[1] == 200
    elif expected:
        assert len(before) == 1 and expected in before[0]["summary"]
    else:
        assert not before
    t.restart()
    if reply:
        t.posts.append({"ts": f"{morning.timestamp() + 10:.6f}", "text": reply, "user": "UC"})
    assert trip(t.c)["slack"]["remembered"]
    _, after = read_cards()
    if expected:
        assert len(after) == 1 and expected in after[0]["summary"]
    else:
        assert not after


def test_slack_recovery_ignores_push_after_revocation(slack_link, monkeypatch):
    t = slack_link
    monkeypatch.setattr(api.slack_events, "enabled", lambda: True)
    assert t.begin().is_success
    w = t.watch()
    assert w.push
    t.stored.clear()
    w.receive(w.signal, {"ts": f"{w.started_at.timestamp() + 1:.6f}", "text": "첫날 저녁에 흑돼지 먹자", "user": "UA"})
    assert not w.push and not w.signal and not w.account.connected and not w.count


@pytest.mark.parametrize("origin,allowed", [("https://reroute-demo.vercel.app", True),
                                            ("https://rerroute.duckdns.org", True), ("https://example.org", False)])
def test_slack_recovery_only_from_production_origins(slack_link, origin, allowed):
    t = slack_link
    assert t.begin().is_success
    t.restart()
    t.c.headers["Origin"] = origin
    assert trip(t.c).get("slack", {}).get("remembered", False) is allowed


@pytest.mark.parametrize("first", ["/trip", "/slack/watch"])
def test_slack_recovery_double_loss_never_resumes_without_consent_retry(slack_link, db, first):
    t = slack_link
    db[1].update(lost_response=True, offline="get")
    response = t.begin()
    assert response.status_code == 503 and not t.watch().signal
    assert t.calls[-2:] == ["enroll", "get"]
    marker = t.stored[t.uid][1]
    assert marker.startswith("pending:") and len(marker) == 104
    db[1].pop("offline")
    t.restart()
    result = t.c.get(first).json()
    status = result["slack"] if first == "/trip" else result
    assert not status["active"] and not status["remembered"]
    assert "등록 여부" in response.json()["detail"] and "감지를 시작하지 않았어요" in response.json()["detail"]
    assert "다시 연결" in status["error"] and not status.get("recovery_error")
    assert not t.c.get("/slack/watch").json()["active"]
    assert "checkpoint" not in t.calls and "auth.test" not in t.calls and "history" not in t.calls
    assert t.c.post("/slack/watch", json={"action": "disconnect"}).is_success and not t.stored


def test_slack_recovery_explicit_retry_after_double_loss(slack_link, db):
    t = slack_link
    db[1].update(lost_response=True, offline="get")
    assert t.begin().status_code == 503
    previous = t.stored[t.uid]
    db[1].pop("offline")
    db[1].pop("lost_response")
    assert t.begin().is_success and t.stored[t.uid] != previous
    t.restart()
    assert trip(t.c)["slack"]["remembered"] and t.poll()
    assert t.calls.count("history") == 1


def test_slack_recovery_unconfirmed_first_checkpoint_does_not_claim_saved(slack_link, db):
    t = slack_link
    db[1]["offline"] = "checkpoint"
    assert t.begin().is_success
    status = t.watch().status()
    assert status["active"] and status["checkpoint_failed"] and not status["remembered"]
    db[1].pop("offline")
    assert t.poll() and t.watch().status()["remembered"]
    t.restart()
    assert trip(t.c)["slack"]["active"] and t.poll()


@pytest.mark.parametrize("source,failure", [
    ("poll", None), ("poll_again", None), ("poll", "conflict"), ("poll", "lost_trip"),
    *((path, error) for path in ("push", "offline") for error in (None, "conflict", "lost_trip")),
])
def test_slack_recovery_after_direct_edit(slack_link, db, source, failure):
    """앱에서 합의한 시각으로 직접 옮긴 뒤에는 같은 한 시간을 더하지 않는다."""
    t = slack_link
    assert t.begin(lookback="24h").is_success
    morning = (t.watch().started_at.astimezone(ZoneInfo("Asia/Seoul")) + timedelta(days=1)).replace(
        hour=10, minute=0, second=0, microsecond=0)
    assert t.c.post("/items", json={"name": "저녁 약속", "at": morning.replace(hour=19).isoformat()}).is_success
    assert t.c.post("/items", json={"name": "점심 약속", "at": morning.replace(hour=12).isoformat()}).is_success

    def post(*lines):
        for line in lines:
            i = len(t.posts)
            t.posts.append({"ts": f"{morning.timestamp() + i:.6f}", "text": line, "user": ("UA", "UB")[i % 2]})

    def cards():
        return [n["summary"] for n in trip(t.c)["slack"]["notices"] if n.get("card")]

    if source in ("push", "offline"):
        assert t.poll()
    if source == "push":
        # 실시간 알림으로 못 받은 앞쪽 두 메시지도 재시작 후 읽어야 한다.
        post("점심 약속 한 시간 미루자", "좋아", "저녁 약속 한 시간 미루자", "좋아")
        watch = t.watch()
        watch.push = True
        for msg in t.posts[2:]:
            watch.receive(watch.signal, msg)
        assert len(cards()) == 1
    else:
        post("저녁 약속 한 시간 미루자", "좋아", "점심 약속 한 시간 미루자", "좋아")
        if source == "offline":
            db[1]["offline"] = "checkpoint"
        assert t.poll()
        assert t.watch().recovery.failed == (source == "offline")
        assert len(cards()) == 2
    assert any("20:00" in s for s in cards())
    answer = t.c.post("/chat", json={"text": "저녁 약속 20:00으로 미뤄줘"}).json()
    assert answer["card"], answer["reply"]
    card_id = answer["card"]["card_id"]
    assert not card_id.startswith("SLK-")
    if failure:
        db[1][failure] = True
    response = t.c.post("/chat/confirm", json={"card_id": card_id})
    assert response.status_code == {None: 200, "conflict": 412, "lost_trip": 503}[failure]
    if failure:
        db[1][failure] = False
    db[1].pop("offline", None)
    receipts = db[0][t.uid]["itinerary"].get("slack_applied", [])
    if source in ("push", "offline") and failure != "conflict":
        # 일정과 함께 저장한 두 메시지의 비교값만 남는다. 읽은 위치를 당기지 않는다.
        assert len(receipts) == 2 and all(len(bytes.fromhex(s)) == 32 for s in receipts)
        assert not any(m["ts"] in str(receipts) for m in t.posts)
    else:
        assert not receipts
    if source == "poll_again":
        post("저녁 약속 30분 더 미루자")
        assert t.poll()
    # 실제로 저장한 시각을 기준으로 판단한다. 다른 약속의 미승인 카드는 유지한다.
    for _ in range(2):
        t.restart()
        assert trip(t.c)["slack"]["remembered"] and t.poll()
        dinner = next(item for item in t.watch().latest.items if item.name == "저녁 약속")
        assert any("13:00" in s for s in cards())
        if failure == "conflict":
            assert "19:00" in dinner.at and any("20:00" in s for s in cards())
        else:
            assert "20:00" in dinner.at and len(cards()) == 1
    if failure != "conflict":
        if source != "poll_again":
            post("저녁 약속 30분 더 미루자")
        post("좋아")
        assert t.poll()
        assert any("20:30" in s for s in cards())
    if receipts:
        assert t.c.post("/slack/watch", json={"action": "stop"}).is_success
        assert "slack_applied" not in db[0][t.uid]["itinerary"]


@pytest.mark.parametrize("source", ["push", "offline", "poll"])
@pytest.mark.parametrize("lunch_agreed", [False, True])
def test_slack_recovery_direct_edit_keeps_reply_context(slack_link, db, source, lunch_agreed):
    """저녁을 직접 바꿔도 그 뒤의 맞장구·반대가 점심 카드를 만들거나 없애지 않는다."""
    t = slack_link
    assert t.begin(lookback="24h").is_success
    day = (t.watch().started_at.astimezone(ZoneInfo("Asia/Seoul")) + timedelta(days=1)).replace(
        hour=10, minute=0, second=0, microsecond=0)
    for name, hour in (("점심 약속", 12), ("저녁 약속", 19)):
        assert t.c.post("/items", json={"name": name, "at": day.replace(hour=hour).isoformat()}).is_success
    assert t.poll()
    lines = [("UA", "점심 약속 한 시간 미루자")]
    if lunch_agreed:
        lines.append(("UB", "좋아"))
    lines += [("UA", "저녁 약속 한 시간 미루자"), ("UB", "좋아"), ("UC", "난 반대" if lunch_agreed else "나도 좋아")]
    for i, (user, text) in enumerate(lines):
        t.posts.append({"ts": f"{day.timestamp() + i:.6f}", "text": text, "user": user})
    if source == "push":
        watch = t.watch()
        watch.push = True
        for message in t.posts:
            watch.receive(watch.signal, message)
    else:
        if source == "offline":
            db[1]["offline"] = "checkpoint"
        assert t.poll()

    def lunch():
        return [n["summary"] for n in trip(t.c)["slack"]["notices"] if n.get("card") and "13:00" in n["summary"]]

    before = lunch()
    assert bool(before) == lunch_agreed
    card = t.c.post("/chat", json={"text": "저녁 약속 20:00으로 미뤄줘"}).json()["card"]
    assert t.c.post("/chat/confirm", json={"card_id": card["card_id"]}).is_success
    assert lunch() == before
    db[1].pop("offline", None)
    for _ in range(2):
        t.restart()
        assert trip(t.c)["slack"]["remembered"] and t.poll()
        assert lunch() == before
        assert not any(n.get("card") and "21:00" in n["summary"] for n in trip(t.c)["slack"]["notices"])


def test_slack_recovery_matches_only_the_same_appointment_and_instant():
    """같은 날·같은 약속의 같은 시각만 제외하고 그 뒤 제안은 복구한다."""
    watch = api.slack_watch.Watch()
    watch.cursor = {"ts": "12.0"}
    agreed = {"item_id": "APT-1", "after": "2027-01-15T20:00:00+09:00", "change": "changed"}
    watch.changes = [
        dict(agreed, event_id="SLK-10", status="proposed"),
        dict(agreed, event_id="SLK-11", status="confirmed", proposal_event_id="SLK-10"),
        dict(agreed, event_id="SLK-12", status="proposed", after="2027-01-15T20:30:00+09:00"),
    ]
    agreements = watch._recovery_cursor()["agreements"]
    assert watch.cursor == {"ts": "12.0"}
    assert "APT-1" not in str(agreements) and "2027-01-15" not in str(agreements)
    item = SimpleNamespace(id="APT-1", type="appointment", status="booked")
    state = SimpleNamespace(items=[item])
    assert not api.slack_watch._reflected(state, agreements)
    item.at = "2027-01-16T20:00:00+09:00"
    assert not api.slack_watch._reflected(state, agreements)
    item.at = "2027-01-15T11:00:00Z"
    assert api.slack_watch._reflected(state, agreements) == {"SLK-10", "SLK-11"}
    item.id = "APT-2"
    assert not api.slack_watch._reflected(state, agreements)


def _approve_slack(t, session, card_id):
    """실제 승인 API를 거쳐 일정과 승인 번호를 한 번에 저장한다."""
    current = next(s for s in trip_memory._active.values() if s["instance_id"] == t.uid)
    current.update(session)
    return t.c.post("/chat/confirm", json={"card_id": card_id, "ok": True})


@pytest.mark.parametrize("lines,reply,replaced,again", [
    (["저녁 약속 한 시간 미루자", "좋아"], [], False, False),
    (["저녁 9시로 미루자", "저녁 약속 8시로 바꿨어"], ["ㅇㅋ"], False, False),
    (["저녁 약속 한 시간 미루자", "좋아"], [], True, True),
    (["저녁 약속 한 시간 미루자", "좋아"], ["저녁 약속 30분 더 미루자", "좋아"], False, True),
])
def test_slack_recovery_approved_messages_never_shift_again(slack_link, lines, reply, replaced, again):
    from reroute.pipeline import slack_cards
    from reroute.tools.loader import load_trip_state

    t = slack_link
    assert t.begin(lookback="24h").is_success
    morning = (t.watch().started_at.astimezone(ZoneInfo("Asia/Seoul")) + timedelta(days=1)).replace(hour=10, minute=0)
    dinner = next(i for i in load_trip_state().items if i.id == "APT-1")
    dinner.at = morning.replace(hour=19, second=0, microsecond=0).isoformat()

    def read(items, messages):
        w = t.watch()
        w.latest.items = items
        for i, line in enumerate(messages):
            ts = morning.timestamp() + len(t.posts)
            users = ("UA", "UB") if messages is lines else ("UC", "UD")
            t.posts.append({"ts": f"{ts:.6f}", "text": line, "user": users[i % 2]})
        assert t.poll()
        session = {"slack_watch": w, "state": w.latest, "instance_id": t.uid}
        notices = slack_cards.panel(session, morning)["notices"]
        return session, [n for n in notices if n.get("card")]

    session, cards = read([dinner], lines)
    assert len(cards) == 1 and "20:00" in cards[0]["summary"]
    response = _approve_slack(t, session, cards[0]["card"]["card_id"])
    assert response.status_code == 200, response.text
    applied = t.watch().latest.items[0]
    assert "20:00" in applied.at
    if again:
        assert t.poll()
    t.restart()
    assert trip(t.c)["slack"]["remembered"]
    current = dinner.model_copy(update={"id": "APT-NEW"}) if replaced else applied
    _, restored = read([current], reply)
    assert len(t.watch().changes) <= len(reply)
    if len(reply) == 2:
        assert len(restored) == 1 and "20:30" in restored[0]["summary"]
    else:
        assert not restored


@pytest.mark.parametrize("failure", ["offline", "lost_checkpoint", "conflict", "lost_trip"])
def test_slack_recovery_approval_waits_for_checkpoint_and_keeps_other_trip_items(slack_link, db, failure):
    from reroute.pipeline import slack_cards
    from reroute.tools.loader import load_trip_state

    t = slack_link
    assert t.begin().is_success
    w = t.watch()
    morning = (w.started_at.astimezone(ZoneInfo("Asia/Seoul")) + timedelta(days=1)).replace(
        hour=10, minute=0, second=0, microsecond=0)
    dinner = next(i for i in load_trip_state().items if i.id == "APT-1")
    dinner.at = morning.replace(hour=19).isoformat()
    lunch = dinner.model_copy(update={"id": "APT-LUNCH", "name": "점심 약속", "at": morning.replace(hour=12).isoformat()})
    w.latest.items = [dinner, lunch]
    for i, line in enumerate(["저녁 약속 한 시간 미루자", "좋아", "점심 약속 한 시간 미루자", "좋아"]):
        t.posts.append({"ts": f"{morning.timestamp() + i:.6f}", "text": line, "user": ("UA", "UB")[i % 2]})
    assert t.poll()
    session = {"slack_watch": w, "state": w.latest, "instance_id": t.uid}
    cards = [n for n in slack_cards.panel(session, morning)["notices"] if n.get("card")]
    assert len(cards) == 2
    card_id = next(n["card"]["card_id"] for n in cards if "20:00" in n["summary"])
    # 승인 전 원래 여행을 저장해 둔다. 일정 쓰기 자체가 거절돼도 복원할 수 있어야 한다.
    db[0][t.uid]["itinerary"]["items"] = [i.model_dump(mode="json") for i in w.latest.items]
    db[1][failure] = "checkpoint" if failure == "offline" else True
    response = _approve_slack(t, session, card_id)
    assert response.status_code == {"lost_trip": 503, "conflict": 412}.get(failure, 409)
    assert "19:00" in session["state"].items[0].at
    db[1][failure] = False
    if failure in ("lost_checkpoint", "conflict"):
        t.restart()
        assert trip(t.c)["slack"]["remembered"]
        w = t.watch()
        assert "19:00" in w.latest.items[0].at
        assert t.poll()
        session = {"slack_watch": w, "state": w.latest, "instance_id": t.uid}
        cards = [n for n in slack_cards.panel(session, morning)["notices"] if n.get("card")]
        assert len(cards) == 2
        card_id = next(n["card"]["card_id"] for n in cards if "20:00" in n["summary"])
    if failure != "lost_trip":
        assert _approve_slack(t, session, card_id).status_code == 200
    t.restart()
    assert trip(t.c)["slack"]["remembered"]
    revived = t.watch()
    assert "20:00" in revived.latest.items[0].at
    assert t.poll()
    notices = slack_cards.panel({"slack_watch": revived, "state": revived.latest}, morning)["notices"]
    assert len(notices) == 1 and "13:00" in notices[0]["summary"] and notices[0]["card"]
