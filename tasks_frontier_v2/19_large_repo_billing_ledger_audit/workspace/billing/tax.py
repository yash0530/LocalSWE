"""Tax calculation utilities for exclusive, inclusive, and reverse-charge rules."""

from __future__ import annotations

from decimal import Decimal

from .currencies import round_minor
from .models import TaxRule


def effective_rate(rule: TaxRule | None) -> Decimal:
    if rule is None or rule.reverse_charge:
        return Decimal("0")
    return rule.rate


def compute_exclusive_tax(taxable_base_minor: int, rule: TaxRule | None) -> int:
    """Compute tax added on top of a tax-exclusive net base."""
    rate = effective_rate(rule)
    if rate == Decimal("0") or taxable_base_minor == 0:
        return 0
    return round_minor(Decimal(taxable_base_minor) * rate)


def extract_inclusive_tax(inclusive_total_minor: int, rule: TaxRule | None) -> tuple[int, int]:
    """Split a tax-inclusive gross amount into ``(net_minor, tax_minor)``.

    Guarantees ``net_minor + tax_minor == inclusive_total_minor`` strictly.
    """
    rate = effective_rate(rule)
    if rate == Decimal("0") or inclusive_total_minor == 0:
        return inclusive_total_minor, 0
    net_minor = round_minor(Decimal(inclusive_total_minor) / (Decimal("1") + rate))
    tax_minor = inclusive_total_minor - net_minor
    return net_minor, tax_minor


def compute_compound_tax(
    taxable_base_minor: int, rules: list[TaxRule]
) -> tuple[int, list[tuple[str, int]]]:
    """Apply a sequence of exclusive tax rules, returning total and breakdown."""
    breakdown: list[tuple[str, int]] = []
    running_base = taxable_base_minor
    total_tax = 0
    for rule in rules:
        t = compute_exclusive_tax(running_base, rule)
        breakdown.append((rule.label, t))
        total_tax += t
        running_base += t
    return total_tax, breakdown


def tax_summary_by_rate(lines: list[tuple[Decimal, int]]) -> dict[Decimal, int]:
    """Aggregate tax amounts grouped by tax rate."""
    out: dict[Decimal, int] = {}
    for rate, tax_minor in lines:
        out[rate] = out.get(rate, 0) + tax_minor
    return out
