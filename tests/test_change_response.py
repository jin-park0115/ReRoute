"""#354 실제 Deep Agent 그래프와 각본 모델. 승인·업체 요청은 실행하지 않는다."""
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from conftest import ScriptedModel, _call
from test_slack_cards import _storm_room
from test_trip_memory import (  # noqa: F401
    _add_gmail_appointment,
    _changes,
    background_mail,
    db,
    gmail,
    personal_inbox,
    start,
    trip,
)

from reroute import api, trip_memory
from reroute.agent import change_response as response
from reroute.pipeline.booking_sync import Notice, Suggestion
from reroute.tools.loader import load_scenario_inputs


@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    monkeypatch.setenv("REROUTE_RESPONSE_AGENT", "1")
    monkeypatch.delenv("REROUTE_CHAT_LIVE", raising=False)
    monkeypatch.setattr(api, "_USED", {"day": None, "calls": 0})


def scripted(monkeypatch, picks, inspect=None, *, before=None):
    history = []

    class Model(ScriptedModel):
        def _generate(self, messages, *args, **kwargs):
            if not history and before:
                before()
            history.append(str(messages))
            return super()._generate(messages, *args, **kwargs)

    def model(mode, **kw):
        assert mode == "replay" and kw["cache"] is False and kw["max_retries"] == 0
        numbers = [n for n, _, _ in picks] if inspect is None else inspect
        script = [_call("read_changes"), _call("inspect_options", {"numbers": numbers}, i="2"),
                  _call("ResponsePlan", {"picks": [{"number": n, "evidence": f"{n}-{kind}", "action": action}
                                                   for n, kind, action in picks]}, i="3")]
        return Model(messages=iter(script))

    monkeypatch.setattr(api, "_mode", lambda _: "replay")
    monkeypatch.setattr(api.agent, "make_model", model)
    return history


def request(c, panel, action="review", consent=True):
    return c.post("/trip/response", json={"key": panel["key"], "action": action, "consent": consent})


@pytest.mark.parametrize("quota", [2, 5])
def test_default_tools_cannot_start_unmetered_work(monkeypatch, quota):
    from reroute.agent import routie

    offered = set()
    reserved = []

    class Model(ScriptedModel):
        def bind_tools(self, tools, **kwargs):
            offered.update(routie._tool_name(t) for t in tools)
            return self

    def reserve():
        if len(reserved) >= quota:
            return False
        reserved.append(1)
        return True

    script = [_call("task", {"description": "확인", "subagent_type": "general-purpose"})]
    script.extend(_call("read_changes", i=str(i)) for i in range(2, 12))
    monkeypatch.setattr(api.agent, "make_model", lambda *a, **kw: Model(messages=iter(script)))
    result = response.run([response.Signal("weather", "비", "a", ("verify",))], 5, reserve)
    assert result["calls"] == len(reserved) <= quota
    assert offered == {"read_changes", "inspect_options", "ResponsePlan"}
    assert result["status"] == "hold"


@pytest.mark.parametrize("quota", [2, 8])
def test_allowed_tool_loop_stops_at_lower_limit(monkeypatch, quota):
    reserved = []

    def reserve():
        if len(reserved) >= quota:
            return False
        reserved.append(1)
        return True

    script = [_call("read_changes", i=str(i)) for i in range(10)]
    monkeypatch.setattr(api.agent, "make_model", lambda *a, **kw: ScriptedModel(messages=iter(script)))
    result = response.run([response.Signal("weather", "비", "a", ("verify",))], 10, reserve)
    assert result["calls"] == len(reserved) == min(quota, 5)
    assert result["status"] == ("retry" if quota == 2 else "hold")


def test_booking_pair_changes_key_while_reviewing(monkeypatch):
    from reroute.pipeline import booking_sync

    c, watch = _storm_room(monkeypatch, "S25")
    watch.changes.clear()
    s = api._S
    item = next(i for i in s["state"].items if i.id == "APT-1")
    notice = Notice("booking", "appointment", "예약", api._now(s), "new", reservation_id="private-new")
    old = Suggestion("update", "시각 변경", item.id, item.revision, notice=notice)
    s["booking_suggestions"] = {"same": old}
    s["cards"]["same"] = api._booking_card(old)
    panel = trip(c)["response_review"]

    def combine():
        cancel = Notice("cancel", "appointment", "취소", api._now(s), "old", reservation_id="private-old")
        assert booking_sync.pair(old, Suggestion("cancel", "취소", notice=cancel), s["state"].tz)[0] == "keep"

    history = scripted(monkeypatch, [(2, "booking", "booking")], before=combine)
    assert request(c, panel).status_code == 412
    latest = trip(c)["response_review"]
    assert latest["key"] != panel["key"] and latest["status"] == "available"
    assert "private-" not in str((history, latest))


