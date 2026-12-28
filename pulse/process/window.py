"""Time-window filtering for reviews."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import date

from pulse.models import RawReview
from pulse.run import DEFAULT_WINDOW_WEEKS, Window, window


def in_window(day: date, span: Window) -> bool:
    return span.contains(day)


def filter_window(
    reviews: Iterable[RawReview], run_date: date, weeks: int = DEFAULT_WINDOW_WEEKS
) -> list[RawReview]:
    """Keep reviews dated within `[run_date - weeks, run_date]`."""
    span = window(run_date, weeks)
    return [r for r in reviews if in_window(r.date, span)]
