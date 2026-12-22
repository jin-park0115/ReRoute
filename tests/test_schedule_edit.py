"""일정 수정·추가(#33): 사본에 적용 → 검사 → 비행기 도착 기준 재계산. 원본은 그대로."""

from datetime import datetime

import pytest

from reroute import api
from reroute.tools import schedule

NOW = datetime.fromisoformat("2027-05-24T15:00:00+09:00")  # S1 승인 대기 무렵(시나리오 시각)


@pytest.fixture(autouse=True)
def fresh_daily_count(monkeypatch):
    """키 있는 PC에선 reset이 replay(가짜 모델)로 돌아 호출 수가 쌓인다: 테스트마다 0에서(test_chat과 같음)."""
    monkeypatch.setattr(api, "_USED", {"day": None, "calls": 0})


@pytest.fixture
def s1():
    """S1 첫 소식 처리 뒤: 도착 20:30, 수하물 20분 → 20:50 공항 출발. 20:45 약속은 지각 위험."""
    api.reset("S1")
    return api._S["state"]


def _at(state, item_id):
    return next(i for i in state.items if i.id == item_id).at


def test_shift_appointment_clears_exit_conflict_only(s1):
    before = s1.model_dump()
    r = schedule.edit_item(s1, "APT-1", {"shift_min": 30}, NOW)
    assert r.ok and _at(r.state, "APT-1") == "2027-05-24T21:15:00+09:00"
    assert next(i for i in r.state.items if i.id == "APT-1").revision == 2
    assert "20:45 → 21:15" in r.message and "공항 출발 예상 20:50부터 약속까지 25분" in r.message
    assert "약속 장소가 정해지지 않아" in r.message and "지각 위험이 사라져요" not in r.message
    assert "APT-1" not in r.at_risk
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
    assert r.ok and "USR-1" in r.at_risk and "19:30에는 갈 수 없어요. 공항에서 20:50에 나올" in r.message


def test_impossible_time_is_said_first_for_any_trip(s1):
    """시각·이름이 달라도 계산한 값으로 말하고, 출발 전 약속은 못 간다고 단정하지 않는다."""
    flight = next(i for i in s1.items if i.id == "FLT-1")
    flight.depart = "2027-05-24T12:00:00+09:00"

    def add(at):
        return schedule.add_item(s1, {"name": "해변 산책", "at": f"2027-05-24T{at}:00+09:00", "duration_min": 20}, NOW)

    late = add("16:10")
    assert "16:10에는 갈 수 없어요" in late.message and schedule.confirm_ask(late, "USR-1") == "그래도 이렇게 바꿀까요?"
    flight.depart = "2027-05-24T17:00:00+09:00"
    early = add("16:10")
    assert "갈 수 없어요" not in early.message and "지각 위험이 있어요" in early.message
    ok = add("21:55")
    assert "갈 수 없어요" not in ok.message and schedule.confirm_ask(ok, "USR-1") == "이렇게 바꿀까요?"


def test_stale_revision_changes_nothing(s1):
    """확인 카드를 만든 뒤 일정이 바뀌었으면 그 카드로는 바꾸지 않는다(상재 리뷰 ①)."""
    first = schedule.edit_item(s1, "APT-1", {"shift_min": 30}, NOW, revision=1)
    late = schedule.edit_item(first.state, "APT-1", {"at": "2027-05-24T21:00:00+09:00"}, NOW, revision=1)
    assert not late.ok and late.state is None and "그새 바뀌어서" in late.message


def test_log_rows_not_shared_between_copies(s1):
    first = schedule.edit_item(s1, "APT-1", {"shift_min": 30}, NOW)
    second = schedule.edit_item(first.state, "APT-1", {"shift_min": 15}, NOW)
    second.state.schedule_log[0]["after"] = "changed"
    assert first.state.schedule_log[0]["after"] == "2027-05-24T21:15:00+09:00"


def _busan_flight():
    return {"id": "FLT-2", "type": "flight", "status": "booked", "revision": 1, "flight": "RR710",
            "arrive": "2027-05-24T15:00:00+09:00", "location": "PUS",
            "baggage_min_checked": 20, "baggage_min_none": 10}