def test_only_current_restore_card_includes_cancelled_item(monkeypatch):
    _, watch = _storm_room(monkeypatch, "S25")
    watch.changes.clear()
    s = api._S
    item = next(i for i in s["state"].items if i.id == "APT-1")
    item.status = "cancelled"
    restore = Suggestion("restore", "대체 예약", item.id, item.revision)
    s["booking_suggestions"] = {"restore": restore}
    s["cards"]["restore"] = api._booking_card(restore)
    rows = response.collect(s, None, api._now(s))
    assert [(r.kind, r.target) for r in rows] == [("booking", item.id)]
    item.revision += 1
    assert not response.collect(s, None, api._now(s))


@pytest.mark.parametrize("kind", ["flight_cancelled", "flight_change_unclear"])
def test_repeated_flight_numbers_keep_resolved_booking(kind):
    state, (event, *_) = load_scenario_inputs("S1")
    flight = next(i for i in state.items if i.type == "flight")
    state.items.append(flight.model_copy(update={"id": "next", "arrive": event.before + timedelta(days=1)}))
    event = event.model_copy(update={"type": kind, "after": None, "source": "email", "sender_verified": True})
    news = api._news(state, event, SimpleNamespace(decision="hold"))
    s = {"state": state, "steps": [{"news": news, "decision": "hold"}]}
    row, = response.collect(s, None, event.occurred_at)
    assert row.target == flight.id and row.kind == ("cancelled" if kind == "flight_cancelled" else "unclear")


@pytest.mark.parametrize("kind", ["cancelled", "unclear"])
@pytest.mark.parametrize("depart,arrive,expected", [
    (None, "2027-05-28T10:00:00+09:00", "ready"),
    (None, "2027-05-24T23:30:00+00:00", "hold"),  # 제주에서는 25일
    ("2027-05-25T23:30:00+09:00", "2027-05-26T00:30:00+09:00", "hold"),
    (None, None, "hold"),
])
def test_disruption_only_blocks_overlapping_weather(monkeypatch, kind, depart, arrive, expected):
    _, watch = _storm_room(monkeypatch, "S25")
    watch.changes.clear()
    s = api._S
    flight = next(i for i in s["state"].items if i.type == "flight")
    flight.arrive, flight.depart = arrive, depart
    s["steps"].append({"decision": "hold", "news": {"flight_id": flight.id, kind: True}})
    rows = response.collect(s, None, api._now(s))
    assert [r.kind for r in rows] == ["weather", kind]
    scripted(monkeypatch, [(1, "weather", "indoor")])
    assert response.run(rows, 5)["status"] == expected


def test_delayed_arrival_only_expires_stops_when_both_times_pass():
    state, (delay, *_) = load_scenario_inputs("S1")
    news = {"flight": delay.flight, "after": delay.after.isoformat()}
    session = {"state": state, "steps": [{"news": news, "decision": "intervene"}]}

    def risks(now):
        return {r.kind for r in response.collect(session, None, now)}

    # 19시 픽업, 20:30 도착, 20:45 저녁. 도착 후에도 저녁에 늦을 위험은 남는다.
    assert risks(delay.after) == {"risk_rental", "risk_appointment"}
    assert risks(delay.after + timedelta(minutes=1)) == {"risk_appointment"}
    assert not risks(delay.after + timedelta(minutes=16))


@pytest.mark.parametrize("day,expected", [(24, "hold"), (27, "ready")])
def test_unrelated_day_does_not_block_transport(monkeypatch, day, expected):
    _, watch = _storm_room(monkeypatch, "S1")
    watch.changes.clear()
    s = api._S
    appt = next(i for i in s["state"].items if i.type == "appointment")
    outdoor = appt.model_copy(update={"id": "walk", "weather_area": "애월", "outdoor": True,
                                      "at": f"2027-05-{day}T21:30:00+09:00"})
    s["state"].items.append(outdoor)
    rows = response.collect(s, None, api._now(s))
    kinds = [r.kind for r in rows]
    picks = [(kinds.index("pending") + 1, "pending", "transport")]
    if day == 24:
        picks.insert(0, (kinds.index("restricted") + 1, "restricted", "pause"))
    assert "restricted" in kinds
    scripted(monkeypatch, picks)
    assert response.run(rows, 5)["status"] == expected


