"""Point-in-time foreign exchange quote storage and conversion."""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal

from .currencies import convert_minor_amount
from .models import CurrencyCode, FXQuote, FXRateNotFoundError


def _to_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


class FXRateStore:
    """Stores timestamped FX quotes and resolves effective rates at a given instant."""

    def __init__(self, quotes: list[FXQuote] | None = None) -> None:
        self._quotes: dict[tuple[CurrencyCode, CurrencyCode], list[FXQuote]] = {}
        if quotes:
            for q in quotes:
                self.add_quote(q)

    def add_quote(self, quote: FXQuote) -> None:
        if quote.rate <= Decimal("0"):
            raise ValueError(f"FX rate must be positive, got {quote.rate}")
        normalized = FXQuote(
            base=quote.base,
            quote=quote.quote,
            rate=quote.rate,
            effective_at=_to_utc(quote.effective_at),
        )
        key = (normalized.base, normalized.quote)
        bucket = self._quotes.setdefault(key, [])
        bucket.append(normalized)
        bucket.sort(key=lambda item: item.effective_at)

    def record(
        self,
        base: CurrencyCode,
        quote: CurrencyCode,
        rate: Decimal | str,
        effective_at: datetime,
    ) -> FXQuote:
        q = FXQuote(base=base, quote=quote, rate=Decimal(str(rate)), effective_at=_to_utc(effective_at))
        self.add_quote(q)
        return q

    def _lookup_direct(
        self, base: CurrencyCode, quote: CurrencyCode, at_utc: datetime
    ) -> FXQuote | None:
        bucket = self._quotes.get((base, quote))
        if not bucket:
            return None
        chosen: FXQuote | None = None
        for q in bucket:
            if q.effective_at <= at_utc:
                chosen = q
            else:
                break
        return chosen

    def get_rate(
        self, base: CurrencyCode, quote: CurrencyCode, at: datetime
    ) -> Decimal:
        """Return the latest effective rate for ``base -> quote`` with ``effective_at <= at``."""
        if base == quote:
            return Decimal("1")
        at_utc = _to_utc(at)

        direct = self._lookup_direct(base, quote, at_utc)
        if direct is not None:
            return direct.rate

        inverse = self._lookup_direct(quote, base, at_utc)
        if inverse is not None:
            return Decimal("1") / inverse.rate

        # Triangulate through USD when direct and inverse quotes are absent.
        if base != CurrencyCode.USD and quote != CurrencyCode.USD:
            leg1 = self._resolve_pair(base, CurrencyCode.USD, at_utc)
            leg2 = self._resolve_pair(CurrencyCode.USD, quote, at_utc)
            if leg1 is not None and leg2 is not None:
                return leg1 * leg2

        raise FXRateNotFoundError(
            f"no FX rate for {base.value}->{quote.value} effective at or before {at_utc.isoformat()}"
        )

    def _resolve_pair(
        self, base: CurrencyCode, quote: CurrencyCode, at_utc: datetime
    ) -> Decimal | None:
        direct = self._lookup_direct(base, quote, at_utc)
        if direct is not None:
            return direct.rate
        inverse = self._lookup_direct(quote, base, at_utc)
        if inverse is not None:
            return Decimal("1") / inverse.rate
        return None

    def convert(
        self,
        amount_minor: int,
        source: CurrencyCode,
        target: CurrencyCode,
        at: datetime,
    ) -> tuple[int, Decimal]:
        rate = self.get_rate(source, target, at)
        converted = convert_minor_amount(amount_minor, source, target, rate)
        return converted, rate
