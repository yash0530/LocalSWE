# Distributed Collaborative Text CRDT (`crdt`)

Implement and harden the multi-file collaborative text CRDT engine in `crdt/` providing **Fugue maximal non-interleaving**, **Strong Eventual Consistency (SEC)** under arbitrary message duplication/reordering/delay/partition healing, **sticky logical cursors & selections**, and **local-only undo/redo**.

## Module Layout

- `crdt/__init__.py` — public exports
- `crdt/clock.py` — logical operation identifiers and clocks (`OpId`, `LamportClock`, `VectorClock`)
- `crdt/fugue.py` — Fugue sequence CRDT tree and operations (`ROOT_ID`, `InsertOp`, `DeleteOp`, `ReviveOp`, `Operation`, `FugueNode`, `FugueTree`)
- `crdt/cursors.py` — sticky logical anchors and selections (`END_ID`, `Anchor`, `Selection`, `anchor_from_index`, `resolve_anchor`, `resolve_selection`)
- `crdt/undo.py` — local-only undo/redo manager (`UndoEntry`, `UndoManager`)
- `crdt/replica.py` — high-level collaborative document replica (`Replica`)

## Public API & Engineering Specification

### 1. Logical Identifiers & Clocks (`crdt/clock.py`)
- `OpId(replica_id: str, counter: int)` is a hashable, totally ordered operation identifier.
  - Ordering must compare numeric `counter` values and break ties deterministically with `replica_id` (or vice versa consistently across all replicas). String-lexicographic comparison of integers is incorrect.
- `LamportClock(replica_id: str, counter: int = 0)` provides `tick() -> OpId` and `observe(op_id: OpId) -> int`.
- `VectorClock` tracks per-replica max counters with `update(op_id)`, `get(replica_id)`, and `merge(other)`.

### 2. Fugue Sequence CRDT (`crdt/fugue.py`)
- Operations:
  - `InsertOp(op_id: OpId, char: str, parent: OpId, side: Literal["L", "R"])`
  - `DeleteOp(op_id: OpId, target: OpId)`
  - `ReviveOp(op_id: OpId, target: OpId, cancels: frozenset[OpId])`
- **Maximal Non-Interleaving**:
  - Concurrent forward or backward typing runs inserted by distinct replicas at the exact same position (including empty document, start of document, middle of document, and adjacent to tombstones) must **not interleave**.
  - Tree insertion rules follow Fugue: if the left origin has no right children, insert as right child (`side="R"`) of the left origin; otherwise descend to the leftmost descendant of the left origin's first right child and insert as its left child (`side="L"`).
  - Sibling children on the same side of the same parent are strictly sorted by `OpId` ascending.
- **Tombstones & Causal Delete/Revive Semantics**:
  - A node is visible if and only if it is not `ROOT_ID` and has **no** uncancelled delete operations (`bool(delete_ops - cancelled_deletes)` is `False`).
  - Applying `InsertOp`, `DeleteOp`, and `ReviveOp` must be **idempotent, commutative, and associative** regardless of arrival order, duplicates, or delays.
  - Operations whose dependencies have not yet arrived (e.g., an `InsertOp` arriving before its `parent`, or a `DeleteOp`/`ReviveOp` arriving before its `target`) must be buffered and drained transitively as dependencies arrive.
- **Scalability**: Tree traversal and indexing must be iterative (not recursive) so long linear edit runs (2,000+ consecutive characters) never trigger `RecursionError`.

### 3. Sticky Cursors & Selections (`crdt/cursors.py`)
- `Anchor(op_id: OpId, assoc: Literal["before", "after"] = "after")`:
  - `assoc="after"` attaches immediately after `op_id` (`ROOT_ID` represents start of document, index `0`).
    - When `op_id` is deleted, falls back to the position immediately after the nearest surviving character to its left (or `0` if none exist).
  - `assoc="before"` attaches immediately before `op_id` (`END_ID` represents end of document, index `len(text)`).
    - When `op_id` is deleted, falls back to the position immediately before the nearest surviving character to its right (or `len(text)` if none exist).
  - If a deleted anchor character is later revived (via undo of a delete), the anchor tracks that logical character again.
  - Concurrent or remote insertions before/after the anchor preserve affinity (`"after"` stays before newly inserted content following `op_id`; `"before"` stays after newly inserted content preceding `op_id`).
- `Selection(anchor: Anchor, head: Anchor)` resolves to `(anchor_index, head_index)` preserving direction (reversed selections keep `anchor_index > head_index`).

### 4. Local-Only Undo / Redo (`crdt/undo.py`)
- Only operations initiated locally on a replica are recorded on that replica's undo stack; remote operations applied via `apply()` / `apply_many()` never enter the local undo stack.
- Each call to `replica.insert(index, text)` or `replica.delete(start, length)` is grouped as a single undo step.
- Calling `undo()` emits inverse operations to broadcast:
  - Undoing a local insert deletes the inserted characters (via new `DeleteOp`s).
  - Undoing a local delete emits `ReviveOp`s cancelling **only that replica's specific `DeleteOp` IDs** — it must NOT revert another replica's concurrent independent delete of the same character.
- Calling `redo()` emits operations to re-apply the step:
  - Redoing an undone insert emits `ReviveOp`s cancelling only that replica's undo `DeleteOp` IDs — it must NOT resurrect a character that another replica independently deleted.
  - Redoing an undone delete emits fresh `DeleteOp`s and updates the entry so subsequent undo cancels those new IDs.
- Multiple consecutive `undo()` / `redo()` cycles must converge cleanly across all replicas under arbitrary message reordering and duplication.
- A new local `insert` or `delete` clears the redo stack.

### 5. Replica API (`crdt/replica.py`)
- `Replica(replica_id: str)` exposes:
  - `text` property (`str`), `__len__()`, `pending_count` property (`int`)
  - `insert(index: int, text: str) -> list[Operation]`
  - `delete(start: int, length: int = 1) -> list[Operation]`
  - `apply(op: Operation) -> bool` (returns `True` iff newly observed/applied)
  - `apply_many(ops: Iterable[Operation]) -> int`
  - `sync_state() -> list[Operation]` (all observed ops for anti-entropy / partition healing)
  - `undo() -> list[Operation]`, `redo() -> list[Operation]`, `can_undo`, `can_redo`
  - `anchor_at(index: int, assoc: str = "after") -> Anchor`, `resolve_anchor(anchor: Anchor) -> int`
  - `selection_at(start: int, end: int, anchor_assoc: str = "after", head_assoc: str = "after") -> Selection`, `resolve_selection(selection: Selection) -> tuple[int, int]`
  - `set_cursor(name: str, index: int, assoc: str = "after") -> Anchor`, `get_cursor(name: str) -> int`
  - `set_selection(name: str, start: int, end: int, anchor_assoc: str = "after", head_assoc: str = "after") -> Selection`, `get_selection(name: str) -> tuple[int, int]`

## Verification

Run the smoke tests from the workspace root:

```bash
pytest tests/test_smoke.py
```

Hidden verification runs 100-seed 5-replica chaotic network fuzzing (partitions, reordering, duplicates, drops followed by anti-entropy healing, sticky cursor/selection checks, and local-only undo/redo), explicit non-interleaving checks (forward/backward/middle/tombstone), causal out-of-order delivery tests, concurrent-delete undo/redo semantics, and deep linear edit scalability checks.
