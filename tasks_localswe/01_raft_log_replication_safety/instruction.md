# Raft Log Replication & Consensus Safety

This repository contains a discrete-event Python implementation of the Raft consensus protocol (`raft/`). The happy-path smoke tests pass, but the implementation has safety defects under partitions, message reordering/duplication, node crashes, and restarts.

Your task is to audit and fix the Raft implementation in `raft/` so that it satisfies the Raft consensus invariants from Ongaro & Ousterhout (2014), *In Search of an Understandable Consensus Algorithm* (Figure 2 and Sections 5.4.1–5.4.2), while remaining live once network faults heal.

## Repository Layout

- `raft/types.py` — Roles, `LogEntry`, `PersistentState`, RPC message dataclasses, and `Message`.
- `raft/log.py` — 1-indexed `RaftLog` storing entries with a sentinel at index 0.
- `raft/storage.py` — `Storage` simulating crash-safe persistent state (only saved state survives `crash()` / `restart()`).
- `raft/state_machine.py` — Deterministic `KVStateMachine` applying replicated commands (`("set", k, v)`, `("del", k)`, `("cas", k, expected, new)`, `("noop",)`).
- `raft/node.py` — `RaftNode` implementing leader election, log replication, RPC handlers, persistence, crash/restart, and state machine application.
- `raft/network.py` — Discrete-event `Network` and `Cluster` simulator supporting partitions, drops, duplicates, reordering, crashes, and restarts.
- `tests/test_smoke.py` — Basic smoke tests (**protected** — do not modify).

## Requirements

1. **Election Safety**: At most one leader may be elected in any given term across the full execution history (including across crashes and restarts).
2. **Log Matching**: If two logs contain an entry with the same index and term, the logs are identical in all entries up through that index.
3. **Leader Append-Only**: While acting as leader in a term, a node never overwrites or deletes entries already in its log.
4. **Leader Completeness**: Any log entry committed in a given term is present in the logs of leaders for all higher-numbered terms, and no two different entries are ever committed at the same index.
5. **State Machine Safety**: If any node applies a log entry at a given index to its state machine, no other node ever applies a different entry at that index.
6. **Crash/Restart Durability**: Persistent state (`current_term`, `voted_for`, `log`) must be durably persisted via `self.storage.save(...)` before any RPC or reply reflecting the change is emitted, and volatile state is reset on `restart()`.
7. **Liveness**: After network faults stop and partitions heal, a single leader is elected and (given a new proposal in the healed cluster if needed) all connected nodes commit and apply all previously acknowledged commands and converge to identical state machine state.

## Constraints

- Keep the public interfaces of `raft` (`RaftNode`, `RaftLog`, `Storage`, `KVStateMachine`, `Network`, `Cluster`, and types in `raft/types.py`) compatible.
- Pure Python >= 3.11 standard library only (plus `pytest` for tests).
- Do not modify `tests/test_smoke.py`.

## Verification

Run the smoke tests with:

```bash
pytest tests/test_smoke.py
```

Hidden verification runs targeted consensus safety tests and a multi-seed discrete-event fault-injection simulator (partitions, drops, duplicates, reordering, crashes, and restarts) asserting all invariants above.
