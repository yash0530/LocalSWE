"""Transactional Database wrapper (starter implementation)."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional, Tuple

from .btree import BPlusTree
from .errors import TxnError
from .pager import PAGE_SIZE, FaultInjector, Pager
from .wal import (
    REC_ABORT,
    REC_BEGIN,
    REC_CHECKPOINT,
    REC_COMMIT,
    REC_END,
    REC_PAGE_IMAGE,
    WalManager,
)


@dataclass
class RecoveryStats:
    redo_count: int = 0
    undo_count: int = 0
    clr_count: int = 0
    truncated_wal_bytes: int = 0
    committed_txns: int = 0
    aborted_txns: int = 0


class Transaction:
    """Single-active-writer database transaction."""

    def __init__(self, db: "Database", txn_id: int, begin_lsn: int) -> None:
        self._db = db
        self.txn_id = txn_id
        self.last_lsn = begin_lsn
        self.active = True

    def _check_active(self) -> None:
        if not self.active:
            raise TxnError(f"Transaction {self.txn_id} is no longer active")

    def put(self, key: bytes, value: bytes) -> None:
        self._check_active()
        self._db._btree.put(key, value)

    def get(self, key: bytes) -> Optional[bytes]:
        self._check_active()
        return self._db._btree.get(key)

    def delete(self, key: bytes) -> bool:
        self._check_active()
        return self._db._btree.delete(key)

    def range_scan(
        self,
        start: Optional[bytes] = None,
        end: Optional[bytes] = None,
        *,
        inclusive_end: bool = False,
    ) -> List[Tuple[bytes, bytes]]:
        self._check_active()
        return self._db._btree.range_scan(start, end, inclusive_end=inclusive_end)

    def commit(self) -> None:
        self._check_active()
        self._db.commit(self)

    def abort(self) -> None:
        self._check_active()
        self._db.abort(self)

    def __enter__(self) -> "Transaction":
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        if self.active:
            if exc_type is None:
                self.commit()
            else:
                self.abort()


class Database:
    """Disk-backed B+Tree database with WAL (starter implementation)."""

    def __init__(
        self,
        path: str | Path,
        *,
        buffer_capacity: int = 64,
        fault_injector: Optional[FaultInjector] = None,
        auto_recover: bool = True,
    ) -> None:
        self.path = Path(path)
        self.wal_path = Path(f"{self.path}.wal")
        self.fault_injector = fault_injector
        self._wal = WalManager(self.wal_path, fault_injector=fault_injector)
        self._pager = Pager(
            self.path,
            buffer_capacity=buffer_capacity,
            wal_flush_cb=self._wal.flush_up_to,
            fault_injector=fault_injector,
        )
        self._active_txn: Optional[Transaction] = None
        self._next_txn_id = 1
        self._btree = BPlusTree(self._pager, write_page_fn=self._write_page_logged)
        self.last_recovery_stats: Optional[RecoveryStats] = None
        if auto_recover:
            self.last_recovery_stats = self.recover()

    def _write_page_logged(self, page_id: int, new_bytes: bytes) -> None:
        if self._active_txn is None:
            raise TxnError("Internal error: write outside active transaction")
        old_bytes = bytes(self._pager.read_page(page_id))
        if page_id not in self._abort_snapshot:
            self._abort_snapshot[page_id] = old_bytes
        rec = self._wal.append(
            REC_PAGE_IMAGE,
            self._active_txn.txn_id,
            self._active_txn.last_lsn,
            page_id=page_id,
            offset=0,
            before_bytes=old_bytes,
            after_bytes=new_bytes,
        )
        self._active_txn.last_lsn = rec.lsn
        self._pager.write_page(page_id, new_bytes)

    def begin(self) -> Transaction:
        if self._active_txn is not None:
            raise TxnError("Another transaction is already active")
        txn_id = self._next_txn_id
        self._next_txn_id += 1
        rec = self._wal.append(REC_BEGIN, txn_id, 0)
        txn = Transaction(self, txn_id, rec.lsn)
        self._active_txn = txn
        self._abort_snapshot = {}
        return txn

    def commit(self, txn: Transaction) -> None:
        if txn is not self._active_txn or not txn.active:
            raise TxnError("Transaction is not the active transaction")
        rec = self._wal.append(REC_COMMIT, txn.txn_id, txn.last_lsn)
        txn.last_lsn = rec.lsn
        self._wal.flush_up_to(rec.lsn)
        end_rec = self._wal.append(REC_END, txn.txn_id, txn.last_lsn)
        txn.last_lsn = end_rec.lsn
        txn.active = False
        self._active_txn = None

    def abort(self, txn: Transaction) -> None:
        if txn is not self._active_txn or not txn.active:
            raise TxnError("Transaction is not the active transaction")
        rec = self._wal.append(REC_ABORT, txn.txn_id, txn.last_lsn)
        txn.last_lsn = rec.lsn
        for pid, old in self._abort_snapshot.items():
            self._pager.write_page(pid, old)
        self._abort_snapshot.clear()
        txn.active = False
        self._active_txn = None

    def put(self, key: bytes, value: bytes, txn: Optional[Transaction] = None) -> None:
        if txn is not None:
            txn.put(key, value)
            return
        with self.begin() as t:
            t.put(key, value)

    def get(self, key: bytes, txn: Optional[Transaction] = None) -> Optional[bytes]:
        if txn is not None:
            return txn.get(key)
        return self._btree.get(key)

    def delete(self, key: bytes, txn: Optional[Transaction] = None) -> bool:
        if txn is not None:
            return txn.delete(key)
        with self.begin() as t:
            return t.delete(key)

    def range_scan(
        self,
        start: Optional[bytes] = None,
        end: Optional[bytes] = None,
        *,
        inclusive_end: bool = False,
        txn: Optional[Transaction] = None,
    ) -> List[Tuple[bytes, bytes]]:
        if txn is not None:
            return txn.range_scan(start, end, inclusive_end=inclusive_end)
        return self._btree.range_scan(start, end, inclusive_end=inclusive_end)

    def flush_dirty(self) -> None:
        self._pager.flush_all()

    def checkpoint(self) -> None:
        self._wal.flush()
        self._pager.flush_all()
        rec = self._wal.append(REC_CHECKPOINT, 0, 0)
        self._wal.flush_up_to(rec.lsn)

    def recover(self) -> RecoveryStats:
        scan = self._wal.scan()
        self._wal.sync_counters(scan.max_lsn)
        self._next_txn_id = max(self._next_txn_id, scan.max_txn_id + 1)
        return RecoveryStats(truncated_wal_bytes=scan.truncated_bytes)

    def verify_invariants(self) -> None:
        self._btree.verify_invariants()

    def simulate_crash(self) -> None:
        if self._active_txn is not None:
            self._active_txn.active = False
            self._active_txn = None
        self._pager.close(flush=False)
        self._wal.close(flush=False)

    def close(self) -> None:
        if self._active_txn is not None:
            self.abort(self._active_txn)
        self._wal.flush()
        self._pager.close(flush=True)
        self._wal.close(flush=True)
