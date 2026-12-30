from __future__ import annotations

import random
from collections.abc import Callable
from typing import Any

from .node import RaftNode
from .storage import Storage
from .types import LogEntry, Message, Role


class Network:
    """Discrete-event message network supporting partitions, drops, duplicates, and reordering."""

    def __init__(self, rng: random.Random | None = None) -> None:
        self.rng: random.Random = rng if rng is not None else random.Random(0)
        self.drop_rate: float = 0.0
        self.duplicate_rate: float = 0.0
        self.max_delay: int = 0
        self.blocked_links: set[tuple[str, str]] = set()
        self.time: int = 0
        # List of (deliver_at_tick, seq, Message)
        self._in_flight: list[tuple[int, int, Message]] = []
        self._seq: int = 0

    def is_blocked(self, src: str, dst: str) -> bool:
        return (src, dst) in self.blocked_links

    def block(self, src: str, dst: str, symmetric: bool = True) -> None:
        self.blocked_links.add((src, dst))
        if symmetric:
            self.blocked_links.add((dst, src))

    def partition(self, groups: list[set[str]]) -> None:
        """Isolate each group from every other group."""
        self.blocked_links.clear()
        for i, ga in enumerate(groups):
            for j, gb in enumerate(groups):
                if i == j:
                    continue
                for a in ga:
                    for b in gb:
                        self.blocked_links.add((a, b))

    def heal(self) -> None:
        self.blocked_links.clear()

    def clear_faults(self) -> None:
        self.drop_rate = 0.0
        self.duplicate_rate = 0.0
        self.max_delay = 0
        self.blocked_links.clear()

    def send(self, msg: Message) -> None:
        if self.is_blocked(msg.src, msg.dst):
            return
        if self.drop_rate > 0.0 and self.rng.random() < self.drop_rate:
            return
        copies = 2 if (self.duplicate_rate > 0.0 and self.rng.random() < self.duplicate_rate) else 1
        for _ in range(copies):
            delay = self.rng.randint(0, self.max_delay) if self.max_delay > 0 else 0
            self._seq += 1
            self._in_flight.append((self.time + delay, self._seq, msg))

    def send_all(self, messages: list[Message]) -> None:
        for msg in messages:
            self.send(msg)

    def pop_ready(self) -> list[Message]:
        """Pop all messages scheduled for delivery at or before current time (shuffled if delayed)."""
        ready: list[Message] = []
        remaining: list[tuple[int, int, Message]] = []
        for deliver_at, seq, msg in self._in_flight:
            if deliver_at <= self.time:
                ready.append(msg)
            else:
                remaining.append((deliver_at, seq, msg))
        self._in_flight = remaining
        if self.max_delay > 0 and len(ready) > 1:
            self.rng.shuffle(ready)
        return ready

    def drop_all(self) -> None:
        self._in_flight.clear()

    @property
    def pending_count(self) -> int:
        return len(self._in_flight)


class Cluster:
    """Convenience harness binding RaftNodes to a discrete-event Network."""

    def __init__(
        self,
        node_ids: list[str] | None = None,
        seed: int = 0,
        election_timeout_range: tuple[int, int] = (10, 20),
        heartbeat_interval: int = 3,
    ) -> None:
        if node_ids is None:
            node_ids = ["n1", "n2", "n3"]
        self.node_ids = list(node_ids)
        self.rng = random.Random(seed)
        self.network = Network(rng=random.Random(self.rng.randint(0, 10**9)))
        self.storages: dict[str, Storage] = {nid: Storage() for nid in self.node_ids}
        self.nodes: dict[str, RaftNode] = {
            nid: RaftNode(
                node_id=nid,
                peers=self.node_ids,
                storage=self.storages[nid],
                rng=random.Random(self.rng.randint(0, 10**9)),
                election_timeout_range=election_timeout_range,
                heartbeat_interval=heartbeat_interval,
            )
            for nid in self.node_ids
        }

    def leader(self) -> RaftNode | None:
        leaders = [
            n for n in self.nodes.values() if not n.crashed and n.role == Role.LEADER
        ]
        if not leaders:
            return None
        return max(leaders, key=lambda n: n.current_term)

    def active_leaders(self) -> list[RaftNode]:
        return [n for n in self.nodes.values() if not n.crashed and n.role == Role.LEADER]

    def step(self, on_deliver: Callable[[RaftNode, Message], None] | None = None) -> None:
        """Advance cluster by one discrete tick and deliver all ready messages."""
        self.network.time += 1
        for nid in self.node_ids:
            node = self.nodes[nid]
            if not node.crashed:
                self.network.send_all(node.tick())

        # Deliver ready messages (cap per-tick rounds to avoid infinite loops on 0-delay echo)
        for _ in range(16):
            ready = self.network.pop_ready()
            if not ready:
                break
            for msg in ready:
                dst = self.nodes.get(msg.dst)
                if dst is None or dst.crashed:
                    continue
                if self.network.is_blocked(msg.src, msg.dst):
                    continue
                replies = dst.handle_message(msg)
                if on_deliver is not None:
                    on_deliver(dst, msg)
                self.network.send_all(replies)

    def run_ticks(
        self,
        ticks: int,
        on_deliver: Callable[[RaftNode, Message], None] | None = None,
    ) -> None:
        for _ in range(ticks):
            self.step(on_deliver=on_deliver)

    def wait_for_leader(
        self,
        max_ticks: int = 200,
        on_deliver: Callable[[RaftNode, Message], None] | None = None,
    ) -> RaftNode | None:
        for _ in range(max_ticks):
            self.step(on_deliver=on_deliver)
            ldr = self.leader()
            if ldr is not None:
                return ldr
        return None

    def propose(self, command: Any) -> LogEntry | None:
        ldr = self.leader()
        if ldr is None:
            return None
        entry = ldr.propose(command)
        self.network.send_all(ldr.drain_outbox())
        return entry

    def crash(self, node_id: str) -> None:
        self.nodes[node_id].crash()

    def restart(self, node_id: str) -> None:
        self.nodes[node_id].restart()