def test_compare_transport_and_contact_are_independent_suggestions(monkeypatch):
    rows = [response.Signal("risk_appointment", "지각", "APT", ("contact", "verify")),
            response.Signal("pending", "택시 비교", "proposal", ("transport", "verify"))]
    scripted(monkeypatch, [(1, "risk_appointment", "contact"), (2, "pending", "transport")])
    assert response.run(rows, 5)["actions"] == [(1, "contact"), (2, "transport")]


@pytest.mark.parametrize("day,expected", [("2027-05-25", "hold"), ("2027-05-28", "ready")])
def test_transport_crossing_midnight_checks_both_days(monkeypatch, day, expected):
    rows = [response.Signal("pending", "택시 비교", "P", ("transport",), days=("2027-05-24", "2027-05-25")),
            response.Signal("cancelled", "결항", "F", ("airline",), days=(day, day))]
    scripted(monkeypatch, [(1, "pending", "transport")])
    assert response.run(rows, 5)["status"] == expected


def test_storm_alone_and_slack_hold(monkeypatch):
    c, _ = _storm_room(monkeypatch, "S28")
    view = trip(c)
    assert view["slack"]["notices"][0]["blocked"]
    panel = view["response_review"]
    before = view["items"]
    assert request(c, panel, consent=False).status_code == 422
    history = scripted(monkeypatch, [(1, "restricted", "pause")])
    result = request(c, panel).json()
    assert result["items"] == before
    assert "이동을 보류" in result["response_review"]["entries"][0]["action"]
    assert request(c, panel).json()["response_review"] == result["response_review"]
    assert len(history) == api._used_today() == 3
    assert "애월" not in str(history)
    assert request(c, panel, "dismiss").json()["response_review"]["status"] == "dismissed"
    assert request(c, panel).json()["response_review"]["status"] == "dismissed"
    assert len(history) == 3


def test_joint_flight_vendor_weather_and_slack(monkeypatch):
    c, _ = _storm_room(monkeypatch, "S25")
    s = api._S
    state = s["state"]
    flight_state, (delay, *_) = load_scenario_inputs("S1")
    flight, rental = [next(i for i in flight_state.items if i.type == kind) for kind in ("flight", "rental")]
    # S25의 비 소식과 같은 날 도착·인수하는 예약으로 맞춘다.
    flight.arrive = (delay.before + timedelta(days=1)).isoformat()
    rental.pickup_at = (datetime.fromisoformat(rental.pickup_at) + timedelta(days=1)).isoformat()
    state.items = [i for i in state.items if i.id not in (flight.id, rental.id)] + [flight, rental]
    s["steps"].append({"news": {"flight": flight.flight, "after": (delay.after + timedelta(days=1)).isoformat()},
                       "after_event": delay.event_id, "decision": "intervene", "shown": {}})
    notice = Notice("change", "rental", "비공개 업체 회신", api._now(s), "원문번호", source="vendor_reply")
    s["booking_suggestions"] = {"card": Suggestion("update", "변경", item_id=rental.id, notice=notice)}
    s["cards"]["card"] = {"action": {"type": "booking_sync"}}
    snapshot = trip(c)
    rows = response.collect(s, snapshot["slack"], api._now(s))
    kinds = [r.kind for r in rows]
    assert {"weather", "risk_rental", "slack", "vendor"} <= set(kinds)
    picks = [(kinds.index(kind) + 1, kind, action)
             for kind, action in [("vendor", "booking"), ("slack", "agreement")]]
    history = scripted(monkeypatch, picks)
    panel = snapshot["response_review"]
    result = request(c, panel).json()
    assert result["items"] == snapshot["items"] and result["schedule_log"] == snapshot["schedule_log"]
    assert result["vendor_requests"] == snapshot["vendor_requests"]
    reviewed = result["response_review"]
    assert reviewed["status"] == "ready"
    assert "업체 회신" in reviewed["entries"][0]["reason"]
    assert "Slack" in reviewed["entries"][1]["reason"]
    assert any("강수 확률" in e["reason"] and not e["action"] for e in reviewed["entries"])
    assert any("렌터카" in e["reason"] and "도착" in e["reason"] for e in reviewed["entries"])
    assert all(secret not in str(history) for secret in ("비공개", "원문번호", "애월", flight.flight, rental.id))
    s["booking_suggestions"].clear()
    assert request(c, panel).status_code == 412
    assert trip(c)["response_review"]["status"] == "available"


