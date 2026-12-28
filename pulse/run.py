"""Run identity and review-window calculation."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

DEFAULT_TIMEZONE = "Asia/Kolkata"
DEFAULT_WINDOW_WEEKS = 12

_RUN_ID_PATTERN = re.compile(r"^(\d{4})-W(\d{2})$")


def local_date(when: date | datetime | None = None, timezone: str = DEFAULT_TIMEZONE) -> date:
    """Return the calendar date of `when` in `timezone`.

    Aware datetimes are converted to `timezone`. Naive datetimes and plain dates are
    treated as already local.
    """
    tz = ZoneInfo(timezone)
    if when is None:
        return datetime.now(tz).date()
    if isinstance(when, datetime):
        return when.astimezone(tz).date() if when.tzinfo is not None else when.date()
    return when


def run_id(when: date | datetime | None = None, timezone: str = DEFAULT_TIMEZONE) -> str:
    """Return the ISO week of `when` in `timezone`, e.g. `2026-W52`."""
    year, week, _ = local_date(when, timezone).isocalendar()
    return f"{year:04d}-W{week:02d}"


def week_start(rid: str) -> date:
    """Return the Monday that starts the ISO week named by `rid`."""
    match = _RUN_ID_PATTERN.match(rid)
    if not match:
        raise ValueError(f"invalid run_id {rid!r}; expected YYYY-Www, e.g. 2026-W52")
    year, week = int(match.group(1)), int(match.group(2))
    try:
        return date.fromisocalendar(year, week, 1)
    except ValueError as exc:
        raise ValueError(f"invalid run_id {rid!r}: {exc}") from exc


def previous_run_id(rid: str) -> str:
    return run_id(week_start(rid) - timedelta(weeks=1))


def completed_run_id(when: date | datetime | None = None, timezone: str = DEFAULT_TIMEZONE) -> str:
    """Return the most recent ISO week that has fully ended at `when`."""
    return previous_run_id(run_id(when, timezone))


@dataclass(frozen=True)
class Window:
    """Inclusive date range of reviews covered by a run."""

    start: date
    end: date

    def contains(self, day: date) -> bool:
        return self.start <= day <= self.end


def window(
    when: date | datetime | None = None,
    weeks: int = DEFAULT_WINDOW_WEEKS,
    timezone: str = DEFAULT_TIMEZONE,
) -> Window:
    """Return `[run_date - weeks, run_date]` for the local run date of `when`."""
    if weeks < 1:
        raise ValueError(f"weeks must be positive (got {weeks})")
    end = local_date(when, timezone)
    return Window(start=end - timedelta(weeks=weeks), end=end)
