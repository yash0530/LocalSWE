from __future__ import annotations

from typing import Any

from .errors import SerializationError
from .lock_table import ConflictManager
from .storage import VersionStore, key_in_range
from .transaction import _DELETE_SENTINEL, Transaction, TxnState


class Database:
    """In-memory MVCC key-value database (currently Snapshot Isolation)."""

    def __init__(self) -> None:
        self._store = VersionStore()
        self._conflicts = ConflictManager()
        self._next_txn_id: int = 1
        self._clock: int = 0
        self._active_count: int = 0
        self._committed_count: int = 0
        self._aborted_count: int = 0
        self._serialization_aborts: int = 0

    def begin(self, read_only: bool = False) -> Transaction:
        txn_id = self._next_txn_id
        self._next_txn_id += 1
        tx = Transaction(db=self, txn_id=txn_id, read_ts=self._clock, read_only=read_only)
        self._active_count += 1
        self._conflicts.register(tx)
        return tx

    def _read(self, tx: Transaction, key: str) -> Any | None:
        ver = self._store.get_visible(key, tx.read_ts)
        self._conflicts.on_read(tx, key)
        if ver is None or ver.is_tombstone:
            return None
        return ver.value

    def _scan(
        self,
        tx: Transaction,
        start_key: str | None,
        end_key: str | None,
    ) -> list[tuple[str, Any]]:
        visible = self._store.scan_visible(start_key, end_key, tx.read_ts)
        self._conflicts.on_scan(tx, start_key, end_key)
        for key, val in tx.write_buffer.items():
            if not key_in_range(key, start_key, end_key):
                continue
            if val is _DELETE_SENTINEL:
                visible.pop(key, None)
            else:
                visible[key] = val
        return sorted(visible.items(), key=lambda kv: kv[0])

    def _commit(self, tx: Transaction) -> int:
        # First-committer-wins write-write conflict check
        for key in tx.write_buffer:
            if self._store.has_conflict_after(key, tx.read_ts):
                self._abort(tx, serialization=True)
                raise SerializationError(f"Write-write conflict on key {key!r}")

        try:
            self._conflicts.on_commit(tx)
        except SerializationError:
            self._abort(tx, serialization=True)
            raise

        if tx.write_buffer:
            self._clock += 1
            commit_ts = self._clock
            for key, val in tx.write_buffer.items():
                if val is _DELETE_SENTINEL:
                    self._store.put_version(key, None, commit_ts, tx.txn_id, is_tombstone=True)
                else:
                    self._store.put_version(key, val, commit_ts, tx.txn_id, is_tombstone=False)
        else:
            commit_ts = self._clock

        tx.commit_ts = commit_ts
        tx.state = TxnState.COMMITTED
        self._active_count -= 1
        self._committed_count += 1
        return commit_ts

    def _abort(self, tx: Transaction, serialization: bool = False) -> None:
        tx.write_buffer.clear()
        tx.state = TxnState.ABORTED
        self._active_count -= 1
        self._aborted_count += 1
        if serialization:
            self._serialization_aborts += 1
        self._conflicts.on_abort(tx)

    def stats(self) -> dict[str, int]:
        return {
            "active": self._active_count,
            "committed": self._committed_count,
            "aborted": self._aborted_count,
            "serialization_aborts": self._serialization_aborts,
        }
