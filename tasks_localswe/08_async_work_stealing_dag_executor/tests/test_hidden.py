"""Hidden verification suite for frontier_v2/08_async_work_stealing_dag_executor."""

from __future__ import annotations

import asyncio
import random
import time

import pytest

from dagexec import (
    DAG,
    CycleError,
    DAGNode,
    DAGScheduler,
    DownstreamCancelledError,
    DuplicateTaskError,
    MissingDependencyError,
    PermanentTaskError,
    RetryExhaustedError,
    RetryPolicy,
    SchedulerClosedError,
    TaskCancelledError,
    TaskState,
    WorkStealingPool,
)
from dagexec.retry import IdempotencyStore


class TransientError(RuntimeError):
    """Retryable transient error used in tests."""


def _leaked_tasks() -> list[asyncio.Task]:
    cur = asyncio.current_task()
    return [t for t in asyncio.all_tasks() if t is not cur and not t.done()]


# ---------------------------------------------------------------------------
# 1. Graph validation & duplicate-edge handling
# ---------------------------------------------------------------------------


def test_graph_validation_errors():
    async def noop(d):
        return 1

    with pytest.raises(DuplicateTaskError):
        DAG([DAGNode("a", noop), DAGNode("a", noop)])

    with pytest.raises(MissingDependencyError):
        DAG([DAGNode("a", noop, deps=("missing",))]).validate()

    with pytest.raises(CycleError):
        DAG([DAGNode("a", noop, deps=("a",))]).validate()

    with pytest.raises(CycleError):
        DAG(
            [
                DAGNode("a", noop, deps=("c",)),
                DAGNode("b", noop, deps=("a",)),
                DAGNode("c", noop, deps=("b",)),
            ]
        ).validate()


def test_duplicate_edges_no_premature_release():
    async def _run():
        events: list[str] = []
        a_done = asyncio.Event()
        b_release = asyncio.Event()

        async def a(d):
            events.append("a_start")
            await asyncio.sleep(0.005)
            events.append("a_end")
            a_done.set()
            return 1

        async def b(d):
            events.append("b_start")
            await b_release.wait()
            events.append("b_end")
            return 2

        async def c(d):
            assert b_release.is_set(), "c started before b finished!"
            events.append("c_start")
            return d["a"] + d["b"]

        dag = DAG(
            [
                DAGNode("a", a),
                DAGNode("b", b),
                # Duplicate dependency on 'a' must not decrement in-degree twice!
                DAGNode("c", c, deps=("a", "a", "b")),
            ]
        )

        async with DAGScheduler(max_concurrency=3) as sched:
            run_task = asyncio.create_task(sched.run(dag))
            await asyncio.wait_for(a_done.wait(), timeout=1.0)
            await asyncio.sleep(0.02)
            assert "c_start" not in events, "Premature release due to duplicate edge!"
            b_release.set()
            res = await asyncio.wait_for(run_task, timeout=1.0)
        assert res.values["c"] == 3
        assert _leaked_tasks() == []

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# 2. Priority inheritance & work-stealing ordering
# ---------------------------------------------------------------------------


def test_effective_priority_inheritance():
    async def noop(d):
        return 0

    dag = DAG(
        [
            DAGNode("low_root", noop, priority=0),
            DAGNode("mid", noop, deps=("low_root",), priority=5),
            DAGNode("crit", noop, deps=("mid",), priority=100),
            DAGNode("side_branch", noop, deps=("low_root",), priority=20),
            DAGNode("unrelated", noop, priority=10),
        ]
    )
    eff = dag.effective_priorities()
    assert eff["low_root"] == 100
    assert eff["mid"] == 100
    assert eff["crit"] == 100
    assert eff["side_branch"] == 20
    assert eff["unrelated"] == 10


