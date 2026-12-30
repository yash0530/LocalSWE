from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import Any

from .objects import GCObject


class TriColorGC:
    """Starter stub GC: tracks allocations but never collects."""

    def __init__(self, threshold: int = 64, growth_factor: float = 2.0, auto_collect: bool = True) -> None:
        self.threshold = threshold
        self.growth_factor = growth_factor
        self.auto_collect = auto_collect
        self.paused = False
        self.total_allocated = 0
        self.total_collected = 0
        self.collections = 0
        self._objects: list[GCObject] = []

    @property
    def live_count(self) -> int:
        return len(self._objects)

    def allocate(self, obj: GCObject) -> GCObject:
        obj.alive = True
        self._objects.append(obj)
        self.total_allocated += 1
        return obj

    def start_cycle(self, roots: Iterable[Any]) -> None:
        pass

    def step(self, budget: int) -> bool:
        return True

    def write_barrier(self, owner: GCObject, value: Any) -> None:
        pass

    def verify_invariants(self) -> None:
        pass

    def collect(self, roots_fn: Callable[[], Iterable[Any]]) -> int:
        return 0
