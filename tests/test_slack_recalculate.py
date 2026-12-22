"""#230 Slack 합의와 약속 승인, 이동편 승인을 구분한다."""

from copy import deepcopy
from datetime import datetime
from threading import Event

import pytest
from fastapi.testclient import TestClient

from reroute import api
from reroute.pipeline import slack, slack_source, slack_watch
from reroute.tools.loader import load_scenario_inputs
from reroute.types import Proposal


@pytest.fixture
def room(monkeypatch):
    for key in ("SUPABASE_URL", "SUPABASE_PUBLISHABLE_KEY", "REROUTE_SLACK_LIVE"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("REROUTE_MODE", "cached")
    monkeypatch.setattr(api.tools_read, "_RECORDS", {})
    session = {"personalized": True}
    monkeypatch.setattr(api, "_S", session)
    state, events = api.load_scenario_inputs("S1")
    apt = next(i for i in state.items if i.id == "APT-1")
    apt.at, apt.location = "2027-05-24T22:00:00+09:00", "해솔 스테이 정문"
    state.plan = ["FLT-1", "CAR-1", "HTL-1", "APT-1", "TKT-1"]
    state.legs.append({"from": "HTL-1", "to": apt.id, "travel_min": 0})
    state.traveler.update(max_extra_cost=10000, max_transfers=1)
    monkeypatch.setattr(api, "load_scenario_inputs", lambda sid: (state, events))
    api._initialize(session, "S1", None)
    watch = session["slack_watch"] = slack_watch.Watch()
    watch.channel = slack_source.Channel("C123", "그룹 DM", live=True)
    watch.signal = Event()
    watch.started_at = session["scenario_time"]
    watch.generation = "test"
    messages = [("A", "저녁 약속 10시 반으로 미룰까?"), ("B", "싫어"), ("C", "좋아"), ("B", "그래 ㅇㅋ")]
    timestamp = int(datetime.fromisoformat("2027-05-24T19:10:00+09:00").timestamp())

    def read(channel, trip, cursor, start, signal, since, *, verified=None):
        assert channel.id == "C123"
        n = cursor or 0
        if verified is not None:
            verified.update(f"SLK-{timestamp + i * 60}.000001" for i in range(n))
        batch = [{"ts": f"{timestamp + i * 60}.000001", "user": f"U{who}", "text": text}
                 for i, (who, text) in enumerate(messages[n:n + 1], n)]
        return slack.to_events(batch, channel.id, trip), n + len(batch)

    monkeypatch.setattr(slack_source, "read", read)
    with TestClient(api.app) as client:
        for index in range(len(messages)):
            assert watch.refresh_before_approval(state)
            shown = client.get("/slack/watch").json()["notices"]
            assert apt.at.endswith("22:00:00+09:00") and not session["state"].proposals
            if not shown:  # 합의 전 제안(대답 없음·반대·엇갈림)은 화면에서 침묵한다. 마지막 동의 뒤에는 보인다
                assert index < len(messages) - 1
                continue
            notice = shown[0]
            assert index >= 2 or "card" not in notice
        yield client, notice["card"]["card_id"], messages


def confirm(client, card, ok=True):
    return client.post("/chat/confirm", json={"card_id": card, "ok": ok})


@pytest.mark.parametrize("private", [False, True])
def test_no_route_then_slack_approval_then_separate_transport_approval(room, private):
    client, card, _ = room
    if private:
        # 저장소 없이도 개인 여행의 원문·선호 검증 경로와 여행별 카드 서명을 함께 거친다.
        api._S.update(instance_id="00000000-0000-4000-8000-000000000001", shared={}, shared_revision=0,
                      overrides=set(), finished_at=None)
        assert confirm(client, card).status_code == 409
        card = client.get("/slack/watch").json()["notices"][0]["card"]["card_id"]
    original = api._S["steps"][0]["shown"]
    assert "APT-1" not in original["impact"]["at_risk"]
    assert not any(a["pass"] for a in original["alternatives"])
    assert "10분 지각" in next(a["reason"] for a in original["alternatives"] if a["id"] == "ALT-LIMO")
    response = confirm(client, card)
    assert response.status_code == 200
    data = response.json()
    assert data["llm_calls"] == 0 and not data["trip"]["vendor_requests"]
    for fact in ("22:00 → 22:30", "리무진 버스", "새로", "5,500원", "22:10", "20분 여유", "별도로 승인"):
        assert fact in data["reply"]
    assert "이동 시간이 반영되지 않아" not in data["reply"]
    assert not api._S["unavailable"]
    proposal, = api._S["state"].proposals
    assert proposal.status == "pending_approval" and proposal.alternative_id == "ALT-LIMO"
    assert data["trip"]["steps"][0]["shown"]["proposal_id"] == proposal.proposal_id
    alert, = api.alerts.opened(data["trip"]["alerts"])
    assert alert["proposal_id"] == proposal.proposal_id and alert["cta"] == "alternatives"
    transport = data["trip"]["chat"][-1]["card"]
    assert transport["action"] == {"type": "user_approved", "proposal_ref": proposal.proposal_id}
    assert transport["travel"]["cost"] == 5500 and proposal.proposal_id not in data["reply"]
    assert confirm(client, card).status_code == 404
    assert len(api._S["state"].schedule_log) == len(api._S["state"].proposals) == 1
    assert not any(getattr(i, "vendor_status", None) == "waiting" for i in api._S["state"].items)
    assert confirm(client, transport["card_id"]).status_code == 200
    assert api._S["state"].proposals[0].status == "approved"
    assert not api.alerts.opened(api._S["alerts"])
    assert confirm(client, transport["card_id"]).status_code == 404
    approval = {"proposal_id": proposal.proposal_id}
    # 차단된 재요청도 이벤트 기록에는 남지만 일정·제안·업체 요청은 바뀌지 않는다.
    approved = api._S["state"].model_dump(exclude={"notified"})
    assert client.post("/approve", json=approval).status_code == 409
    assert api._S["state"].model_dump(exclude={"notified"}) == approved


@pytest.fixture
def approved_limo(room):
    client, card, _ = room
    trip = confirm(client, card).json()["trip"]
    assert confirm(client, trip["chat"][-1]["card"]["card_id"]).is_success
    proposal, = api._S["state"].proposals
    assert proposal.status == "approved" and proposal.alternative_id == "ALT-LIMO"
    return room


@pytest.mark.parametrize("channel", ["chat", "slack"])
def test_earlier_meeting_warns_before_and_after_without_replacing_approved_ride(approved_limo, channel):
    client, _, messages = approved_limo
    state = api._S["state"]
    before = state.model_dump()
    if channel == "chat":
        card = client.post("/chat", json={"text": "약속 30분 당겨줘"}).json()["card"]
        preview = card["text"]
    else:
        messages.append(("A", "저녁 약속 22시로 확정"))
        assert api._S["slack_watch"].refresh_before_approval(state)
        card = client.get("/slack/watch").json()["notices"][0]["card"]
        preview = card["impact"]
    assert api._S["state"].model_dump() == before
    for fact in ("리무진 버스", "22:10", "10분 지각"):
        assert fact in preview
    response = confirm(client, card["card_id"])
    assert response.is_success
    data = response.json()
    for fact in ("22:30 → 22:00", "리무진 버스", "22:10", "10분 지각"):
        assert fact in data["reply"]
    assert "card" not in data["trip"]["chat"][-1]
    current = api._S["state"]
    assert current.model_dump()["proposals"] == before["proposals"]
    assert data["trip"]["vendor_requests"] == before.get("vendor_requests", [])
    assert next(i for i in current.items if i.id == "CAR-1") == next(i for i in state.items if i.id == "CAR-1")


@pytest.mark.parametrize("minutes, expected", [(0, "정각"), (5, "5분 지각"), (None, "확인 필요")])
def test_approved_ride_includes_hotel_to_meeting_leg(approved_limo, minutes, expected):
    client, _, _ = approved_limo
    state = api._S["state"]
    next(leg for leg in state.legs if leg["from"] == "HTL-1" and leg["to"] == "APT-1")["travel_min"] = minutes
    card = client.post("/chat", json={"text": "약속 22시 10분으로 바꿔줘"}).json()["card"]
    assert expected in card["text"]
    assert ("지각" in card["text"]) == (minutes == 5)


@pytest.mark.parametrize("case", ["이전 운항 통지", "다른 여행", "다른 운항일", "다른 항공편"])
def test_approved_ride_must_match_current_flight_notice(approved_limo, case):
    client, _, _ = approved_limo
    state = api._S["state"]
    original = next(n for n in state.notified if n["event_id"] == state.proposals[0].source_event_id)
    if case == "이전 운항 통지":
        corrected = deepcopy(original)
        corrected["event_id"] = "corrected"
        corrected["key"]["after"] = "2027-05-24T20:35:00+09:00"
        state.notified.append(corrected)
    else:
        original["key"].update({"다른 여행": {"trip_id": "other"}, "다른 운항일": {"flight_date": "2027-05-25"},
                                "다른 항공편": {"flight": "KE0001"}}[case])
    card = client.post("/chat", json={"text": "약속 30분 당겨줘"}).json()["card"]
    assert "리무진" not in card["text"] and "확인해 주세요" in card["text"]


@pytest.mark.parametrize("case", ["거절", "번복", "조회 실패", "일정 버전 변경"])
def test_no_recalculation_when_not_applied(room, case, monkeypatch):
    client, card, messages = room
    if case == "번복":
        messages.append(("A", "원래대로 하자"))
    elif case == "조회 실패":
        def fail(*args, **kwargs):
            raise slack_source.ReadError("요청 제한", 60)

        monkeypatch.setattr(slack_source, "read", fail)
    elif case == "일정 버전 변경":
        next(i for i in api._S["state"].items if i.id == "APT-1").revision += 1
    monkeypatch.setattr(api, "_recalculate", lambda *args: pytest.fail("미승인 일정 재계산"))
    before, steps = api._S["state"].model_dump(), deepcopy(api._S["steps"])
    result = confirm(client, card, case != "거절")
    assert result.status_code == (200 if case == "거절" else 409)
    assert api._S["state"].model_dump() == before and api._S["steps"] == steps


@pytest.mark.parametrize("case", ["재확인", "거절"])
def test_new_transport_card_can_be_refused_or_invalidated(room, case):
    client, card, _ = room
    trip = confirm(client, card).json()["trip"]
    transport = trip["chat"][-1]["card"]
    if case == "재확인":
        api._S["state"].traveler["max_extra_cost"] = 3000
        assert confirm(client, transport["card_id"]).status_code == 404
    else:
        assert confirm(client, transport["reject_card_id"]).status_code == 200
        assert api._S["state"].proposals[0].status == "rejected"
        assert confirm(client, transport["card_id"]).status_code == 404
    assert api._S["state"].schedule_log == trip["schedule_log"]
    assert not any(getattr(i, "vendor_status", None) == "waiting" for i in api._S["state"].items)


def test_newer_flight_correction_cannot_revive_a_hidden_route(room):
    client, card, _ = room
    _, events = load_scenario_inputs("S4")
    correction = api._process(api._S, events[-1])
    assert correction.decision == "silent_no_impact"
    assert confirm(client, card).status_code == 409
    updated = client.get("/slack/watch").json()["notices"][0]["card"]["card_id"]
    result = confirm(client, updated)
    assert result.status_code == 200 and "22:30" in result.json()["reply"]
    assert not api._S["state"].proposals
    assert "리무진" not in result.json()["reply"]


def test_only_pending_proposals_on_affected_trip_are_replaced(room):
    client, card, _ = room
    session = api._S
    session["state"].traveler["max_extra_cost"] = 50000
    api._recalculate(session)
    state = session["state"]
    old, = state.proposals
    foreign = Proposal(proposal_id="other", alternative_id="ALT-TAXI", source_event_id="other-event")
    waiting = Proposal(proposal_id="waiting", alternative_id="ALT-TAXI", status="approved", source_event_id="done")
    state.proposals.extend([foreign, waiting])
    session["events"]["other-event"] = session["events"][old.source_event_id].model_copy(
        update={"event_id": "other-event", "trip_id": "other-trip"})
    session["steps"].append({**deepcopy(session["steps"][0]), "after_event": "other-event"})
    other_step = deepcopy(session["steps"][-1])
    session["alerts"].append({**session["alerts"][-1], "id": "ALR-other", "event_id": "other-event"})
    session["cards"] = {p.proposal_id: {"action": {"type": "user_approved", "proposal_ref": p.proposal_id}}
                        for p in (old, foreign)}
    rental = next(i for i in state.items if i.id == "CAR-1")
    rental.vendor_status, rental.vendor_proposal_id = "waiting", waiting.proposal_id
    state.vendor_requests = [{"item_id": rental.id, "simulated": True, "text": "기존 문의"}]
    assert confirm(client, card).status_code == 200
    current = session["state"]
    assert next(i for i in current.items if i.id == rental.id) == rental
    assert current.vendor_requests == state.vendor_requests
    assert session["steps"][-1] == other_step and list(session["cards"]) == ["other"]
    assert foreign in current.proposals and waiting in current.proposals
    assert next(a for a in session["alerts"] if a["id"] == "ALR-other")["status"] == "open"
    assert "card" not in session["chat"][-1]
    assert next(p for p in current.proposals if p.proposal_id == old.proposal_id).status == "withdrawn"
    assert confirm(client, old.proposal_id).status_code == 404


def test_agreed_change_is_asked_once_in_routie_chat(room):
    import time

    client, card, _ = room
    for _ in range(100):
        if client.get("/slack/watch").json().get("asked"):
            break
        time.sleep(0.02)
    chat = client.get("/trip").json()["chat"]
    asks = [m for m in chat if (m.get("card") or {}).get("card_id") == card]
    assert len(asks) == 1
    assert asks[0]["text"].startswith("대화를 보니") and "동행자" not in asks[0]["text"]
    assert asks[0]["card"]["buttons"] == ["앱 일정에 반영", "그대로 두기"]
    client.get("/slack/watch")
    assert len([m for m in client.get("/trip").json()["chat"] if (m.get("card") or {}).get("card_id") == card]) == 1
    assert confirm(client, card).is_success
