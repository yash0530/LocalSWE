#!/usr/bin/env bash
set -euo pipefail

cat > dagexec/metrics.py <<'EOF'
"""Execution metrics and task state tracking."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
import time


class TaskState(str, Enum):
    """Lifecycle states of a DAG node."""

    PENDING = "pending"
    QUEUED = "queued"
    RUNNING = "running"
    RETRYING = "retrying"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    SKIPPED = "skipped"
    CANCELLED = "cancelled"


TERMINAL_STATES = frozenset(
    {TaskState.SUCCEEDED, TaskState.FAILED, TaskState.SKIPPED, TaskState.CANCELLED}
)


@dataclass
class TaskRecord:
    """Per-task execution record."""

    task_id: str
    state: TaskState = TaskState.PENDING
    attempts: int = 0
    priority: int = 0
    effective_priority: int = 0
    worker_id: int | None = None
    started_at: float | None = None
    finished_at: float | None = None
    error: BaseException | None = None
    deduplicated: bool = False


@dataclass
class ExecutionMetrics:
    """Aggregate execution telemetry for a scheduler run."""

    records: dict[str, TaskRecord] = field(default_factory=dict)
    peak_concurrency: int = 0
    current_concurrency: int = 0
    steals: int = 0
    total_executions: int = 0
    total_retries: int = 0

    def ensure_record(
        self, task_id: str, priority: int = 0, effective_priority: int = 0
    ) -> TaskRecord:
        rec = self.records.get(task_id)
        if rec is None:
            rec = TaskRecord(
                task_id=task_id,
                priority=priority,
                effective_priority=effective_priority,
            )
            self.records[task_id] = rec
        return rec

    def record_start(self, task_id: str, worker_id: int | None = None) -> None:
        rec = self.ensure_record(task_id)
        rec.state = TaskState.RUNNING
        rec.worker_id = worker_id
        rec.attempts += 1
        if rec.started_at is None:
            rec.started_at = time.monotonic()
        self.total_executions += 1
        if rec.attempts > 1:
            self.total_retries += 1
        self.current_concurrency += 1
        if self.current_concurrency > self.peak_concurrency:
            self.peak_concurrency = self.current_concurrency

    def record_finish(
        self, task_id: str, state: TaskState, error: BaseException | None = None
    ) -> None:
        rec = self.ensure_record(task_id)
        rec.state = state
        rec.error = error
        rec.finished_at = time.monotonic()
        if self.current_concurrency > 0:
            self.current_concurrency -= 1

    def record_steal(self) -> None:
        self.steals += 1

    def snapshot(self) -> dict[str, object]:
        return {
            "peak_concurrency": self.peak_concurrency,
            "current_concurrency": self.current_concurrency,
            "steals": self.steals,
            "total_executions": self.total_executions,
            "total_retries": self.total_retries,
            "states": {tid: rec.state.value for tid, rec in self.records.items()},
        }
EOF

cat > dagexec/graph.py <<'EOF'
"""DAG definition, validation, and transitive priority inheritance."""

from __future__ import annotations

from collections import deque
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field
import heapq
from typing import Any

from .errors import CycleError, DuplicateTaskError, MissingDependencyError
from .retry import RetryPolicy

TaskFn = Callable[[dict[str, Any]], Awaitable[Any]]


@dataclass
class DAGNode:
    """A single node in an executable DAG."""

    task_id: str
    fn: TaskFn
    deps: tuple[str, ...] = ()
    priority: int = 0
    retry_policy: RetryPolicy = field(default_factory=RetryPolicy)
    idempotency_key: str | None = None
    timeout: float | None = None

    def __post_init__(self) -> None:
        # Deduplicate deps while preserving order.
        self.deps = tuple(dict.fromkeys(self.deps))


class DAG:
    """Directed Acyclic Graph of async tasks."""

    def __init__(self, nodes: Iterable[DAGNode] = ()) -> None:
        self._nodes: dict[str, DAGNode] = {}
        self._deps: dict[str, frozenset[str]] = {}
        self._dependents: dict[str, list[str]] = {}
        self._dirty = True
        for node in nodes:
            self.add_node(node)

    def add_node(self, node: DAGNode) -> None:
        if node.task_id in self._nodes:
            raise DuplicateTaskError(f"Duplicate task_id: {node.task_id!r}")
        self._nodes[node.task_id] = node
        self._dirty = True

    @property
    def nodes(self) -> dict[str, DAGNode]:
        return dict(self._nodes)

    def get_node(self, task_id: str) -> DAGNode:
        return self._nodes[task_id]

    def _ensure_edges(self) -> None:
        if not self._dirty:
            return
        deps_map: dict[str, frozenset[str]] = {}
        adj_sets: dict[str, set[str]] = {tid: set() for tid in self._nodes}
        for tid, node in self._nodes.items():
            dedup = frozenset(node.deps)
            if tid in dedup:
                raise CycleError(f"Self-dependency cycle on task {tid!r}")
            for dep in dedup:
                if dep not in self._nodes:
                    raise MissingDependencyError(
                        f"Task {tid!r} depends on missing task {dep!r}"
                    )
                adj_sets[dep].add(tid)
            deps_map[tid] = dedup
        self._deps = deps_map
        self._dependents = {tid: sorted(children) for tid, children in adj_sets.items()}
        self._dirty = False

    def dependencies(self, task_id: str) -> frozenset[str]:
        self._ensure_edges()
        return self._deps[task_id]

    def dependents(self, task_id: str) -> list[str]:
        self._ensure_edges()
        return list(self._dependents[task_id])

    def validate(self) -> list[str]:
        """Validate references and acyclicity, returning a topological order."""
        return self.topological_order()

    def _raw_topo(self) -> list[str]:
        self._ensure_edges()
        in_degree = {tid: len(self._deps[tid]) for tid in self._nodes}
        heap: list[tuple[int, str]] = [
            (-self._nodes[tid].priority, tid)
            for tid, deg in in_degree.items()
            if deg == 0
        ]
        heapq.heapify(heap)
        order: list[str] = []
        while heap:
            _, tid = heapq.heappop(heap)
            order.append(tid)
            for child in self._dependents[tid]:
                in_degree[child] -= 1
                if in_degree[child] == 0:
                    heapq.heappush(heap, (-self._nodes[child].priority, child))
        if len(order) != len(self._nodes):
            raise CycleError("Cycle detected in DAG")
        return order

    def effective_priorities(self) -> dict[str, int]:
        """Compute transitive priority inheritance in reverse topological order."""
        order = self._raw_topo()
        eff = {tid: self._nodes[tid].priority for tid in self._nodes}
        for tid in reversed(order):
            best = eff[tid]
            for child in self._dependents[tid]:
                if eff[child] > best:
                    best = eff[child]
            eff[tid] = best
        return eff

    def topological_order(self) -> list[str]:
        """Return a valid topological order, breaking ties by effective priority desc."""
        eff = self.effective_priorities()
        in_degree = {tid: len(self._deps[tid]) for tid in self._nodes}
        heap: list[tuple[int, str]] = [
            (-eff[tid], tid) for tid, deg in in_degree.items() if deg == 0
        ]
        heapq.heapify(heap)
        order: list[str] = []
        while heap:
            _, tid = heapq.heappop(heap)
            order.append(tid)
            for child in self._dependents[tid]:
                in_degree[child] -= 1
                if in_degree[child] == 0:
                    heapq.heappush(heap, (-eff[child], child))
        if len(order) != len(self._nodes):
            raise CycleError("Cycle detected in DAG")
        return order

    def transitive_dependents(self, task_id: str) -> set[str]:
        self._ensure_edges()
        visited: set[str] = set()
        q = deque(self._dependents[task_id])
        while q:
            cur = q.popleft()
            if cur in visited:
                continue
            visited.add(cur)
            for nxt in self._dependents[cur]:
                if nxt not in visited:
                    q.append(nxt)
        return visited
EOF

cat > dagexec/retry.py <<'EOF'
"""Retry policies, capped exponential backoff, and coalescing idempotency store."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
import random
from typing import Any


