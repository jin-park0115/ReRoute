"""#351 연속 지연·정정 공지는 받은 순서와 상관없이 같은 도착 시각이 된다."""
from datetime import datetime, timedelta
from itertools import permutations

import pytest

from reroute.pipeline.notice_chain import latest
from reroute.types import Event

T0 = datetime.fromisoformat("2027-01-15T06:00:00+09:00")


def at(clock, day=15):
    return datetime.fromisoformat(f"2027-01-{day}T{clock}:00+09:00")


def pick(*pairs, booked="10:40"):
    """(변경 전, 변경 후)를 받은 순서대로."""
    rows = [Event(event_id=f"E{i}", source="email", source_record_id=f"m{i}", sender_verified=True, trip_id="T",
                  type="flight_arrival_changed", flight="RR901", occurred_at=T0 + timedelta(minutes=i),
                  before=b if isinstance(b, datetime) else at(b), after=a if isinstance(a, datetime) else at(a))
            for i, (b, a) in enumerate(pairs)]
    chosen = latest(at(booked), rows)
    return chosen and chosen.after.strftime("%d %H:%M")


AGAIN = [("10:40", "13:10"), ("13:10", "20:40"), ("20:40", "22:30"), ("22:30", "20:40"), ("20:40", "22:30")]
CHAIN = [("10:40", "13:10"), ("13:10", "18:00"), ("18:00", "20:40"), ("20:40", "22:30"), ("22:30", "20:40")]


def test_linked_notices_never_settle_on_a_wrong_time_in_any_order():
    results = [pick(*order) for order in permutations(CHAIN)]
    assert pick(*CHAIN) == "15 20:40"
    assert set(results) == {"15 20:40"}


@pytest.mark.parametrize("pairs, expected", [
    ([("10:40", "12:40"), ("10:40", "12:40"), ("12:40", "20:40")], "15 20:40"),  # 영문 중복
    ([("10:40", "12:40"), ("12:40", "20:40"), ("10:40", "12:40")], "15 20:40"),  # 늦은 재전송은 되돌리지 않는다
    ([("10:40", "12:40"), ("10:40", "11:20")], "15 11:20"),  # 매번 예약 시각에서 말하는 공지: 늦게 받은 정정
    ([("10:40", "20:40"), ("20:40", "10:40")], "15 10:40"),  # 정시 복귀
    ([("22:30", at("00:30", 16)), ("10:40", "22:30")], "16 00:30"),  # 자정 통과 + 역순
    (AGAIN, None),
    ([*AGAIN, ("10:40", "13:10")], None),  # 무관한 과거 중복은 보류를 풀지 않는다
    ([*AGAIN, ("10:40", "13:10"), ("13:10", "20:40")], None),
    ([*AGAIN[1:], ("10:40", "13:10")], None),  # 늦게 온 앞 공지도 재지연 여부는 알려 주지 않는다
    ([*AGAIN, ("22:30", "21:30")], "15 21:30"),  # 새 공지가 오면 풀린다
    ([*AGAIN, ("20:40", "21:00")], "15 21:00"),
    ([*AGAIN[:3], AGAIN[2], AGAIN[3]], "15 20:40"),  # 정정 전에 온 영문 중복은 보류하지 않는다
    ([("13:10", "18:00")], None),  # 앞 공지가 아직 없음
    ([("10:40", "13:10"), ("15:00", "18:00")], None),  # 가운데 공지가 빠짐
    ([("10:40", "13:10"), ("10:40", "20:40"), ("13:10", "10:40")], None),  # 이은 결과와 받은 순서가 다름
    ([("10:40", "20:40"), ("20:40", "10:40"), ("10:40", "20:40")], None),  # 재전송인지 다시 지연인지 모름
])
def test_notice_order_edges(pairs, expected):
    assert pick(*pairs) == expected
