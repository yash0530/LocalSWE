"""Retry policies, exponential backoff, and idempotency store."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
import random
from typing import Any


@dataclass(frozen=True)
class RetryPolicy:
    """Configuration controlling retries and exponential backoff."""

    max_attempts: int = 1
    base_delay: float = 0.0
    max_delay: float = 1.0
    jitter: float = 0.0
    retry_on: tuple[type[BaseException], ...] = (Exception,)

    def __post_init__(self) -> None:
        if self.max_attempts < 1:
            raise ValueError("max_attempts must be >= 1")
        if self.base_delay < 0.0:
            raise ValueError("base_delay must be >= 0.0")
        if self.max_delay < 0.0:
            raise ValueError("max_delay must be >= 0.0")
        if not (0.0 <= self.jitter <= 1.0):
            raise ValueError("jitter must be in [0.0, 1.0]")

    def is_retryable(self, exc: BaseException) -> bool:
        return isinstance(exc, Exception)

    def compute_delay(self, attempt: int, rng: random.Random | None = None) -> float:
        """Compute backoff delay in seconds after a failed 1-based attempt."""
        delay = self.base_delay * (2 ** (attempt - 1))
        if self.jitter > 0.0:
            r = rng or random
            delay *= r.uniform(1.0 - self.jitter, 1.0 + self.jitter)
        return max(0.0, delay)


class IdempotencyStore:
    """Stores results keyed by idempotency_key."""

    def __init__(self) -> None:
        self._results: dict[str, Any] = {}
        self._inflight: dict[str, asyncio.Future[Any]] = {}

    def has_result(self, key: str) -> bool:
        return key in self._results

    async def run_once(
        self,
        key: str,
        coro_factory: Callable[[], Awaitable[Any]],
    ) -> tuple[Any, bool]:
        """Run coro_factory for key, returning (result, was_deduplicated)."""
        if key in self._results:
            return self._results[key], True
        result = await coro_factory()
        self._results[key] = result
        return result, False