def test_priority_inheritance_prevents_starvation():
    async def _run():
        started: list[str] = []

        async def make_fn(name: str):
            async def _fn(deps):
                started.append(name)
                await asyncio.sleep(0.002)
                return name
            return _fn

        nodes = [
            DAGNode(f"med_{i}", await make_fn(f"med_{i}"), priority=10)
            for i in range(12)
        ]
        nodes.extend(
            [
                DAGNode("low_root", await make_fn("low_root"), priority=0),
                DAGNode("low_mid", await make_fn("low_mid"), deps=("low_root",), priority=1),
                DAGNode("critical", await make_fn("critical"), deps=("low_mid",), priority=100),
            ]
        )
        dag = DAG(nodes)
        async with DAGScheduler(max_concurrency=1) as sched:
            res = await asyncio.wait_for(sched.run(dag), timeout=2.0)

        assert all(st == TaskState.SUCCEEDED for st in res.states.values())
        assert started[:3] == ["low_root", "low_mid", "critical"], (
            f"Priority inversion detected! Execution order: {started}"
        )
        assert _leaked_tasks() == []

    asyncio.run(_run())


def test_pool_priority_and_stealing_under_contention():
    async def _run():
        pool = WorkStealingPool(num_workers=3)
        pool.start()
        gate = asyncio.Event()
        order: list[int] = []
        active = 0
        peak = 0

        async def blocker(wid: int):
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            await gate.wait()
            active -= 1

        async def job(prio: int, wid: int):
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            order.append(prio)
            await asyncio.sleep(0.001)
            active -= 1
            return prio

        # Fill all 3 workers so subsequent tasks queue up on worker 0 (forcing stealing & priority ordering).
        blockers = [await pool.submit(1000, blocker) for _ in range(3)]
        await asyncio.sleep(0.01)

        prios = [1, 50, 10, 90, 20, 70, 5, 80, 30, 60]
        futs = [
            await pool.submit(p, lambda wid, p=p: job(p, wid), preferred_worker=0)
            for p in prios
        ]
        gate.set()
        await asyncio.wait_for(asyncio.gather(*blockers, *futs), timeout=2.0)
        await pool.shutdown(cancel=False)

        assert peak <= 3, f"Pool exceeded bounded concurrency: peak={peak}"
        # Highest priority jobs must be dispatched before lowest priority jobs.
        assert order[:3] == [90, 80, 70], f"Wrong priority order: {order}"
        assert sorted(order) == sorted(prios)
        assert _leaked_tasks() == []

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# 3. 50-seed jittered diamond & layered DAG stress tests
# ---------------------------------------------------------------------------


def test_50_seed_diamond_and_topo_stress():
    async def _run_seed(seed: int) -> None:
        rng = random.Random(seed)
        layers = rng.randint(3, 5)
        width = rng.randint(3, 6)
        max_conc = rng.randint(2, 5)
        exec_counts: dict[str, int] = {}
        start_t: dict[str, float] = {}
        finish_t: dict[str, float] = {}
        active = 0
        peak = 0

        nodes: list[DAGNode] = []
        prev_layer: list[str] = []
        for li in range(layers):
            cur_layer: list[str] = []
            w = 1 if li == 0 or li == layers - 1 else width
            for wi in range(w):
                tid = f"L{li}_N{wi}"
                cur_layer.append(tid)
                exec_counts[tid] = 0
                if not prev_layer:
                    deps: tuple[str, ...] = ()
                else:
                    k = rng.randint(1, len(prev_layer))
                    chosen = rng.sample(prev_layer, k)
                    # Occasionally inject duplicate dependency edge.
                    if rng.random() < 0.3:
                        chosen.append(rng.choice(chosen))
                    deps = tuple(chosen)

                delay = rng.uniform(0.0, 0.003)

                async def _fn(dep_vals: dict, tid=tid, delay=delay, expected_deps=set(deps)):
                    nonlocal active, peak
                    assert set(dep_vals.keys()) == expected_deps
                    exec_counts[tid] += 1
                    start_t[tid] = time.monotonic()
                    active += 1
                    peak = max(peak, active)
                    if delay > 0:
                        await asyncio.sleep(delay)
                    else:
                        await asyncio.sleep(0)
                    active -= 1
                    finish_t[tid] = time.monotonic()
                    return sum(dep_vals.values()) + 1

                nodes.append(
                    DAGNode(tid, _fn, deps=deps, priority=rng.randint(0, 100))
                )
            prev_layer = cur_layer

        dag = DAG(nodes)
        async with DAGScheduler(max_concurrency=max_conc) as sched:
            res = await asyncio.wait_for(sched.run(dag), timeout=2.0)

        assert all(st == TaskState.SUCCEEDED for st in res.states.values())
        assert all(c == 1 for c in exec_counts.values()), f"Seed {seed}: double exec {exec_counts}"
        assert peak <= max_conc, f"Seed {seed}: peak={peak} > max_conc={max_conc}"
        for n in nodes:
            for d in set(n.deps):
                assert start_t[n.task_id] >= finish_t[d], (
                    f"Seed {seed}: topo violation {d} -> {n.task_id}"
                )
        assert _leaked_tasks() == []

    async def _all():
        for seed in range(50):
            await _run_seed(seed)

    asyncio.run(_all())