@pytest.mark.parametrize("said, status", [
    ("risk_appointment입니다. " + "약속을 놓칠 수 있어 동행자에게 먼저 연락하는 것이 좋습니다. " * 3, "ready"),
    ("risk_hotel", "hold"),  # 조사한 근거와 다르면 받지 않는다
])
def test_plan_survives_extra_words_around_the_evidence(monkeypatch, said, status):
    scripted(monkeypatch, [(1, said, "contact")])
    row = response.Signal("risk_appointment", "지각", "APT", ("contact", "verify"))
    assert response.run([row], 5)["status"] == status


@pytest.mark.parametrize("picks,inspect", [
    ([(1, "restricted", "indoor")], [1]),
    ([(1, "invalid", "pause")], [1]),
    ([(1, "restricted", "pause")], []),
    ([(1, "restricted", "pause")] * 2, [1]),
    ([(2, "weather", "time")], [2]),
    ([], []),
])
def test_unverified_or_unsafe_plan_is_held(monkeypatch, picks, inspect):
    scripted(monkeypatch, picks, inspect)
    result = response.run([response.Signal("restricted", "이동 금지", "a", ("pause",)),
                           response.Signal("weather", "다른 일정", "b", ("time",))], 5)
    assert result["status"] == "hold" and not result["actions"]


def test_recheck_while_planning(monkeypatch):
    c, _ = _storm_room(monkeypatch, "S25")
    panel = trip(c)["response_review"]

    def change():
        api._S["state"].items[0].revision += 1

    scripted(monkeypatch, [(1, "weather", "verify")], before=change)
    assert request(c, panel).status_code == 412
    current = trip(c)["response_review"]
    assert current["key"] != panel["key"] and current["status"] == "available"
    assert request(c, current).json()["response_review"]["status"] == "ready"


@pytest.mark.parametrize("mode", ["cached", "budget", "failure"])
def test_fallback_never_writes(monkeypatch, mode):
    c, _ = _storm_room(monkeypatch, "S28")
    panel = trip(c)["response_review"]
    if mode != "cached":
        monkeypatch.setattr(api, "_mode", lambda _: "replay")
    if mode == "budget":
        monkeypatch.setattr(api, "DAILY_LLM_CALLS", 1)

    def fail(*a, **kw):
        assert mode == "failure"
        raise TimeoutError

    monkeypatch.setattr(api.agent, "make_model", fail)
    result = request(c, panel).json()
    assert result["response_review"]["status"] == ("hold" if mode == "cached" else "retry")
    assert result["response_review"]["entries"] == panel["entries"]
    assert result["schedule_log"] == [] and api._used_today() == 0
    if mode == "failure":
        history = scripted(monkeypatch, [(1, "restricted", "pause")])
        assert request(c, panel, consent=False).status_code == 422
        assert trip(c)["response_review"]["status"] == "retry" and not history
        assert request(c, panel).json()["response_review"]["status"] == "ready"


def test_account_scope_and_revision(db, monkeypatch):  # noqa: F811
    c = start(scenario="S28")
    panel = trip(c)["response_review"]
    stranger = start("B", "S28")
    assert request(stranger, panel).status_code == 412
    history = scripted(monkeypatch, [(1, "restricted", "pause")])
    rev = c.get("/trip").headers["X-Trip-Revision"]
    before = [s["state"].model_dump() for s in trip_memory._active.values()]
    result = request(c, panel)
    assert result.headers["X-Trip-Revision"] == rev
    assert result.json()["response_review"]["status"] == "ready"
    assert before == [s["state"].model_dump() for s in trip_memory._active.values()]
    assert len(history) == 3


