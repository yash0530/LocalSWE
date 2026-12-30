"""Token bucket rate limiter."""
from __future__ import annotations

import math
from dataclasses import dataclass

from .clock import Clock, SystemClock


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
        if rate < 0:
            raise ValueError("rate must be >= 0")
        if capacity <= 0:
            raise ValueError("capacity must be > 0")
        self.rate = float(rate)
        self.capacity = float(capacity)
        self.clock: Clock = clock if clock is not None else SystemClock()
        self._tokens = float(capacity if initial_tokens is None else initial_tokens)
        self._last_ts = self.clock.wall_now()

    def _refill(self) -> None:
        now = self.clock.wall_now()
        elapsed = now - self._last_ts
        self._last_ts = now
        self._tokens = min(self.capacity, self._tokens + elapsed * self.rate)

    def available(self) -> float:
        self._refill()
        return self._tokens

    def allow(self, cost: float = 1.0) -> Decision:
        self._refill()
        if self._tokens >= cost:
            self._tokens -= cost
            return Decision(True, self._tokens, 0.0, self.capacity, "allowed")
        retry = (cost - self._tokens) / self.rate if self.rate > 0 else math.inf
        return Decision(False, self._tokens, retry, self.capacity, "rate_limited")

    def try_acquire(self, cost: float = 1.0) -> bool:
        return self.allow(cost).allowed

    def refund(self, amount: float) -> float:
        self._tokens = min(self.capacity, self._tokens + amount)
        return self._tokens

    def set_rate(self, new_rate: float) -> None:
        self.rate = float(new_rate)

    def set_capacity(self, new_capacity: float) -> None:
        self.capacity = float(new_capacity)
        if self._tokens > self.capacity:
            self._tokens = self.capacity
