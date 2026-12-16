"""#107 항공편 제안과 앱 일정 반영. 가짜 모델은 계산 도구의 실제 반환값을 읽는다."""

import json

import pytest
from conftest import ScriptedModel, _call
from langchain_core.messages import ToolMessage

from eval.grade import grade
from reroute.agent import agent
from reroute.gates.prefilter import gate_in
from reroute.pipeline import runner
from reroute.tools.loader import load_all_scenarios, load_scenario_inputs
from reroute.tools.timeutil import parse_aware
from reroute.types import Event, TripState


class RankedModel(ScriptedModel):
    """정답 파일과 별개로 도구가 반환한 첫 통과 후보를 고른다."""

    def _generate(self, messages, *args, **kwargs):
        last = messages[-1]
        if isinstance(last, ToolMessage) and last.name == "find_alternatives":
            rows = json.loads(last.content)
            first = next(a for a in rows if a["pass"])
            self.messages = iter([_call("AgentOutput", {
                "decision": "intervene", "alternative_id": first["id"], "reason": "모델이 추가한 999원",
            }, "3")])
        return super()._generate(messages, *args, **kwargs)


def ranked():
    return RankedModel(messages=iter([_call("propagate_delay"), _call("find_alternatives", i="2")]))


@pytest.mark.parametrize("sid", ["S8", "S9", "E18", "E19", "E20", "E21"])
def test_track_end_to_end(monkeypatch, tmp_path, sid):
    monkeypatch.setattr(agent, "make_model", lambda *args, **kwargs: ranked())
    result = runner.replay(sid, runs_dir=tmp_path)
    scenario = next(s for s in load_all_scenarios("eval" if sid.startswith("E") else "dev")
                    if s["scenario_id"] == sid)
    stats = grade(scenario, result["log"])
    assert stats["correct"] and stats["at_risk_match"], stats
    assert not stats["unsupported_claims"] and not stats["missing_required_citations"]
    state = result["final_state"]
    assert state.proposals[0].alternative_id == scenario["expected"]["recommended"]
    assert state.proposals[0].status == scenario["expected"]["proposal_status_final"]
    assert "999원" not in result["log"][0]["reason"]
    steps = json.loads(result["path"].with_suffix(".state.json").read_text(encoding="utf-8"))["steps"]
    assert len([a for a in steps[0]["shown"]["alternatives"] if a.get("flight")]) == 6
    assert steps[0]["items"][0]["flight"] == "KE1207"
    if not sid.startswith("S"):
        return
    assert result["log"][1]["llm_calls"] == 0
    assert "도착 후 이동비 별도" in result["log"][0]["reason"]
    drafts = steps[0]["shown"]["drafts"]
    assert {d["kind"] for d in drafts} == {"flight_change_request", "schedule_diff"}
    assert all("도착 후 이동비 별도" in d["text"] and "KE9002" in d["text"] for d in drafts)
    assert "필수 일정 확인 필요" in next(d["text"] for d in drafts if d["kind"] == "schedule_diff")
    flight, car = state.items[:2]
    assert not hasattr(car, "vendor_status")
    if sid == "S8":
        assert (flight.flight, flight.revision, flight.vendor_status) == ("KE9002", 2, "waiting")
        assert flight.depart.endswith("17:50:00+09:00") and flight.arrive.endswith("19:05:00+09:00")
        impact = steps[1]["shown"]["impact"]
        assert not impact["at_risk"] and impact["new_times"]["pickup_done"].endswith("20:00:00+09:00")
        assert not state.preferences_log
    else:
        assert (flight.flight, flight.revision) == ("KE1207", 1)
        assert len(state.preferences_log) == 1 and state.preferences_log[0]["chosen"] == "ALT-TAXI"
        assert all("flight" not in a for a in steps[1]["shown"]["alternatives"])
        assert all("KE9002" not in d["text"] for d in steps[1]["shown"]["drafts"])
        assert any("택시" in d["text"] for d in steps[1]["shown"]["drafts"])


def proposed(sid="S8"):
    state, (notice, answer) = load_scenario_inputs(sid)
    assert gate_in(notice, state)["pass"]
    d = agent.run(notice, state, model=ranked())
    assert d.proposal and d.proposal.alternative_id == "ALT-FLIGHT-KE9002"
    state.proposals.append(d.proposal)
    return TripState.model_validate_json(state.model_dump_json()), answer


@pytest.fixture
def flight_api(monkeypatch):
    from fastapi.testclient import TestClient

    from reroute import api

    monkeypatch.setattr(api, "_S", {})
    monkeypatch.setattr(agent, "make_model", lambda *args, **kwargs: ranked())
    return TestClient(api.app)


