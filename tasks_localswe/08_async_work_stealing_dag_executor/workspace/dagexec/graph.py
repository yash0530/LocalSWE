"""DAG definition, validation, and priority calculation."""

from __future__ import annotations

from collections import deque
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field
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
        self.deps = tuple(self.deps)


class DAG:
    """Directed Acyclic Graph of async tasks."""

    def __init__(self, nodes: Iterable[DAGNode] = ()) -> None:
        self._nodes: dict[str, DAGNode] = {}
        self._dependents: dict[str, list[str]] = {}
        for node in nodes:
            self.add_node(node)

    def add_node(self, node: DAGNode) -> None:
        if node.task_id in self._nodes:
            raise DuplicateTaskError(f"Duplicate task_id: {node.task_id!r}")
        self._nodes[node.task_id] = node
        self._dependents.setdefault(node.task_id, [])

    @property
    def nodes(self) -> dict[str, DAGNode]:
        return dict(self._nodes)

    def get_node(self, task_id: str) -> DAGNode:
        return self._nodes[task_id]

    def dependencies(self, task_id: str) -> frozenset[str]:
        return frozenset(self._nodes[task_id].deps)

    def dependents(self, task_id: str) -> list[str]:
        self._ensure_edges()
        return list(self._dependents.get(task_id, ()))

    def _ensure_edges(self) -> None:
        adj: dict[str, list[str]] = {tid: [] for tid in self._nodes}
        for tid, node in self._nodes.items():
            for dep in node.deps:
                if dep not in self._nodes:
                    raise MissingDependencyError(
                        f"Task {tid!r} depends on missing task {dep!r}"
                    )
                adj[dep].append(tid)
        self._dependents = adj

    def validate(self) -> list[str]:
        """Validate references and acyclicity, returning a topological order."""
        return self.topological_order()

    def topological_order(self) -> list[str]:
        self._ensure_edges()
        in_degree: dict[str, int] = {
            tid: len(set(node.deps)) for tid, node in self._nodes.items()
        }
        ready = deque(
            sorted(
                (tid for tid, deg in in_degree.items() if deg == 0),
                key=lambda tid: (-self._nodes[tid].priority, tid),
            )
        )
        order: list[str] = []
        while ready:
            tid = ready.popleft()
            order.append(tid)
            seen: set[str] = set()
            for child in self._dependents[tid]:
                if child in seen:
                    continue
                seen.add(child)
                in_degree[child] -= 1
                if in_degree[child] == 0:
                    ready.append(child)
        if len(order) != len(self._nodes):
            raise CycleError("Cycle detected in DAG")
        return order

    def effective_priorities(self) -> dict[str, int]:
        """Compute scheduling priority for each node."""
        self.validate()
        return {tid: node.priority for tid, node in self._nodes.items()}

    def transitive_dependents(self, task_id: str) -> set[str]:
        self._ensure_edges()
        visited: set[str] = set()
        q = deque(self._dependents.get(task_id, ()))
        while q:
            cur = q.popleft()
            if cur in visited:
                continue
            visited.add(cur)
            for nxt in self._dependents.get(cur, ()):
                if nxt not in visited:
                    q.append(nxt)
        return visited
