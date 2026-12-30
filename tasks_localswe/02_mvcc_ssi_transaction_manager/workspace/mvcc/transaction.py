from __future__ import annotations

from enum import Enum
from typing import TYPE_CHECKING, Any

from .errors import TransactionClosedError, TransactionError

if TYPE_CHECKING:
    from .database import Database

_DELETE_SENTINEL = object()


class TxnState(Enum):
    ACTIVE = "active"
    COMMITTED = "committed"
    ABORTED = "aborted"


class Transaction:
    """A handle for a single MVCC transaction."""

    def __init__(
        self,
        db: Database,
        txn_id: int,
        read_ts: int,
        read_only: bool = False,
    ) -> None:
        self._db = db
        self.txn_id: int = txn_id
        self.read_ts: int = read_ts
        self.commit_ts: int | None = None
        self.read_only: bool = read_only
        self.state: TxnState = TxnState.ACTIVE
        self.write_buffer: dict[str, Any] = {}

    @property
    def is_active(self) -> bool:
        return self.state == TxnState.ACTIVE

    def _ensure_active(self) -> None:
        if self.state != TxnState.ACTIVE:
            raise TransactionClosedError(
                f"Transaction {self.txn_id} is {self.state.value}"
            )

    def read(self, key: str) -> Any | None:
        self._ensure_active()
        if key in self.write_buffer:
            val = self.write_buffer[key]
            return None if val is _DELETE_SENTINEL else val
        return self._db._read(self, key)

    def write(self, key: str, value: Any) -> None:
        self._ensure_active()
        if self.read_only:
            raise TransactionError(f"Transaction {self.txn_id} is read-only")
        self.write_buffer[key] = value

    def delete(self, key: str) -> None:
        self._ensure_active()
        if self.read_only:
            raise TransactionError(f"Transaction {self.txn_id} is read-only")
        self.write_buffer[key] = _DELETE_SENTINEL

    def scan(
        self,
        start_key: str | None = None,
        end_key: str | None = None,
    ) -> list[tuple[str, Any]]:
        self._ensure_active()
        return self._db._scan(self, start_key, end_key)

    def commit(self) -> int:
        self._ensure_active()
        return self._db._commit(self)

    def abort(self) -> None:
        if self.state == TxnState.ABORTED:
            return
        if self.state == TxnState.COMMITTED:
            raise TransactionClosedError(f"Transaction {self.txn_id} already committed")
        self._db._abort(self)

    def __enter__(self) -> Transaction:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        if self.state != TxnState.ACTIVE:
            return
        if exc_type is not None:
            self.abort()
        else:
            self.commit()
