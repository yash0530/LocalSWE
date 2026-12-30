"""Coupon validation, discount calculation, and tax-mode ordering."""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal

from .currencies import allocate_largest_remainder, round_minor
from .models import BillingError, Coupon, CouponType, CurrencyCode, TaxRule
from .tax import compute_exclusive_tax, extract_inclusive_tax


def validate_coupon(
    coupon: Coupon,
    currency: CurrencyCode,
    at: datetime,
    redemption_count: int = 0,
) -> None:
    if not coupon.active:
        raise BillingError(f"coupon {coupon.code!r} is inactive")
    at_utc = at.astimezone(timezone.utc) if at.tzinfo else at.replace(tzinfo=timezone.utc)
    if coupon.expires_at is not None:
        exp = coupon.expires_at
        exp_utc = exp.astimezone(timezone.utc) if exp.tzinfo else exp.replace(tzinfo=timezone.utc)
        if at_utc >= exp_utc:
            raise BillingError(f"coupon {coupon.code!r} expired at {exp_utc.isoformat()}")
    if coupon.max_redemptions is not None and redemption_count >= coupon.max_redemptions:
        raise BillingError(f"coupon {coupon.code!r} has reached max redemptions")
    if coupon.coupon_type == CouponType.FIXED_AMOUNT:
        if coupon.currency is not None and coupon.currency != currency:
            raise BillingError(
                f"coupon {coupon.code!r} currency {coupon.currency.value} != {currency.value}"
            )
        if coupon.amount_minor < 0:
            raise BillingError(f"coupon {coupon.code!r} amount must be non-negative")
    elif coupon.coupon_type == CouponType.PERCENT:
        if coupon.percent < Decimal("0") or coupon.percent > Decimal("100"):
            raise BillingError(f"coupon {coupon.code!r} percent out of range: {coupon.percent}")


def compute_discount_amount(base_minor: int, coupon: Coupon | None) -> int:
    """Compute non-negative coupon discount capped at ``base_minor``."""
    if coupon is None or base_minor <= 0:
        return 0
    if coupon.coupon_type == CouponType.PERCENT:
        raw = (Decimal(base_minor) * coupon.percent) / Decimal("100")
        return min(base_minor, round_minor(raw))
    return min(base_minor, coupon.amount_minor)


def allocate_coupon_discounts(
    line_bases: list[int],
    coupon: Coupon | None,
) -> list[int]:
    """Allocate a coupon discount deterministically across line bases."""
    if not line_bases:
        return []
    if coupon is None:
        return [0] * len(line_bases)
    if coupon.coupon_type == CouponType.PERCENT:
        return [compute_discount_amount(base, coupon) for base in line_bases]
    total_base = sum(line_bases)
    total_discount = min(total_base, coupon.amount_minor)
    weights = [Decimal(max(0, b)) for b in line_bases]
    return allocate_largest_remainder(total_discount, weights)


def apply_coupon_and_tax_to_line(
    *,
    gross_minor: int,
    discount_minor: int,
    tax_rule: TaxRule | None,
    tax_inclusive: bool,
) -> tuple[int, int, int, int]:
    """Compute ``(applied_discount, net_minor, tax_minor, total_minor)`` for one line.

    Per ``docs/SPEC.md``:
    - Tax-exclusive: discount reduces the pre-tax base; tax is computed on ``gross - discount``.
    - Tax-inclusive: discount reduces the tax-inclusive total; tax is extracted from ``gross - discount``.
    """
    applied_discount = min(max(0, discount_minor), max(0, gross_minor))
    if tax_inclusive:
        pre_net, _ = extract_inclusive_tax(gross_minor, tax_rule)
        discounted_net = max(0, pre_net - applied_discount)
        tax_minor = compute_exclusive_tax(discounted_net, tax_rule)
        total_minor = discounted_net + tax_minor
        return applied_discount, discounted_net, tax_minor, total_minor
    else:
        tax_minor = compute_exclusive_tax(gross_minor, tax_rule)
        net_minor = gross_minor - applied_discount
        total_minor = max(0, gross_minor + tax_minor - applied_discount)
        return applied_discount, net_minor, tax_minor, total_minor
