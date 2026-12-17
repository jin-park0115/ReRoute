"""#195. 업체가 다시 잡은 픽업의 안전 여부와 재발을 실제 관문을 거쳐 확인한다."""

from datetime import datetime, timedelta

import pytest
from conftest import ScriptedModel, _call

from reroute.agent import agent, tools_read
from reroute.agent.chat import status_text
from reroute.gates.prefilter import gate_in
from reroute.pipeline import runner
from reroute.pipeline.gmail_flow import _unrecorded
from reroute.tools import calc
from reroute.tools.loader import load_scenario_inputs
from reroute.types import Decision, Event, TripState


@pytest.fixture(autouse=True)
def isolate(monkeypatch):
    monkeypatch.setattr(tools_read, "_RECORDS", {})


def process(state, event):
    gate = gate_in(event, state)
    if not gate["pass"]:
        return Decision(decision=gate["decision"], reason=gate["reason"])
    result = agent.run(event, state)
    if result.proposal:
        state.proposals.append(result.proposal)
    return result


def resolved():
    state, events = load_scenario_inputs("S1")
    assert [process(state, e).decision for e in events] == ["intervene", "apply_approved", "resume_resolved"]
    # 도착일이 바뀌어도 렌터카 단독 경계를 확인할 수 있도록 별도 약속과 숙소 마감을 제외한다.
    state.items = [i for i in state.items if i.type not in ("appointment", "hotel")]
    return TripState.model_validate_json(state.model_dump_json())


def change(hm, seq=1, day=25):
    notice = load_scenario_inputs("S1")[1][0]
    at = notice.before.replace(day=day, hour=int(hm[:2]), minute=int(hm[-2:]))
    return notice.model_copy(update={
        "event_id": f"delay-{seq}", "source_record_id": f"mail-{seq}", "after": at,
        "occurred_at": notice.occurred_at + timedelta(hours=2, minutes=seq),
        "body": f"KE1207편 제주 도착 예정 시각이 18:00에서 {hm}으로 변경되었습니다.",
    })


@pytest.mark.parametrize("hm,late", [("08:24", False), ("08:25", False), ("08:26", True)])
def test_counter_deadline_and_completion(hm, late):
    state = resolved()
    event = change(hm)
    impact = calc.propagate_delay(state, event)
    assert impact.new_times["pickup_done"].strftime("%H:%M") == ("09:21" if late else "09:20")
    result = process(state, event)
    assert "CAR-1" in result.reason and "09:00" in result.reason
    if late:
        assert result.decision == "intervene" and result.at_risk == ["CAR-1"]
        assert result.proposal.rental_item_ids == ["CAR-1"]
        assert result.proposal.status == "pending_approval"
    else:
        assert result.decision == "silent_no_impact" and not result.llm_calls
        assert not result.proposal and not result.drafts
    assert state.notified[-1]["event_id"] == event.event_id


def test_again_only_after_recovery():
    state = resolved()
    first = process(state, change("08:26"))
    assert first.decision == "intervene"
    assert state.items[1].home_card == "픽업 재확인 필요"
    assert "재확인" in status_text(state, "CAR-1")
    state = TripState.model_validate_json(state.model_dump_json())
    sms = change("08:26", 2).model_copy(update={"source": "sms"})
    for e, expected in [(sms, "silent_duplicate"), (change("08:27", 3), "silent_no_impact"),
                        (change("08:24", 2), "silent_duplicate"), (change("08:25", 4), "correct")]:
        d = process(state, e)
        assert (d.decision, d.llm_calls, d.proposal) == (expected, 0, None)
    assert [p.status for p in state.proposals] == ["approved", "withdrawn"]
    assert state.items[1].home_card == "픽업 확정 · 이동 시간 확인 필요"
    assert "다음 필수 일정" in status_text(state, "CAR-1")
    again = process(state, change("08:26", 5))
    assert again.decision == "intervene" and again.proposal.proposal_id != first.proposal.proposal_id


@pytest.mark.parametrize("update", ["known", "cancelled", "optional"])
def test_pickup_check_clears_when_travel_no_longer_unknown(update):
    state = resolved()
    assert state.items[1].home_card == "픽업 확정 · 이동 시간 확인 필요"
    if update == "known":
        state.legs.append({"from": "CAR-1", "to": "TKT-1", "travel_min": 25})
    elif update == "cancelled":
        next(i for i in state.items if i.id == "TKT-1").status = "cancelled"
    else:
        state.traveler["must_keep"] = []
    result = process(state, change("08:25"))
    assert result.decision == "silent_no_impact" and not result.llm_calls
    assert state.items[1].home_card == "해결됨"
    assert "이동 시간" not in status_text(state, "CAR-1")


