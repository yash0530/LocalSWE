#!/usr/bin/env bash
set -euo pipefail

cat > mvcc/lock_table.py <<'PY'
from __future__ import annotations

from typing import TYPE_CHECKING

from .errors import SerializationError
from .storage import VersionStore, key_in_range
from .transaction import TxnState

if TYPE_CHECKING:
    from .transaction import Transaction


class ConflictManager:
    """Serializable Snapshot Isolation (Cahill et al. 2008) conflict manager.

    Tracks point and range-predicate SIREAD locks and concurrent rw-antidependency
    edges (in_conflicts / out_conflicts) to detect dangerous rw -> rw structures
    across active and committed transactions without global serialization.
    """

    def __init__(self, store: VersionStore | None = None) -> None:
        self._store = store
        self._transactions: dict[int, Transaction] = {}
        self._in_conflicts: dict[int, set[int]] = {}
        self._out_conflicts: dict[int, set[int]] = {}
        self._siread_keys: dict[str, set[int]] = {}
        self._txn_keys: dict[int, set[str]] = {}
        self._txn_ranges: dict[int, list[tuple[str | None, str | None]]] = {}

    def register(self, tx: Transaction) -> None:
        tid = tx.txn_id
        self._transactions[tid] = tx
        self._in_conflicts[tid] = set()
        self._out_conflicts[tid] = set()
        self._txn_keys[tid] = set()
        self._txn_ranges[tid] = []

    def _is_live(self, tid: int) -> bool:
        t = self._transactions.get(tid)
        return t is not None and t.state != TxnState.ABORTED

    def _is_committed(self, tid: int) -> bool:
        t = self._transactions.get(tid)
        return t is not None and t.state == TxnState.COMMITTED

    def _has_live(self, peers: set[int]) -> bool:
        return any(self._is_live(p) for p in peers)

    def _has_committed(self, peers: set[int]) -> bool:
        return any(self._is_committed(p) for p in peers)

    def _add_rw_edge(self, reader_id: int, writer_id: int) -> None:
        if reader_id == writer_id:
            return
        if not self._is_live(reader_id) or not self._is_live(writer_id):
            return
        self._out_conflicts[reader_id].add(writer_id)
        self._in_conflicts[writer_id].add(reader_id)

    def _check_reader_after_edge(self, tx: Transaction) -> None:
        """If tx ->rw-> P ->rw-> B where P and B are already committed, abort tx."""
        tid = tx.txn_id
        for p_id in self._out_conflicts[tid]:
            if self._is_committed(p_id) and self._has_committed(self._out_conflicts[p_id]):
                raise SerializationError(
                    f"SSI dangerous structure detected on read for txn {tid}"
                )

    def on_read(self, tx: Transaction, key: str) -> None:
        tid = tx.txn_id
        self._siread_keys.setdefault(key, set()).add(tid)
        self._txn_keys[tid].add(key)

        if self._store is not None:
            for writer_id in self._store.writers_after(key, tx.read_ts):
                self._add_rw_edge(tid, writer_id)
            self._check_reader_after_edge(tx)

    def on_scan(
        self,
        tx: Transaction,
        start_key: str | None,
        end_key: str | None,
    ) -> None:
        tid = tx.txn_id
        self._txn_ranges[tid].append((start_key, end_key))

        if self._store is not None:
            for key in self._store.keys_in_range(start_key, end_key):
                for writer_id in self._store.writers_after(key, tx.read_ts):
                    self._add_rw_edge(tid, writer_id)
            self._check_reader_after_edge(tx)

    def _readers_for_key(self, key: str) -> set[int]:
        readers = set(self._siread_keys.get(key, ()))
        for tid, ranges in self._txn_ranges.items():
            if not self._is_live(tid):
                continue
            for start_key, end_key in ranges:
                if key_in_range(key, start_key, end_key):
                    readers.add(tid)
                    break
        return readers

    def on_commit(self, tx: Transaction) -> None:
        tid = tx.txn_id
        # Record rw-antidependency edges T_r ->rw-> tx for every key written/deleted by tx.
        for key in tx.write_buffer:
            for reader_id in self._readers_for_key(key):
                if reader_id == tid:
                    continue
                reader = self._transactions.get(reader_id)
                if reader is None or reader.state == TxnState.ABORTED:
                    continue
                if reader.state == TxnState.ACTIVE or (
                    reader.commit_ts is not None and reader.commit_ts > tx.read_ts
                ):
                    self._add_rw_edge(reader_id, tid)

        # Rule 1: tx is the pivot (A ->rw-> tx ->rw-> B, A live, B committed).
        if self._has_live(self._in_conflicts[tid]) and self._has_committed(self._out_conflicts[tid]):
            raise SerializationError(f"SSI pivot conflict on commit for txn {tid}")

        # Rule 2: tx is A (tx ->rw-> P ->rw-> B, P committed, B committed).
        for p_id in self._out_conflicts[tid]:
            if self._is_committed(p_id) and self._has_committed(self._out_conflicts[p_id]):
                raise SerializationError(f"SSI incoming dangerous structure for txn {tid}")

        # Rule 3: tx is B (A ->rw-> P ->rw-> tx, P committed, A live).
        for p_id in self._in_conflicts[tid]:
            if self._is_committed(p_id) and self._has_live(self._in_conflicts[p_id]):
                raise SerializationError(f"SSI outgoing dangerous structure for txn {tid}")

    def on_abort(self, tx: Transaction) -> None:
        tid = tx.txn_id
        # Detach from peers' conflict sets so aborted txns cannot cause false aborts.
        for peer_id in list(self._in_conflicts.get(tid, ())):
            self._out_conflicts.get(peer_id, set()).discard(tid)
        for peer_id in list(self._out_conflicts.get(tid, ())):
            self._in_conflicts.get(peer_id, set()).discard(tid)
        self._in_conflicts[tid].clear()
        self._out_conflicts[tid].clear()

        # Release SIREAD locks held by the aborted transaction.
        for key in self._txn_keys.pop(tid, ()):
            holders = self._siread_keys.get(key)
            if holders is not None:
                holders.discard(tid)
                if not holders:
                    del self._siread_keys[key]
        self._txn_ranges.pop(tid, None)
