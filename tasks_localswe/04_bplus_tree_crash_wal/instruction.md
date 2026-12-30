# Disk-Backed B+Tree with ARIES-Style Crash-Recoverable WAL

Fix and complete the 512-byte-page disk-backed B+Tree storage engine and ARIES-style redo/undo Write-Ahead Logging (WAL) recovery system in `storage/`.

## Repository Layout

- `storage/__init__.py` — public package exports
- `storage/errors.py` — exception hierarchy (`StorageError`, `CrashInjectedError`, `CorruptionError`, `TxnError`, `BPlusTreeInvariantError`)
- `storage/pager.py` — 512-byte page disk manager, superblock (page 0), buffer pool, WAL-before-flush enforcement, and `FaultInjector`
- `storage/wal.py` — binary length-prefixed, CRC32-protected ARIES WAL records (`BEGIN`, `PAGE_IMAGE`, `COMMIT`, `ABORT`, `CLR`, `END`, `CHECKPOINT`)
- `storage/btree.py` — disk-backed 512-byte-page B+Tree with doubly-linked leaves, splits, merges, sibling redistribution, free-list page reuse, and invariant checker
- `storage/db.py` — transactional `Database`, `Transaction`, `RecoveryStats`, and 3-pass ARIES crash recovery
- `tests/test_smoke.py` — basic smoke tests (**protected; do not modify**)

## Public API & Semantics

### Constants & Page Layout (`storage/pager.py`, `storage/btree.py`)
- `PAGE_SIZE = 512`
- `MAX_KEY_SIZE = 64` bytes, `MAX_VAL_SIZE = 128` bytes (keys and values are `bytes`; non-bytes or oversized entries raise `TypeError` / `ValueError`).
- Every page has a 12-byte common header at offset `0..12`: `<BBHQ` = `(page_type, flags, num_keys, page_lsn)` where `page_type` is `0=META`, `1=INTERNAL`, `2=LEAF`, `3=FREE`.
- Page 0 (`META`) stores magic `b"BPTW"`, version `1`, `root_page_id`, `page_count`, and `free_list_head`.
- Write-Ahead Logging protocol: before flushing any dirty page with `page_lsn = L`, the pager MUST ensure the WAL is flushed up to LSN `L`.

### Write-Ahead Log (`storage/wal.py`)
- Each WAL record is self-framing and protected by CRC32.
- Record types: `REC_BEGIN=1`, `REC_PAGE_IMAGE=2`, `REC_COMMIT=3`, `REC_ABORT=4`, `REC_CLR=5`, `REC_END=6`, `REC_CHECKPOINT=7`.
- `scan()` reads all valid records from the start of the WAL, stops cleanly at EOF or the first truncated/CRC-corrupted tail record, and reports `truncated_bytes`.
- Truncated or corrupted tails MUST be truncated during recovery so future appends never read past garbage.

### B+Tree (`storage/btree.py`)
- Supports `get(key) -> bytes | None`, `put(key, value) -> None`, `delete(key) -> bool`, and `range_scan(start=None, end=None, *, inclusive_end=False) -> list[tuple[bytes, bytes]]`.
- Supports **leaf splits**, **internal splits**, **root growth**, **leaf & internal sibling redistribution (borrow)**, **leaf & internal merges**, **root collapse**, and **free-list page reuse**.
- `verify_invariants()` checks:
  1. Every page is exactly 512 bytes and `page_count` bounds all live and free pages.
  2. All leaves reside at the same depth.
  3. Keys are strictly sorted within every node and across the entire leaf chain.
  4. Internal separator keys correctly partition child subtrees (`k_{i-1} <= subtree(c_i) < k_i`).
  5. Leaf `next_leaf` and `prev_leaf` pointers form an exact doubly-linked chain matching left-to-right tree order.
  6. No non-root node is empty (`num_keys >= 1`).
  7. Occupancy invariant: no non-root leaf or internal node stays below its minimum byte occupancy (`LEAF_MIN_BYTES` / `INTERNAL_MIN_BYTES`, exported by `storage.btree`) when an adjacent sibling could lend an entry without falling below minimum occupancy, or merge with it (including separator for internal) within `LEAF_DATA_CAP` / `INTERNAL_DATA_CAP`.
  8. No page leaks/cycles: live tree pages and free-list pages are disjoint and free of cycles.

### Transactions & ARIES Recovery (`storage/db.py`)
- `Database(path, *, buffer_capacity=64, fault_injector=None, auto_recover=True)` stores data at `path` and WAL at `f"{path}.wal"`.
- Single active write transaction at a time (calling `begin()` while another transaction is active raises `TxnError`).
- `Transaction` supports `put`, `get`, `delete`, `range_scan`, `commit`, `abort`, and context-manager usage (`__enter__` / `__exit__`, committing on normal exit and aborting on exception).
- Convenience methods `db.put`, `db.get`, `db.delete`, `db.range_scan` run inside an implicit transaction when called without an active transaction.
- `commit()` forces the WAL through the `COMMIT` record (NO-FORCE on data pages).
- `abort()` rolls back all modifications of the transaction using undo + CLRs.
- `flush_dirty()` flushes dirty buffer pool pages (honoring the WAL rule).
- `checkpoint()` flushes WAL and all dirty pages and records a `CHECKPOINT`.
- `simulate_crash()` closes underlying file descriptors immediately **without** flushing buffer pool pages or committing active transactions.
- `recover() -> RecoveryStats` performs 3-pass ARIES recovery:
  1. **Analysis**: scans valid WAL records (truncating any torn/corrupt tail), determines committed vs loser transactions, and preserves `undo_next_lsn` from any previously written `CLR` records.
  2. **Redo**: replays all `PAGE_IMAGE` and `CLR` records in ascending LSN order whenever `disk_page_lsn < rec.lsn` (repeating history), including reconstructing pages not yet flushed to disk.
  3. **Undo**: rolls back all loser transactions in reverse LSN order using `undo_next_lsn`, writing and fsyncing a `CLR` record for each undo step so **repeated crashes during recovery are strictly idempotent**.
- Reopening with `auto_recover=True` must recover exact committed state after arbitrary crashes (torn WAL tail, mid-split/merge/redistribution crash, committed unflushed pages, uncommitted flushed dirty pages, and repeated crash during recovery).

## Verification

Run the smoke test suite with:

```bash
pytest tests/test_smoke.py
```

The final evaluation runs additional hidden tests injecting crashes at dozens of write/recovery steps, checking B+Tree structural invariants, fill-factor/merge/redistribution behavior, and randomized workloads against a reference dictionary oracle. Only pure Python >= 3.11 standard library and `pytest` may be used.
