"""Double-entry general ledger with strict per-currency balance enforcement."""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime

from .models import AccountCode, CurrencyCode, JournalEntry, JournalLine, UnbalancedEntryError


class Ledger:
    """Append-only double-entry general ledger."""

    def __init__(self) -> None:
        self._entries: list[JournalEntry] = []
        self._by_id: dict[str, JournalEntry] = {}
        self._seq = 0

    def next_entry_id(self) -> str:
        self._seq += 1
        return f"je_{self._seq:06d}"

    @staticmethod
    def validate_balanced(lines: tuple[JournalLine, ...] | list[JournalLine]) -> None:
        totals: dict[CurrencyCode, tuple[int, int]] = {}
        for line in lines:
            d, c = totals.get(line.currency, (0, 0))
            totals[line.currency] = (d + line.debit_minor, c + line.credit_minor)
        for cur, (debits, credits) in totals.items():
            if debits != credits:
                raise UnbalancedEntryError(
                    f"unbalanced journal entry in {cur.value}: debits={debits}, credits={credits}"
                )

    def post(
        self,
        *,
        posted_at: datetime,
        reference_type: str,
        reference_id: str,
        lines: list[JournalLine],
        description: str = "",
        entry_id: str | None = None,
    ) -> JournalEntry:
        filtered = tuple(ln for ln in lines if ln.debit_minor > 0 or ln.credit_minor > 0)
        if not filtered:
            raise ValueError("cannot post empty journal entry")
        self.validate_balanced(filtered)
        eid = entry_id or self.next_entry_id()
        if eid in self._by_id:
            raise ValueError(f"duplicate journal entry_id: {eid}")
        entry = JournalEntry(
            entry_id=eid,
            posted_at=posted_at,
            reference_type=reference_type,
            reference_id=reference_id,
            lines=filtered,
            description=description,
        )
        self._entries.append(entry)
        self._by_id[eid] = entry
        return entry

    @property
    def entries(self) -> tuple[JournalEntry, ...]:
        return tuple(self._entries)

    def get(self, entry_id: str) -> JournalEntry:
        return self._by_id[entry_id]

    def entries_for_reference(self, reference_type: str, reference_id: str) -> list[JournalEntry]:
        return [
            e
            for e in self._entries
            if e.reference_type == reference_type and e.reference_id == reference_id
        ]

    def account_balance(
        self,
        account: AccountCode,
        currency: CurrencyCode,
        *,
        customer_id: str | None = None,
    ) -> int:
        """Return signed ``debits - credits`` balance for an account and currency."""
        total = 0
        for entry in self._entries:
            for line in entry.lines:
                if line.account != account or line.currency != currency:
                    continue
                if customer_id is not None and line.customer_id != customer_id:
                    continue
                total += line.debit_minor - line.credit_minor
        return total

    def trial_balance(self, currency: CurrencyCode) -> dict[AccountCode, int]:
        """Return ``debits - credits`` by account for ``currency``."""
        balances: dict[AccountCode, int] = defaultdict(int)
        for entry in self._entries:
            for line in entry.lines:
                if line.currency == currency:
                    balances[line.account] += line.debit_minor - line.credit_minor
        return dict(balances)

    def check_global_balance(self) -> dict[CurrencyCode, int]:
        """Return net ``sum(debits) - sum(credits)`` per currency (must all be 0)."""
        net: dict[CurrencyCode, int] = defaultdict(int)
        for entry in self._entries:
            for line in entry.lines:
                net[line.currency] += line.debit_minor - line.credit_minor
        return dict(net)