def test_disabled_and_no_changes(monkeypatch):
    c, _ = _storm_room(monkeypatch, "S25")
    panel = trip(c)["response_review"]
    monkeypatch.delenv("REROUTE_RESPONSE_AGENT")
    assert "response_review" not in trip(c)
    assert request(c, panel).status_code == 404
    assert response.run([], 5)["calls"] == 0


def test_personal_gmail_delay_from_actual_pipeline(background_mail, db, monkeypatch):  # noqa: F811
    monkeypatch.setattr(api, "_now", lambda s: datetime.fromisoformat("2027-01-15T09:00:00+09:00"))
    c = background_mail.client
    _add_gmail_appointment(c, db)
    assert "response_review" not in trip(c)
    gmail(c, "fake-A")
    db[1]["delay"] = "2027년 1월 15일 RR901편 도착 시각 10:40에서 12:40으로 변경"
    panel = trip(c)["response_review"]
    assert "12:10 약속" in panel["entries"][0]["reason"]
    history = scripted(monkeypatch, [(1, "risk_appointment", "contact")])
    result = request(c, panel).json()["response_review"]
    assert result["status"] == "ready" and "문의" in result["entries"][0]["action"]
    assert all(v not in str(history) for v in ("점심", "RR901", "12:10", "12:40", "fake-A"))

    # 약속이 지났어도 도착 전이면 남기고, 둘 다 지나면 재검토 대상에서 뺀다.
    monkeypatch.setattr(api, "_now", lambda s: datetime.fromisoformat("2027-01-15T12:20:00+09:00"))
    assert trip(c)["response_review"]["key"] == panel["key"]
    monkeypatch.setattr(api, "_now", lambda s: datetime.fromisoformat("2027-01-17T09:00:00+09:00"))
    assert "response_review" not in trip(c)
    assert request(c, panel).status_code == 412


def test_delayed_ticket_can_be_reviewed_without_sending_booking_details(background_mail, db, monkeypatch):  # noqa: F811
    monkeypatch.setattr(api, "_now", lambda s: datetime.fromisoformat("2027-01-15T09:00:00+09:00"))
    c = background_mail.client
    archive = db[0][c.headers["X-Trip-Id"]]["itinerary"]
    archive["items"].append({"id": "USR-1", "type": "ticket", "name": "비공개 공연",
                             "at": "2027-01-15T12:10:00+09:00"})
    trip_memory._active.clear()
    assert "response_review" not in trip(c)
    gmail(c, "fake-A")
    db[1]["delay"] = "2027년 1월 15일 RR901편 도착 시각 10:40에서 12:40으로 변경"
    panel = trip(c)["response_review"]
    assert "12:10 입장" in panel["entries"][0]["reason"]
    history = scripted(monkeypatch, [(1, "risk_ticket", "contact")])
    result = request(c, panel).json()["response_review"]
    assert result["status"] == "ready" and "문의" in result["entries"][0]["action"]
    assert all(v not in str(history) for v in ("비공개 공연", "USR-1", "RR901", "12:10", "12:40"))


def test_slack_alone_and_decline(monkeypatch):
    c, _ = _storm_room(monkeypatch, "S25")
    api._S["state"].notified.clear()
    view = trip(c)
    card = view["slack"]["notices"][0]["card"]["card_id"]
    panel = view["response_review"]
    history = scripted(monkeypatch, [(1, "slack", "agreement")])
    assert request(c, panel).json()["response_review"]["status"] == "ready"
    assert all(v not in str(history) for v in ("동행자B", "애월", "8시로 하자", card))
    outcome = c.post("/chat/confirm", json={"card_id": card, "ok": False})
    assert outcome.is_success and "response_review" not in trip(c)
    assert request(c, panel).status_code == 412
    assert trip(c)["items"] == view["items"]


def test_rejected_while_tool_running(monkeypatch):
    c, _ = _storm_room(monkeypatch, "S28")
    panel = trip(c)["response_review"]

    def reject():
        assert request(c, panel).json()["response_review"]["status"] == "running"
        assert request(c, panel, "dismiss").is_success

    history = scripted(monkeypatch, [(1, "restricted", "pause")], before=reject)
    assert request(c, panel).status_code == 412
    assert trip(c)["response_review"]["status"] == "dismissed" and len(history) == 3


