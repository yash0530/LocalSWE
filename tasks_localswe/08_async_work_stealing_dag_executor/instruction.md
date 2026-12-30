# Task: Fix Concurrent Bugs in Work-Stealing Async DAG Executor

This repository implements an `asyncio`-based bounded-concurrency, work-stealing DAG task scheduler (`dagexec`). It passes the small happy-path smoke tests, but contains multiple subtle concurrency, scheduling, retry, and lifecycle bugs under contention, failures, retries, and cancellation.

## Package Layout

- `dagexec/errors.py` — exception hierarchy (`DAGError`, `CycleError`, `DuplicateTaskError`, `MissingDependencyError`, `SchedulerClosedError`, `TaskCancelledError`, `DownstreamCancelledError`, `RetryExhaustedError`, `PermanentTaskError`).
- `dagexec/graph.py` — `DAGNode`, `DAG`, validation, topological ordering, dependency/dependent queries, transitive dependents, and effective priority computation.
- `dagexec/retry.py` — `RetryPolicy` and async-safe `IdempotencyStore`.
- `dagexec/metrics.py` — `TaskState`, `TaskRecord`, `ExecutionMetrics`.
- `dagexec/pool.py` — `WorkStealingPool` with bounded async workers, per-worker priority queues, work stealing, and graceful drain/cancellation.
- `dagexec/scheduler.py` — `DAGResult` and `DAGScheduler` orchestrating dependency release, dynamic failure cascades, retries, idempotency, and shutdown.

## Contract & Invariants

1. **Topological & Exactly-Once Execution**
   - Validate DAGs on `validate()` / `run()`: reject duplicate task IDs (`DuplicateTaskError`), missing dependencies (`MissingDependencyError`), and cycles (`CycleError`).
   - Duplicate entries in a node's `deps` must be handled consistently without prematurely releasing dependents or skewing in-degrees.
   - No node may execute until all of its dependencies have succeeded.
   - Every reachable node in a converging DAG (including diamonds and dense layered graphs) must execute **at most once** (excluding explicit retries of the same attempt loop).

2. **Priority Inheritance & Work-Stealing Fairness**
   - Higher integer `priority` means higher scheduling priority.
   - `DAG.effective_priorities()` must compute transitive priority inheritance: each node's effective priority is the maximum of its own `priority` and the effective priorities of all downstream dependents.
   - `WorkStealingPool` must strictly bound concurrent executions to `num_workers`, schedule higher-priority ready tasks ahead of lower-priority ones, preserve priority order when stealing across workers, and never starve queued work.

3. **Deadlock-Free Failure Cascades**
   - Avoid lock-ordering deadlocks and missed wakeups across `await` points.
   - Under `fail_fast=False`, a permanently failing task transitions to `FAILED` with its error recorded in `DAGResult.errors`, and **all transitive** downstream dependents transition to `SKIPPED` with `DownstreamCancelledError(task_id, failed_upstream, cause)` recorded in `DAGResult.errors`. Unrelated branches continue to completion. `run()` must always terminate even when the final remaining tasks are skipped by a cascade.
   - Under `fail_fast=True`, the first permanent failure cancels all other in-flight tasks, drains them cleanly, marks non-terminal nodes appropriately, and raises the originating failure exception.

4. **Retries, Backoff & Idempotency**
   - `RetryPolicy.max_attempts` is the exact maximum number of attempts (1 means no retries; 3 means at most 3 total calls).
   - Only exceptions matching `isinstance(exc, Exception) and isinstance(exc, policy.retry_on)` (and not `PermanentTaskError`) are retryable (`RetryPolicy.is_retryable(exc) -> bool`); non-retryable exceptions fail immediately on attempt 1 with no backoff sleep. `asyncio.CancelledError` must never be retried or swallowed.
   - Backoff delay (`RetryPolicy.compute_delay(attempt: int, rng: random.Random | None = None) -> float`) for failed attempt `attempt` (1-indexed, sleeping only if `attempt < max_attempts`):
     - `raw = min(max_delay, base_delay * (2 ** (attempt - 1)))`
     - If `jitter > 0`, multiply by a uniform random factor in `[1 - jitter, 1 + jitter]` and clamp to `[0.0, max_delay]`.
   - Exhausting `max_attempts` raises `RetryExhaustedError(task_id, attempts, last_error)` chained with `__cause__ = last_error`.
   - Nodes sharing the same `idempotency_key` within a scheduler must coalesce concurrent in-flight executions and reuse the cached result after success (so the underlying side effect runs once). `IdempotencyStore.run_once(key, coro_factory) -> tuple[Any, bool]` returns `(result, was_deduplicated)`. If the leader fails or is cancelled, the in-flight slot must be cleared so subsequent retries can proceed.

5. **Graceful Cancellation & Shutdown**
   - External cancellation (`asyncio.CancelledError`) of `DAGScheduler.run()`, cancellation via `cancel_event`, `fail_fast=True`, and `shutdown(cancel=True)` must cancel and **await/drain** all spawned scheduler/pool tasks before returning or raising — leaving zero orphaned pending tasks.
   - On external cancellation of `run()`, `asyncio.CancelledError` must be re-raised after cleanup.
   - Calling `run()` or `WorkStealingPool.submit()` after `shutdown()` must raise `SchedulerClosedError`.
   - `shutdown(cancel=False)` must allow already-queued tasks to drain before stopping workers.

## Verification

Run the smoke tests with:

```bash
pytest tests/test_smoke.py
```

Do not modify `tests/test_smoke.py`. Hidden verification runs multi-seed jittered async stress tests with strict per-test deadlines checking all invariants above.