def test_booking_card_is_read_only_and_matches_display(flight_api):
    before = flight_api.post("/reset", json={"scenario_id": "S8"}).json()
    options = before["steps"][0]["shown"]["alternatives"]
    card, = [a["booking_card"] for a in options if "booking_card" in a]
    assert (card["flight"], card["origin"], card["destination"]) == ("KE9002", "GMP", "CJU")
    assert card["depart"] == "2027-05-24T17:50:00+09:00"
    assert card["airport_arrive"] == "2027-05-24T19:05:00+09:00"
    assert (card["passengers"], card["checked_bag"], card["seat_preference"]) == (1, True, "창가")
    assert card["extra_cost"] == 50000 and card["demo"] and card["search"]["url"].startswith("https://www.koreanair.com/")
    text = {"text": "예약 준비 카드 보여줘"}
    reply = flight_api.post("/chat", json=text).json()
    assert reply["booking_card"] == card == reply["trip"]["chat"][-1]["booking_card"]
    assert reply["card"] is reply["action"] is None and reply["llm_calls"] == 0
    for key in ("items", "proposals", "steps"):
        assert reply["trip"][key] == before[key]
    assert flight_api.post("/approve").status_code == 200
    assert flight_api.post("/chat", json=text).json()["booking_card"] == card


def test_booking_card_hidden_on_rejection_or_reset(flight_api):
    before = flight_api.post("/reset", json={"scenario_id": "S9"}).json()
    choices = before["steps"][0]["shown"]["alternatives"]
    assert all(("booking_card" in a) == (a.get("kind") == "flight" and a["pass"]) for a in choices)
    assert next(a for a in choices if a.get("flight") == "RR202")["booking_card"]["search"] is None
    assert flight_api.post("/reject", json={"chosen_instead": "ALT-TAXI"}).status_code == 200
    text = {"text": "예약준비카드"}
    assert flight_api.post("/chat", json=text).json()["booking_card"] is None
    assert flight_api.post("/reset", json={"scenario_id": "S1"}).status_code == 200
    assert flight_api.post("/chat", json=text).json()["booking_card"] is None


@pytest.mark.parametrize(("field", "value"), [("seat_preference", "통로"), ("passengers", 2), ("checked_bag", False)])
def test_booking_changed_since_preview(field, value):
    state, answer = proposed()
    state.traveler[field] = value
    assert agent.run(answer, state).decision == "hold"
    assert state.proposals[0].status == "withdrawn" and state.items[0].flight == "KE1207"


def test_booking_override_and_no_sample_leak():
    from reroute.tools.flight_booking import booking_conditions, flight_rows
    from reroute.tools.loader import _state

    state = _state({"traveler.passengers": 2, "traveler.seat_preference": "통로", "traveler.checked_bag": False})
    original = next(f for f in flight_rows() if f["flight"] == "KE1207")
    assert booking_conditions(original, state.trip_id, state.traveler) == {
        "passengers": 2, "seat_preference": "통로", "checked_bag": False,
    }
    assert not any(booking_conditions(original, "OTHER", {}).values())


def test_approval_only_changes_the_booked_day():
    state, answer = proposed()
    current = state.items[0]
    previous = current.model_copy(update={"id": "PREV", "arrive": "2027-05-23T18:00:00+09:00"})
    state.items.insert(0, previous)
    original = previous.model_dump()
    assert agent.run(answer, state).decision == "apply_approved"
    assert current.flight == "KE9002" and current.vendor_status == "waiting"
    assert previous.model_dump() == original


def test_api_approve_flight(flight_api):
    assert flight_api.post("/reset", json={"scenario_id": "S8"}).status_code == 200
    response = flight_api.post("/approve")
    data = response.json()
    assert response.status_code == 200, data["reason"]
    assert data["decision"] == "apply_approved"
    trip = data["trip"]
    flight = next(i for i in trip["items"] if i["id"] == "FLT-1")
    assert (flight["flight"], flight["vendor_status"]) == ("KE9002", "waiting")
    assert trip["proposals"][0]["status"] == "approved"
    assert not trip["preferences_log"]


@pytest.mark.parametrize(("seconds", "status"), [(0, 200), (1, 409)])
def test_api_flight_prep_boundary(flight_api, monkeypatch, seconds, status):
    from reroute import api

    # 14:12부터 기다려 17:50 출발까지 정확히 60분 남으면 승인, 1초라도 모자라면 철회.
    clock = iter([0, (2 * 60 + 38) * 60 + seconds])
    monkeypatch.setattr(api, "monotonic", lambda: next(clock))
    assert flight_api.post("/reset", json={"scenario_id": "S8"}).status_code == 200
    response = flight_api.post("/approve")
    assert response.status_code == status
    proposal = response.json()["trip"]["proposals"][0]
    assert proposal["status"] == ("approved" if status == 200 else "withdrawn")


