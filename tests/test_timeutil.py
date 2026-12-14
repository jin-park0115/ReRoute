from datetime import date

import pytest

from reroute.tools.timeutil import add_minutes, as_utc, local_time, parse_aware


def test_different_offsets_same_instant():
    close = local_time(date(2027, 5, 24), "20:00", "Asia/Seoul")
    assert as_utc(close) == as_utc("2027-05-24T07:00:00-04:00")
    assert as_utc(close) < as_utc("2027-05-24T11:01:00Z")
    with pytest.raises(ValueError):
        parse_aware("2027-05-24T20:00:00")


@pytest.mark.parametrize("clock", ["9:00", "20:00:01", "25:00", "02:30"])
def test_bad_clock_or_dst_gap(clock):
    with pytest.raises(ValueError):
        local_time(date(2027, 3, 14), clock, "America/New_York")


def test_elapsed_minutes_across_dst():
    start = local_time(date(2027, 3, 14), "01:50", "America/New_York")
    assert add_minutes(start, 20).isoformat() == "2027-03-14T03:10:00-04:00"
