from datetime import date, timedelta

from app.delivery_dates import next_open_day


def weekday_calendar(start: date, days: int, holidays: set[date] | None = None) -> dict[date, bool]:
    dates = [start + timedelta(days=n) for n in range(days)]
    return {day: day.weekday() < 5 and day not in (holidays or set()) for day in dates}


def test_open_day_is_returned_unchanged() -> None:
    monday = date(2026, 6, 1)
    assert next_open_day(weekday_calendar(monday, 14), monday) == monday


def test_weekend_rolls_to_monday() -> None:
    calendar = weekday_calendar(date(2026, 6, 1), 14)
    assert next_open_day(calendar, date(2026, 6, 6)) == date(2026, 6, 8)


def test_holidays_and_weekend_across_year_boundary() -> None:
    # Thursday 31 December and Friday 1 January are closed, then comes a weekend.
    holidays = {date(2026, 12, 31), date(2027, 1, 1)}
    calendar = weekday_calendar(date(2026, 12, 28), 14, holidays)
    assert next_open_day(calendar, date(2026, 12, 31)) == date(2027, 1, 4)


def test_no_open_day_in_the_window() -> None:
    start = date(2026, 6, 1)
    assert next_open_day({start + timedelta(days=n): False for n in range(90)}, start) is None
    assert next_open_day({}, start) is None


def test_days_before_from_date_are_ignored() -> None:
    assert next_open_day({date(2026, 6, 1): True}, date(2026, 6, 2)) is None


def test_missing_dates_count_as_closed_and_order_does_not_matter() -> None:
    calendar = {date(2026, 6, 5): True, date(2026, 6, 3): True}
    assert next_open_day(calendar, date(2026, 6, 2)) == date(2026, 6, 3)