PY

python3 - <<'PY'
from pathlib import Path

db_path = Path("mvcc/database.py")
src = db_path.read_text()

replacements = [
    (
        "        self._conflicts = ConflictManager()",
        "        self._conflicts = ConflictManager(store=self._store)",
    ),
    (
        """    def _read(self, tx: Transaction, key: str) -> Any | None:
        ver = self._store.get_visible(key, tx.read_ts)
        self._conflicts.on_read(tx, key)
        if ver is None or ver.is_tombstone:
            return None
        return ver.value""",
        """    def _read(self, tx: Transaction, key: str) -> Any | None:
        ver = self._store.get_visible(key, tx.read_ts)
        try:
            self._conflicts.on_read(tx, key)
        except SerializationError:
            self._abort(tx, serialization=True)
            raise
        if ver is None or ver.is_tombstone:
            return None
        return ver.value""",
    ),
    (
        """    def _scan(
        self,
        tx: Transaction,
        start_key: str | None,
        end_key: str | None,
    ) -> list[tuple[str, Any]]:
        visible = self._store.scan_visible(start_key, end_key, tx.read_ts)
        self._conflicts.on_scan(tx, start_key, end_key)""",
        """    def _scan(
        self,
        tx: Transaction,
        start_key: str | None,
        end_key: str | None,
    ) -> list[tuple[str, Any]]:
        visible = self._store.scan_visible(start_key, end_key, tx.read_ts)
        try:
            self._conflicts.on_scan(tx, start_key, end_key)
        except SerializationError:
            self._abort(tx, serialization=True)
            raise""",
    ),
]

for old, new in replacements:
    assert old in src, f"expected snippet not found in mvcc/database.py:\n{old}"
    src = src.replace(old, new, 1)

db_path.write_text(src)
PY
