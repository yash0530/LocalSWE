"""Subscription plan change proration calculations."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from .calendar import to_utc, to_zone
from .currencies import round_minor
from .models import Plan, ProrationResult

_STANDARD_YEAR_DAYS = Decimal("365")


def _period_fraction(
    period_start: datetime,
    period_end: datetime,
    change_at: datetime,
    tz_name: str,
    interval: str = "month",
) -> tuple[Decimal, Decimal]:
    """Compute ``(elapsed_fraction, remaining_fraction)`` for a plan change."""
    start_local = to_zone(period_start, tz_name)
    end_local = to_zone(period_end, tz_name)
    change_local = to_zone(change_at, tz_name)

    change_utc = to_utc(change_at)
    start_utc = to_utc(period_start)
    end_utc = to_utc(period_end)
    if change_utc <= start_utc:
        return Decimal("0"), Decimal("1")
    if change_utc >= end_utc:
        return Decimal("1"), Decimal("0")

    elapsed_days = Decimal((change_local.date() - start_local.date()).days)
    if interval == "year":
        total_days = _STANDARD_YEAR_DAYS
    else:
        total_days = Decimal((end_local.date() - start_local.date()).days)

    if total_days <= 0:
        return Decimal("1"), Decimal("0")

    elapsed_fraction = min(Decimal("1"), max(Decimal("0"), elapsed_days / total_days))
    remaining_fraction = Decimal("1") - elapsed_fraction
    return elapsed_fraction, remaining_fraction


def calculate_proration(
    *,
    old_plan: Plan,
    new_plan: Plan,
    period_start: datetime,
    period_end: datetime,
    change_at: datetime,
    tz_name: str = "UTC",
) -> ProrationResult:
    """Calculate credit for unused time on ``old_plan`` and charge for ``new_plan``."""
    elapsed_frac, remaining_frac = _period_fraction(
        period_start, period_end, change_at, tz_name, interval=old_plan.interval
    )
    unused_credit = round_minor(Decimal(old_plan.price_minor) * remaining_frac)
    new_charge = round_minor(Decimal(new_plan.price_minor) * remaining_frac)
    return ProrationResult(
        unused_credit_minor=unused_credit,
        new_charge_minor=new_charge,
        net_due_minor=new_charge - unused_credit,
        elapsed_fraction=elapsed_frac,
        remaining_fraction=remaining_frac,
        period_start=period_start,
        period_end=period_end,
        change_at=change_at,
    )


def calculate_cancellation_credit(
    *,
    plan: Plan,
    period_start: datetime,
    period_end: datetime,
    cancel_at: datetime,
    tz_name: str = "UTC",
) -> int:
    """Calculate unused-period credit minor units on mid-cycle cancellation."""
    _, remaining_frac = _period_fraction(
        period_start, period_end, cancel_at, tz_name, interval=plan.interval
    )
    return round_minor(Decimal(plan.price_minor) * remaining_frac)