from .errors import PermanentTaskError


@dataclass(frozen=True)
class RetryPolicy:
    """Configuration controlling retries and exponential backoff."""

    max_attempts: int = 1
    base_delay: float = 0.0
    max_delay: float = 1.0
    jitter: float = 0.0
    retry_on: tuple[type[BaseException], ...] = (Exception,)

    def __post_init__(self) -> None:
        if self.max_attempts < 1:
            raise ValueError("max_attempts must be >= 1")
        if self.base_delay < 0.0:
            raise ValueError("base_delay must be >= 0.0")
        if self.max_delay < 0.0:
            raise ValueError("max_delay must be >= 0.0")
        if not (0.0 <= self.jitter <= 1.0):
            raise ValueError("jitter must be in [0.0, 1.0]")

    def is_retryable(self, exc: BaseException) -> bool:
        if isinstance(exc, (asyncio.CancelledError, PermanentTaskError)):
            return False
        return isinstance(exc, Exception) and isinstance(exc, self.retry_on)

    def compute_delay(self, attempt: int, rng: random.Random | None = None) -> float:
        """Compute capped exponential backoff delay after failed 1-based attempt."""
        if attempt < 1:
            raise ValueError("attempt must be >= 1")
        raw = min(self.max_delay, self.base_delay * (2 ** (attempt - 1)))
        if self.jitter > 0.0:
            r = rng or random
            raw *= r.uniform(1.0 - self.jitter, 1.0 + self.jitter)
        return max(0.0, min(self.max_delay, raw))


