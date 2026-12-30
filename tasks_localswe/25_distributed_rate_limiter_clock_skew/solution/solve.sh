#!/usr/bin/env bash
set -euo pipefail

WORK="${M5_WORKSPACE:-$(pwd)}"
cd "$WORK"

cat <<'EOF' > ratelimit/clock.py
"""Clock abstractions and backward-jump-safe monotonic guard."""
from __future__ import annotations

import math
import threading
import time
from typing import Protocol


class Clock(Protocol):
    def now(self) -> float: ...
    def wall_now(self) -> float: ...


class SystemClock:
    def now(self) -> float:
        return time.monotonic()

    def wall_now(self) -> float:
        return time.time()


class FakeClock:
    def __init__(self, monotonic: float = 0.0, wall: float = 1_700_000_000.0) -> None:
        self._lock = threading.Lock()
        self._monotonic = float(monotonic)
        self._wall = float(wall)

    def now(self) -> float:
        with self._lock:
            return self._monotonic

    def wall_now(self) -> float:
        with self._lock:
            return self._wall

    def advance(self, dt: float) -> None:
        if not math.isfinite(dt):
            raise ValueError("dt must be finite")
        with self._lock:
            self._monotonic += dt
            self._wall += dt

    def advance_monotonic(self, dt: float) -> None:
        if not math.isfinite(dt):
            raise ValueError("dt must be finite")
        with self._lock:
            self._monotonic += dt

    def jump_wall(self, dt: float) -> None:
        if not math.isfinite(dt):
            raise ValueError("dt must be finite")
        with self._lock:
            self._wall += dt

    def set_monotonic(self, t: float) -> None:
        if not math.isfinite(t):
            raise ValueError("timestamp must be finite")
        with self._lock:
            self._monotonic = float(t)

    def set_wall(self, t: float) -> None:
        if not math.isfinite(t):
            raise ValueError("timestamp must be finite")
        with self._lock:
            self._wall = float(t)


class MonotonicGuard:
    """Protects limiters against NaN/Inf and backward jumps without permanent lockout."""

    def __init__(self, initial_ts: float | None = None) -> None:
        if initial_ts is not None and not math.isfinite(initial_ts):
            raise ValueError("initial_ts must be finite")
        self._last_ts: float | None = float(initial_ts) if initial_ts is not None else None

    @property
    def last_ts(self) -> float | None:
        return self._last_ts

    def sample(self, raw_ts: float) -> tuple[float, float]:
        ts = float(raw_ts)
        if not math.isfinite(ts):
            raise ValueError(f"non-finite clock timestamp: {raw_ts!r}")
        if self._last_ts is None:
            self._last_ts = ts
            return (0.0, 0.0)
        if ts < self._last_ts:
            back = self._last_ts - ts
            # Re-anchor to ts so the next forward tick refills immediately (no lockout).
            self._last_ts = ts
            return (0.0, back)
        elapsed = ts - self._last_ts
        self._last_ts = ts
        return (elapsed, 0.0)
EOF

cat <<'EOF' > ratelimit/bucket.py
"""Thread-safe clock-skew-safe TokenBucket rate limiter."""
from __future__ import annotations

import math
import threading
from dataclasses import dataclass

from .clock import Clock, MonotonicGuard, SystemClock

_EPS = 1e-12


@dataclass(frozen=True)
class Decision:
    allowed: bool
    remaining: float
    retry_after: float
    limit: float
    reason: str = ""