def test_another_risk_does_not_reopen_a_safe_car():
    state = resolved()
    hotel = next(i for i in load_scenario_inputs("S1")[0].items if i.type == "hotel")
    state.items.append(hotel)
    # 택시 도착은 체크인 마감 이후. 모델이 이동편을 선택하지 않고 위험만 안내한다.
    event = change("22:00", day=24)
    assert gate_in(event, state)["pass"]
    assert calc.propagate_delay(state, event).at_risk == [hotel.id]
    model = ScriptedModel(messages=iter([_call("AgentOutput", {"decision": "intervene", "reason": "숙소 확인"})]))
    result = agent.run(event, state, model=model)
    assert result.at_risk == [hotel.id]
    assert all(d.kind != "vendor_request" for d in result.drafts)


@pytest.mark.parametrize("keep_ticket", [False, True])
def test_new_approval_and_vendor_response_are_bound_to_new_proposal(keep_ticket):
    state = resolved()
    if not keep_ticket:
        state.traveler["must_keep"] = []
    car = state.items[1]
    old = car.vendor_proposal_id
    d = process(state, change("08:26"))
    assert car.vendor_status == "confirmed" and car.vendor_proposal_id == old
    assert state.proposals[0].status == "approved"
    new = d.proposal.proposal_id
    assert new != old
    assert "05/26 09:00" in next(item.text for item in d.drafts if item.kind == "vendor_request")
    at = change("08:26").occurred_at + timedelta(minutes=5)
    approve = Event(event_id="new-approval", source="user", source_record_id="approval", type="user_approved",
                    trip_id=state.trip_id, occurred_at=at, proposal_ref=new)
    assert process(state, approve).decision == "apply_approved"
    assert car.vendor_status == "waiting" and car.vendor_proposal_id == new
    assert car.vendor_history[-1]["proposal_id"] == old
    reply = load_scenario_inputs("S1")[1][2].model_copy(update={
        "occurred_at": at + timedelta(minutes=10), "proposal_id": old, "body": "5월 26일 09:00 픽업 가능합니다.",
    })
    assert agent.run(reply, state).decision == "hold"
    del reply.proposal_id
    assert agent.run(reply, state).decision == "hold"
    assert car.vendor_status == "waiting"
    reply.proposal_id = new
    outcome = agent.run(reply, state)
    assert car.pickup_at.startswith("2027-05-26T09:00")
    # 26일 인수는 25일 박물관 입장권을 지킬 수 없다. 픽업만 해결됐다.
    later = process(state, change("08:27", 2))
    if keep_ticket:
        assert outcome.decision == "intervene" and outcome.at_risk == ["TKT-1"]
        assert later.at_risk == ["TKT-1"] and not later.proposal.rental_item_ids
    else:
        assert outcome.decision == "resume_resolved"
        assert later.decision == "silent_no_impact"


def test_two_cars_only_new_risk_is_proposed():
    state = resolved()
    second = state.items[1].model_copy(update={"id": "CAR-2", "pickup_at": "2027-05-25T09:05:00+09:00"})
    state.items.append(second)
    state.legs.append({"from": "FLT-1", "to": second.id, "travel_min": 15})
    assert process(state, change("08:26")).at_risk == ["CAR-1"]
    event = change("08:31", 2)
    second_notice = process(state, event)
    assert calc.propagate_delay(state, event).at_risk == ["CAR-1", "CAR-2"]
    assert second_notice.at_risk == ["CAR-2"]
    assert second_notice.proposal.rental_item_ids == ["CAR-2"]
    assert [d.item_id for d in second_notice.drafts if d.kind == "vendor_request"] == ["CAR-2"]
    assert process(state, change("08:34", 3)).decision == "silent_no_impact"


@pytest.mark.parametrize("vendor", ["not_requested", "waiting", "declined", "timeout"])
def test_unconfirmed_not_treated_as_resolved(vendor):
    state = resolved()
    car = state.items[1]
    car.vendor_status = vendor
    car.status = "unresolved" if vendor in ("declined", "timeout") else "at_risk"
    car.pickup_at = "2027-05-24T19:00:00+09:00"
    event = change("21:00", day=24)
    assert gate_in(event, state)["pass"]
    assert car.id in calc.propagate_delay(state, event).at_risk
    assert "pickup_alerts" not in state.notified[-1]


@pytest.mark.parametrize("missing", ["bag", "close", "shuttle", "pickup"])
def test_unknown_does_not_close_pending_risk(missing):
    state = resolved()
    process(state, change("08:26"))
    if missing == "bag":
        state.traveler["checked_bag"] = None
    elif missing == "close":
        state.items[1].closes = None
    elif missing == "pickup":
        state.items[1].pickup_at = None
    else:
        state.legs[0]["travel_min"] = None
    d = process(state, change("08:27", 2))
    assert d.decision == "hold" and not d.llm_calls
    assert state.proposals[-1].status == "pending_approval"


