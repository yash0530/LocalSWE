"""Distributed rate limiter."""
from __future__ import annotations

from collections.abc import Sequence

from .bucket import Decision, TokenBucket
from .clock import Clock, SystemClock


class DistributedRateLimiter:
    def __init__(
        self,
        node_ids: Sequence[str],
        rate: float,
        capacity: float,
        clock: Clock | None = None,
        *,
        over_admission_mode: str = "bounded",
    ) -> None:
        if not node_ids:
            raise ValueError("node_ids must be non-empty")
        self.node_ids = list(node_ids)
        self.rate = float(rate)
        self.capacity = float(capacity)
        self.clock: Clock = clock if clock is not None else SystemClock()
        self.over_admission_mode = over_admission_mode
        self._buckets = {nid: TokenBucket(rate, capacity, clock=self.clock) for nid in self.node_ids}
        self._admitted = {nid: 0.0 for nid in self.node_ids}
        self._groups = [set(self.node_ids)]

    def _same_group(self, a: str, b: str) -> bool:
        return any(a in g and b in g for g in self._groups)

    def partition(self, groups: Sequence[Sequence[str]]) -> None:
        self._groups = [set(g) for g in groups]

    def heal(self) -> None:
        self._groups = [set(self.node_ids)]

    def allow(self, node_id: str, cost: float = 1.0) -> Decision:
        d = self._buckets[node_id].allow(cost)
        if d.allowed:
            self._admitted[node_id] += cost
        return d

    def sync_pair(self, a: str, b: str) -> bool:
        if not self._same_group(a, b):
            return False
        ta = self._buckets[a].available()
        tb = self._buckets[b].available()
        best = max(ta, tb)
        self._buckets[a]._tokens = best
        self._buckets[b]._tokens = best
        return True

    def gossip_round(self) -> int:
        count = 0
        for i in range(len(self.node_ids)):
            for j in range(i + 1, len(self.node_ids)):
                if self.sync_pair(self.node_ids[i], self.node_ids[j]):
                    count += 1
        return count

    def sync_all(self) -> None:
        self.gossip_round()

    def current_tokens(self, node_id: str) -> float:
        return self._buckets[node_id].available()

    def admitted_by_node(self, node_id: str) -> float:
        return self._admitted[node_id]

    def total_admitted(self) -> float:
        return sum(self._admitted.values())

    def converged(self) -> bool:
        vals = [self.current_tokens(nid) for nid in self.node_ids]
        return max(vals) - min(vals) < 1e-6
