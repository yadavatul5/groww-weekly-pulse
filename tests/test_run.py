from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest

from pulse.run import local_date, previous_run_id, run_id, week_start, window

IST = ZoneInfo("Asia/Kolkata")


@pytest.mark.parametrize(
    ("day", "expected"),
    [
        (date(2026, 12, 21), "2026-W52"),  # Monday
        (date(2026, 12, 27), "2026-W52"),  # Sunday
        (date(2026, 12, 28), "2026-W53"),
        (date(2027, 1, 1), "2026-W53"),
        (date(2027, 1, 3), "2026-W53"),
        (date(2027, 1, 4), "2027-W01"),
        (date(2024, 12, 30), "2025-W01"),
    ],
)
def test_run_id_boundaries(day: date, expected: str) -> None:
    assert run_id(day) == expected


def test_run_id_uses_kolkata_time() -> None:
    # Sunday 20:00 UTC is Monday 01:30 in Kolkata.
    moment = datetime(2027, 1, 3, 20, 0, tzinfo=UTC)
    assert local_date(moment) == date(2027, 1, 4)
    assert run_id(moment) == "2027-W01"
    assert run_id(moment, timezone="UTC") == "2026-W53"


def test_every_day_2026_to_2028() -> None:
    day = date(2026, 1, 1)
    while day <= date(2028, 12, 31):
        year, week, _ = day.isocalendar()
        expected = f"{year}-W{week:02d}"
        for clock in (time(0, 0), time(23, 59)):
            moment = datetime.combine(day, clock, tzinfo=IST).astimezone(UTC)
            assert run_id(moment) == expected
            span = window(moment, weeks=12)
            assert span.end == day
            assert span.start == day - timedelta(days=84)
        assert week_start(expected) <= day <= week_start(expected) + timedelta(days=6)
        day += timedelta(days=1)


def test_window_is_inclusive() -> None:
    span = window(date(2026, 12, 27), weeks=8)
    assert span.start == date(2026, 11, 1)
    assert span.end == date(2026, 12, 27)
    assert span.contains(span.start) and span.contains(span.end)
    assert not span.contains(span.start - timedelta(days=1))
    assert not span.contains(span.end + timedelta(days=1))


def test_window_across_year_rollover() -> None:
    span = window(date(2027, 1, 4), weeks=12)
    assert span.start == date(2026, 10, 12)
    assert span.end == date(2027, 1, 4)


def test_previous_run_id_rollover() -> None:
    assert previous_run_id("2027-W01") == "2026-W53"
    assert previous_run_id("2026-W01") == "2025-W52"


@pytest.mark.parametrize("bad", ["2026-52", "2026-W5", "2027-W53", "2026-W00"])
def test_invalid_run_id(bad: str) -> None:
    with pytest.raises(ValueError, match="invalid run_id"):
        week_start(bad)
