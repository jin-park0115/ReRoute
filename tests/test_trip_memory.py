"""Supabase 요청 경계만 대체한다. 사용자 상태, 카드, 추천·삭제는 실제 경로를 지난다."""

from collections import OrderedDict
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient

from reroute import api, trip_memory
from reroute.agent import chat, tools_read


@pytest.fixture
def db(monkeypatch):
    monkeypatch.setenv("SUPABASE_URL", "https://example.supabase.co")
    monkeypatch.setenv("SUPABASE_PUBLISHABLE_KEY", "sb_publishable_test")
    monkeypatch.setenv("REROUTE_MODE", "cached")
    monkeypatch.setattr(trip_memory, "_active", OrderedDict())
    owners = {"Bearer A": str(uuid4()), "Bearer B": str(uuid4())}
    rows = {}
    flags = {"fail": False, "conflict": False}

    def request(method, url, *, headers, params=None, json=None, **kwargs):
        assert headers["apikey"] == "sb_publishable_test"
        owner = owners.get(headers["Authorization"])
        if not owner:
            return httpx.Response(401)
        if url.endswith("/auth/v1/user"):
            return httpx.Response(200, json={"id": owner})
        assert url.endswith("/rest/v1/trip_memory")
        if method == "POST":
            uid = str(uuid4())
            rows[uid] = dict(id=uid, user_id=owner, revision=0, **json)
            return httpx.Response(201, json=[rows[uid]])
        row = rows.get(params["id"].removeprefix("eq."))
        assert params["user_id"] == f"eq.{owner}"
        if not row or row["user_id"] != owner:
            return httpx.Response(200, json=[])
        if method == "PATCH":
            if flags["fail"]:
                raise httpx.ConnectError("private failure")
            if flags["conflict"] or params["revision"] != f"eq.{row['revision']}":
                return httpx.Response(200, json=[])
            assert json["revision"] == row["revision"] + 1
            row.update(json)
        return httpx.Response(200, json=[row])

    monkeypatch.setattr(httpx, "request", request)
    # 테스트용 모델은 첫 소식에만 사용한다. 챗봇은 유료 호출 없이 규칙으로 해석한다.
    monkeypatch.setattr(chat, "interpret", lambda t, state, mode, now: (chat.by_rules(t, state, now), "rules", 0))
    return rows, flags


def start(user="A"):
    c = TestClient(api.app, headers={"Authorization": f"Bearer {user}"})
    r = c.post("/reset", json={"scenario_id": "S5"})
    assert r.status_code == 200, r.text
    c.headers["X-Trip-Id"] = r.json()["instance_id"]
    return c


def trip(c):
    r = c.get("/trip")
    assert r.status_code == 200, r.text
    return r.json()


def reject(c, pid):
    return c.post("/reject", json={"proposal_id": pid, "reason": "cost_over", "chosen_instead": "ALT-LIMO"})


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
        trip_memory._active.clear()  # 새 서버에서는 DB의 설정과 거절 기록만 남는다.
        assert reject(c, pid).status_code == 412
        assert trip(c)["options"]["max_extra_cost"] == 45000
        assert reject(c, pid).status_code == 404
    assert trip(c)["proposals"][0]["alternative_id"] == "ALT-LIMO"
    assert trip(c)["chat"] == []
    assert trip(start())["preferences_log"] == []
    assert trip(c)["preferences_log"][-1]["count"] == 2
    data = c.delete("/memory").json()
    assert data["options"]["max_extra_cost"] == 45000
    assert data["proposals"][0]["alternative_id"] == "ALT-TAXI"
    saved = rows[c.headers["X-Trip-Id"]]["memory"]
    assert set(saved) == {"rejections", "options", "cleared"}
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

    def probe(text, *args):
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
    assert pending["card_id"] not in str(row) and "택시로 해줘" not in str(row)
    trip_memory._active.clear()
    restored = trip(c)
    assert restored["items"] == before["items"] and restored["schedule_log"] == before["schedule_log"]
    assert not restored["chat"]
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
    assert not trip(c)["schedule_log"] and trip(c)["proposals"][0]["status"] == "pending_approval"


def test_chat_edit_and_simulated_request_restore_without_messages(db):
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
    trip_memory._active.clear()
    restored = trip(c)
    assert restored["items"] == edited["items"] and not restored["chat"]
    assert restored["vendor_requests"][0]["at"] == edited["vendor_requests"][0]["at"]
    assert restored["vendor_requests"][0]["simulated"]


def test_restore_recalculates_delay_and_rejects_malformed_saved_times(db):
    rows, _ = db
    c = start()
    assert c.post("/onboarding/done").is_success
    saved = rows[c.headers["X-Trip-Id"]]["memory"]["itinerary"]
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


def test_created_booking_trip_keeps_taste_but_has_its_own_identity(db):
    a, b = start(), start("B")
    original = a.headers["X-Trip-Id"]
    assert a.post("/options", json={"max_extra_cost": 45000}).is_success
    assert a.post("/onboarding/done").is_success
    assert reject(a, trip(a)["proposals"][0]["proposal_id"]).is_success
    hotel = next(c for c in a.get("/bookings").json()["cards"] if c["kind"] == "hotel")
    selection = {"selected": {hotel["id"]: {"deadline": "22:00"}}}
    result = a.post("/trip", json=selection)
    assert result.is_success, result.text
    new = result.json()
    assert new["scenario_id"] == "custom" and new["instance_id"] != original
    assert new["onboarded"] and new["traveler"]["max_extra_cost"] == 45000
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
    rows, _ = db
    rows[new["instance_id"]]["memory"].pop("itinerary")
    trip_memory._active.clear()
    assert a.get("/trip").status_code == 410  # 구버전 예약 여행은 재구성할 데이터가 없다
    a.headers["X-Trip-Id"] = original
    assert trip(a)["traveler"]["max_extra_cost"] == 45000


def test_reset_releases_only_own_previous_custom_trip(db):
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
        assert a.post("/chat/confirm", json={"card_id": card, "ok": True}).is_success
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