def _consume_future_exception(fut: asyncio.Future[Any]) -> None:
    if not fut.cancelled():
        fut.exception()


class IdempotencyStore:
    """Async-safe coalescing store keyed by idempotency_key."""

    def __init__(self) -> None:
        self._results: dict[str, Any] = {}
        self._inflight: dict[str, asyncio.Future[Any]] = {}

    def has_result(self, key: str) -> bool:
        return key in self._results

    async def run_once(
        self,
        key: str,
        coro_factory: Callable[[], Awaitable[Any]],
    ) -> tuple[Any, bool]:
        """Run coro_factory once per key, coalescing concurrent in-flight callers.

        Returns (result, was_deduplicated).
        """
        if key in self._results:
            return self._results[key], True

        existing = self._inflight.get(key)
        if existing is not None:
            result = await asyncio.shield(existing)
            return result, True

        loop = asyncio.get_running_loop()
        fut: asyncio.Future[Any] = loop.create_future()
        fut.add_done_callback(_consume_future_exception)
        self._inflight[key] = fut

        try:
            result = await coro_factory()
        except asyncio.CancelledError:
            self._inflight.pop(key, None)
            if not fut.done():
                fut.cancel()
            raise
        except BaseException as exc:
            self._inflight.pop(key, None)
            if not fut.done():
                fut.set_exception(exc)
            raise
        else:
            self._results[key] = result
            self._inflight.pop(key, None)
            if not fut.done():
                fut.set_result(result)
            return result, False
EOF