def test_api_reject_flight_once(flight_api):
    assert flight_api.post("/reset", json={"scenario_id": "S9"}).status_code == 200
    body = {"chosen_instead": "ALT-TAXI"}
    response = flight_api.post("/reject", json=body)
    data = response.json()
    assert response.status_code == 200, data["reason"]
    assert data["decision"] == "record_rejection"
    trip = data["trip"]
    assert next(i["flight"] for i in trip["items"] if i["id"] == "FLT-1") == "KE1207"
    assert trip["proposals"][0]["status"] == "rejected"
    (row,) = trip["preferences_log"]
    assert (row["chosen"], row["count"]) == ("ALT-TAXI", 1)
    assert flight_api.post("/reject", json=body).status_code == 409
    assert flight_api.get("/trip").json()["preferences_log"] == [row]


def test_missing_notification_holds_before_proposal():
    state, (notice, _) = load_scenario_inputs("S8")
    result = agent.run(notice, state, model=ranked())
    assert result.decision == "hold" and not result.proposal and not result.drafts
    assert "알림" in result.reason


def test_flight_description_is_not_an_approval_condition(monkeypatch):
    from reroute.agent import user_events

    state, answer = proposed()
    find = user_events.find_alternatives

    def reworded(*args, **kwargs):
        return [a.model_copy(update={"reason": "다듬은 문구"}) for a in find(*args, **kwargs)]

    monkeypatch.setattr(user_events, "find_alternatives", reworded)
    assert agent.run(answer, state).decision == "apply_approved"


def test_answer_before_flight_notice_stays_on_hold():
    state, answer = proposed()
    answer.occurred_at = parse_aware("2027-05-24T14:04:59+09:00")
    result = agent.run(answer, state)
    assert result.decision == "hold" and "제안 이전" in result.reason
    assert state.proposals[0].status == "pending_approval"


def test_missing_source_does_not_create_an_approvable_flight():
    state, events = load_scenario_inputs("S8")
    notice = events[0].model_copy(update={"body": None})
    assert gate_in(notice, state)["pass"]
    result = agent.run(notice, state, model=ranked())
    assert result.decision == "hold" and not result.drafts and not result.proposal
    assert "flight_offer" not in state.notified[0]


def test_excluded_candidate_is_held():
    state, events = load_scenario_inputs("S8")
    model = ScriptedModel(messages=iter([_call("AgentOutput", {
        "decision": "intervene", "alternative_id": "ALT-FLIGHT-RR201", "reason": "좌석 없음",
    })]))
    d = agent.run(events[0], state, model=model)
    assert d.decision == "hold" and d.proposal is None and not d.drafts


@pytest.mark.parametrize("change", ["late", "budget", "correction", "pickup", "required"])
def test_recheck_before_approval(change):
    state, answer = proposed()
    if change == "late":
        answer.occurred_at = parse_aware("2027-05-24T17:00:00+09:00")
    elif change == "budget":
        state.traveler["max_extra_cost"] = 49999
    elif change == "pickup":
        next(i for i in state.items if i.type == "rental").duration_min -= 1
    elif change == "required":
        state.traveler["must_keep"] = ["CAR-1"]
    else:
        earlier = state.notified[0]
        state.notified.append({**earlier, "event_id": "changed", "revision": earlier["revision"] + 1})
    assert agent.run(answer, state).decision == "hold"
    assert state.items[0].revision == 1 and state.proposals[0].status == "withdrawn"


def test_rejection_checks_choice_and_logs_only_once():
    state, answer = proposed("S9")
    invalid = answer.model_copy(update={"chosen_instead": "ALT-CALLTAXI"})
    assert agent.run(invalid, state).decision == "hold"
    assert not state.preferences_log
    assert agent.run(answer, state).decision == "record_rejection"
    assert agent.run(answer, state).decision == "hold"
    assert len(state.preferences_log) == 1


@pytest.mark.parametrize(("text", "outcome"), [
    ("KE9002편으로 변경되었습니다.", "confirmed"),
    ("KE9002편으로 변경이 불가합니다.", "declined"),
    (None, "timeout"),
])
def test_verified_airline_reply(text, outcome):
    state, answer = proposed()
    assert agent.run(answer, state).decision == "apply_approved"
    assert agent.run(answer, state).decision == "hold"
    flight = state.items[0]
    reply = Event(event_id="reply", source="vendor_reply", source_record_id="airline-1",
                  trip_id=state.trip_id, type="vendor_reply", item=flight.id, sender_verified=True,
                  proposal_id=state.proposals[0].proposal_id, body=text,
                  occurred_at="2027-05-24T14:30:00+09:00")
    for change in ({"sender_verified": False}, {"proposal_id": "other"}, {"flight": "OTHER"},
                   {"body": "확인 중입니다."}, {"type": "reply_timeout"}):
        assert agent.run(reply.model_copy(update=change), state).decision == "hold"
        assert flight.vendor_status == "waiting"
    if not text:
        reply.type = "reply_timeout"
        reply.occurred_at = parse_aware(flight.depart)
    assert gate_in(reply, state)["pass"]
    result = agent.run(reply, state)
    assert flight.vendor_status == outcome and flight.revision == 2
    assert result.llm_calls == 0
    assert [c.quote for c in result.citations] == ([text] if text else [])
    assert agent.run(reply, state).decision == "silent_duplicate"