def test_unlinked_flight_order_keeps_risk(s1):
    """연결 안 된 부산행이 목록 앞에 있어도 제주 일정의 위험은 그대로(상재 리뷰 ②)."""
    before = set(schedule._impact(s1).at_risk)
    s1.items.insert(0, type(s1.items[0]).model_validate(_busan_flight()))
    assert set(schedule._impact(s1).at_risk) == before == {"CAR-1", "APT-1"}


def test_ambiguous_flights_keep_risk(s1):
    """어느 편에 연결됐는지 하나로 정해지지 않으면 위험을 해소됐다고 단정하지 않는다."""
    s1.items.insert(0, type(s1.items[0]).model_validate(_busan_flight()))
    s1.plan = ["FLT-2", *s1.plan]
    assert {"CAR-1", "APT-1"} <= set(schedule._impact(s1).at_risk)


# ── #164 숙소 체크인 마감·렌터카 영업 종료 충돌 ──

def test_late_appointment_warns_hotel_deadline(s1):
    """22:30~23:30 약속은 해솔 스테이 체크인 마감 23:00보다 30분 늦게 끝난다: 바꾸되 경고."""
    r = schedule.edit_item(s1, "APT-1", {"at": "2027-05-24T22:30:00+09:00"}, NOW)
    assert r.ok and "해솔 스테이 체크인 마감(23:00)보다 30분 늦게 끝나요" in r.message
    assert [(c.kind, c.other_id, c.over_min, c.blocking) for c in r.conflicts] == [("hotel_deadline", "HTL-1", 30, False)]


def test_known_travel_time_is_added(s1):
    next(leg for leg in s1.legs if leg["from"] == "APT-1")["travel_min"] = 30
    r = schedule.edit_item(s1, "APT-1", {"at": "2027-05-24T22:00:00+09:00"}, NOW)  # 23:00 끝 + 30분 = 23:30
    assert r.ok and [(c.kind, c.over_min) for c in r.conflicts] == [("hotel_deadline", 30)]
    assert "해솔 스테이까지 30분" in r.message
    ok = schedule.edit_item(s1, "APT-1", {"at": "2027-05-24T21:00:00+09:00"}, NOW)  # 22:00 + 30분 = 22:30
    assert ok.conflicts == [] and "체크인" not in ok.message


def test_unknown_travel_is_recorded_not_guessed(s1):
    """이동 시간이 없으면 추측하지 않고 기록만(문장에는 안 넣음)."""
    r = schedule.edit_item(s1, "APT-1", {"at": "2027-05-24T20:00:00+09:00"}, NOW)
    assert r.ok and [c.kind for c in r.conflicts] == ["travel_unknown"] and "체크인" not in r.message


def test_appointment_after_checkin_next_day_has_no_hotel_conflict(s1):
    r = schedule.add_item(s1, {"name": "카페", "at": "2027-05-25T10:00:00+09:00"}, NOW)
    assert r.ok and r.conflicts == []


@pytest.mark.parametrize("pickup,kinds", [
    ("2027-05-24T20:30:00+09:00", [("rental_closes", 50)]),  # 20:30 + 인수 20분 = 20:50 > 20:00
    ("2027-05-24T19:30:00+09:00", []),                       # 19:50 ≤ 20:00
    ("2027-05-25T07:30:00+09:00", [("rental_opens", 30)]),
])
def test_rental_hours(s1, pickup, kinds):
    car = next(i for i in s1.items if i.id == "CAR-1").model_copy(update={"pickup_at": pickup})
    assert [(c.kind, c.over_min) for c in schedule.conflicts(s1, car, NOW)] == kinds


def test_overlap_still_blocks_with_same_message(s1):
    r = schedule.edit_item(s1, "APT-1", {"at": "2027-05-25T13:30:00+09:00"}, NOW)
    assert not r.ok and r.message == "제주 박물관 입장권(05/25 14:00)과 시간이 겹쳐서 바꾸지 않았어요."
