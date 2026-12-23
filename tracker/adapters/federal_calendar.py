"""US federal business-day helpers for certification due dates."""
from __future__ import annotations

import datetime as dt
from typing import Optional


def _nth_weekday(year: int, month: int, weekday: int, n: int) -> dt.date:
    d = dt.date(year, month, 1)
    while d.weekday() != weekday:
        d += dt.timedelta(days=1)
    return d + dt.timedelta(weeks=n - 1)


def _last_weekday(year: int, month: int, weekday: int) -> dt.date:
    if month == 12:
        d = dt.date(year + 1, 1, 1) - dt.timedelta(days=1)
    else:
        d = dt.date(year, month + 1, 1) - dt.timedelta(days=1)
    while d.weekday() != weekday:
        d -= dt.timedelta(days=1)
    return d


def _observed(d: dt.date) -> dt.date:
    if d.weekday() == 5:
        return d - dt.timedelta(days=1)
    if d.weekday() == 6:
        return d + dt.timedelta(days=1)
    return d


def federal_holidays(year: int) -> set:
    days = {
        _observed(dt.date(year, 1, 1)),
        _nth_weekday(year, 1, 0, 3),
        _nth_weekday(year, 2, 0, 3),
        _last_weekday(year, 5, 0),
        _observed(dt.date(year, 6, 19)),
        _observed(dt.date(year, 7, 4)),
        _nth_weekday(year, 9, 0, 1),
        _nth_weekday(year, 10, 0, 2),
        _observed(dt.date(year, 11, 11)),
        _nth_weekday(year, 11, 3, 4),
        _observed(dt.date(year, 12, 25)),
    }
    next_new_year = dt.date(year + 1, 1, 1)
    if next_new_year.weekday() == 5:
        days.add(dt.date(year, 12, 31))
    return days


def is_non_business_day(d: dt.date) -> bool:
    return d.weekday() >= 5 or d in federal_holidays(d.year)


def next_business_day(d: dt.date) -> dt.date:
    nxt = d + dt.timedelta(days=1)
    while is_non_business_day(nxt):
        nxt += dt.timedelta(days=1)
    return nxt


def in_weekend_or_holiday_window(due: Optional[dt.date], first_cert: Optional[dt.date]) -> bool:
    if due is None or first_cert is None:
        return False
    if not is_non_business_day(due):
        return False
    return due < first_cert <= next_business_day(due)