def test_gate_does_not_count_an_unsent_alert():
    state = resolved()
    assert gate_in(change("08:26"), state)["pass"]
    assert process(state, change("08:27", 2)).decision == "intervene"


def test_gmail_fallback_remembers_the_actual_rental_target():
    state = resolved()
    event = change("08:26")
    assert gate_in(event, state)["pass"]
    result = _unrecorded(event, state)
    assert result.proposal.rental_item_ids == ["CAR-1"]
    assert "픽업 위험 재발" in result.reason
    assert not gate_in(change("08:28", 2), state)["pass"]


def test_confirmed_pickup_closing_time_and_original_date():
    state = resolved()
    car = state.items[1]
    car.closes = "09:20"
    result = process(state, change("21:30", day=24))
    assert result.decision == "silent_no_impact" and "05/25 09:00" in result.reason
    car.closes = "09:19"
    assert calc.propagate_delay(state, change("21:31", 2, day=24)).at_risk == [car.id]


def test_same_flight_on_different_date_is_not_suppressed():
    state = resolved()
    process(state, change("08:26"))
    another = state.items[0].model_copy(update={"id": "FLT-2", "arrive": "2027-05-25T07:00:00+09:00"})
    state.items.append(another)
    state.legs.append({"from": another.id, "to": "CAR-1", "travel_min": 15})
    event = change("08:27", 2)
    event.before = event.before.replace(day=25, hour=7)
    assert process(state, event).at_risk == ["CAR-1"]
    other = change("08:29", 3).model_copy(update={"trip_id": "OTHER"})
    saved = state.model_dump_json()
    assert process(state, other).decision == "silent_no_impact"
    assert state.model_dump_json() == saved


def test_runner_restart_keeps_alert_and_logs_correction(monkeypatch, tmp_path):
    state = resolved()
    repeat = change("08:30", 2).model_copy(update={"restart_before": True})
    events = [change("08:26"), repeat, change("08:25", 3)]
    monkeypatch.setattr(runner, "load_scenario_inputs", lambda _: (state, events))
    result = runner.replay("S1", mode="cached", runs_dir=tmp_path)
    first, same, safe = result["log"]
    assert [first["decision"], same["decision"], safe["decision"]] == ["intervene", "silent_no_impact", "correct"]
    assert first["at_risk"] == ["CAR-1"] and "09:01" in first["reason"]
    assert "CAR-1" in same["reason"] and same["llm_calls"] == safe["llm_calls"] == 0
    assert [p.status for p in result["final_state"].proposals] == ["approved", "withdrawn"]


def test_unknown_bag_safe_in_both_cases_corrects():
    state = resolved()
    process(state, change("08:26"))
    state.traveler["checked_bag"] = None
    d = process(state, change("08:24", 2))
    assert d.decision == "correct" and d.llm_calls == 0
    assert state.proposals[-1].status == "withdrawn"


def test_changed_booking_cannot_use_earlier_approval_card():
    state = resolved()
    d = process(state, change("08:26"))
    car = state.items[1]
    car.revision += 1
    approve = load_scenario_inputs("S1")[1][1].model_copy(update={
        "proposal_ref": d.proposal.proposal_id, "occurred_at": change("08:26").occurred_at + timedelta(minutes=1),
    })
    assert process(state, approve).decision == "hold"
    assert car.vendor_status == "confirmed" and car.vendor_proposal_id == state.proposals[0].proposal_id


def test_impossible_next_pickup_is_not_requested():
    state = resolved()
    state.items[1].closes = "09:19"
    d = process(state, change("21:30", day=24))
    assert "CAR-1" in d.at_risk
    assert not any(draft.kind == "vendor_request" for draft in d.drafts)
    assert not d.proposal or not d.proposal.rental_item_ids


def test_gmail_timeout_targets_the_renewed_request(monkeypatch):
    from reroute import gmail_api

    box = gmail_api.Inbox()
    box.state = resolved()
    d = process(box.state, change("08:26"))
    approve = load_scenario_inputs("S1")[1][1].model_copy(update={
        "proposal_ref": d.proposal.proposal_id, "occurred_at": change("08:26").occurred_at + timedelta(minutes=1),
    })
    assert process(box.state, approve).decision == "apply_approved"
    car = box.state.items[1]
    box.followup = {"status": "waiting", "item": car.id, "proposal_id": car.vendor_proposal_id,
                    "deadline": car.reply_deadline}
    monkeypatch.setattr(gmail_api, "_now", lambda: datetime.fromisoformat(car.reply_deadline))
    box.receive([])
    assert box.followup["status"] == "timeout"
    assert box.state.items[1].vendor_history[-1]["status"] == "confirmed"


