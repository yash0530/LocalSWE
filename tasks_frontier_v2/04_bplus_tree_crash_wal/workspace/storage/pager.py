"""512-byte page disk manager and buffer pool (starter implementation)."""
from __future__ import annotations

import os
import struct
from collections import OrderedDict
from pathlib import Path
from typing import Callable, Optional, Set

from .errors import CorruptionError, CrashInjectedError

PAGE_SIZE = 512

PAGE_META = 0
PAGE_INTERNAL = 1
PAGE_LEAF = 2
PAGE_FREE = 3

COMMON_HDR_FMT = "<BBHQ"  # page_type, flags, num_keys, page_lsn
COMMON_HDR_SIZE = struct.calcsize(COMMON_HDR_FMT)  # 12

META_MAGIC = b"BPTW"
META_VERSION = 1
META_BODY_FMT = "<4sIIII"  # magic, version, root_page_id, page_count, free_list_head
META_BODY_SIZE = struct.calcsize(META_BODY_FMT)  # 20


def get_page_type(page: bytes | bytearray) -> int:
    return page[0]


def get_page_lsn(page: bytes | bytearray) -> int:
    return struct.unpack_from("<Q", page, 4)[0]


def set_page_lsn(page: bytearray, lsn: int) -> None:
    struct.pack_into("<Q", page, 4, lsn)


def pack_meta_page(root_page_id: int, page_count: int, free_list_head: int, page_lsn: int = 0) -> bytes:
    buf = bytearray(PAGE_SIZE)
    struct.pack_into(COMMON_HDR_FMT, buf, 0, PAGE_META, 0, 0, page_lsn)
    struct.pack_into(META_BODY_FMT, buf, COMMON_HDR_SIZE, META_MAGIC, META_VERSION, root_page_id, page_count, free_list_head)
    return bytes(buf)


def unpack_meta_page(page: bytes | bytearray) -> tuple[int, int, int, int]:
    if len(page) != PAGE_SIZE:
        raise CorruptionError(f"Expected {PAGE_SIZE}-byte meta page, got {len(page)}")
    ptype, _flags, _nkeys, page_lsn = struct.unpack_from(COMMON_HDR_FMT, page, 0)
    magic, version, root_pid, page_count, free_head = struct.unpack_from(META_BODY_FMT, page, COMMON_HDR_SIZE)
    if ptype != PAGE_META or magic != META_MAGIC or version != META_VERSION:
        raise CorruptionError("Invalid database meta page header")
    return root_pid, page_count, free_head, page_lsn


class FaultInjector:
    """Deterministic fault/crash injector for WAL and pager I/O."""

    def __init__(
        self,
        fail_at: Optional[int] = None,
        *,
        tear_bytes: int = 0,
        target_ops: Optional[Set[str]] = None,
    ) -> None:
        self.fail_at = fail_at
        self.tear_bytes = tear_bytes
        self.target_ops = set(target_ops) if target_ops is not None else None
        self.op_count = 0
        self.triggered = False

    def should_fire(self, op_name: str) -> bool:
        if self.target_ops is not None and op_name not in self.target_ops:
            return False
        self.op_count += 1
        if self.fail_at is not None and not self.triggered and self.op_count >= self.fail_at:
            self.triggered = True
            return True
        return False

    def on_op(self, op_name: str) -> None:
        if self.should_fire(op_name):
            raise CrashInjectedError(f"Injected crash at op={op_name} count={self.op_count}")


