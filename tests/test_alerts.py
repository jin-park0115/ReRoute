"""홈 화면 알림 기록: 알릴 일이 생기면 열고, 대안을 고르거나 답하면 닫는다. 녹화 응답만 쓴다(유료 호출 0회)."""

import pytest
from fastapi.testclient import TestClient

from reroute import alerts
from reroute.agent import tools_read
from reroute.api import _process, app
from reroute.tools.loader import load_scenario_inputs


def _replay(scenario_id: str) -> list[dict]:
    """예제의 사용자 승인·거절·답변까지 모두 처리한 뒤의 알림 기록."""
    tools_read._RECORDS.clear()
    state, events = load_scenario_inputs(scenario_id)
    s = {"state": state, "steps": [], "mode": "cached", "seq": 0}
    for event in events:
        _process(s, event)
    return s["alerts"]


def _brief(rows: list[dict]) -> list[tuple]:
    return [(a["kind"], a["status"], a["cleared_by"]) for a in rows]


@pytest.mark.parametrize(("scenario_id", "expected"), [
    ("S1", [("risk", "cleared", "approved")]),  # 대안 승인 → 해제, 업체 확정은 새 알림 없음
    ("S5", [("risk", "cleared", "rejected")]),  # 추천 대신 다른 방법을 골라도 선택이 끝난 것
    ("S4", [("risk", "cleared", "withdrawn")]),  # 정정으로 위험이 사라지면 제안 철회와 함께 해제
    ("S3", [("question", "cleared", "answered")]),
])
def test_alert_opens_and_clears(scenario_id, expected):
    assert _brief(_replay(scenario_id)) == expected


def test_vendor_decline_reopens_an_alert():
    rows = _replay("E14")
    assert _brief(rows) == [("risk", "cleared", "approved"), ("unresolved", "open", None)]
    assert rows[1]["item_ids"] == ["CAR-1"] and rows[1]["cta"] == "alternatives"
    assert [a["id"] for a in alerts.opened(rows)] == [rows[1]["id"]]


def test_duplicate_notice_does_not_add_alert():
    assert _brief(_replay("S2")) == [("risk", "open", None)]


def test_risk_alert_names_items_and_flight_change():
    c = TestClient(app)
    (row,) = c.post("/reset", json={"scenario_id": "S1"}).json()["alerts"]
    assert (row["kind"], row["status"], row["cta"]) == ("risk", "open", "alternatives")
    assert (row["title"], row["item_names"]) == ("일정 2건을 조정해야 해요", "바른렌터카 제주공항점, 친구와 저녁 약속")
    assert row["detail"] == "KE1207 2시간 30분 지연 · 도착 18:00 → 20:30"


def _no_option(event_id: str, at: str, decision: str = "intervene", at_risk=("CAR-1",)):
    from datetime import datetime

    from reroute.types import Decision, Event
    event = Event(event_id=event_id, source="email", source_record_id=event_id, trip_id="T", type="flight_arrival_changed",
                  flight="KE1207", before=datetime.fromisoformat("2027-05-24T19:30:00+09:00"),
                  after=datetime.fromisoformat(at), occurred_at=datetime.fromisoformat("2027-05-24T15:00:00+09:00"))
    return event, Decision(decision=decision, reason="대안 없음", at_risk=list(at_risk) if decision == "intervene" else [])


def test_shorter_delay_is_still_a_delay_from_the_booking():
    """22:30으로 늦어졌다가 20:40으로 줄면 '110분 당겨짐'이 아니라 예약보다 늦은 것이다."""
    from datetime import datetime

    state, _ = load_scenario_inputs("S1")
    event, _ = _no_option("E1", "2027-05-24T20:40:00+09:00")
    event = event.model_copy(update={"before": datetime.fromisoformat("2027-05-24T22:30:00+09:00")})
    assert alerts._detail(event, state) == "KE1207 2시간 40분 지연 · 도착 18:00 → 20:40"
    back = event.model_copy(update={"after": datetime.fromisoformat("2027-05-24T18:00:00+09:00")})
    assert alerts._detail(back, state) == "KE1207 4시간 30분 당겨짐 · 도착 22:30 → 18:00"  # 예약한 시각으로 돌아온 정정


def test_risk_without_option_is_cleared_by_next_notice():
    state, _ = load_scenario_inputs("S1")
    rows: list[dict] = []
    alerts.update(rows, state, *_no_option("E1", "2027-05-24T22:30:00+09:00"))
    assert _brief(rows) == [("risk", "open", None)] and rows[0]["cta"] == "chat"
    assert rows[0]["detail"] == "KE1207 4시간 30분 지연 · 도착 18:00 → 22:30"  # 앞 소식(19:30)이 아니라 예약한 도착 기준
    alerts.update(rows, state, *_no_option("E2", "2027-05-24T19:40:00+09:00", "silent_duplicate"))
    assert rows[0]["status"] == "open"  # 같은 통지가 또 와도 그대로
    alerts.update(rows, state, *_no_option("E3", "2027-05-24T19:40:00+09:00", "resume_resolved"))
    assert _brief(rows) == [("risk", "cleared", "superseded")]


def test_api_returns_alerts_and_clears_after_choice():
    c = TestClient(app)
    trip = c.post("/reset", json={"scenario_id": "S1"}).json()
    assert _brief(trip["alerts"]) == [("risk", "open", None)]
    trip = c.post("/approve", json={}).json()["trip"]
    assert _brief(trip["alerts"]) == [("risk", "cleared", "approved")]
    assert trip["alerts"][0]["cleared_at"]
