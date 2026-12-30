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
    """Executes DAGs over a bounded WorkStealingPool."""

    def __init__(self, max_concurrency: int = 4) -> None:
        if max_concurrency < 1:
            raise ValueError("max_concurrency must be >= 1")
        self.max_concurrency = max_concurrency
        self._idempotency = IdempotencyStore()
        self._closed = False
        self._active_pools: set[WorkStealingPool] = set()

    async def __aenter__(self) -> DAGScheduler:
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        await self.shutdown(cancel=True)

    async def shutdown(self, cancel: bool = True) -> None:
        self._closed = True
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
        dag.validate()
        nodes = dag.nodes
        eff_prio = dag.effective_priorities()
        metrics = ExecutionMetrics()
        for tid, node in nodes.items():
            metrics.ensure_record(tid, priority=node.priority, effective_priority=eff_prio[tid])

        if not nodes:
            return DAGResult(metrics=metrics)

        pool = WorkStealingPool(self.max_concurrency, metrics=metrics)
        pool.start()
        self._active_pools.add(pool)

        state: dict[str, TaskState] = {tid: TaskState.PENDING for tid in nodes}
        remaining_deps: dict[str, int] = {
            tid: len(dag.dependencies(tid)) for tid in nodes
        }
        values: dict[str, Any] = {}
        errors: dict[str, BaseException] = {}
        state_lock = asyncio.Lock()
        done_event = asyncio.Event()
        runners: dict[str, asyncio.Task[None]] = {}
        first_error: list[BaseException] = []

        async def _execute_node(node: DAGNode) -> Any:
            dep_results = {d: values[d] for d in dag.dependencies(node.task_id)}
            policy = node.retry_policy
            attempt = 0
            last_exc: BaseException | None = None
            while attempt <= policy.max_attempts:
                attempt += 1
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
                        return res
                    return await _call()
                except BaseException as exc:
                    last_exc = exc
                    if not policy.is_retryable(exc):
                        raise
                    delay = policy.compute_delay(attempt)
                    if delay > 0:
                        metrics.ensure_record(node.task_id).state = TaskState.RETRYING
                        await asyncio.sleep(delay)
            assert last_exc is not None
            raise RetryExhaustedError(node.task_id, attempt, last_exc) from last_exc

        async def _run_node(tid: str) -> None:
            node = nodes[tid]
            try:
                async def _factory(worker_id: int) -> Any:
                    metrics.record_start(tid, worker_id=worker_id)
                    try:
                        val = await _execute_node(node)
                    except BaseException as exc:
                        metrics.record_finish(tid, TaskState.FAILED, error=exc)
                        raise
                    metrics.record_finish(tid, TaskState.SUCCEEDED)
                    return val

                fut = await pool.submit(eff_prio[tid], _factory)
                result = await fut
            except BaseException as exc:
                await _on_failure(tid, exc)
                return
            await _on_success(tid, result)

        def _spawn_ready(tid: str) -> None:
            state[tid] = TaskState.QUEUED
            runners[tid] = asyncio.create_task(_run_node(tid), name=f"dagexec-node-{tid}")

        async def _on_success(tid: str, result: Any) -> None:
            to_spawn: list[str] = []
            async with state_lock:
                if state[tid] in TERMINAL_STATES:
                    return
                values[tid] = result
                state[tid] = TaskState.SUCCEEDED
                for child in dag.dependents(tid):
                    remaining_deps[child] -= 1
                    if remaining_deps[child] <= 0:
                        to_spawn.append(child)
            if to_spawn:
                await asyncio.sleep(0)
                async with state_lock:
                    for child in to_spawn:
                        if state[child] == TaskState.PENDING:
                            _spawn_ready(child)
            async with state_lock:
                if all(st in TERMINAL_STATES for st in state.values()):
                    done_event.set()

        async def _on_failure(tid: str, exc: BaseException) -> None:
            async with state_lock:
                if state[tid] in TERMINAL_STATES:
                    return
                state[tid] = TaskState.FAILED
                errors[tid] = exc
                if not first_error:
                    first_error.append(exc)
                if fail_fast:
                    await pool.cancel_all()
                else:
                    for child in dag.dependents(tid):
                        if state[child] not in TERMINAL_STATES:
                            d_err = DownstreamCancelledError(child, tid, exc)
                            state[child] = TaskState.SKIPPED
                            errors[child] = d_err
                            metrics.ensure_record(child).state = TaskState.SKIPPED
                            metrics.ensure_record(child).error = d_err

        async with state_lock:
            roots = sorted(
                (tid for tid, deg in remaining_deps.items() if deg == 0),
                key=lambda tid: (-eff_prio[tid], tid),
            )
            for tid in roots:
                _spawn_ready(tid)

        try:
            await done_event.wait()
        except asyncio.CancelledError:
            for r in runners.values():
                r.cancel()
            raise
        finally:
            self._active_pools.discard(pool)
            await pool.shutdown(cancel=True)

        if fail_fast and first_error:
            raise first_error[0]

        return DAGResult(values=values, errors=errors, states=state, metrics=metrics)
