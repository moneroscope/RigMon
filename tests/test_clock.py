"""Times and dates in messages, in both formats."""

from __future__ import annotations

from datetime import date, datetime

import pytest

from rigmon.bot import clock, incidents


@pytest.fixture(autouse=True)
def restored():
    yield
    clock.use(twelve_hour=True)


@pytest.mark.parametrize(
    ("hour", "twelve", "full"),
    [(0, "12:05 AM", "00:05"), (9, "9:05 AM", "09:05"), (11, "11:05 AM", "11:05"),
     (12, "12:05 PM", "12:05"), (13, "1:05 PM", "13:05"), (23, "11:05 PM", "23:05")],
)
def test_every_part_of_the_day(hour, twelve, full):
    assert clock.clock(hour, 5) == twelve
    clock.use(twelve_hour=False)
    assert clock.clock(hour, 5) == full


def test_dates_and_seconds():
    moment = datetime(2027, 1, 31, 14, 20, 5)
    assert clock.time_of(moment, seconds=True) == "2:20:05 PM"
    assert clock.day_and_time(moment) == "Jan 31 2:20 PM"
    clock.use(twelve_hour=False)
    assert clock.time_of(moment, seconds=True) == "14:20:05"
    assert clock.day(date(2027, 1, 31)) == "31.01."


def test_a_period_shows_dates_only_across_midnight():
    start = datetime(2027, 1, 31, 23, 50).timestamp()
    assert incidents.period(start - 600, start) == "10 min · 11:40 PM–11:50 PM"
    assert incidents.period(start, start + 1200) == "20 min · Jan 31 11:50 PM–Feb 1 12:10 AM"
