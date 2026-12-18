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


@pytest.mark.parametrize(("text", "withdrawn"), [
    ("5월 25일 KE1207편이 기상 악화로 결항되었습니다.", False),
    ("5월 24일 KE1207편이 기상 악화로 결항되었습니다.", True),
    ("KE1207편이 기상 악화로 결항되었습니다.", False),
    ("KE1207편이 결항되었습니다.\n본 메일은 2027년 5월 24일 기준 정보입니다.", False),
    ("Flight KE1207 on May 24 has been cancelled.", True),
    ("OZ8901편이 기상 악화로 결항되었습니다.", False),  # 다른 편
])
def test_cancellation_matches_flight_and_operating_date(monkeypatch, text, withdrawn):
    state, flight, other = _trip()
    next(i for i in state.items if i.type == "flight").depart = "2027-05-24T16:00:00+09:00"
    mail = gmail.Mail(record_id="mail-cancel", sender="대한항공", verified=True, subject="[운항 정보] 안내",
                      text=text, received_at=datetime.fromisoformat("2027-05-24T08:00+09:00"))
    monkeypatch.setattr(api.gmail_api, "received", lambda: [mail])
    monkeypatch.setenv("REROUTE_MODE", "cached")
    s = {"gmail": True, "state": state, "steps": [], "events": {}}
    api._gmail_news(s, None)
    assert flight.status == ("withdrawn" if withdrawn else "pending_approval")
    assert other.status == "pending_approval"
    assert mail.record_id in s["gmail_seen"]


def test_other_trip_withdraws_nothing():
    state, _, _ = _trip()
    _, (notice, _) = load_scenario_inputs("S4")
    event = notice.model_copy(update={"type": "flight_cancelled", "trip_id": "other"})
    assert pending_for_cancel(event, state) == []
