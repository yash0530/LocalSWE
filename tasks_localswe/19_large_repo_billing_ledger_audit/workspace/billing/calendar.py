"""Timezone-aware billing calendar utilities."""

from __future__ import annotations

import calendar
from datetime import datetime, timezone
from zoneinfo import ZoneInfo


def is_leap_year(year: int) -> bool:
    return calendar.isleap(year)


def days_in_month(year: int, month: int) -> int:
    return calendar.monthrange(year, month)[1]


def ensure_aware(dt: datetime, tz_name: str = "UTC") -> datetime:
    """Attach ``tz_name`` if ``dt`` is naive, otherwise return it unchanged."""
    if dt.tzinfo is None:
        return dt.replace(tzinfo=ZoneInfo(tz_name))
    return dt


def to_utc(dt: datetime, default_tz: str = "UTC") -> datetime:
    """Convert a datetime to UTC."""
    return ensure_aware(dt, default_tz).astimezone(timezone.utc)


def to_zone(dt: datetime, tz_name: str) -> datetime:
    """Convert an instant to the given IANA timezone."""
    return ensure_aware(dt, "UTC").astimezone(ZoneInfo(tz_name))


def add_billing_months(
    start: datetime, months: int, tz_name: str, anchor_day: int | None = None
) -> datetime:
    """Advance ``start`` by ``months`` in the customer's IANA timezone.

    Preserves local wall-clock time and clamps ``anchor_day`` to the target
    month's last valid day (e.g. Jan 31 -> Feb 28 in non-leap, Feb 29 in leap).
    """
    tz = ZoneInfo(tz_name)
    local = to_zone(start, tz_name)
    anchor = anchor_day if anchor_day is not None else local.day

    total_months = (local.month - 1) + months
    year = local.year + total_months // 12
    month = (total_months % 12) + 1
    day = min(anchor, days_in_month(year, month))

    return datetime(
        year,
        month,
        day,
        local.hour,
        local.minute,
        local.second,
        local.microsecond,
        tzinfo=tz,
    )


def add_billing_years(
    start: datetime, years: int, tz_name: str, anchor_day: int | None = None
) -> datetime:
    """Advance ``start`` by ``years`` in the customer's timezone, clamping Feb 29."""
    return add_billing_months(start, years * 12, tz_name, anchor_day=anchor_day)


def elapsed_utc_seconds(start: datetime, end: datetime) -> int:
    """Exact real elapsed UTC seconds between two instants."""
    delta = to_utc(end) - to_utc(start)
    return int(delta.total_seconds())


def period_bounds(
    start: datetime,
    interval: str,
    interval_count: int,
    tz_name: str,
    anchor_day: int | None = None,
) -> tuple[datetime, datetime]:
    """Compute ``(period_start, period_end)`` in the tenant's timezone."""
    local_start = to_zone(start, tz_name)
    if interval == "month":
        local_end = add_billing_months(local_start, interval_count, tz_name, anchor_day)
    elif interval == "year":
        local_end = add_billing_years(local_start, interval_count, tz_name, anchor_day)
    else:
        raise ValueError(f"unsupported billing interval: {interval!r}")
    return local_start, local_end
