"""Thread-safe connection pool."""
from __future__ import annotations

import threading
import time
from collections import deque

from .errors import PoolExhaustedError


class ConnectionPool:
    def __init__(
        self,
        max_connections: int,
        *,
        max_queue_size: int = 1024,
        max_per_tenant: int | None = None,
    ) -> None:
        if max_connections <= 0:
            raise ValueError("max_connections must be > 0")
        if max_queue_size < 0:
            raise ValueError("max_queue_size must be >= 0")
        if max_per_tenant is not None and max_per_tenant <= 0:
            raise ValueError("max_per_tenant must be > 0")
        self.max_connections = max_connections
        self.max_queue_size = max_queue_size
        self.max_per_tenant = max_per_tenant
        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)
        self._idle: deque[str] = deque(f"conn-{i}" for i in range(max_connections))
        self._in_use: dict[str, str] = {}
        self._waiters: list[tuple[str, str]] = []
        self._seq = 0
        self._granted: dict[str, int] = {}

    @property
    def active_count(self) -> int:
        with self._lock:
            return len(self._in_use)

    @property
    def idle_count(self) -> int:
        with self._lock:
            return len(self._idle)

    @property
    def queued_count(self) -> int:
        with self._lock:
            return len(self._waiters)

    def _next_request_id(self) -> str:
        self._seq += 1
        return f"req-{self._seq}"

    def request(self, tenant_id: str, request_id: str | None = None) -> str | None:
        with self._cond:
            rid = request_id if request_id is not None else self._next_request_id()
            if self._idle:
                conn_id = self._idle.popleft()
                self._in_use[conn_id] = tenant_id
                self._granted[tenant_id] = self._granted.get(tenant_id, 0) + 1
                return conn_id
            if len(self._waiters) >= self.max_queue_size:
                raise PoolExhaustedError("connection pool queue full")
            self._waiters.append((tenant_id, rid))
            return None

    def release(self, conn_id: str) -> tuple[str, str] | None:
        with self._cond:
            if conn_id not in self._in_use:
                raise ValueError(f"connection {conn_id} is not in use")
            del self._in_use[conn_id]
            if self._waiters:
                tenant_id, rid = self._waiters.pop()
                self._in_use[conn_id] = tenant_id
                self._granted[tenant_id] = self._granted.get(tenant_id, 0) + 1
                self._cond.notify_all()
                return (tenant_id, rid)
            self._idle.append(conn_id)
            self._cond.notify_all()
            return None

    def acquire(self, tenant_id: str, timeout: float = 1.0) -> str:
        deadline = time.monotonic() + timeout
        with self._cond:
            while True:
                if self._idle:
                    conn_id = self._idle.popleft()
                    self._in_use[conn_id] = tenant_id
                    self._granted[tenant_id] = self._granted.get(tenant_id, 0) + 1
                    return conn_id
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise PoolExhaustedError("acquire timed out")
                self._cond.wait(timeout=remaining)

    def stats(self) -> dict:
        with self._lock:
            return {
                "active": len(self._in_use),
                "idle": len(self._idle),
                "queued": len(self._waiters),
                "granted_by_tenant": dict(self._granted),
            }
