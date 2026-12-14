"""#16 이벤트 정규화 완료 기준."""

import json
from pathlib import Path

import pytest

from reroute.pipeline.normalize import normalize
from reroute.tools.loader import load_trip_state

ROOT = Path(__file__).resolve().parent.parent
FILES = [ROOT / "sample-data" / "events.json", ROOT / "eval" / "scenarios_eval.json"]


def raw_events(path=FILES[0]):
    data = json.loads(path.read_text(encoding="utf-8"))
    return {e["event_id"]: e for s in data["scenarios"] for e in s["events"]}


@pytest.fixture(scope="module")
def state():
    return load_trip_state()


@pytest.mark.parametrize("path", FILES, ids=["dev", "eval"])
def test_every_event_converts(path, state):
    for raw in raw_events(path).values():
        n = normalize(raw, state)
        if n.kind == "flight_change" and n.status == "accept":
            assert n.key is not None, raw["event_id"]


def test_s1_flight_change_accepted_with_key(state):
    n = normalize(raw_events()["EVT-101"], state)
    assert (n.kind, n.status) == ("flight_change", "accept")
    assert (n.key.trip_id, n.key.flight, n.key.flight_date.isoformat()) == ("TRIP-JEJU-01", "KE1207", "2027-05-24")
    assert (n.key.before.hour, n.key.after.hour, n.key.after.minute) == (9, 11, 30)  # UTC


def test_unverified_airline_sender_is_held(state):
    raw = {**raw_events()["EVT-101"], "sender": "kal-notice@air1ine-alert.example", "sender_verified": False}
    n = normalize(raw, state)
    assert (n.status, n.key) == ("hold", None)


def test_same_flight_other_operating_date_not_applied(state):
    raw = {**raw_events()["EVT-101"],
           "before": "2027-05-31T18:00:00+09:00", "after": "2027-05-31T20:30:00+09:00"}
    assert normalize(raw, state).status == "unrelated"


def test_valid_vendor_reply_accepted_both_source_styles(state):
    raw = raw_events()["EVT-103"]  # 개발용: source email + type vendor_reply
    n = normalize(raw, state)
    assert (n.kind, n.status) == ("vendor", "accept")
    n = normalize({**raw, "source": "vendor_reply"}, state)  # 평가용 표기
    assert (n.kind, n.status) == ("vendor", "accept")


def test_email_and_sms_of_same_change_share_key(state):
    ev = raw_events()
    email, sms = normalize(ev["EVT-201"], state), normalize(ev["EVT-202"], state)
    assert email.event.source_record_id != sms.event.source_record_id
    assert email.key == sms.key


def test_correction_has_different_key(state):
    ev = raw_events()
    assert normalize(ev["EVT-401"], state).key != normalize(ev["EVT-402"], state).key


def test_user_and_channel_pass_without_sender_check(state):
    ev = raw_events()
    assert normalize(ev["EVT-102"], state).kind == "user"
    assert normalize(ev["EVT-702"], state).kind == "channel"


def test_eval_cases_impersonation_unconfirmed_other_flight(state):
    ev = raw_events(FILES[1])
    assert normalize(ev["EVT-E03-1"], state).status == "hold"  # 사칭 발신자
    assert normalize(ev["EVT-E06-1"], state).status == "hold"  # 지연 '가능성'만 안내
    assert normalize(ev["EVT-E10-1"], state).status == "unrelated"  # 다른 편·날짜


def test_other_trip_and_naive_time(state):
    raw = raw_events()["EVT-101"]
    assert normalize({**raw, "trip_id": "TRIP-OTHER"}, state).status == "unrelated"
    with pytest.raises(ValueError):
        normalize({**raw, "after": "2027-05-24T20:30:00"}, state)
