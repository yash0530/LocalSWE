"""Smoke tests for dagexec happy-path execution."""

import asyncio

from dagexec import DAG, DAGNode, DAGScheduler, TaskState


def test_linear_chain():
    async def _run():
        order: list[str] = []

        async def make_fn(name: str, val: int, deps: dict):
            order.append(name)
            return sum(deps.values()) + val

        dag = DAG(
            [
                DAGNode("a", lambda d: make_fn("a", 1, d)),
                DAGNode("b", lambda d: make_fn("b", 2, d), deps=("a",)),
                DAGNode("c", lambda d: make_fn("c", 3, d), deps=("b",)),
            ]
        )
        async with DAGScheduler(max_concurrency=2) as sched:
            res = await sched.run(dag)
        assert order == ["a", "b", "c"]
        assert res.values == {"a": 1, "b": 3, "c": 6}
        assert all(st == TaskState.SUCCEEDED for st in res.states.values())

    asyncio.run(_run())


def test_simple_diamond():
    async def _run():
        async def root(deps):
            return 10

        async def left(deps):
            await asyncio.sleep(0.005)
            return deps["root"] + 5

        async def right(deps):
            await asyncio.sleep(0.03)
            return deps["root"] * 2

        async def join(deps):
            return deps["left"] + deps["right"]

        dag = DAG(
            [
                DAGNode("root", root),
                DAGNode("left", left, deps=("root",)),
                DAGNode("right", right, deps=("root",)),
                DAGNode("join", join, deps=("left", "right")),
            ]
        )
        async with DAGScheduler(max_concurrency=2) as sched:
            res = await sched.run(dag)
        assert res.values["join"] == 35
        assert res.states["join"] == TaskState.SUCCEEDED

    asyncio.run(_run())


def test_empty_dag():
    async def _run():
        async with DAGScheduler(max_concurrency=2) as sched:
            res = await sched.run(DAG())
        assert res.values == {}
        assert res.errors == {}

    asyncio.run(_run())