class TokenBucket:
    def __init__(
        self,
        rate: float,
        capacity: float,
        clock: Clock | None = None,
        initial_tokens: float | None = None,
    ) -> None:
        if not math.isfinite(rate) or rate < 0:
            raise ValueError("rate must be finite and >= 0")
        if not math.isfinite(capacity) or capacity <= 0:
            raise ValueError("capacity must be finite and > 0")
        init = capacity if initial_tokens is None else initial_tokens
        if not math.isfinite(init) or init < 0 or init > capacity:
            raise ValueError("initial_tokens must be finite and within [0, capacity]")
        self.rate = float(rate)
        self.capacity = float(capacity)
        self.clock: Clock = clock if clock is not None else SystemClock()
        self._tokens = float(init)
        self._lock = threading.Lock()
        self._guard = MonotonicGuard(self.clock.now())

    def _refill_locked(self, raw_now: float | None = None) -> None:
        ts = self.clock.now() if raw_now is None else raw_now
        elapsed, _ = self._guard.sample(ts)
        if elapsed > 0.0 and self.rate > 0.0:
            added = elapsed * self.rate
            new_tokens = self._tokens + added
            self._tokens = self.capacity if new_tokens >= self.capacity else new_tokens

    def _consume_locked(self, amount: float) -> None:
        self._tokens = max(0.0, self._tokens - amount)

    def available(self) -> float:
        with self._lock:
            self._refill_locked()
            return self._tokens

    def allow(self, cost: float = 1.0) -> Decision:
        if isinstance(cost, bool) or not math.isfinite(cost) or cost < 0:
            raise ValueError("cost must be finite and >= 0")
        cost_f = float(cost)
        with self._lock:
            self._refill_locked()
            if cost_f > self.capacity + _EPS:
                return Decision(False, self._tokens, math.inf, self.capacity, "cost_exceeds_capacity")
            if cost_f == 0.0:
                return Decision(True, self._tokens, 0.0, self.capacity, "allowed")
            if self._tokens + _EPS >= cost_f:
                self._tokens = max(0.0, self._tokens - cost_f)
                return Decision(True, self._tokens, 0.0, self.capacity, "allowed")
            deficit = max(0.0, cost_f - self._tokens)
            retry = deficit / self.rate if self.rate > 0.0 else math.inf
            return Decision(False, self._tokens, retry, self.capacity, "rate_limited")

    def try_acquire(self, cost: float = 1.0) -> bool:
        return self.allow(cost).allowed

    def refund(self, amount: float) -> float:
        if not math.isfinite(amount) or amount < 0:
            raise ValueError("refund amount must be finite and >= 0")
        with self._lock:
            self._tokens = min(self.capacity, self._tokens + float(amount))
            return self._tokens

    def set_rate(self, new_rate: float) -> None:
        if not math.isfinite(new_rate) or new_rate < 0:
            raise ValueError("rate must be finite and >= 0")
        with self._lock:
            # Refill accrued tokens at the OLD rate before switching.
            self._refill_locked()
            self.rate = float(new_rate)

    def set_capacity(self, new_capacity: float) -> None:
        if not math.isfinite(new_capacity) or new_capacity <= 0:
            raise ValueError("capacity must be finite and > 0")
        with self._lock:
            self._refill_locked()
            self.capacity = float(new_capacity)
            if self._tokens > self.capacity:
                self._tokens = self.capacity
EOF

cat <<'EOF' > ratelimit/sliding.py
"""Clock-skew-safe exact and bounded sub-window sliding-window rate limiters."""
from __future__ import annotations

import math
import threading
from collections import deque

from .bucket import Decision
from .clock import Clock, MonotonicGuard, SystemClock

_EPS = 1e-12


class SlidingWindowLog:
    def __init__(
        self,
        limit: int,
        window_seconds: float,
        clock: Clock | None = None,
    ) -> None:
        if isinstance(limit, bool) or not isinstance(limit, int) or limit <= 0:
            raise ValueError("limit must be a positive int")
        if not math.isfinite(window_seconds) or window_seconds <= 0:
            raise ValueError("window_seconds must be finite and > 0")
        self.limit = limit
        self.window_seconds = float(window_seconds)
        self.clock: Clock = clock if clock is not None else SystemClock()
        self._lock = threading.Lock()
        self._guard = MonotonicGuard()
        self._events: deque[float] = deque()

    def _sync_locked(self) -> float:
        raw_now = self.clock.now()
        _, back = self._guard.sample(raw_now)
        if back > 0.0 and self._events:
            # Shift recorded timestamps backward by the jump magnitude to preserve exact TTL.
            self._events = deque(ts - back for ts in self._events)
        now = self._guard.last_ts
        assert now is not None
        cutoff = now - self.window_seconds + _EPS
        while self._events and self._events[0] <= cutoff:
            self._events.popleft()
        return now

    def current_usage(self) -> int:
        with self._lock:
            self._sync_locked()
            return len(self._events)

    def allow(self, cost: int = 1) -> Decision:
        if isinstance(cost, bool) or not isinstance(cost, int) or cost < 0:
            raise ValueError("cost must be a non-negative int")
        with self._lock:
            now = self._sync_locked()
            if cost > self.limit:
                return Decision(False, float(self.limit - len(self._events)), math.inf, float(self.limit), "cost_exceeds_limit")
            if len(self._events) + cost <= self.limit:
                for _ in range(cost):
                    self._events.append(now)
                return Decision(True, float(self.limit - len(self._events)), 0.0, float(self.limit), "allowed")
            # Determine earliest timestamp at which `cost` slots will be free.
            needed_freed = (len(self._events) + cost) - self.limit
            release_ts = self._events[needed_freed - 1]
            retry = max(0.0, release_ts + self.window_seconds - now)
            return Decision(False, float(self.limit - len(self._events)), retry, float(self.limit), "rate_limited")