cat > dagexec/pool.py <<'EOF'
"""Bounded async work-stealing worker pool with priority preservation."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
import heapq
from typing import Any

from .errors import SchedulerClosedError, TaskCancelledError
from .metrics import ExecutionMetrics

WorkFactory = Callable[[int], Awaitable[Any]]


@dataclass(eq=False)
class _WorkItem:
    priority: int
    seq: int
    factory: WorkFactory
    future: asyncio.Future[Any]
    exec_task: asyncio.Task[Any] | None = field(default=None, repr=False)


class WorkStealingPool:
    """Bounded worker pool with per-worker max-priority queues and work stealing."""

    def __init__(
        self,
        num_workers: int,
        metrics: ExecutionMetrics | None = None,
    ) -> None:
        if num_workers < 1:
            raise ValueError("num_workers must be >= 1")
        self.num_workers = num_workers
        self.metrics = metrics
        self._queues: list[list[tuple[int, int, _WorkItem]]] = [
            [] for _ in range(num_workers)
        ]
        self._workers: list[asyncio.Task[None]] = []
        self._cond = asyncio.Condition()
        self._started = False
        self._closed = False
        self._cancelling_workers = False
        self._seq = 0
        self._rr = 0
        self._active_items: set[_WorkItem] = set()

    def start(self) -> None:
        if self._started or self._closed:
            return
        self._started = True
        for wid in range(self.num_workers):
            task = asyncio.create_task(
                self._worker_loop(wid), name=f"dagexec-worker-{wid}"
            )
            self._workers.append(task)

    @property
    def closed(self) -> bool:
        return self._closed

    @property
    def active_worker_tasks(self) -> list[asyncio.Task[None]]:
        return [t for t in self._workers if not t.done()]

    async def submit(
        self,
        priority: int,
        factory: WorkFactory,
        *,
        preferred_worker: int | None = None,
    ) -> asyncio.Future[Any]:
        async with self._cond:
            if self._closed:
                raise SchedulerClosedError("WorkStealingPool is closed")
            if not self._started:
                self.start()
            loop = asyncio.get_running_loop()
            fut: asyncio.Future[Any] = loop.create_future()
            self._seq += 1
            item = _WorkItem(
                priority=priority, seq=self._seq, factory=factory, future=fut
            )
            if preferred_worker is None:
                wid = self._rr % self.num_workers
                self._rr += 1
            else:
                wid = preferred_worker % self.num_workers
            # Negate priority so heapq (min-heap) pops highest priority first, FIFO ties.
            heapq.heappush(self._queues[wid], (-priority, item.seq, item))
            self._cond.notify_all()
            return fut

    def enqueue_sync(
        self,
        priority: int,
        factory: WorkFactory,
        *,
        preferred_worker: int | None = None,
    ) -> asyncio.Future[Any]:
        """Synchronously enqueue work (used by completion hooks to avoid priority inversion)."""
        if self._closed:
            raise SchedulerClosedError("WorkStealingPool is closed")
        if not self._started:
            self.start()
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[Any] = loop.create_future()
        self._seq += 1
        item = _WorkItem(
            priority=priority, seq=self._seq, factory=factory, future=fut
        )
        if preferred_worker is None:
            wid = self._rr % self.num_workers
            self._rr += 1
        else:
            wid = preferred_worker % self.num_workers
        heapq.heappush(self._queues[wid], (-priority, item.seq, item))
        return fut

    def _pop_local(self, wid: int) -> _WorkItem | None:
        q = self._queues[wid]
        while q:
            item = heapq.heappop(q)[2]
            if not item.future.done():
                return item
        return None

    def _steal(self, thief_id: int) -> _WorkItem | None:
        # Pick the highest-priority item across non-empty victim queues,
        # breaking ties in favor of the busiest queue.
        best_vid = -1
        best_key: tuple[int, int, int] | None = None
        for offset in range(1, self.num_workers):
            vid = (thief_id + offset) % self.num_workers
            q = self._queues[vid]
            while q and q[0][2].future.done():
                heapq.heappop(q)
            if not q:
                continue
            neg_prio, seq, _ = q[0]
            key = (neg_prio, -len(q), seq)
            if best_key is None or key < best_key:
                best_key = key
                best_vid = vid
        if best_vid == -1:
            return None
        item = heapq.heappop(self._queues[best_vid])[2]
        if self.metrics is not None:
            self.metrics.record_steal()
        return item

    def _pop_best_for_worker(self, wid: int) -> _WorkItem | None:
        # Respect global priority ordering: check if any other queue holds a
        # strictly higher-priority item than local queue before popping local.
        local_q = self._queues[wid]
        while local_q and local_q[0][2].future.done():
            heapq.heappop(local_q)

        best_vid = wid if local_q else -1
        best_key = (local_q[0][0], local_q[0][1]) if local_q else None

        for offset in range(1, self.num_workers):
            vid = (wid + offset) % self.num_workers
            q = self._queues[vid]
            while q and q[0][2].future.done():
                heapq.heappop(q)
            if not q:
                continue
            cand_key = (q[0][0], q[0][1])
            if best_key is None or cand_key < best_key:
                best_key = cand_key
                best_vid = vid

        if best_vid == -1:
            return None
        item = heapq.heappop(self._queues[best_vid])[2]
        if best_vid != wid and self.metrics is not None:
            self.metrics.record_steal()
        return item

    def _has_work(self) -> bool:
        return any(self._queues)

    async def _worker_loop(self, wid: int) -> None:
        while True:
            async with self._cond:
                while True:
                    if self._cancelling_workers:
                        return
                    item = self._pop_best_for_worker(wid)
                    if item is not None:
                        break
                    if self._closed:
                        return
                    await self._cond.wait()
                if item.future.done():
                    continue
                self._active_items.add(item)

            exec_task = asyncio.create_task(
                item.factory(wid), name=f"dagexec-exec-{wid}-{item.seq}"
            )
            item.exec_task = exec_task

            def _on_fut_done(f: asyncio.Future[Any], t: asyncio.Task[Any] = exec_task) -> None:
                if f.cancelled() and not t.done():
                    t.cancel()

            item.future.add_done_callback(_on_fut_done)

            try:
                result = await exec_task
            except asyncio.CancelledError:
                if not item.future.done():
                    item.future.cancel()
                # If the worker itself is being cancelled during shutdown, exit after draining.
                if self._cancelling_workers:
                    if not exec_task.done():
                        exec_task.cancel()
                        try:
                            await exec_task
                        except BaseException:
                            pass
                    return
            except Exception as exc:
                if not item.future.done():
                    item.future.set_exception(exc)
            except BaseException as exc:
                if not item.future.done():
                    item.future.set_exception(exc)
                raise
            else:
                if not item.future.done():
                    item.future.set_result(result)
            finally:
                item.exec_task = None
                async with self._cond:
                    self._active_items.discard(item)
                    if self._has_work():
                        self._cond.notify_all()

    async def cancel_all(self) -> None:
        tasks_to_cancel: list[asyncio.Task[Any]] = []
        async with self._cond:
            for q in self._queues:
                while q:
                    _, _, item = heapq.heappop(q)
                    if not item.future.done():
                        item.future.set_exception(TaskCancelledError("Pool cancelled"))
            for item in list(self._active_items):
                if item.exec_task is not None and not item.exec_task.done():
                    item.exec_task.cancel()
                    tasks_to_cancel.append(item.exec_task)
                if not item.future.done():
                    item.future.cancel()
            self._cond.notify_all()
        if tasks_to_cancel:
            await asyncio.gather(*tasks_to_cancel, return_exceptions=True)

    async def shutdown(self, cancel: bool = True) -> None:
        exec_tasks: list[asyncio.Task[Any]] = []
        async with self._cond:
            self._closed = True
            if cancel:
                self._cancelling_workers = True
                for q in self._queues:
                    while q:
                        _, _, item = heapq.heappop(q)
                        if not item.future.done():
                            item.future.set_exception(TaskCancelledError("Pool shutdown"))
                for item in list(self._active_items):
                    if item.exec_task is not None and not item.exec_task.done():
                        item.exec_task.cancel()
                        exec_tasks.append(item.exec_task)
                    if not item.future.done():
                        item.future.cancel()
            self._cond.notify_all()

        if cancel:
            for w in self._workers:
                if not w.done():
                    w.cancel()

        # Drain all active exec tasks and worker tasks cleanly (even if caller is cancelled).
        pending: list[asyncio.Task[Any]] = list(exec_tasks) + list(self._workers)
        while pending:
            done_set, not_done = await asyncio.wait(pending)
            pending = list(not_done)
            # Touch exceptions to prevent unretrieved-task warnings.
            for t in done_set:
                if not t.cancelled():
                    t.exception()
EOF

cat > dagexec/scheduler.py <<'EOF'
"""DAGScheduler orchestrating dependency release, retries, cascades, and shutdown."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any

