"""결항 소식은 그 편·운항일 예약에서 나온 대기 제안만 거둔다(상재 님 제보: 다른 날 같은 편 결항 메일에 전부 철회)."""

from datetime import datetime

import pytest

from reroute import api
from reroute.gates.prefilter import gate_in
from reroute.gates.recheck import pending_for_cancel
from reroute.pipeline import gmail
from reroute.tools.loader import load_scenario_inputs
from reroute.types import Proposal


def _trip():
    """S4: KE1207 5/24 18:00 도착 지연으로 대기 제안 하나 + 항공편과 무관한 대기 제안 하나."""
    state, (notice, _) = load_scenario_inputs("S4")
    assert gate_in(notice, state)["pass"]
    flight = Proposal(proposal_id=f"PRP-{notice.event_id}", alternative_id="ALT-TAXI", source_event_id=notice.event_id)
    other = Proposal(proposal_id="PRP-SLACK", alternative_id="ALT-TAXI", source_event_id="EVT-SLACK")
    state.proposals += [flight, other]
    return state, flight, other


def _cancel(text, state):
    mail = gmail.Mail(record_id="mail-cancel", sender="대한항공", verified=True, subject="[운항 정보] 안내",
                      text=text, received_at=datetime.fromisoformat("2027-05-24T08:00+09:00"))
    event, _ = gmail.to_event(mail, state)
    assert event.type == "flight_cancelled"
    return event


@pytest.mark.parametrize(("text", "withdrawn"), [
    ("5월 25일 KE1207편이 기상 악화로 결항되었습니다.", False),  # 같은 편명, 다른 날
    ("5월 24일 KE1207편이 기상 악화로 결항되었습니다.", True),
    ("KE1207편이 기상 악화로 결항되었습니다.", True),  # 날짜 없음 → 그 편명 제안은 거둔다
    ("Flight KE1207 on May 24 has been cancelled.", True),
    ("OZ8901편이 기상 악화로 결항되었습니다.", False),  # 다른 편
])
def test_cancellation_matches_flight_and_operating_date(text, withdrawn):
    state, flight, _ = _trip()
    event = _cancel(text, state)
    assert pending_for_cancel(event, state) == ([flight] if withdrawn else [])


def test_mail_tail_date_is_not_the_operating_date():
    state, flight, _ = _trip()
    event = _cancel("KE1207편이 기상 악화로 결항되었습니다.\n본 메일은 2027년 5월 20일 기준 정보입니다.", state)
    assert pending_for_cancel(event, state) == [flight]


def test_other_trip_withdraws_nothing():
    state, _, _ = _trip()
    event = _cancel("KE1207편이 기상 악화로 결항되었습니다.", state).model_copy(update={"trip_id": "other"})
    assert pending_for_cancel(event, state) == []


@pytest.mark.parametrize(("text", "flight_status"), [
    ("5월 25일 KE1207편이 기상 악화로 결항되었습니다.", "pending_approval"),
    ("5월 24일 KE1207편이 기상 악화로 결항되었습니다.", "withdrawn"),
])
def test_gmail_news_keeps_unrelated_proposals(monkeypatch, text, flight_status):
    state, flight, other = _trip()
    event = _cancel(text, state)
    s = {"gmail": True, "state": state, "gmail_seen": set()}
    monkeypatch.setattr(api.gmail_api, "news", lambda s: [event])
    monkeypatch.setattr(api, "_process", lambda s, e: None)
    api._gmail_news(s, None)
    assert (flight.status, other.status) == (flight_status, "pending_approval")
    assert event.source_record_id in s["gmail_seen"]
