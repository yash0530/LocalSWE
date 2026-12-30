"""ISO 4217 currency precision, banker's rounding, and deterministic allocation."""

from __future__ import annotations

from decimal import Decimal, ROUND_HALF_EVEN
from typing import Iterable, Sequence

from .models import CurrencyCode, Money

MINOR_UNIT_EXPONENTS: dict[CurrencyCode, int] = {
    CurrencyCode.USD: 2,
    CurrencyCode.EUR: 2,
    CurrencyCode.GBP: 2,
    CurrencyCode.CHF: 2,
    CurrencyCode.CAD: 2,
    CurrencyCode.JPY: 0,
    CurrencyCode.KRW: 0,
    CurrencyCode.BHD: 3,
    CurrencyCode.KWD: 3,
}


def minor_unit_exponent(currency: CurrencyCode) -> int:
    """Return the ISO 4217 decimal exponent (minor digits) for ``currency``."""
    return MINOR_UNIT_EXPONENTS[currency]


def minor_unit_scale(currency: CurrencyCode) -> Decimal:
    """Return 10**exponent as a Decimal."""
    return Decimal(10) ** minor_unit_exponent(currency)


def round_minor(value: Decimal | int) -> int:
    """Round a Decimal already denominated in minor units using ROUND_HALF_EVEN."""
    dec = value if isinstance(value, Decimal) else Decimal(value)
    return int(dec.quantize(Decimal("1"), rounding=ROUND_HALF_EVEN))


def major_to_minor(amount: Decimal | str | int, currency: CurrencyCode) -> int:
    """Convert a major-unit decimal amount into rounded integer minor units."""
    dec = amount if isinstance(amount, Decimal) else Decimal(str(amount))
    return round_minor(dec * minor_unit_scale(currency))


def minor_to_major(amount_minor: int, currency: CurrencyCode) -> Decimal:
    """Convert integer minor units to an exact Decimal in major units."""
    exp = minor_unit_exponent(currency)
    scale = Decimal(10) ** exp
    quant = Decimal(1).scaleb(-exp)
    return (Decimal(amount_minor) / scale).quantize(quant)


def format_money(money: Money) -> str:
    """Format a Money value with its ISO currency code."""
    return f"{money.currency.value} {minor_to_major(money.amount_minor, money.currency)}"


def convert_minor_amount(
    amount_minor: int,
    source_currency: CurrencyCode,
    target_currency: CurrencyCode,
    rate: Decimal,
) -> int:
    """Convert integer minor units between currencies with differing exponents.

    ``rate`` is expressed as major units of ``target_currency`` per 1 major unit
    of ``source_currency``.
    """
    if source_currency == target_currency and rate == Decimal("1"):
        return amount_minor
    src_major = Decimal(amount_minor) / minor_unit_scale(source_currency)
    tgt_major = src_major * rate
    return round_minor(tgt_major * minor_unit_scale(target_currency))


def allocate_largest_remainder(total_minor: int, weights: Sequence[Decimal]) -> list[int]:
    """Deterministically distribute ``total_minor`` across ``weights``.

    Uses largest-remainder apportionment so ``sum(result) == total_minor`` exactly.
    Negative totals are allocated by magnitude and negated.
    """
    if not weights:
        return []
    sign = -1 if total_minor < 0 else 1
    target = abs(total_minor)
    weight_sum = sum(weights, Decimal("0"))
    if target == 0 or weight_sum == 0:
        return [0] * len(weights)

    floors: list[int] = []
    remainders: list[tuple[Decimal, int]] = []
    for idx, w in enumerate(weights):
        exact = (Decimal(target) * w) / weight_sum
        floored = int(exact)
        floors.append(floored)
        remainders.append((exact - Decimal(floored), idx))

    residual = target - sum(floors)
    # Sort descending by fractional remainder, then ascending by index for determinism.
    remainders.sort(key=lambda item: (-item[0], item[1]))
    for i in range(residual):
        floors[remainders[i][1]] += 1
    return [sign * x for x in floors]


def allocate_even(total_minor: int, parts: int) -> list[int]:
    """Split ``total_minor`` as evenly as possible into ``parts`` buckets."""
    if parts <= 0:
        raise ValueError("parts must be positive")
    return allocate_largest_remainder(total_minor, [Decimal("1")] * parts)


def sum_minor(values: Iterable[int]) -> int:
    return sum(values, 0)