# ---------------------------------------------------------------------------
# 4. 50-seed jittered dynamic failure cascade & deadlock stress tests
# ---------------------------------------------------------------------------


def test_50_seed_failure_cascade_no_deadlock():
    async def _run_seed(seed: int) -> None:
        rng = random.Random(1000 + seed)
        # Build a failing chain of depth 3 + unrelated healthy branch + converging diamond
        fail_root = "fail_root"
        executed: set[str] = set()

        async def _make_ok(tid: str):
            delay = rng.uniform(0.0, 0.004)
            async def _fn(d):
                executed.add(tid)
                await asyncio.sleep(delay)
                return tid
            return _fn

        async def _make_fail(tid: str):
            delay = rng.uniform(0.0, 0.004)
            async def _fn(d):
                executed.add(tid)
                await asyncio.sleep(delay)
                raise PermanentTaskError(f"boom-{tid}")
            return _fn

        nodes = [
            DAGNode(fail_root, await _make_fail(fail_root), priority=rng.randint(0, 50)),
            DAGNode("child_1", await _make_ok("child_1"), deps=(fail_root,)),
            DAGNode("grandchild_2", await _make_ok("grandchild_2"), deps=("child_1",)),
            DAGNode("healthy_a", await _make_ok("healthy_a"), priority=rng.randint(0, 50)),
            DAGNode("healthy_b", await _make_ok("healthy_b"), deps=("healthy_a",)),
            DAGNode("join_bad", await _make_ok("join_bad"), deps=("grandchild_2", "healthy_b")),
        ]
        dag = DAG(nodes)
        async with DAGScheduler(max_concurrency=rng.randint(1, 4)) as sched:
            res = await asyncio.wait_for(sched.run(dag, fail_fast=False), timeout=1.5)

        assert res.states[fail_root] == TaskState.FAILED
        assert isinstance(res.errors[fail_root], PermanentTaskError)
        for desc in ("child_1", "grandchild_2", "join_bad"):
            assert res.states[desc] == TaskState.SKIPPED, f"Seed {seed}: {desc} was {res.states[desc]}"
            err = res.errors[desc]
            assert isinstance(err, DownstreamCancelledError)
            assert err.failed_upstream == fail_root
            assert desc not in executed
        assert res.states["healthy_a"] == TaskState.SUCCEEDED
        assert res.states["healthy_b"] == TaskState.SUCCEEDED
        assert _leaked_tasks() == []

    async def _all():
        for seed in range(50):
            await _run_seed(seed)

    asyncio.run(_all())


def test_50_seed_fail_fast_no_deadlock_no_leak():
    async def _run_seed(seed: int) -> None:
        rng = random.Random(2000 + seed)
        started_slow = asyncio.Event()

        async def boom(d):
            await asyncio.sleep(rng.uniform(0.0, 0.004))
            raise PermanentTaskError(f"ff-{seed}")

        async def slow(d):
            started_slow.set()
            await asyncio.sleep(5.0)
            return "should_never_finish"

        dag = DAG(
            [
                DAGNode("boom", boom),
                DAGNode("slow_a", slow),
                DAGNode("slow_b", slow),
                DAGNode("slow_c", slow, deps=("slow_a",)),
            ]
        )
        async with DAGScheduler(max_concurrency=3) as sched:
            with pytest.raises(PermanentTaskError, match=f"ff-{seed}"):
                await asyncio.wait_for(sched.run(dag, fail_fast=True), timeout=1.0)
        assert _leaked_tasks() == []

    async def _all():
        for seed in range(50):
            await _run_seed(seed)

    asyncio.run(_all())


# ---------------------------------------------------------------------------
# 5. Retries, capped backoff, retry_on, and idempotency coalescing
# ---------------------------------------------------------------------------


