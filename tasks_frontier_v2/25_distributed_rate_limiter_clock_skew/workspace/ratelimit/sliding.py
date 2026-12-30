"""Sliding-window rate limiters."""
from __future__ import annotations

import math
from collections import deque

from .bucket import Decision
from .clock import Clock, SystemClock


class SlidingWindowLog:
    def __init__(
        self,
        limit: int,
        window_seconds: float,
        clock: Clock | None = None,
    ) -> None:
        if limit <= 0:
            raise ValueError("limit must be > 0")
        if window_seconds <= 0:
            raise ValueError("window_seconds must be > 0")
        self.limit = int(limit)
        self.window_seconds = float(window_seconds)
        self.clock: Clock = clock if clock is not None else SystemClock()
        self._events: deque[float] = deque()

    def _prune(self, now: float) -> None:
        cutoff = now - self.window_seconds
        while self._events and self._events[0] <= cutoff:
            self._events.popleft()

    def current_usage(self) -> int:
        now = self.clock.wall_now()
        self._prune(now)
        return len(self._events)

    def allow(self, cost: int = 1) -> Decision:
        now = self.clock.wall_now()
        self._prune(now)
        if len(self._events) + cost <= self.limit:
            for _ in range(cost):
                self._events.append(now)
            return Decision(True, float(self.limit - len(self._events)), 0.0, float(self.limit), "allowed")
        retry = (self._events[0] + self.window_seconds - now) if self._events else math.inf
        return Decision(False, float(self.limit - len(self._events)), max(0.0, retry), float(self.limit), "rate_limited")


class SlidingWindowCounter:
    def __init__(
        self,
        limit: int,
        window_seconds: float,
        num_buckets: int = 60,
        clock: Clock | None = None,
    ) -> None:
        if limit <= 0:
            raise ValueError("limit must be > 0")
        if window_seconds <= 0:
            raise ValueError("window_seconds must be > 0")
        if num_buckets <= 0:
            raise ValueError("num_buckets must be > 0")
        self.limit = int(limit)
        self.window_seconds = float(window_seconds)
        self.num_buckets = int(num_buckets)
        self.clock: Clock = clock if clock is not None else SystemClock()
        self._bucket_width = self.window_seconds / self.num_buckets
        self._buckets: dict[int, int] = {}

    def _usage(self, now: float) -> float:
        cur = int(now // self._bucket_width)
        min_idx = cur - self.num_buckets
        for k in [k for k in self._buckets if k < min_idx]:
            del self._buckets[k]
        return float(sum(self._buckets.values()))

    def current_usage(self) -> float:
        return self._usage(self.clock.wall_now())

    def allow(self, cost: int = 1) -> Decision:
        now = self.clock.wall_now()
        usage = self._usage(now)
        if usage + cost <= self.limit:
            idx = int(now // self._bucket_width)
            self._buckets[idx] = self._buckets.get(idx, 0) + cost
            return Decision(True, self.limit - (usage + cost), 0.0, float(self.limit), "allowed")
        return Decision(False, max(0.0, self.limit - usage), self._bucket_width, float(self.limit), "rate_limited")