def _answered(notice):
    return load_scenario_inputs("S3")[1][1].model_copy(update={
        "trip_id": notice.trip_id, "value": True, "occurred_at": notice.occurred_at + timedelta(minutes=5),
    })


@pytest.mark.parametrize("source", ["email", "kac"])
def test_late_answer_does_not_replay_an_obsolete_delay(source):
    state = resolved()
    state.traveler["checked_bag"] = None
    asked = change("08:26")
    assert "질문" in process(state, asked).reason
    newer = change("08:24", 2).model_copy(update={"source": source})
    assert process(state, newer).decision == "silent_no_impact"
    state = TripState.model_validate_json(state.model_dump_json())
    result = process(state, _answered(asked))
    assert not result.proposal and not result.drafts and result.llm_calls == 0
    assert len(state.proposals) == 1 and state.items[1].home_card == "픽업 확정 · 이동 시간 확인 필요"


@pytest.mark.parametrize("missing", ["bag", "close", "shuttle", "pickup"])
def test_uncertainty_does_not_end_an_active_alert(missing):
    state = resolved()
    first = process(state, change("08:26"))
    assert first.decision == "intervene"
    prior = state.model_copy(deep=True)
    if missing == "bag":
        state.traveler["checked_bag"] = None
    elif missing == "shuttle":
        state.legs[0]["travel_min"] = None
    elif missing == "close":
        state.items[1].closes = None
    else:
        state.items[1].pickup_at = None
    assert process(state, change("08:27", 2)).decision == "hold"
    state.traveler, state.legs, state.items = prior.traveler, prior.legs, prior.items
    state = TripState.model_validate_json(state.model_dump_json())
    later = process(state, change("08:28", 3))
    assert (later.decision, later.llm_calls, later.proposal) == ("silent_no_impact", 0, None)
    assert process(state, change("08:25", 4)).decision == "correct"
    assert process(state, change("08:29", 5)).decision == "intervene"


@pytest.mark.parametrize("with_mail", [True, False])
def test_airport_recovery_withdraws_pickup_proposal(monkeypatch, with_mail):
    from types import SimpleNamespace

    from reroute import flight_monitor, gmail_api, kac

    box = gmail_api.Inbox()
    box.state = resolved()
    box.booking = {"flight": "KE1207", "departure_airport": "GMP", "location": "CJU",
                   "depart": "2027-05-24T16:55:00+09:00", "arrive": "2027-05-24T18:00:00+09:00"}
    first = change("08:26").model_copy(update={"source": "email" if with_mail else "kac"})
    assert box._change(first)
    pending = box.state.proposals[-1]
    assert pending.status == "pending_approval" and box.latest["card"]
    if with_mail:
        box.notice, box.notice_at = first.after.isoformat(), first.occurred_at
    flight = kac.Flight.booking(box.booking)
    checked = first.occurred_at + timedelta(minutes=1)
    report = kac.Report(checked=checked, arrival=change("08:25").after)
    job = kac.Watch(flight=flight, report=report)
    monkeypatch.setattr(flight_monitor, "clock", lambda: checked)
    monkeypatch.setattr(flight_monitor, "active", SimpleNamespace(read=lambda _: job))
    job.report = report.model_copy(update={"checked": checked - timedelta(minutes=4)})
    box.reflect()
    assert box.state.proposals[-1].status == "pending_approval" and box.latest["card"]
    job.report = report
    box.reflect()
    assert box.state.proposals[-1].status == "withdrawn"
    assert box.latest["decision"] == "correct" and not box.latest["card"] and not box.offer
    assert box.state.items[1].home_card == "픽업 확정 · 이동 시간 확인 필요"
    assert not box.deliveries and box.state.proposals[0].status == "approved"
    if with_mail:
        assert box.latest["after"] == box.notice == first.after.isoformat()


def test_answer_restores_current_risk_once_and_keeps_home_in_sync():
    state = resolved()
    state.traveler["checked_bag"] = None
    asked = change("08:26")
    assert "질문" in process(state, asked).reason
    answer = _answered(asked)
    assert process(state, answer).decision == "intervene"
    assert state.items[1].home_card == "픽업 재확인 필요"
    again = answer.model_copy(update={"event_id": "reply-2", "source_record_id": "reply-2"})
    assert process(state, again).proposal is None
    assert len(state.proposals) == 2
    assert process(state, change("08:27", 2)).decision == "silent_no_impact"


def test_same_risk_after_rejected_offer_and_baggage_answer():
    state = resolved()
    notice = process(state, change("08:26"))
    notice.proposal.status = "rejected"
    state.traveler["checked_bag"] = None
    asked = change("08:27", 2)
    assert "질문" in process(state, asked).reason
    d = process(state, _answered(asked))
    assert (d.decision, d.proposal, d.llm_calls) == ("resume_silent", None, 0)
    assert process(state, change("08:28", 3)).decision == "silent_no_impact"
