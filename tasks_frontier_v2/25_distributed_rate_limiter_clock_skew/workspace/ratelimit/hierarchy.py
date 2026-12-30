"""Hierarchical rate limiter."""
from __future__ import annotations

from dataclasses import dataclass, field

from .bucket import Decision, TokenBucket
from .clock import Clock, SystemClock


@dataclass
class QuotaNode:
    name: str
    rate: float
    capacity: float
    bucket: TokenBucket
    parent: str | None = None
    borrowable: bool = True
    min_reserve: float = 0.0
    max_borrow: float | None = None
    children: list[str] = field(default_factory=list)
    admitted: float = 0.0


class HierarchicalRateLimiter:
    def __init__(
        self,
        root_rate: float,
        root_capacity: float,
        clock: Clock | None = None,
    ) -> None:
        self.clock: Clock = clock if clock is not None else SystemClock()
        self._nodes: dict[str, QuotaNode] = {
            "root": QuotaNode(
                name="root",
                rate=root_rate,
                capacity=root_capacity,
                bucket=TokenBucket(root_rate, root_capacity, clock=self.clock),
                parent=None,
                borrowable=False,
            )
        }

    def add_node(
        self,
        name: str,
        rate: float,
        capacity: float,
        *,
        parent: str = "root",
        borrowable: bool = True,
        min_reserve: float = 0.0,
        max_borrow: float | None = None,
    ) -> None:
        if name in self._nodes:
            raise ValueError(f"node {name!r} already exists")
        if parent not in self._nodes:
            raise KeyError(f"unknown parent node {parent!r}")
        self._nodes[name] = QuotaNode(
            name=name,
            rate=rate,
            capacity=capacity,
            bucket=TokenBucket(rate, capacity, clock=self.clock),
            parent=parent,
            borrowable=borrowable,
            min_reserve=min_reserve,
            max_borrow=max_borrow,
        )
        self._nodes[parent].children.append(name)

    def admit(self, node_name: str, cost: float = 1.0) -> Decision:
        node = self._nodes[node_name]
        d = node.bucket.allow(cost)
        if d.allowed:
            node.admitted += cost
        return d

    def available(self, node_name: str) -> float:
        return self._nodes[node_name].bucket.available()

    def total_admitted(self, node_name: str) -> float:
        return self._nodes[node_name].admitted

    def set_node_rate(self, node_name: str, rate: float) -> None:
        node = self._nodes[node_name]
        node.bucket.set_rate(rate)
        node.rate = float(rate)

    def node_stats(self, node_name: str) -> dict:
        node = self._nodes[node_name]
        return {
            "name": node.name,
            "available": node.bucket.available(),
            "capacity": node.capacity,
            "rate": node.rate,
            "admitted": node.admitted,
        }