class SlidingWindowCounter:
    def __init__(
        self,
        limit: int,
        window_seconds: float,
        num_buckets: int = 60,
        clock: Clock | None = None,
    ) -> None:
        if isinstance(limit, bool) or not isinstance(limit, int) or limit <= 0:
            raise ValueError("limit must be a positive int")
        if not math.isfinite(window_seconds) or window_seconds <= 0:
            raise ValueError("window_seconds must be finite and > 0")
        if isinstance(num_buckets, bool) or not isinstance(num_buckets, int) or num_buckets <= 0:
            raise ValueError("num_buckets must be a positive int")
        self.limit = limit
        self.window_seconds = float(window_seconds)
        self.num_buckets = num_buckets
        self.clock: Clock = clock if clock is not None else SystemClock()
        self._bucket_width = self.window_seconds / self.num_buckets
        self._lock = threading.Lock()
        self._guard = MonotonicGuard()
        self._origin: float | None = None
        self._buckets: dict[int, int] = {}

    def _sync_locked(self) -> tuple[float, float]:
        raw_now = self.clock.now()
        _, back = self._guard.sample(raw_now)
        now = self._guard.last_ts
        assert now is not None
        if self._origin is None:
            self._origin = now
        elif back > 0.0:
            # Shift origin backward by the jump so bucket TTLs stay intact without lockout.
            self._origin -= back

        window_start = now - self.window_seconds
        w = self._bucket_width
        origin = self._origin
        usage = 0.0
        expired: list[int] = []
        for idx, count in self._buckets.items():
            b_start = origin + idx * w
            b_end = b_start + w
            if b_end <= window_start + _EPS:
                expired.append(idx)
            elif b_start >= window_start - _EPS:
                usage += count
            else:
                overlap = (b_end - window_start) / w
                if overlap > 0.0:
                    usage += count * min(1.0, overlap)
        for idx in expired:
            del self._buckets[idx]
        return now, usage

    def current_usage(self) -> float:
        with self._lock:
            _, usage = self._sync_locked()
            return usage

    def allow(self, cost: int = 1) -> Decision:
        if isinstance(cost, bool) or not isinstance(cost, int) or cost < 0:
            raise ValueError("cost must be a non-negative int")
        with self._lock:
            now, usage = self._sync_locked()
            if cost > self.limit:
                return Decision(False, max(0.0, self.limit - usage), math.inf, float(self.limit), "cost_exceeds_limit")
            if usage + cost <= self.limit + _EPS:
                assert self._origin is not None
                idx = math.floor((now - self._origin) / self._bucket_width + _EPS)
                self._buckets[idx] = self._buckets.get(idx, 0) + cost
                rem = max(0.0, self.limit - (usage + cost))
                return Decision(True, rem, 0.0, float(self.limit), "allowed")
            # Estimate time until enough weight expires from the oldest bucket.
            retry = self._bucket_width
            if self._buckets and self._origin is not None:
                oldest_idx = min(self._buckets)
                oldest_end = self._origin + (oldest_idx + 1) * self._bucket_width
                retry = max(0.0, oldest_end - (now - self.window_seconds))
            return Decision(False, max(0.0, self.limit - usage), retry, float(self.limit), "rate_limited")
EOF

cat <<'EOF' > ratelimit/hierarchy.py
"""Hierarchical token-bucket rate limiter with atomic safe quota borrowing."""
from __future__ import annotations

import math
import threading
from dataclasses import dataclass, field

from .bucket import Decision, TokenBucket
from .clock import Clock, SystemClock

_EPS = 1e-12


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
    borrowed: float = 0.0


