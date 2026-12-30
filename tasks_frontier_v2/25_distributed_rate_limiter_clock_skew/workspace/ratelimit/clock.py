"""Clock abstractions and monotonic guard."""
from __future__ import annotations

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
        with self._lock:
            self._monotonic += dt
            self._wall += dt

    def advance_monotonic(self, dt: float) -> None:
        with self._lock:
            self._monotonic += dt

    def jump_wall(self, dt: float) -> None:
        with self._lock:
            self._wall += dt

    def set_monotonic(self, t: float) -> None:
        with self._lock:
            self._monotonic = float(t)

    def set_wall(self, t: float) -> None:
        with self._lock:
            self._wall = float(t)


class MonotonicGuard:
    def __init__(self) -> None:
        self._last_ts: float | None = None

    def sample(self, raw_ts: float) -> tuple[float, float]:
        if self._last_ts is None:
            self._last_ts = raw_ts
            return (0.0, 0.0)
        elapsed = raw_ts - self._last_ts
        self._last_ts = raw_ts
        return (elapsed, 0.0)
