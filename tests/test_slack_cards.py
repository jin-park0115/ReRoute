"""Slack 제안은 앱에 직접 반영하지 않는다. 승인할 때 근거와 일정이 모두 같아야 한다."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from threading import Event

import pytest
from fastapi.testclient import TestClient

from reroute import api
from reroute.pipeline import slack_source, slack_watch

AT = "2027-05-24T20:00:00+09:00"
LATER = "2027-05-24T21:00:00+09:00"


def change(watch, key="a", **values):
    watch.changes.append({"event_id": key, "item_id": "APT-1", "item": "친구와 저녁 약속",
                          "change": "changed", "after": AT, "status": "confirmed", **values})
    watch.proofs[key] = {"source": f"C123/{key}", "at": datetime.fromisoformat("2027-05-24T14:02:00+09:00"),
                         "alias": "동행자B", "quote": "8시로 하자"}


@pytest.fixture
def room(monkeypatch):
    for name in ("SUPABASE_URL", "SUPABASE_PUBLISHABLE_KEY", "REROUTE_SLACK_LIVE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("REROUTE_MODE", "cached")
    monkeypatch.setattr(api, "_S", {})
    with TestClient(api.app) as client:
        assert client.post("/reset", json={"scenario_id": "S1"}).is_success
        watch = api._S["slack_watch"] = slack_watch.Watch()
        watch.channel = slack_source.Channel("C123", "제주여행")
        watch.generation = "start"
        watch.signal = Event()
        monkeypatch.setattr(api.chat, "reply", lambda *a: pytest.fail("모델 경로 호출"))
        monkeypatch.setattr(api.agent, "run", lambda *a: pytest.fail("모델 경로 호출"))
        yield client, watch


def notice(client):
    r = client.get("/slack/watch")
    assert r.is_success
    (current,) = r.json()["notices"]
    return current


def confirm(client, card, ok=True):
    return client.post("/chat/confirm", json={"card_id": card, "ok": ok})


def test_preview_then_approve_once(room):
    c, w = room
    change(w)
    original = api._S["state"].model_dump()
    card = notice(c)["card"]
    assert card["impact"] and notice(c)["card"] == card
    assert c.get("/trip").json()["slack"]["notices"][0]["card"] == card
    assert c.post("/chat/confirm", json={"card_id": card["card_id"]}).status_code == 422
    assert original == api._S["state"].model_dump()
    result = confirm(c, card["card_id"]).json()
    assert result["llm_calls"] == 0
    assert result["trip"]["schedule_log"] == [
        {"item_id": "APT-1", "before": "2027-05-24T20:45:00+09:00", "after": AT}]
    assert notice(c)["summary"] == "Slack 20:00 / 앱 20:00"
    assert notice(c)["resolution"] == "applied" and "card" not in notice(c)
    assert confirm(c, card["card_id"]).status_code == 404
    assert len(c.get("/trip").json()["schedule_log"]) == 1


def test_one_winner_for_concurrent_clicks(room):
    c, w = room
    change(w)
    card = notice(c)["card"]["card_id"]
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: confirm(c, card).status_code, range(2)))
    assert sorted(results) == [200, 404]
    assert len(c.get("/trip").json()["schedule_log"]) == 1


def test_decline_survives_repeat_but_allows_new_time(room):
    c, w = room
    change(w)
    assert confirm(c, notice(c)["card"]["card_id"], False).is_success
    change(w, "again")
    assert "card" not in notice(c) and notice(c)["resolution"] == "declined"
    assert "/ 앱 20:45" in notice(c)["summary"]
    assert not c.get("/trip").json()["schedule_log"]
    change(w, "later", after=LATER)
    assert "card" in notice(c) and "21:00" in notice(c)["summary"]
    change(w, "new-consensus", after=AT)
    assert "card" in notice(c) and "20:00" in notice(c)["summary"]


@pytest.mark.parametrize("reason", [
    "revision", "overlap", "must_keep", "correction", "withdrawal", "channel", "generation",
    "stopped", "missing", "cancelled", "error", "edited", "conflict", "trip",
])
def test_stale_approval_never_writes(room, reason):
    c, w = room
    change(w)
    card = notice(c)["card"]["card_id"]
    state = api._S["state"]
    if reason == "revision":
        next(i for i in state.items if i.id == "APT-1").revision += 1
    elif reason == "overlap":
        next(i for i in state.items if i.type == "ticket").at = AT
    elif reason == "must_keep":
        state.traveler["must_keep"].append("APT-1")
    elif reason == "correction":
        change(w, "b", after=LATER)
    elif reason == "withdrawal":
        change(w, "b", status="clue", why="제안을 거둠")
    elif reason == "channel":
        w.channel = slack_source.Channel("C456", "공항픽업")
    elif reason == "generation":
        w.generation = "restart"
    elif reason == "stopped":
        w.stop()
    elif reason == "missing":
        w.proofs.clear()
    elif reason == "cancelled":
        change(w, "b", change="cancelled", after=None)
    elif reason == "error":
        w.error = "연결 중단"
    elif reason == "edited":
        w.proofs["a"]["source"] = "C123/new"
    elif reason == "conflict":
        w.proofs["a"]["ambiguous"] = True
    elif reason == "trip":
        state.trip_id = "different"
    original = state.model_dump()
    r = confirm(c, card)
    assert r.status_code == 409 and "적용하지" in r.json()["reply"]
    assert api._S["state"].model_dump() == original
    assert not r.json()["trip"]["schedule_log"]


@pytest.mark.parametrize("status", ["proposed", "clue"])
def test_unconfirmed_never_gets_a_card(room, status):
    c, w = room
    change(w, status=status)
    assert "card" not in notice(c)


@pytest.mark.parametrize(("target", "reason"), [
    ("CAR-1", "업체"), ("FLT-1", "업체"), ("HTL-1", "업체"), ("TKT-1", "업체"), ("APT-1", "꼭 지킬"),
])
def test_protected_cancellation(room, target, reason):
    c, w = room
    api._S["state"].traveler["must_keep"].append("APT-1")
    change(w, change="cancelled", item_id=target, after=None)
    report = notice(c)
    assert reason in report["blocked"] and "card" not in report
    assert not c.get("/trip").json()["vendor_requests"]


@pytest.mark.parametrize("ok", [True, False])
def test_cancel_only_personal_appointment(room, ok):
    c, w = room
    change(w, change="cancelled", after=None)
    r = confirm(c, notice(c)["card"]["card_id"], ok)
    assert r.status_code == 200 and r.json()["llm_calls"] == 0
    item = next(i for i in r.json()["trip"]["items"] if i["id"] == "APT-1")
    assert (item["status"] == "cancelled") == ok
    assert bool(r.json()["trip"]["schedule_log"]) == ok
    assert "card" not in notice(c)


def test_new_appointment_is_linked_and_not_repeated(room):
    c, w = room
    new = {"item_id": None, "item": "공항 카페", "change": "new", "after": "2027-05-25T10:00:00+09:00"}
    change(w, **new)
    assert "미등록" in notice(c)["summary"]
    r = confirm(c, notice(c)["card"]["card_id"])
    assert r.is_success and "앱 10:00" in notice(c)["summary"]
    assert "앱 10:00" in c.post("/chat", json={"text": "슬랙에서 카페 몇 시?"}).json()["reply"]
    change(w, "repeat", **new)
    assert "card" not in notice(c)
    assert len([i for i in r.json()["trip"]["items"] if i.get("name") == "공항 카페"]) == 1


def test_overlap_and_late_risk(room):
    c, w = room
    ticket = next(i for i in api._S["state"].items if i.type == "ticket")
    change(w, after=ticket.at)
    assert "겹쳐" in notice(c)["blocked"] and "card" not in notice(c)
    change(w, "b", after=AT)
    assert "지각 위험" in notice(c)["card"]["impact"]