def test_retry_policy_math():
    p = RetryPolicy(max_attempts=3, base_delay=0.05, max_delay=0.12, jitter=0.2, retry_on=(TransientError,))
    rng = random.Random(42)
    for att in (1, 2, 3, 5):
        d = p.compute_delay(att, rng=rng)
        assert 0.0 <= d <= 0.12, f"Delay {d} exceeded max_delay=0.12"
    p_no_jitter = RetryPolicy(max_attempts=4, base_delay=0.05, max_delay=0.12, jitter=0.0)
    assert p_no_jitter.compute_delay(1) == pytest.approx(0.05)
    assert p_no_jitter.compute_delay(2) == pytest.approx(0.10)
    assert p_no_jitter.compute_delay(3) == pytest.approx(0.12)
    assert p_no_jitter.compute_delay(4) == pytest.approx(0.12)
    assert p.is_retryable(TransientError("x")) is True
    assert p.is_retryable(PermanentTaskError("x")) is False
    assert p.is_retryable(ValueError("x")) is False
    assert p.is_retryable(asyncio.CancelledError()) is False


def test_retry_exact_attempts_and_permanent_failure():
    async def _run():
        counts = {"flaky": 0, "exhaust": 0, "perm": 0}

        async def flaky(d):
            counts["flaky"] += 1
            if counts["flaky"] < 3:
                raise TransientError("try again")
            return "ok"

        async def exhaust(d):
            counts["exhaust"] += 1
            raise TransientError(f"fail-{counts['exhaust']}")

        async def perm(d):
            counts["perm"] += 1
            raise ValueError("do not retry")

        dag = DAG(
            [
                DAGNode(
                    "flaky",
                    flaky,
                    retry_policy=RetryPolicy(
                        max_attempts=3, base_delay=0.002, max_delay=0.01, retry_on=(TransientError,)
                    ),
                ),
                DAGNode(
                    "exhaust",
                    exhaust,
                    retry_policy=RetryPolicy(
                        max_attempts=2, base_delay=0.002, max_delay=0.01, retry_on=(TransientError,)
                    ),
                ),
                DAGNode(
                    "after_exhaust",
                    flaky,
                    deps=("exhaust",),
                ),
                DAGNode(
                    "perm",
                    perm,
                    retry_policy=RetryPolicy(
                        max_attempts=5, base_delay=0.5, max_delay=1.0, retry_on=(TransientError,)
                    ),
                ),
            ]
        )
        t0 = time.monotonic()
        async with DAGScheduler(max_concurrency=3) as sched:
            res = await asyncio.wait_for(sched.run(dag, fail_fast=False), timeout=1.0)
        elapsed = time.monotonic() - t0

        assert counts["flaky"] == 3
        assert counts["exhaust"] == 2, f"Off-by-one retry count: {counts['exhaust']}"
        assert counts["perm"] == 1, f"Non-retryable error was retried: {counts['perm']}"
        assert elapsed < 0.3, f"Unexpected backoff sleep on non-retryable/final attempt: {elapsed:.3f}s"

        assert res.states["flaky"] == TaskState.SUCCEEDED
        assert res.values["flaky"] == "ok"

        assert res.states["exhaust"] == TaskState.FAILED
        err = res.errors["exhaust"]
        assert isinstance(err, RetryExhaustedError)
        assert err.attempts == 2
        assert isinstance(err.__cause__, TransientError)
        assert str(err.__cause__) == "fail-2"

        assert res.states["after_exhaust"] == TaskState.SKIPPED
        assert isinstance(res.errors["after_exhaust"], DownstreamCancelledError)
        assert res.states["perm"] == TaskState.FAILED
        assert isinstance(res.errors["perm"], ValueError)
        assert _leaked_tasks() == []

    asyncio.run(_run())