class Pager:
    """512-byte page file manager with an LRU buffer pool."""

    def __init__(
        self,
        path: Path,
        *,
        buffer_capacity: int = 64,
        wal_flush_cb: Optional[Callable[[int], None]] = None,
        fault_injector: Optional[FaultInjector] = None,
    ) -> None:
        self.path = Path(path)
        self.buffer_capacity = max(4, buffer_capacity)
        self.wal_flush_cb = wal_flush_cb
        self.fault_injector = fault_injector
        self._cache: OrderedDict[int, bytearray] = OrderedDict()
        self._dirty: Set[int] = set()
        self._closed = False

        if not self.path.exists() or self.path.stat().st_size == 0:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self._fd = os.open(str(self.path), os.O_RDWR | os.O_CREAT, 0o644)
            meta = pack_meta_page(root_page_id=0, page_count=1, free_list_head=0, page_lsn=0)
            self._raw_write_page(0, meta, hook=None)
        else:
            self._fd = os.open(str(self.path), os.O_RDWR)

    def _ensure_open(self) -> None:
        if self._closed:
            raise OSError("Pager is closed")

    def disk_page_count(self) -> int:
        self._ensure_open()
        st = os.fstat(self._fd)
        return st.st_size // PAGE_SIZE

    def _raw_read_page(self, page_id: int) -> bytes:
        self._ensure_open()
        os.lseek(self._fd, page_id * PAGE_SIZE, os.SEEK_SET)
        data = os.read(self._fd, PAGE_SIZE)
        if len(data) < PAGE_SIZE:
            return data + b"\x00" * (PAGE_SIZE - len(data))
        return data

    def _raw_write_page(self, page_id: int, data: bytes, hook: Optional[str] = "page_write") -> None:
        self._ensure_open()
        if len(data) != PAGE_SIZE:
            raise ValueError(f"Page data must be exactly {PAGE_SIZE} bytes")
        if hook and self.fault_injector is not None:
            self.fault_injector.on_op(hook)
        os.lseek(self._fd, page_id * PAGE_SIZE, os.SEEK_SET)
        view = memoryview(data)
        written = 0
        while written < PAGE_SIZE:
            n = os.write(self._fd, view[written:])
            if n <= 0:
                raise OSError("Short write on pager")
            written += n
        os.fsync(self._fd)

    def read_page_direct(self, page_id: int) -> bytearray:
        return bytearray(self._raw_read_page(page_id))

    def write_page_direct(self, page_id: int, data: bytes | bytearray, hook: str = "recovery_page_write") -> None:
        self._raw_write_page(page_id, bytes(data), hook=hook)

    def truncate_pages(self, page_count: int) -> None:
        self._ensure_open()
        target = max(1, page_count) * PAGE_SIZE
        os.ftruncate(self._fd, target)
        os.fsync(self._fd)

    def read_page(self, page_id: int) -> bytearray:
        self._ensure_open()
        if page_id in self._cache:
            self._cache.move_to_end(page_id)
            return bytearray(self._cache[page_id])
        if len(self._cache) >= self.buffer_capacity:
            self._evict_one()
        raw = bytearray(self._raw_read_page(page_id))
        self._cache[page_id] = raw
        return bytearray(raw)

    def write_page(self, page_id: int, data: bytes | bytearray) -> None:
        self._ensure_open()
        if len(data) != PAGE_SIZE:
            raise ValueError(f"Page data must be exactly {PAGE_SIZE} bytes")
        if page_id not in self._cache and len(self._cache) >= self.buffer_capacity:
            self._evict_one()
        self._cache[page_id] = bytearray(data)
        self._cache.move_to_end(page_id)
        self._dirty.add(page_id)

    def _evict_one(self) -> None:
        pid, page = self._cache.popitem(last=False)
        if pid in self._dirty:
            self._dirty.remove(pid)
            self._raw_write_page(pid, bytes(page), hook="page_write")

    def flush_page(self, page_id: int) -> None:
        self._ensure_open()
        if page_id in self._dirty:
            page = self._cache[page_id]
            self._raw_write_page(page_id, bytes(page), hook="page_write")
            self._dirty.remove(page_id)

    def flush_all(self) -> None:
        self._ensure_open()
        for pid in sorted(list(self._dirty)):
            self.flush_page(pid)

    def clear_cache(self) -> None:
        self._cache.clear()
        self._dirty.clear()

    def close(self, *, flush: bool = True) -> None:
        if self._closed:
            return
        try:
            if flush:
                self.flush_all()
        finally:
            self._dirty.clear()
            self._cache.clear()
            os.close(self._fd)
            self._closed = True
