"""Bounded async work-stealing worker pool."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
import heapq
from typing import Any

from .errors import SchedulerClosedError, TaskCancelledError
from .metrics import ExecutionMetrics

WorkFactory = Callable[[int], Awaitable[Any]]


@dataclass(eq=False)
class _WorkItem:
    priority: int
    seq: int
    factory: WorkFactory
    future: asyncio.Future[Any]


class WorkStealingPool:
    """Bounded worker pool with per-worker priority queues and work stealing."""

    def __init__(
        self,
        num_workers: int,
        metrics: ExecutionMetrics | None = None,
    ) -> None:
        if num_workers < 1:
            raise ValueError("num_workers must be >= 1")
        self.num_workers = num_workers
        self.metrics = metrics
        self._queues: list[list[tuple[int, int, _WorkItem]]] = [
            [] for _ in range(num_workers)
        ]
        self._workers: list[asyncio.Task[None]] = []
        self._lock = asyncio.Lock()
        self._cond = asyncio.Condition(self._lock)
        self._started = False
        self._closed = False
        self._draining = False
        self._seq = 0
        self._rr = 0
        self._active_items: set[_WorkItem] = set()
        self._on_worker_idle_hook: Callable[[], Awaitable[None]] | None = None

    def start(self) -> None:
        if self._started:
            return
        self._started = True
        for wid in range(self.num_workers):
            task = asyncio.create_task(self._worker_loop(wid), name=f"dagexec-worker-{wid}")
            self._workers.append(task)

    @property
    def closed(self) -> bool:
        return self._closed

    @property
    def active_worker_tasks(self) -> list[asyncio.Task[None]]:
        return [t for t in self._workers if not t.done()]

    async def submit(
        self,
        priority: int,
        factory: WorkFactory,
        *,
        preferred_worker: int | None = None,
    ) -> asyncio.Future[Any]:
        async with self._cond:
            if self._closed:
                raise SchedulerClosedError("WorkStealingPool is closed")
            if not self._started:
                self.start()
            loop = asyncio.get_running_loop()
            fut: asyncio.Future[Any] = loop.create_future()
            self._seq += 1
            item = _WorkItem(priority=priority, seq=self._seq, factory=factory, future=fut)
            if preferred_worker is None:
                wid = self._rr % self.num_workers
                self._rr += 1
            else:
                wid = preferred_worker % self.num_workers
            heapq.heappush(self._queues[wid], (priority, item.seq, item))
            self._cond.notify()
            return fut

    def _pop_local(self, wid: int) -> _WorkItem | None:
        q = self._queues[wid]
        if not q:
            return None
        return heapq.heappop(q)[2]

    def _steal(self, thief_id: int) -> _WorkItem | None:
        best_vid = -1
        best_len = 0
        for offset in range(1, self.num_workers):
            vid = (thief_id + offset) % self.num_workers
            qlen = len(self._queues[vid])
            if qlen > best_len:
                best_len = qlen
                best_vid = vid
        if best_vid == -1:
            return None
        item = self._queues[best_vid].pop()[2]
        if self.metrics is not None:
            self.metrics.record_steal()
        return item

    def _has_work(self) -> bool:
        return any(self._queues)

    async def _worker_loop(self, wid: int) -> None:
        while True:
            async with self._cond:
                while not self._has_work():
                    if self._closed:
                        return
                    await self._cond.wait()
                item = self._pop_local(wid)
                if item is None:
                    item = self._steal(wid)
                if item is None:
                    continue
                if item.future.cancelled():
                    continue
                self._active_items.add(item)

            try:
                result = await item.factory(wid)
            except BaseException as exc:
                if not item.future.done():
                    item.future.set_exception(exc)
            else:
                if not item.future.done():
                    item.future.set_result(result)
            finally:
                async with self._cond:
                    self._active_items.discard(item)

    async def cancel_all(self) -> None:
        async with self._cond:
            for q in self._queues:
                while q:
                    _, _, item = heapq.heappop(q)
                    if not item.future.done():
                        item.future.set_exception(TaskCancelledError("Pool cancelled"))
            for item in list(self._active_items):
                if not item.future.done():
                    item.future.cancel()
            self._cond.notify_all()

    async def shutdown(self, cancel: bool = True) -> None:
        async with self._cond:
            self._closed = True
            if cancel:
                for q in self._queues:
                    while q:
                        _, _, item = heapq.heappop(q)
                        if not item.future.done():
                            item.future.set_exception(TaskCancelledError("Pool shutdown"))
                self._cond.notify_all()
            else:
                self._draining = True
                self._cond.notify_all()

        if cancel:
            for w in self._workers:
                w.cancel()
        else:
            if self._workers:
                await asyncio.gather(*self._workers, return_exceptions=True)
