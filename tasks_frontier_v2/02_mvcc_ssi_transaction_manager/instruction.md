# MVCC Serializable Snapshot Isolation (SSI)

This repository contains a multi-file in-memory MVCC key-value store (`mvcc/`) that currently implements **Snapshot Isolation (SI)** with first-committer-wins write-write conflict detection. Because it only enforces SI, it is vulnerable to serializability anomalies such as write skew, multi-transaction read-only anomalies, and predicate phantoms across range scans.

Your task is to upgrade the transaction manager in `mvcc/` to true **Serializable Snapshot Isolation (SSI)** while preserving MVCC concurrency.

## Repository Layout

- `mvcc/errors.py` — Exception hierarchy (`TransactionError`, `TransactionClosedError`, `SerializationError`).
- `mvcc/version.py` — Immutable `Version` records (with tombstones for deletes).
- `mvcc/storage.py` — `VersionStore` storing per-key version chains and serving snapshot lookups and range scans.
- `mvcc/lock_table.py` — Conflict tracking manager (`ConflictManager`, currently a stub).
- `mvcc/transaction.py` — `Transaction` handle (`read`, `write`, `delete`, `scan`, `commit`, `abort`, context manager).
- `mvcc/database.py` — `Database` coordinator (`begin(read_only=False)`, `stats()`).
- `tests/test_smoke.py` — Basic Snapshot Isolation smoke tests (**protected** — do not modify).

## Public API Semantics

- `db = Database()`
- `tx = db.begin(read_only: bool = False)` — Starts a transaction at the current snapshot timestamp (`tx.read_ts`).
- `tx.read(key: str) -> Any | None` — Returns the value visible to `tx` (reflecting `tx`'s own buffered writes/deletes), or `None` if absent/deleted.
- `tx.write(key: str, value: Any) -> None` — Buffers a write to `key`. Raises `TransactionError` if `tx.read_only` is `True`, `TransactionClosedError` if `tx` is not active.
- `tx.delete(key: str) -> None` — Buffers deletion of `key`. Raises `TransactionError` if `tx.read_only` is `True`, `TransactionClosedError` if `tx` is not active.
- `tx.scan(start_key: str | None = None, end_key: str | None = None) -> list[tuple[str, Any]]` — Returns sorted `(key, value)` pairs for keys in the half-open range `[start_key, end_key)` (`None` means unbounded) visible to `tx` (including `tx`'s own buffered writes/deletes).
- `tx.commit() -> int` — Commits `tx`, returning its monotonically assigned `commit_ts`. On a write-write or serializability conflict, aborts `tx` and raises `SerializationError`. (`SerializationError` may also be raised eagerly during `read()` or `scan()`, aborting `tx`, if a dangerous conflict structure is detected.)
- `tx.abort() -> None` — Aborts `tx` and discards its buffered writes (idempotent if already aborted; raises `TransactionClosedError` if already committed).
- Context manager (`with db.begin() as tx:`): commits on normal exit if still active, aborts on exception if still active.
- `db.stats() -> dict[str, int]` — Returns counts including `"active"`, `"committed"`, `"aborted"`, and `"serialization_aborts"`.

## Requirements

1. **Conflict Serializability**: Every committed execution history must be conflict-serializable — its Direct Serialization Graph (DSG) over `ww`, `wr`, and `rw` dependencies (including dependencies induced by point reads, deletes, and range-scan predicates) must be acyclic.
2. **Anomaly Prevention**: Prevent write skew, multi-transaction read-only anomalies (G2-item), phantom inserts/updates into scanned ranges, and predicate delete/insert skew.
3. **True MVCC Concurrency**:
   - Do **not** serialize transactions with a global lock (interleaved single-threaded API calls must proceed concurrently without blocking).
   - Snapshot reads must continue to observe the transaction's snapshot as of `begin()`.
   - Disjoint concurrent read-write transactions and disjoint concurrent range-scan/write transactions must commit without aborting.
   - Innocent read-only transactions that are not part of a serialization anomaly must not be blindly aborted merely because concurrent writers exist.
4. **Abort Cleanliness**: Aborted transactions must leave no committed versions behind and must not cause spurious aborts of unrelated future transactions.
5. **Compatibility**: Keep existing public classes, method signatures, and exception types compatible. Pure Python >= 3.11 standard library only (plus `pytest` for tests). Do not modify `tests/test_smoke.py`.

## Verification

Run the smoke tests with:

```bash
pytest tests/test_smoke.py
```

Hidden verification tests targeted serializability anomalies, concurrent non-conflicting workloads, innocent read-only workloads, and randomized interleaved schedules validated by a DSG cycle oracle.