from .errors import (
    DownstreamCancelledError,
    RetryExhaustedError,
    SchedulerClosedError,
    TaskCancelledError,
)
from .graph import DAG, DAGNode
from .metrics import TERMINAL_STATES, ExecutionMetrics, TaskState
from .pool import WorkStealingPool
from .retry import IdempotencyStore


@dataclass
class DAGResult:
    """Outcome of executing a DAG."""

    values: dict[str, Any] = field(default_factory=dict)
    errors: dict[str, BaseException] = field(default_factory=dict)
    states: dict[str, TaskState] = field(default_factory=dict)
    metrics: ExecutionMetrics = field(default_factory=ExecutionMetrics)


class DAGScheduler:
    """Executes DAGs over a bounded WorkStealingPool with full lifecycle guarantees."""

    def __init__(self, max_concurrency: int = 4) -> None:
        if max_concurrency < 1:
            raise ValueError("max_concurrency must be >= 1")
        self.max_concurrency = max_concurrency
        self._idempotency = IdempotencyStore()
        self._closed = False
        self._active_pools: set[WorkStealingPool] = set()
        self._active_cancel_events: set[asyncio.Event] = set()

    async def __aenter__(self) -> DAGScheduler:
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        await self.shutdown(cancel=True)

    async def shutdown(self, cancel: bool = True) -> None:
        self._closed = True
        if cancel:
            for ev in list(self._active_cancel_events):
                ev.set()
        pools = list(self._active_pools)
        self._active_pools.clear()
        for pool in pools:
            await pool.shutdown(cancel=cancel)

    async def run(
        self,
        dag: DAG,
        *,
        fail_fast: bool = False,
        cancel_event: asyncio.Event | None = None,
    ) -> DAGResult:
        if self._closed:
            raise SchedulerClosedError("DAGScheduler is closed")

        dag.validate()
        nodes = dag.nodes
        eff_prio = dag.effective_priorities()
        metrics = ExecutionMetrics()
        for tid, node in nodes.items():
            metrics.ensure_record(
                tid, priority=node.priority, effective_priority=eff_prio[tid]
            )

        if not nodes:
            return DAGResult(metrics=metrics)

        pool = WorkStealingPool(self.max_concurrency, metrics=metrics)
        pool.start()
        self._active_pools.add(pool)
        internal_cancel = asyncio.Event()
        self._active_cancel_events.add(internal_cancel)

        state: dict[str, TaskState] = {tid: TaskState.PENDING for tid in nodes}
        remaining_deps: dict[str, int] = {
            tid: len(dag.dependencies(tid)) for tid in nodes
        }
        values: dict[str, Any] = {}
        errors: dict[str, BaseException] = {}
        runners: dict[str, asyncio.Task[None]] = {}
        first_error: list[BaseException] = []
        done_event = asyncio.Event()
        aborted = False

        def _check_all_done() -> None:
            if all(st in TERMINAL_STATES for st in state.values()):
                done_event.set()

        def _spawn_ready(tid: str) -> None:
            if state[tid] != TaskState.PENDING or aborted:
                return
            state[tid] = TaskState.QUEUED
            node = nodes[tid]

            async def _factory(worker_id: int) -> Any:
                try:
                    val = await _execute_node(node, worker_id)
                except asyncio.CancelledError:
                    _on_cancelled(tid)
                    raise
                except BaseException as exc:
                    if isinstance(exc, TaskCancelledError):
                        _on_cancelled(tid)
                    else:
                        _on_failure(tid, exc)
                    raise
                # Release downstream dependents BEFORE returning to the worker loop
                # so high-priority children cannot be preempted by lower-priority queued work.
                _on_success(tid, val)
                return val

            try:
                fut = pool.enqueue_sync(eff_prio[tid], _factory)
            except SchedulerClosedError:
                _on_cancelled(tid)
                return

            async def _await_node() -> None:
                try:
                    await fut
                except asyncio.CancelledError:
                    if not fut.done():
                        fut.cancel()
                    raise
                except BaseException:
                    pass

            runners[tid] = asyncio.create_task(
                _await_node(), name=f"dagexec-node-{tid}"
            )

        async def _execute_node(node: DAGNode, worker_id: int) -> Any:
            dep_results = {d: values[d] for d in dag.dependencies(node.task_id)}
            policy = node.retry_policy
            last_exc: BaseException | None = None

            for attempt in range(1, policy.max_attempts + 1):
                metrics.record_start(node.task_id, worker_id=worker_id)
                try:
                    async def _call() -> Any:
                        coro = node.fn(dep_results)
                        if node.timeout is not None:
                            return await asyncio.wait_for(coro, timeout=node.timeout)
                        return await coro

                    if node.idempotency_key is not None:
                        res, dedup = await self._idempotency.run_once(
                            node.idempotency_key, _call
                        )
                        metrics.ensure_record(node.task_id).deduplicated = dedup
                    else:
                        res = await _call()
                except asyncio.CancelledError:
                    metrics.record_finish(node.task_id, TaskState.CANCELLED)
                    raise
                except BaseException as exc:
                    last_exc = exc
                    if not policy.is_retryable(exc):
                        metrics.record_finish(node.task_id, TaskState.FAILED, error=exc)
                        raise
                    if attempt >= policy.max_attempts:
                        err = RetryExhaustedError(node.task_id, attempt, exc)
                        metrics.record_finish(node.task_id, TaskState.FAILED, error=err)
                        raise err from exc
                    metrics.record_finish(node.task_id, TaskState.RETRYING, error=exc)
                    delay = policy.compute_delay(attempt)
                    if delay > 0.0:
                        await asyncio.sleep(delay)
                else:
                    metrics.record_finish(node.task_id, TaskState.SUCCEEDED)
                    return res

            assert last_exc is not None
            raise RetryExhaustedError(node.task_id, policy.max_attempts, last_exc) from last_exc

        async def _run_node(tid: str) -> None:
            node = nodes[tid]
            try:
                async def _factory(worker_id: int) -> Any:
                    return await _execute_node(node, worker_id)

                fut = await pool.submit(eff_prio[tid], _factory)
                result = await fut
            except asyncio.CancelledError:
                _on_cancelled(tid)
                return
            except BaseException as exc:
                if isinstance(exc, TaskCancelledError):
                    _on_cancelled(tid)
                else:
                    _on_failure(tid, exc)
                return
            _on_success(tid, result)

        def _on_cancelled(tid: str) -> None:
            if state[tid] in TERMINAL_STATES:
                return
            err = TaskCancelledError(f"Task {tid!r} was cancelled")
            state[tid] = TaskState.CANCELLED
            errors[tid] = err
            rec = metrics.ensure_record(tid)
            rec.state = TaskState.CANCELLED
            rec.error = err
            _check_all_done()

        def _on_success(tid: str, result: Any) -> None:
            # Purely synchronous atomic state transition: zero awaits -> zero TOCTOU races.
            if state[tid] in TERMINAL_STATES:
                return
            values[tid] = result
            state[tid] = TaskState.SUCCEEDED
            ready: list[str] = []
            for child in dag.dependents(tid):
                if state[child] != TaskState.PENDING:
                    continue
                remaining_deps[child] -= 1
                if remaining_deps[child] == 0:
                    ready.append(child)
            ready.sort(key=lambda c: (-eff_prio[c], c))
            for child in ready:
                _spawn_ready(child)
            _check_all_done()

        def _on_failure(tid: str, exc: BaseException) -> None:
            nonlocal aborted
            # Purely synchronous atomic state transition: zero locks held across awaits.
            if state[tid] in TERMINAL_STATES:
                return
            state[tid] = TaskState.FAILED
            errors[tid] = exc
            if not first_error:
                first_error.append(exc)

            if fail_fast:
                aborted = True
                for other_id in nodes:
                    if state[other_id] not in TERMINAL_STATES:
                        if state[other_id] == TaskState.PENDING:
                            d_err = DownstreamCancelledError(other_id, tid, exc)
                            state[other_id] = TaskState.SKIPPED
                            errors[other_id] = d_err
                            rec = metrics.ensure_record(other_id)
                            rec.state = TaskState.SKIPPED
                            rec.error = d_err
                        else:
                            c_err = TaskCancelledError(f"Aborted due to failure of {tid!r}")
                            state[other_id] = TaskState.CANCELLED
                            errors[other_id] = c_err
                            rec = metrics.ensure_record(other_id)
                            rec.state = TaskState.CANCELLED
                            rec.error = c_err
                done_event.set()
            else:
                # Transitive downstream failure cascade.
                for desc in dag.transitive_dependents(tid):
                    if state[desc] not in TERMINAL_STATES:
                        d_err = DownstreamCancelledError(desc, tid, exc)
                        state[desc] = TaskState.SKIPPED
                        errors[desc] = d_err
                        rec = metrics.ensure_record(desc)
                        rec.state = TaskState.SKIPPED
                        rec.error = d_err
                _check_all_done()

        def _mark_remaining_cancelled() -> None:
            for tid in nodes:
                if state[tid] not in TERMINAL_STATES:
                    c_err = TaskCancelledError(f"Task {tid!r} cancelled")
                    state[tid] = TaskState.CANCELLED
                    errors[tid] = c_err
                    rec = metrics.ensure_record(tid)
                    rec.state = TaskState.CANCELLED
                    rec.error = c_err

        async def _drain_all() -> None:
            nonlocal aborted
            aborted = True
            for r in runners.values():
                if not r.done():
                    r.cancel()
            await pool.shutdown(cancel=True)
            if runners:
                pending = list(runners.values())
                while pending:
                    done_set, not_done = await asyncio.wait(pending)
                    pending = list(not_done)
                    for t in done_set:
                        if not t.cancelled():
                            t.exception()

        # Submit roots in strict descending effective priority order.
        roots = sorted(
            (tid for tid, deg in remaining_deps.items() if deg == 0),
            key=lambda tid: (-eff_prio[tid], tid),
        )
        for tid in roots:
            _spawn_ready(tid)
        _check_all_done()

        done_task = asyncio.create_task(done_event.wait(), name="dagexec-done-wait")
        wait_tasks: set[asyncio.Task[Any]] = {done_task}
        internal_task = asyncio.create_task(
            internal_cancel.wait(), name="dagexec-internal-cancel"
        )
        wait_tasks.add(internal_task)
        ext_cancel_task: asyncio.Task[Any] | None = None
        if cancel_event is not None:
            ext_cancel_task = asyncio.create_task(
                cancel_event.wait(), name="dagexec-ext-cancel"
            )
            wait_tasks.add(ext_cancel_task)

        cancelled_by_event = False
        try:
            finished, pending = await asyncio.wait(
                wait_tasks, return_when=asyncio.FIRST_COMPLETED
            )
            for t in pending:
                t.cancel()
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)

            if not done_event.is_set():
                cancelled_by_event = True
                _mark_remaining_cancelled()
        except asyncio.CancelledError:
            aborted = True
            for t in wait_tasks:
                if not t.done():
                    t.cancel()
            await asyncio.gather(*wait_tasks, return_exceptions=True)
            _mark_remaining_cancelled()
            await _drain_all()
            self._active_pools.discard(pool)
            self._active_cancel_events.discard(internal_cancel)
            raise
        else:
            await _drain_all()
            self._active_pools.discard(pool)
            self._active_cancel_events.discard(internal_cancel)

        if fail_fast and first_error:
            raise first_error[0]

        if cancelled_by_event:
            return DAGResult(values=values, errors=errors, states=state, metrics=metrics)

        return DAGResult(values=values, errors=errors, states=state, metrics=metrics)
EOF