class HierarchicalRateLimiter:
    def __init__(
        self,
        root_rate: float,
        root_capacity: float,
        clock: Clock | None = None,
    ) -> None:
        self.clock: Clock = clock if clock is not None else SystemClock()
        self._lock = threading.Lock()
        self._nodes: dict[str, QuotaNode] = {
            "root": QuotaNode(
                name="root",
                rate=float(root_rate),
                capacity=float(root_capacity),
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
        if min_reserve < 0 or min_reserve > capacity:
            raise ValueError("min_reserve must be within [0, capacity]")
        if max_borrow is not None and (not math.isfinite(max_borrow) or max_borrow < 0):
            raise ValueError("max_borrow must be finite and >= 0")
        with self._lock:
            if name in self._nodes:
                raise ValueError(f"node {name!r} already exists")
            if parent not in self._nodes:
                raise KeyError(f"unknown parent node {parent!r}")
            self._nodes[name] = QuotaNode(
                name=name,
                rate=float(rate),
                capacity=float(capacity),
                bucket=TokenBucket(rate, capacity, clock=self.clock),
                parent=parent,
                borrowable=bool(borrowable),
                min_reserve=float(min_reserve),
                max_borrow=None if max_borrow is None else float(max_borrow),
            )
            self._nodes[parent].children.append(name)

    def _refill_all_locked(self) -> None:
        now = self.clock.now()
        for node in self._nodes.values():
            with node.bucket._lock:
                node.bucket._refill_locked(now)

    def _ancestors_locked(self, node_name: str) -> list[QuotaNode]:
        chain: list[QuotaNode] = []
        cur = self._nodes[node_name].parent
        while cur is not None:
            anc = self._nodes[cur]
            chain.append(anc)
            cur = anc.parent
        return chain

    def admit(self, node_name: str, cost: float = 1.0) -> Decision:
        if isinstance(cost, bool) or not math.isfinite(cost) or cost < 0:
            raise ValueError("cost must be finite and >= 0")
        cost_f = float(cost)
        with self._lock:
            if node_name not in self._nodes:
                raise KeyError(f"unknown node {node_name!r}")
            self._refill_all_locked()
            node = self._nodes[node_name]
            ancestors = self._ancestors_locked(node_name)

            # Hard conservation check: every ancestor must have at least `cost` available.
            for anc in ancestors:
                if anc.bucket._tokens + _EPS < cost_f:
                    deficit = max(0.0, cost_f - anc.bucket._tokens)
                    retry = deficit / anc.rate if anc.rate > 0 else math.inf
                    return Decision(False, anc.bucket._tokens, retry, node.capacity, f"ancestor_cap:{anc.name}")

            if cost_f == 0.0:
                return Decision(True, node.bucket._tokens, 0.0, node.capacity, "own_quota")

            # Fast path: satisfied entirely from own bucket.
            if node.bucket._tokens + _EPS >= cost_f:
                node.bucket._consume_locked(cost_f)
                for anc in ancestors:
                    anc.bucket._consume_locked(cost_f)
                node.admitted += cost_f
                return Decision(True, node.bucket._tokens, 0.0, node.capacity, "own_quota")

            # Borrow path: borrow deficit from parent unallocated headroom and lendable siblings.
            if not node.borrowable or not ancestors:
                deficit = max(0.0, cost_f - node.bucket._tokens)
                retry = deficit / node.rate if node.rate > 0 else math.inf
                return Decision(False, node.bucket._tokens, retry, node.capacity, "quota_exceeded")

            own_avail = node.bucket._tokens
            deficit = max(0.0, cost_f - own_avail)
            if node.max_borrow is not None and deficit > node.max_borrow + _EPS:
                retry = deficit / node.rate if node.rate > 0 else math.inf
                return Decision(False, own_avail, retry, node.capacity, "max_borrow_exceeded")

            parent = ancestors[0]
            sum_children = sum(self._nodes[c].bucket._tokens for c in parent.children)
            parent_spare = max(0.0, parent.bucket._tokens - sum_children)
            siblings = [
                self._nodes[c]
                for c in sorted(parent.children)
                if c != node_name
            ]
            sib_lendable = [
                (sib, max(0.0, sib.bucket._tokens - sib.min_reserve))
                for sib in siblings
            ]
            total_lendable = parent_spare + sum(avail for _, avail in sib_lendable)
            if total_lendable + _EPS < deficit:
                retry = deficit / parent.rate if parent.rate > 0 else math.inf
                return Decision(False, own_avail, retry, node.capacity, "quota_exceeded")

            # Atomic commit: consume own, borrow from parent headroom first then siblings.
            node.bucket._consume_locked(own_avail)
            remaining_deficit = max(0.0, deficit - parent_spare)
            if remaining_deficit > 0.0:
                # Drain lendable siblings proportionally (respecting min_reserve strictly).
                sib_total = sum(avail for _, avail in sib_lendable)
                if sib_total > 0.0:
                    still_needed = remaining_deficit
                    for i, (sib, avail) in enumerate(sib_lendable):
                        if avail <= 0.0 or still_needed <= 0.0:
                            continue
                        if i == len(sib_lendable) - 1:
                            take = min(avail, still_needed)
                        else:
                            take = min(avail, remaining_deficit * (avail / sib_total))
                        sib.bucket._consume_locked(take)
                        still_needed -= take
                    # Any rounding dust taken deterministically from siblings with headroom.
                    if still_needed > 1e-12:
                        for sib, _ in sib_lendable:
                            spare = max(0.0, sib.bucket._tokens - sib.min_reserve)
                            if spare > 0.0:
                                take = min(spare, still_needed)
                                sib.bucket._consume_locked(take)
                                still_needed -= take
                                if still_needed <= 1e-12:
                                    break
            for anc in ancestors:
                anc.bucket._consume_locked(cost_f)
            node.admitted += cost_f
            node.borrowed += deficit
            return Decision(True, node.bucket._tokens, 0.0, node.capacity, "borrowed")

    def available(self, node_name: str) -> float:
        with self._lock:
            self._refill_all_locked()
            return self._nodes[node_name].bucket._tokens

    def total_admitted(self, node_name: str) -> float:
        with self._lock:
            return self._nodes[node_name].admitted

    def set_node_rate(self, node_name: str, rate: float) -> None:
        if not math.isfinite(rate) or rate < 0:
            raise ValueError("rate must be finite and >= 0")
        with self._lock:
            self._refill_all_locked()
            node = self._nodes[node_name]
            node.bucket.rate = float(rate)
            node.rate = float(rate)

    def node_stats(self, node_name: str) -> dict:
        with self._lock:
            self._refill_all_locked()
            node = self._nodes[node_name]
            return {
                "name": node.name,
                "available": node.bucket._tokens,
                "capacity": node.capacity,
                "rate": node.rate,
                "admitted": node.admitted,
                "borrowed": node.borrowed,
            }
EOF

cat <<'EOF' > ratelimit/cluster.py
"""Partition-resilient CRDT distributed rate limiter with exact event replay."""
from __future__ import annotations

import math
import threading
from collections.abc import Sequence
from dataclasses import dataclass, field

from .bucket import Decision
from .clock import Clock, MonotonicGuard, SystemClock

_EPS = 1e-12


@dataclass
class _NodeState:
    node_id: str
    seq: int = 0
    # G-Set of admission events: (origin_node_id, seq) -> (guarded_ts, cost)
    events: dict[tuple[str, int], tuple[float, float]] = field(default_factory=dict)
    local_admitted: float = 0.0
    # Partition-mode local slice state for "bounded" mode
    partitioned: bool = False
    slice_rate: float = 0.0
    slice_cap: float = 0.0
    slice_tokens: float = 0.0
    slice_last_ts: float = 0.0


def _replay_tokens(
    events: dict[tuple[str, int], tuple[float, float]],
    base_ts: float,
    base_tokens: float,
    rate: float,
    capacity: float,
    up_to_ts: float,
) -> float:
    """Deterministic replay allowing negative tokens (overdraft debt) for concurrent bursts."""
    ordered = sorted(events.items(), key=lambda kv: (kv[1][0], kv[0][0], kv[0][1]))
    tokens = base_tokens
    cur_ts = base_ts
    for _, (ev_ts, cost) in ordered:
        if ev_ts < cur_ts:
            # Guarded event slightly earlier than cur_ts: subtract cost without negative refill.
            tokens -= cost
            continue
        elapsed = ev_ts - cur_ts
        cur_ts = ev_ts
        if elapsed > 0.0 and rate > 0.0:
            tokens = min(capacity, tokens + elapsed * rate)
        tokens -= cost
    if up_to_ts > cur_ts and rate > 0.0:
        tokens = min(capacity, tokens + (up_to_ts - cur_ts) * rate)
    return tokens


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
        if len(set(node_ids)) != len(node_ids):
            raise ValueError("node_ids must be unique")
        if not math.isfinite(rate) or rate < 0:
            raise ValueError("rate must be finite and >= 0")
        if not math.isfinite(capacity) or capacity <= 0:
            raise ValueError("capacity must be finite and > 0")
        if over_admission_mode not in ("bounded", "available"):
            raise ValueError("over_admission_mode must be 'bounded' or 'available'")

        self.node_ids = list(node_ids)
        self.rate = float(rate)
        self.capacity = float(capacity)
        self.clock: Clock = clock if clock is not None else SystemClock()
        self.over_admission_mode = over_admission_mode
        self._lock = threading.Lock()
        self._guard = MonotonicGuard(self.clock.now())
        self._base_ts: float = self._guard.last_ts  # type: ignore[assignment]
        self._base_tokens: float = self.capacity
        self._nodes: dict[str, _NodeState] = {nid: _NodeState(node_id=nid) for nid in self.node_ids}
        self._groups: list[set[str]] = [set(self.node_ids)]

    def _now_locked(self) -> float:
        raw = self.clock.now()
        _, back = self._guard.sample(raw)
        if back > 0.0:
            self._base_ts -= back
            for st in self._nodes.values():
                st.slice_last_ts -= back
                if st.events:
                    st.events = {k: (ts - back, c) for k, (ts, c) in st.events.items()}
        assert self._guard.last_ts is not None
        return self._guard.last_ts

    def _same_group_locked(self, a: str, b: str) -> bool:
        return any(a in g and b in g for g in self._groups)

    def _is_partitioned_locked(self) -> bool:
        return len(self._groups) > 1

    def _node_tokens_locked(self, st: _NodeState, now: float) -> float:
        return _replay_tokens(
            st.events,
            self._base_ts,
            self._base_tokens,
            self.rate,
            self.capacity,
            now,
        )

    def partition(self, groups: Sequence[Sequence[str]]) -> None:
        with self._lock:
            now = self._now_locked()
            seen: set[str] = set()
            parsed: list[set[str]] = []
            for g in groups:
                gs = set(g)
                if not gs:
                    continue
                if seen & gs:
                    raise ValueError("partition groups must be disjoint")
                unknown = gs - set(self.node_ids)
                if unknown:
                    raise ValueError(f"unknown node ids in partition: {sorted(unknown)}")
                seen |= gs
                parsed.append(gs)
            if seen != set(self.node_ids):
                raise ValueError("partition groups must cover all node_ids")
            self._groups = parsed
            if len(parsed) > 1:
                n = len(self.node_ids)
                for st in self._nodes.values():
                    g_tok = self._node_tokens_locked(st, now)
                    st.partitioned = True
                    st.slice_rate = self.rate / n
                    st.slice_cap = self.capacity / n
                    st.slice_tokens = min(st.slice_cap, max(0.0, g_tok) / n)
                    st.slice_last_ts = now
            else:
                for st in self._nodes.values():
                    st.partitioned = False

    def heal(self) -> None:
        with self._lock:
            self._groups = [set(self.node_ids)]
            for st in self._nodes.values():
                st.partitioned = False

    def _refill_slice_locked(self, st: _NodeState, now: float) -> None:
        elapsed = max(0.0, now - st.slice_last_ts)
        st.slice_last_ts = now
        if elapsed > 0.0 and st.slice_rate > 0.0:
            st.slice_tokens = min(st.slice_cap, st.slice_tokens + elapsed * st.slice_rate)

    def allow(self, node_id: str, cost: float = 1.0) -> Decision:
        if isinstance(cost, bool) or not math.isfinite(cost) or cost < 0:
            raise ValueError("cost must be finite and >= 0")
        cost_f = float(cost)
        with self._lock:
            if node_id not in self._nodes:
                raise KeyError(f"unknown node_id: {node_id!r}")
            now = self._now_locked()
            st = self._nodes[node_id]

            if cost_f == 0.0:
                rem = self._node_tokens_locked(st, now)
                return Decision(True, max(0.0, rem), 0.0, self.capacity, "allowed")

            if st.partitioned and self.over_admission_mode == "bounded":
                self._refill_slice_locked(st, now)
                if cost_f > st.slice_cap + _EPS:
                    return Decision(False, st.slice_tokens, math.inf, st.slice_cap, "partition_slice_exceeded")
                if st.slice_tokens + _EPS < cost_f:
                    deficit = max(0.0, cost_f - st.slice_tokens)
                    retry = deficit / st.slice_rate if st.slice_rate > 0 else math.inf
                    return Decision(False, st.slice_tokens, retry, st.slice_cap, "partition_bounded")
                st.slice_tokens = max(0.0, st.slice_tokens - cost_f)
                st.seq += 1
                st.events[(node_id, st.seq)] = (now, cost_f)
                st.local_admitted += cost_f
                return Decision(True, st.slice_tokens, 0.0, st.slice_cap, "allowed_bounded")

            tokens = self._node_tokens_locked(st, now)
            if cost_f > self.capacity + _EPS:
                return Decision(False, max(0.0, tokens), math.inf, self.capacity, "cost_exceeds_capacity")
            if tokens + _EPS >= cost_f:
                st.seq += 1
                st.events[(node_id, st.seq)] = (now, cost_f)
                st.local_admitted += cost_f
                rem = max(0.0, tokens - cost_f)
                return Decision(True, rem, 0.0, self.capacity, "allowed")
            deficit = max(0.0, cost_f - tokens)
            retry = deficit / self.rate if self.rate > 0 else math.inf
            reason = "overdraft_debt" if tokens < 0.0 else "rate_limited"
            return Decision(False, max(0.0, tokens), retry, self.capacity, reason)

    def sync_pair(self, a: str, b: str) -> bool:
        with self._lock:
            if a not in self._nodes or b not in self._nodes:
                raise KeyError("unknown node_id")
            if not self._same_group_locked(a, b):
                return False
            sa, sb = self._nodes[a], self._nodes[b]
            merged = dict(sa.events)
            merged.update(sb.events)
            sa.events = dict(merged)
            sb.events = dict(merged)
            return True

    def gossip_round(self) -> int:
        with self._lock:
            count = 0
            n = len(self.node_ids)
            for i in range(n):
                for j in range(i + 1, n):
                    a, b = self.node_ids[i], self.node_ids[j]
                    if self._same_group_locked(a, b):
                        sa, sb = self._nodes[a], self._nodes[b]
                        merged = dict(sa.events)
                        merged.update(sb.events)
                        sa.events = dict(merged)
                        sb.events = dict(merged)
                        count += 1
            return count

    def sync_all(self) -> None:
        with self._lock:
            now = self._now_locked()
            for g in self._groups:
                merged: dict[tuple[str, int], tuple[float, float]] = {}
                for nid in g:
                    merged.update(self._nodes[nid].events)
                for nid in g:
                    self._nodes[nid].events = dict(merged)
            # Safe compaction when fully connected and all events drained to full capacity.
            if len(self._groups) == 1:
                sample = next(iter(self._nodes.values()))
                tok = self._node_tokens_locked(sample, now)
                if len(sample.events) > 2048 and tok >= self.capacity - _EPS:
                    self._base_ts = now
                    self._base_tokens = self.capacity
                    for st in self._nodes.values():
                        st.events.clear()

    def current_tokens(self, node_id: str) -> float:
        with self._lock:
            now = self._now_locked()
            return self._node_tokens_locked(self._nodes[node_id], now)

    def admitted_by_node(self, node_id: str) -> float:
        with self._lock:
            return self._nodes[node_id].local_admitted

    def total_admitted(self) -> float:
        with self._lock:
            return sum(st.local_admitted for st in self._nodes.values())

    def converged(self) -> bool:
        with self._lock:
            now = self._now_locked()
            first = self._nodes[self.node_ids[0]]
            ref_events = first.events
            ref_tok = self._node_tokens_locked(first, now)
            for nid in self.node_ids[1:]:
                st = self._nodes[nid]
                if st.events != ref_events:
                    return False
                if abs(self._node_tokens_locked(st, now) - ref_tok) > 1e-9:
                    return False
            return True
EOF
