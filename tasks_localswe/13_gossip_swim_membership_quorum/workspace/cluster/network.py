from __future__ import annotations

import random
from typing import TYPE_CHECKING

from .types import Message

if TYPE_CHECKING:
    from .node import ClusterNode


class Network:
    """Deterministic tick-based simulated network with partitions, drops, duplicates, and delays."""

    def __init__(
        self,
        seed: int = 0,
        drop_rate: float = 0.0,
        dup_rate: float = 0.0,
        min_delay: int = 1,
        max_delay: int = 1,
    ) -> None:
        if min_delay < 0 or max_delay < min_delay:
            raise ValueError("invalid delay bounds")
        self.rng = random.Random(seed)
        self.drop_rate = drop_rate
        self.dup_rate = dup_rate
        self.min_delay = min_delay
        self.max_delay = max_delay
        self.tick = 0
        self.nodes: dict[str, ClusterNode] = {}
        self.blocked_edges: set[tuple[str, str]] = set()
        self.crashed: set[str] = set()
        self._in_flight: list[tuple[int, int, Message]] = []
        self._seq = 0
        self.sent_count = 0
        self.dropped_count = 0
        self.delivered_count = 0
        self.duplicated_count = 0

    def register(self, node: ClusterNode) -> None:
        self.nodes[node.node_id] = node

    def partition_one_way(self, src: str, dst: str) -> None:
        self.blocked_edges.add((src, dst))

    def partition(self, a: str, b: str) -> None:
        self.blocked_edges.add((a, b))
        self.blocked_edges.add((b, a))

    def heal_one_way(self, src: str, dst: str) -> None:
        self.blocked_edges.discard((src, dst))

    def heal(self, a: str, b: str) -> None:
        self.blocked_edges.discard((a, b))
        self.blocked_edges.discard((b, a))

    def heal_all(self) -> None:
        self.blocked_edges.clear()

    def isolate(self, node_id: str) -> None:
        for other in self.nodes:
            if other != node_id:
                self.partition(node_id, other)

    def reconnect(self, node_id: str) -> None:
        for other in self.nodes:
            if other != node_id:
                self.heal(node_id, other)

    def set_crashed(self, node_id: str, crashed: bool) -> None:
        if crashed:
            self.crashed.add(node_id)
        else:
            self.crashed.discard(node_id)

    def is_blocked(self, src: str, dst: str) -> bool:
        return (src, dst) in self.blocked_edges

    def send(self, msg: Message) -> None:
        self.sent_count += 1
        if msg.src != msg.dst:
            if msg.src in self.crashed or msg.dst in self.crashed:
                self.dropped_count += 1
                return
            if self.is_blocked(msg.src, msg.dst):
                self.dropped_count += 1
                return
            if self.drop_rate > 0.0 and self.rng.random() < self.drop_rate:
                self.dropped_count += 1
                return
        delay = 0 if msg.src == msg.dst else self.rng.randint(self.min_delay, self.max_delay)
        self._enqueue(self.tick + delay, msg)
        if msg.src != msg.dst and self.dup_rate > 0.0 and self.rng.random() < self.dup_rate:
            dup_delay = self.rng.randint(self.min_delay, self.max_delay + 1)
            self._enqueue(self.tick + dup_delay, msg)
            self.duplicated_count += 1

    def _enqueue(self, deliver_at: int, msg: Message) -> None:
        self._seq += 1
        self._in_flight.append((deliver_at, self._seq, msg))

    def step(self, tick_nodes: bool = True) -> int:
        """Advance network by one tick, deliver due messages, and optionally tick all live nodes."""
        self.tick += 1
        if tick_nodes:
            for nid in sorted(self.nodes):
                if nid not in self.crashed:
                    self.nodes[nid].on_tick(self.tick)
        return self.deliver_due()

    def deliver_due(self) -> int:
        due: list[tuple[int, int, Message]] = []
        remaining: list[tuple[int, int, Message]] = []
        for item in self._in_flight:
            if item[0] <= self.tick:
                due.append(item)
            else:
                remaining.append(item)
        self._in_flight = remaining
        due.sort(key=lambda x: (x[0], x[1]))
        delivered = 0
        for _, _, msg in due:
            if msg.dst in self.crashed:
                self.dropped_count += 1
                continue
            if msg.src != msg.dst and self.is_blocked(msg.src, msg.dst):
                self.dropped_count += 1
                continue
            node = self.nodes.get(msg.dst)
            if node is not None:
                node.on_message(msg)
                self.delivered_count += 1
                delivered += 1
        return delivered

    def drain(self, max_ticks: int = 200, tick_nodes: bool = True) -> int:
        total = 0
        for _ in range(max_ticks):
            total += self.step(tick_nodes=tick_nodes)
            if not self._in_flight and not tick_nodes:
                break
        return total

    def in_flight_count(self) -> int:
        return len(self._in_flight)
