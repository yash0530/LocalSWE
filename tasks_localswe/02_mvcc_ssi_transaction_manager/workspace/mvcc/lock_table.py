from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .transaction import Transaction


class ConflictManager:
    """Tracks read/write conflict metadata across active and committed transactions."""

    def __init__(self) -> None:
        self._transactions: dict[int, Transaction] = {}

    def register(self, tx: Transaction) -> None:
        self._transactions[tx.txn_id] = tx

    def on_read(self, tx: Transaction, key: str) -> None:
        """Hook called when a transaction reads a point key."""

    def on_scan(
        self,
        tx: Transaction,
        start_key: str | None,
        end_key: str | None,
    ) -> None:
        """Hook called when a transaction scans a half-open key range [start_key, end_key)."""

    def on_commit(self, tx: Transaction) -> None:
        """Hook called before a transaction commits; may raise SerializationError."""

    def on_abort(self, tx: Transaction) -> None:
        """Hook called when a transaction aborts."""