def test_idempotency_coalescing_and_failure_cleanup():
    async def _run():
        calls = 0

        async def shared_effect(d):
            nonlocal calls
            calls += 1
            await asyncio.sleep(0.02)
            return 42

        dag = DAG(
            [
                DAGNode("a", shared_effect, idempotency_key="charge-1"),
                DAGNode("b", shared_effect, idempotency_key="charge-1"),
                DAGNode("c", shared_effect, idempotency_key="charge-1", deps=("a",)),
            ]
        )
        async with DAGScheduler(max_concurrency=3) as sched:
            res = await asyncio.wait_for(sched.run(dag), timeout=1.0)
        assert calls == 1, f"Expected single side-effect execution, got {calls}"
        assert res.values == {"a": 42, "b": 42, "c": 42}

        # Verify failed leader clears slot so retry succeeds
        store = IdempotencyStore()
        attempts = 0

        async def fail_then_ok():
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise TransientError("first failed")
            return "recovered"

        with pytest.raises(TransientError):
            await store.run_once("k", fail_then_ok)
        val, dedup = await store.run_once("k", fail_then_ok)
        assert val == "recovered" and dedup is False
        val2, dedup2 = await store.run_once("k", fail_then_ok)
        assert val2 == "recovered" and dedup2 is True
        assert attempts == 2
        assert _leaked_tasks() == []

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# 6. Graceful cancellation, drain, and shutdown lifecycle
# ---------------------------------------------------------------------------


def test_external_cancellation_leaves_no_orphans():
    async def _run():
        started = asyncio.Event()
        cancelled_count = 0

        async def sleeper(d):
            nonlocal cancelled_count
            started.set()
            try:
                await asyncio.sleep(10.0)
            except asyncio.CancelledError:
                cancelled_count += 1
                raise

        dag = DAG([DAGNode(f"s{i}", sleeper) for i in range(4)])
        sched = DAGScheduler(max_concurrency=4)
        task = asyncio.create_task(sched.run(dag))
        await asyncio.wait_for(started.wait(), timeout=1.0)
        await asyncio.sleep(0.01)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, timeout=1.0)
        await sched.shutdown(cancel=True)
        await asyncio.sleep(0.01)
        assert cancelled_count >= 1
        assert _leaked_tasks() == []

    asyncio.run(_run())


def test_cancel_event_and_closed_scheduler():
    async def _run():
        cancel_ev = asyncio.Event()
        started = asyncio.Event()

        async def sleeper(d):
            started.set()
            await asyncio.sleep(10.0)

        dag = DAG([DAGNode(f"t{i}", sleeper) for i in range(3)])
        sched = DAGScheduler(max_concurrency=2)
        run_task = asyncio.create_task(sched.run(dag, cancel_event=cancel_ev))
        await asyncio.wait_for(started.wait(), timeout=1.0)
        cancel_ev.set()
        res = await asyncio.wait_for(run_task, timeout=1.0)
        assert all(st == TaskState.CANCELLED for st in res.states.values())

        await sched.shutdown(cancel=True)
        with pytest.raises(SchedulerClosedError):
            await sched.run(DAG())
        assert _leaked_tasks() == []

    asyncio.run(_run())


def test_cancelled_error_not_retried():
    async def _run():
        attempts = 0

        async def retry_trap(d):
            nonlocal attempts
            attempts += 1
            await asyncio.sleep(10.0)

        dag = DAG(
            [
                DAGNode(
                    "trap",
                    retry_trap,
                    retry_policy=RetryPolicy(
                        max_attempts=5, base_delay=0.05, retry_on=(BaseException,)
                    ),
                )
            ]
        )
        sched = DAGScheduler(max_concurrency=1)
        t = asyncio.create_task(sched.run(dag))
        await asyncio.sleep(0.02)
        t.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(t, timeout=1.0)
        await sched.shutdown(cancel=True)
        assert attempts == 1, f"CancelledError must not be retried, got {attempts}"
        assert _leaked_tasks() == []

    asyncio.run(_run())


def test_pool_graceful_drain_and_closed():
    async def _run():
        pool = WorkStealingPool(num_workers=2)
        pool.start()
        completed: list[int] = []

        async def work(i: int, wid: int):
            await asyncio.sleep(0.01)
            completed.append(i)
            return i

        futs = [await pool.submit(i, lambda wid, i=i: work(i, wid)) for i in range(6)]
        await asyncio.wait_for(pool.shutdown(cancel=False), timeout=1.0)
        assert sorted(completed) == [0, 1, 2, 3, 4, 5]
        assert sorted(f.result() for f in futs) == [0, 1, 2, 3, 4, 5]
        with pytest.raises(SchedulerClosedError):
            await pool.submit(0, lambda wid: work(99, wid))
        assert _leaked_tasks() == []

    asyncio.run(_run())
