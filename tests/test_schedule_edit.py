"""일정 수정·추가(#33): 사본에 적용 → 검사 → 비행기 도착 기준 재계산. 원본은 그대로."""

from datetime import datetime

import pytest

from reroute import api
from reroute.tools import schedule

NOW = datetime.fromisoformat("2027-05-24T15:00:00+09:00")  # S1 승인 대기 무렵(시나리오 시각)


@pytest.fixture
def s1():
    """S1 첫 소식 처리 뒤: 도착 20:30, 수하물 20분 → 20:50 공항 출발. 20:45 약속은 지각 위험."""
    api.reset("S1")
    return api._S["state"]


def _at(state, item_id):
    return next(i for i in state.items if i.id == item_id).at


def test_shift_appointment_clears_risk(s1):
    before = s1.model_dump()
    r = schedule.edit_item(s1, "APT-1", {"shift_min": 30}, NOW)
    assert r.ok and _at(r.state, "APT-1") == "2027-05-24T21:15:00+09:00"
    assert next(i for i in r.state.items if i.id == "APT-1").revision == 2
    assert "20:45 → 21:15" in r.message and "지각 위험이 사라져요" in r.message
    assert r.state.schedule_log == [{"item_id": "APT-1", "before": "2027-05-24T20:45:00+09:00",
                                     "after": "2027-05-24T21:15:00+09:00"}]
    assert s1.model_dump() == before  # 원본 불변


def test_set_absolute_time(s1):
    r = schedule.edit_item(s1, "APT-1", {"at": "2027-05-24T21:30:00+09:00"}, NOW)
    assert r.ok and _at(r.state, "APT-1") == "2027-05-24T21:30:00+09:00"


@pytest.mark.parametrize("item_id,changes,now,words", [
    ("NOPE-1", {"shift_min": 30}, NOW, "없는 일정"),
    ("APT-1", {"at": "2027-05-24T14:00:00+09:00"}, NOW, "이미 지난"),
    ("APT-1", {}, NOW, "바꿀 시각"),
])
def test_edit_refused(s1, item_id, changes, now, words):
    r = schedule.edit_item(s1, item_id, changes, now)
    assert not r.ok and r.state is None and words in r.message


def test_vendor_booking_not_edited_directly(s1):
    r = schedule.edit_item(s1, "CAR-1", {"at": "2027-05-25T10:00:00+09:00"}, NOW)
    assert not r.ok and r.vendor and "업체" in r.message


def test_must_keep_refused(s1):
    s1.traveler["must_keep"] = ["APT-1"]
    r = schedule.edit_item(s1, "APT-1", {"shift_min": 30}, NOW)
    assert not r.ok and "꼭 지킬 일정" in r.message


def test_add_item(s1):
    r = schedule.add_item(s1, {"name": "카페", "at": "2027-05-25T10:00:00+09:00"}, NOW)
    assert r.ok
    new = r.state.items[-1]
    assert (new.id, new.type, new.name, new.at, new.duration_min) == ("USR-1", "appointment", "카페",
                                                                       "2027-05-25T10:00:00+09:00", 60)
    assert len(s1.items) == 5  # 원본 불변
    again = schedule.add_item(r.state, {"name": "서점", "at": "2027-05-25T16:00:00+09:00"}, NOW)
    assert again.state.items[-1].id == "USR-2"


def test_overlap_refused(s1):
    r = schedule.add_item(s1, {"name": "점심", "at": "2027-05-25T13:30:00+09:00"}, NOW)  # 13:30~14:30 vs 입장권 14:00
    assert not r.ok and "제주 박물관 입장권" in r.message and "겹" in r.message


def test_outside_opening_hours_refused(s1):
    r = schedule.add_item(s1, {"name": "카페", "at": "2027-05-25T09:00:00+09:00", "opens": "10:00", "closes": "20:00"}, NOW)
    assert not r.ok and "영업시간" in r.message


def test_new_risk_is_warned(s1):
    r = schedule.add_item(s1, {"name": "공항 근처 저녁", "at": "2027-05-24T19:30:00+09:00", "duration_min": 30}, NOW)
    assert r.ok and "USR-1" in r.at_risk and "지각 위험" in r.message
