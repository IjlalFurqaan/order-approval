"""Delivery date rules. This file does not use the database or the current time."""

from collections.abc import Mapping
from datetime import date


def next_open_day(calendar: Mapping[date, bool], from_date: date) -> date | None:
    """Return the first open day on or after `from_date`, or None if there is none.

    A date that is not in the calendar counts as closed. We do not guess.
    """
    return min(
        (day for day, is_open in calendar.items() if is_open and day >= from_date), default=None
    )