def test_same_item_uses_one_action(monkeypatch):
    rows = [response.Signal("weather", "비", "same", ("indoor", "time", "verify")),
            response.Signal("slack", "시간 변경", "same", ("agreement",))]
    for picks in [[(1, "weather", "time")], [(1, "weather", "verify"), (2, "slack", "agreement")]]:
        scripted(monkeypatch, picks)
        assert response.run(rows, 5)["status"] == "hold"


def test_weather_agent_can_select_verified_time_alternative(monkeypatch):
    c, watch = _storm_room(monkeypatch, "S25")
    watch.changes.clear()
    panel = trip(c)["response_review"]
    scripted(monkeypatch, [(1, "weather", "time")])
    review = request(c, panel).json()["response_review"]
    assert review["status"] == "ready"
    assert "시간 변경" in review["entries"][0]["action"]


@pytest.mark.parametrize("enabled,missing,calls", [(False, False, 0), (True, True, 0), (True, False, 3)])
def test_public_chat_quota_per_call(db, monkeypatch, enabled, missing, calls):  # noqa: F811
    c = start(scenario="S28")
    panel = trip(c)["response_review"]
    history = scripted(monkeypatch, [(1, "restricted", "pause")])
    monkeypatch.setattr(api, "_mode", lambda _: "cached")
    monkeypatch.setattr(api, "resolve_mode", lambda: SimpleNamespace(mode="replay"))
    monkeypatch.setenv("REROUTE_CHAT_LIVE", "1" if enabled else "0")
    db[1]["no_budget_table"] = missing
    result = request(c, panel).json()["response_review"]
    assert result["status"] == ("ready" if calls else "retry" if missing else "hold")
    assert len(history) == api._used_today() == db[1].get("budget", 0) == calls


@pytest.mark.parametrize("budget,remaining", [("daily", 0), ("daily", 2), ("db", 0), ("db", 2)])
def test_retry_same_changes_after_budget_reset(db, monkeypatch, budget, remaining):  # noqa: F811
    c = start(scenario="S28")
    panel = trip(c)["response_review"]
    history = scripted(monkeypatch, [(1, "restricted", "pause")])
    monkeypatch.setattr(api, "_mode", lambda _: "cached")
    monkeypatch.setattr(api, "resolve_mode", lambda: SimpleNamespace(mode="replay"))
    monkeypatch.setenv("REROUTE_CHAT_LIVE", "1")
    api._used_today()
    if budget == "daily":
        api._USED["calls"] = api.DAILY_LLM_CALLS - remaining
    else:
        db[1]["budget"] = api.DAILY_LLM_CALLS - remaining
    first = request(c, panel).json()["response_review"]
    assert first["status"] == "retry" and first["entries"] == panel["entries"]
    assert len(history) == remaining
    assert api._used_today() == (api.DAILY_LLM_CALLS if budget == "daily" else remaining)
    assert db[1].get("budget", 0) == (api.DAILY_LLM_CALLS if budget == "db" else remaining)
    api._USED["calls"] = db[1]["budget"] = 0
    assert request(c, panel, consent=False).status_code == 422
    assert trip(c)["response_review"]["status"] == "retry" and len(history) == remaining
    assert request(c, panel).json()["response_review"]["status"] == "ready"
    assert len(history) == remaining + 3 and api._used_today() == db[1]["budget"] == 3


def test_gap_closed_at_same_time_clears_old_check(background_mail, db, monkeypatch):  # noqa: F811
    """#355 앞 공지로 연결이 완성돼도 마지막 도착 시각 자체는 같을 수 있다."""
    from reroute import gmail_watch as watch

    monkeypatch.setattr(api, "_now", lambda s: datetime.fromisoformat("2027-01-15T09:00:00+09:00"))
    g = background_mail
    _add_gmail_appointment(g.client, db)
    trip(g.client)
    assert g.client.post("/gmail/watch", headers=g.headers).is_success
    watch.drain()
    for name, before, after in [("a", "10:40", "20:40"), ("c", "22:30", "20:40"), ("b", "20:40", "22:30")]:
        _changes(g, (name, before, after))
        g.signal()
        watch.drain()
        view = trip(g.client)
        reasons = [entry["reason"] for entry in view["response_review"]["entries"]]
        assert ("도착 시각 확인 필요" in reasons) == (name == "c")
    assert "20:40" in view["gmail_monitor"]["notice"]["after"]
    assert any("12:10 약속" in reason for reason in reasons)
