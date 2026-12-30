#!/usr/bin/env bash
set -euo pipefail

cat > storage/pager.py <<'EOF'
"""512-byte page disk manager and buffer pool with strict WAL enforcement."""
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
    struct.pack_into(
        META_BODY_FMT,
        buf,
        COMMON_HDR_SIZE,
        META_MAGIC,
        META_VERSION,
        root_page_id,
        page_count,
        free_list_head,
    )
    return bytes(buf)


def unpack_meta_page(page: bytes | bytearray) -> tuple[int, int, int, int]:
    if len(page) != PAGE_SIZE:
        raise CorruptionError(f"Expected {PAGE_SIZE}-byte meta page, got {len(page)}")
    ptype, _flags, _nkeys, page_lsn = struct.unpack_from(COMMON_HDR_FMT, page, 0)
    magic, version, root_pid, page_count, free_head = struct.unpack_from(
        META_BODY_FMT, page, COMMON_HDR_SIZE
    )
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
    """512-byte page file manager with an LRU buffer pool and WAL-before-flush."""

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
        chunks = []
        rem = PAGE_SIZE
        while rem > 0:
            c = os.read(self._fd, rem)
            if not c:
                break
            chunks.append(c)
            rem -= len(c)
        data = b"".join(chunks)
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

    def _enforce_wal(self, page: bytes | bytearray) -> None:
        if self.wal_flush_cb is not None:
            plsn = get_page_lsn(page)
            if plsn > 0:
                self.wal_flush_cb(plsn)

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
            self._enforce_wal(page)
            self._dirty.remove(pid)
            self._raw_write_page(pid, bytes(page), hook="page_write")

    def flush_page(self, page_id: int) -> None:
        self._ensure_open()
        if page_id in self._dirty:
            page = self._cache[page_id]
            self._enforce_wal(page)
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
EOF

cat > storage/wal.py <<'EOF'
"""Binary CRC32-protected ARIES Write-Ahead Log."""
from __future__ import annotations

import os
import struct
import zlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional

from .errors import CrashInjectedError
from .pager import FaultInjector

REC_BEGIN = 1
REC_PAGE_IMAGE = 2
REC_COMMIT = 3
REC_ABORT = 4
REC_CLR = 5
REC_END = 6
REC_CHECKPOINT = 7

VALID_REC_TYPES = frozenset({
    REC_BEGIN,
    REC_PAGE_IMAGE,
    REC_COMMIT,
    REC_ABORT,
    REC_CLR,
    REC_END,
    REC_CHECKPOINT,
})

HDR_FMT = "<IQQQB"  # total_len, lsn, prev_lsn, txn_id, rec_type
HDR_SIZE = struct.calcsize(HDR_FMT)  # 29
CRC_SIZE = 4
MIN_REC_SIZE = HDR_SIZE + CRC_SIZE  # 33
MAX_REC_SIZE = 4096

IMG_HDR_FMT = "<IHH"  # page_id, offset, data_len
IMG_HDR_SIZE = struct.calcsize(IMG_HDR_FMT)

CLR_HDR_FMT = "<IHHQ"  # page_id, offset, data_len, undo_next_lsn
CLR_HDR_SIZE = struct.calcsize(CLR_HDR_FMT)


@dataclass(frozen=True)
class WalRecord:
    lsn: int
    prev_lsn: int
    txn_id: int
    rec_type: int
    page_id: int = 0
    offset: int = 0
    before_bytes: bytes = b""
    after_bytes: bytes = b""
    undo_next_lsn: int = 0


@dataclass
class WalScanResult:
    records: List[WalRecord] = field(default_factory=list)
    valid_end_offset: int = 0
    truncated_bytes: int = 0
    max_lsn: int = 0
    max_txn_id: int = 0


def _encode_record(rec: WalRecord) -> bytes:
    if rec.rec_type == REC_PAGE_IMAGE:
        if len(rec.before_bytes) != len(rec.after_bytes):
            raise ValueError("PAGE_IMAGE before and after lengths must match")
        payload = struct.pack(IMG_HDR_FMT, rec.page_id, rec.offset, len(rec.before_bytes))
        payload += rec.before_bytes + rec.after_bytes
    elif rec.rec_type == REC_CLR:
        payload = struct.pack(CLR_HDR_FMT, rec.page_id, rec.offset, len(rec.after_bytes), rec.undo_next_lsn)
        payload += rec.after_bytes
    else:
        payload = b""
    total_len = HDR_SIZE + len(payload) + CRC_SIZE
    header = struct.pack(HDR_FMT, total_len, rec.lsn, rec.prev_lsn, rec.txn_id, rec.rec_type)
    body = header + payload
    crc = zlib.crc32(body) & 0xFFFFFFFF
    return body + struct.pack("<I", crc)


def _decode_record(raw: bytes) -> Optional[WalRecord]:
    if len(raw) < MIN_REC_SIZE:
        return None
    total_len, lsn, prev_lsn, txn_id, rec_type = struct.unpack_from(HDR_FMT, raw, 0)
    if total_len != len(raw) or rec_type not in VALID_REC_TYPES or lsn == 0:
        return None
    body = raw[:-CRC_SIZE]
    (stored_crc,) = struct.unpack_from("<I", raw, len(raw) - CRC_SIZE)
    actual_crc = zlib.crc32(body) & 0xFFFFFFFF
    if stored_crc != actual_crc:
        return None
    payload = raw[HDR_SIZE:-CRC_SIZE]
    if rec_type == REC_PAGE_IMAGE:
        if len(payload) < IMG_HDR_SIZE:
            return None
        page_id, offset, data_len = struct.unpack_from(IMG_HDR_FMT, payload, 0)
        if offset + data_len > 512 or len(payload) != IMG_HDR_SIZE + 2 * data_len:
            return None
        start = IMG_HDR_SIZE
        before = payload[start : start + data_len]
        after = payload[start + data_len :]
        return WalRecord(lsn, prev_lsn, txn_id, rec_type, page_id, offset, before, after, 0)
    if rec_type == REC_CLR:
        if len(payload) < CLR_HDR_SIZE:
            return None
        page_id, offset, data_len, undo_next = struct.unpack_from(CLR_HDR_FMT, payload, 0)
        if offset + data_len > 512 or len(payload) != CLR_HDR_SIZE + data_len:
            return None
        redo = payload[CLR_HDR_SIZE:]
        return WalRecord(lsn, prev_lsn, txn_id, rec_type, page_id, offset, b"", redo, undo_next)
    if payload:
        return None
    return WalRecord(lsn, prev_lsn, txn_id, rec_type)


class WalManager:
    """Append-only CRC32-protected WAL file manager."""

    def __init__(self, path: Path, *, fault_injector: Optional[FaultInjector] = None) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.fault_injector = fault_injector
        self._fd = os.open(str(self.path), os.O_RDWR | os.O_CREAT, 0o644)
        self._next_lsn = 1
        self._flushed_lsn = 0
        self._end_offset = os.fstat(self._fd).st_size
        self._closed = False

    def _ensure_open(self) -> None:
        if self._closed:
            raise OSError("WAL is closed")

    def sync_counters(self, max_lsn: int) -> None:
        self._next_lsn = max(self._next_lsn, max_lsn + 1)
        self._flushed_lsn = max(self._flushed_lsn, max_lsn)

    def _write_all(self, data: bytes) -> None:
        os.lseek(self._fd, self._end_offset, os.SEEK_SET)
        view = memoryview(data)
        written = 0
        while written < len(data):
            n = os.write(self._fd, view[written:])
            if n <= 0:
                raise OSError("Short write on WAL")
            written += n

    def append(
        self,
        rec_type: int,
        txn_id: int,
        prev_lsn: int,
        *,
        page_id: int = 0,
        offset: int = 0,
        before_bytes: bytes = b"",
        after_bytes: bytes = b"",
        undo_next_lsn: int = 0,
        hook: str = "wal_append",
    ) -> WalRecord:
        self._ensure_open()
        lsn = self._next_lsn
        rec = WalRecord(
            lsn=lsn,
            prev_lsn=prev_lsn,
            txn_id=txn_id,
            rec_type=rec_type,
            page_id=page_id,
            offset=offset,
            before_bytes=before_bytes,
            after_bytes=after_bytes,
            undo_next_lsn=undo_next_lsn,
        )
        raw = _encode_record(rec)
        if self.fault_injector is not None and self.fault_injector.should_fire(hook):
            tear = self.fault_injector.tear_bytes
            if tear > 0:
                cut = min(tear, len(raw) - 1) if len(raw) > 1 else 0
                if cut > 0:
                    self._write_all(raw[:cut])
                    os.fsync(self._fd)
                    self._end_offset += cut
            raise CrashInjectedError(f"Injected crash at op={hook} lsn={lsn}")
        self._write_all(raw)
        self._end_offset += len(raw)
        self._next_lsn += 1
        return rec

    def flush_up_to(self, lsn: int) -> None:
        self._ensure_open()
        if lsn <= self._flushed_lsn:
            return
        if self.fault_injector is not None:
            self.fault_injector.on_op("wal_fsync")
        os.fsync(self._fd)
        self._flushed_lsn = max(self._flushed_lsn, lsn)

    def flush(self) -> None:
        self.flush_up_to(self._next_lsn - 1)

    def scan(self) -> WalScanResult:
        self._ensure_open()
        file_size = os.fstat(self._fd).st_size
        os.lseek(self._fd, 0, os.SEEK_SET)
        chunks = []
        remaining = file_size
        while remaining > 0:
            c = os.read(self._fd, remaining)
            if not c:
                break
            chunks.append(c)
            remaining -= len(c)
        data = b"".join(chunks)

        res = WalScanResult()
        pos = 0
        prev_lsn_seen = 0
        while pos + MIN_REC_SIZE <= len(data):
            total_len = struct.unpack_from("<I", data, pos)[0]
            if total_len < MIN_REC_SIZE or total_len > MAX_REC_SIZE or pos + total_len > len(data):
                break
            rec = _decode_record(data[pos : pos + total_len])
            if rec is None or rec.lsn <= prev_lsn_seen:
                break
            res.records.append(rec)
            prev_lsn_seen = rec.lsn
            res.max_lsn = rec.lsn
            res.max_txn_id = max(res.max_txn_id, rec.txn_id)
            pos += total_len
        res.valid_end_offset = pos
        res.truncated_bytes = len(data) - pos
        return res

    def truncate(self, offset: int) -> None:
        self._ensure_open()
        os.ftruncate(self._fd, offset)
        os.fsync(self._fd)
        self._end_offset = offset

    def close(self, *, flush: bool = True) -> None:
        if self._closed:
            return
        try:
            if flush:
                self.flush()
        finally:
            os.close(self._fd)
            self._closed = True
EOF

cat > storage/btree.py <<'EOF'
"""Disk-backed 512-byte-page B+Tree with splits, merges, redistribution, and free-list."""
from __future__ import annotations

import struct
from bisect import bisect_left, bisect_right
from dataclasses import dataclass
from typing import Callable, List, Optional, Set, Tuple

from .errors import BPlusTreeInvariantError, CorruptionError
from .pager import (
    COMMON_HDR_FMT,
    COMMON_HDR_SIZE,
    PAGE_FREE,
    PAGE_INTERNAL,
    PAGE_LEAF,
    PAGE_SIZE,
    Pager,
    pack_meta_page,
    unpack_meta_page,
)

MAX_KEY_SIZE = 64
MAX_VAL_SIZE = 128

LEAF_HDR_FMT = "<II"  # next_leaf, prev_leaf
LEAF_HDR_SIZE = struct.calcsize(LEAF_HDR_FMT)  # 8
LEAF_DATA_OFFSET = COMMON_HDR_SIZE + LEAF_HDR_SIZE  # 20
LEAF_DATA_CAP = PAGE_SIZE - LEAF_DATA_OFFSET  # 492
LEAF_MIN_BYTES = (LEAF_DATA_CAP - (4 + MAX_KEY_SIZE + MAX_VAL_SIZE)) // 2  # 148

INT_HDR_FMT = "<I"  # first_child
INT_HDR_SIZE = struct.calcsize(INT_HDR_FMT)  # 4
INT_DATA_OFFSET = COMMON_HDR_SIZE + INT_HDR_SIZE  # 16
INTERNAL_DATA_CAP = PAGE_SIZE - INT_DATA_OFFSET  # 496
INTERNAL_MIN_BYTES = (INTERNAL_DATA_CAP - 2 * (6 + MAX_KEY_SIZE)) // 2  # 178


def _validate_key(key: bytes) -> None:
    if not isinstance(key, (bytes, bytearray)):
        raise TypeError("Key must be bytes")
    if len(key) > MAX_KEY_SIZE:
        raise ValueError(f"Key exceeds MAX_KEY_SIZE ({MAX_KEY_SIZE})")


def _validate_val(val: bytes) -> None:
    if not isinstance(val, (bytes, bytearray)):
        raise TypeError("Value must be bytes")
    if len(val) > MAX_VAL_SIZE:
        raise ValueError(f"Value exceeds MAX_VAL_SIZE ({MAX_VAL_SIZE})")


def _leaf_entry_size(k: bytes, v: bytes) -> int:
    return 4 + len(k) + len(v)


def _int_entry_size(k: bytes) -> int:
    return 6 + len(k)


def _pack_free_page(next_free: int) -> bytes:
    buf = bytearray(PAGE_SIZE)
    struct.pack_into(COMMON_HDR_FMT, buf, 0, PAGE_FREE, 0, 0, 0)
    struct.pack_into("<I", buf, COMMON_HDR_SIZE, next_free)
    return bytes(buf)


def _unpack_free_page(page: bytes | bytearray) -> int:
    ptype = page[0]
    if ptype != PAGE_FREE:
        raise CorruptionError(f"Expected FREE page, got type {ptype}")
    return struct.unpack_from("<I", page, COMMON_HDR_SIZE)[0]


@dataclass
class LeafNode:
    keys: List[bytes]
    vals: List[bytes]
    next_leaf: int = 0
    prev_leaf: int = 0
    page_lsn: int = 0

    def used_bytes(self) -> int:
        return sum(_leaf_entry_size(k, v) for k, v in zip(self.keys, self.vals))

    def pack(self) -> bytes:
        if self.used_bytes() > LEAF_DATA_CAP:
            raise CorruptionError("Leaf node exceeds page capacity")
        buf = bytearray(PAGE_SIZE)
        struct.pack_into(COMMON_HDR_FMT, buf, 0, PAGE_LEAF, 0, len(self.keys), self.page_lsn)
        struct.pack_into(LEAF_HDR_FMT, buf, COMMON_HDR_SIZE, self.next_leaf, self.prev_leaf)
        off = LEAF_DATA_OFFSET
        for k, v in zip(self.keys, self.vals):
            struct.pack_into("<HH", buf, off, len(k), len(v))
            off += 4
            buf[off : off + len(k)] = k
            off += len(k)
            buf[off : off + len(v)] = v
            off += len(v)
        return bytes(buf)

    @classmethod
    def unpack(cls, page: bytes | bytearray) -> "LeafNode":
        ptype, _flags, nkeys, lsn = struct.unpack_from(COMMON_HDR_FMT, page, 0)
        if ptype != PAGE_LEAF:
            raise CorruptionError(f"Expected LEAF page, got type {ptype}")
        next_leaf, prev_leaf = struct.unpack_from(LEAF_HDR_FMT, page, COMMON_HDR_SIZE)
        keys: List[bytes] = []
        vals: List[bytes] = []
        off = LEAF_DATA_OFFSET
        for _ in range(nkeys):
            if off + 4 > PAGE_SIZE:
                raise CorruptionError("Corrupted leaf entry header")
            klen, vlen = struct.unpack_from("<HH", page, off)
            off += 4
            if off + klen + vlen > PAGE_SIZE:
                raise CorruptionError("Corrupted leaf entry payload")
            keys.append(bytes(page[off : off + klen]))
            off += klen
            vals.append(bytes(page[off : off + vlen]))
            off += vlen
        return cls(keys, vals, next_leaf, prev_leaf, lsn)


@dataclass
class InternalNode:
    keys: List[bytes]
    children: List[int]  # len == len(keys) + 1
    page_lsn: int = 0

    def used_bytes(self) -> int:
        return sum(_int_entry_size(k) for k in self.keys)

    def pack(self) -> bytes:
        if len(self.children) != len(self.keys) + 1:
            raise CorruptionError("Internal node child/key count mismatch")
        if self.used_bytes() > INTERNAL_DATA_CAP:
            raise CorruptionError("Internal node exceeds page capacity")
        buf = bytearray(PAGE_SIZE)
        struct.pack_into(COMMON_HDR_FMT, buf, 0, PAGE_INTERNAL, 0, len(self.keys), self.page_lsn)
        struct.pack_into(INT_HDR_FMT, buf, COMMON_HDR_SIZE, self.children[0])
        off = INT_DATA_OFFSET
        for k, child in zip(self.keys, self.children[1:]):
            struct.pack_into("<HI", buf, off, len(k), child)
            off += 6
            buf[off : off + len(k)] = k
            off += len(k)
        return bytes(buf)

    @classmethod
    def unpack(cls, page: bytes | bytearray) -> "InternalNode":
        ptype, _flags, nkeys, lsn = struct.unpack_from(COMMON_HDR_FMT, page, 0)
        if ptype != PAGE_INTERNAL:
            raise CorruptionError(f"Expected INTERNAL page, got type {ptype}")
        (first_child,) = struct.unpack_from(INT_HDR_FMT, page, COMMON_HDR_SIZE)
        keys: List[bytes] = []
        children: List[int] = [first_child]
        off = INT_DATA_OFFSET
        for _ in range(nkeys):
            if off + 6 > PAGE_SIZE:
                raise CorruptionError("Corrupted internal entry header")
            klen, child = struct.unpack_from("<HI", page, off)
            off += 6
            if off + klen > PAGE_SIZE:
                raise CorruptionError("Corrupted internal entry key")
            keys.append(bytes(page[off : off + klen]))
            off += klen
            children.append(child)
        return cls(keys, children, lsn)


WritePageFn = Callable[[int, bytes], None]


class BPlusTree:
    """Disk-backed B+Tree over 512-byte pages."""

    def __init__(self, pager: Pager, write_page_fn: Optional[WritePageFn] = None) -> None:
        self.pager = pager
        self._write_page_fn = write_page_fn or pager.write_page

    def _read_meta(self) -> Tuple[int, int, int, int]:
        return unpack_meta_page(self.pager.read_page(0))

    def _write_meta(self, root_pid: int, page_count: int, free_head: int) -> None:
        self._write_page_fn(0, pack_meta_page(root_pid, page_count, free_head))

    def _alloc_page(self) -> int:
        root_pid, page_count, free_head, _ = self._read_meta()
        if free_head != 0:
            pid = free_head
            next_free = _unpack_free_page(self.pager.read_page(pid))
            self._write_meta(root_pid, page_count, next_free)
            return pid
        pid = page_count
        self._write_meta(root_pid, page_count + 1, free_head)
        return pid

    def _free_page(self, pid: int) -> None:
        root_pid, page_count, free_head, _ = self._read_meta()
        self._write_page_fn(pid, _pack_free_page(free_head))
        self._write_meta(root_pid, page_count, pid)

    def _find_leaf(self, key: bytes) -> Tuple[int, LeafNode, List[Tuple[int, int]]]:
        root_pid, _, _, _ = self._read_meta()
        stack: List[Tuple[int, int]] = []
        pid = root_pid
        while True:
            raw = self.pager.read_page(pid)
            if raw[0] == PAGE_LEAF:
                return pid, LeafNode.unpack(raw), stack
            node = InternalNode.unpack(raw)
            idx = bisect_right(node.keys, key)
            stack.append((pid, idx))
            pid = node.children[idx]

    def get(self, key: bytes) -> Optional[bytes]:
        key = bytes(key)
        _validate_key(key)
        root_pid, _, _, _ = self._read_meta()
        if root_pid == 0:
            return None
        _, leaf, _ = self._find_leaf(key)
        idx = bisect_left(leaf.keys, key)
        if idx < len(leaf.keys) and leaf.keys[idx] == key:
            return leaf.vals[idx]
        return None

    def range_scan(
        self,
        start: Optional[bytes] = None,
        end: Optional[bytes] = None,
        *,
        inclusive_end: bool = False,
    ) -> List[Tuple[bytes, bytes]]:
        root_pid, _, _, _ = self._read_meta()
        if root_pid == 0:
            return []
        if start is None:
            pid = root_pid
            while True:
                raw = self.pager.read_page(pid)
                if raw[0] == PAGE_LEAF:
                    leaf = LeafNode.unpack(raw)
                    break
                pid = InternalNode.unpack(raw).children[0]
        else:
            start = bytes(start)
            _validate_key(start)
            pid, leaf, _ = self._find_leaf(start)
        if end is not None:
            end = bytes(end)
            _validate_key(end)

        out: List[Tuple[bytes, bytes]] = []
        while True:
            idx = bisect_left(leaf.keys, start) if start is not None else 0
            start = None
            for i in range(idx, len(leaf.keys)):
                k = leaf.keys[i]
                if end is not None:
                    if inclusive_end and k > end:
                        return out
                    if not inclusive_end and k >= end:
                        return out
                out.append((k, leaf.vals[i]))
            if leaf.next_leaf == 0:
                return out
            pid = leaf.next_leaf
            leaf = LeafNode.unpack(self.pager.read_page(pid))

    # ------------------------------------------------------------------
    # Splits & insert
    # ------------------------------------------------------------------

    def _choose_leaf_split(self, keys: List[bytes], vals: List[bytes]) -> int:
        sizes = [_leaf_entry_size(k, v) for k, v in zip(keys, vals)]
        total = sum(sizes)
        best_mid = len(keys) // 2
        best_diff = total + 1
        left_b = 0
        for mid in range(1, len(keys)):
            left_b += sizes[mid - 1]
            right_b = total - left_b
            if left_b <= LEAF_DATA_CAP and right_b <= LEAF_DATA_CAP:
                diff = abs(left_b - right_b)
                if diff < best_diff:
                    best_diff = diff
                    best_mid = mid
        return best_mid

    def _choose_internal_split(self, keys: List[bytes]) -> int:
        sizes = [_int_entry_size(k) for k in keys]
        total = sum(sizes)
        best_mid = len(keys) // 2
        best_diff = total + 1
        prefix = 0
        for mid in range(1, len(keys) - 1):
            prefix += sizes[mid - 1]
            left_b = prefix
            right_b = total - prefix - sizes[mid]
            if left_b <= INTERNAL_DATA_CAP and right_b <= INTERNAL_DATA_CAP:
                diff = abs(left_b - right_b)
                if diff < best_diff:
                    best_diff = diff
                    best_mid = mid
        return best_mid

    def _propagate_internal_split(
        self,
        node_pid: int,
        node: InternalNode,
        stack: List[Tuple[int, int]],
    ) -> None:
        while node.used_bytes() > INTERNAL_DATA_CAP:
            mid = self._choose_internal_split(node.keys)
            promoted = node.keys[mid]
            right_pid = self._alloc_page()
            right = InternalNode(node.keys[mid + 1 :], node.children[mid + 1 :])
            left = InternalNode(node.keys[:mid], node.children[: mid + 1])
            self._write_page_fn(node_pid, left.pack())
            self._write_page_fn(right_pid, right.pack())

            if not stack:
                new_root = self._alloc_page()
                self._write_page_fn(new_root, InternalNode([promoted], [node_pid, right_pid]).pack())
                _, pc, fh, _ = self._read_meta()
                self._write_meta(new_root, pc, fh)
                return

            parent_pid, cidx = stack.pop()
            parent = InternalNode.unpack(self.pager.read_page(parent_pid))
            parent.keys.insert(cidx, promoted)
            parent.children.insert(cidx + 1, right_pid)
            node_pid, node = parent_pid, parent

        self._write_page_fn(node_pid, node.pack())

    def put(self, key: bytes, val: bytes) -> None:
        key, val = bytes(key), bytes(val)
        _validate_key(key)
        _validate_val(val)
        root_pid, _, _, _ = self._read_meta()
        if root_pid == 0:
            pid = self._alloc_page()
            leaf = LeafNode([key], [val])
            self._write_page_fn(pid, leaf.pack())
            _, pc, fh, _ = self._read_meta()
            self._write_meta(pid, pc, fh)
            return

        leaf_pid, leaf, stack = self._find_leaf(key)
        idx = bisect_left(leaf.keys, key)
        if idx < len(leaf.keys) and leaf.keys[idx] == key:
            leaf.vals[idx] = val
        else:
            leaf.keys.insert(idx, key)
            leaf.vals.insert(idx, val)

        if leaf.used_bytes() <= LEAF_DATA_CAP:
            self._write_page_fn(leaf_pid, leaf.pack())
            return

        mid = self._choose_leaf_split(leaf.keys, leaf.vals)
        old_next = leaf.next_leaf
        right_pid = self._alloc_page()
        right = LeafNode(
            leaf.keys[mid:],
            leaf.vals[mid:],
            next_leaf=old_next,
            prev_leaf=leaf_pid,
        )
        left = LeafNode(
            leaf.keys[:mid],
            leaf.vals[:mid],
            next_leaf=right_pid,
            prev_leaf=leaf.prev_leaf,
        )
        self._write_page_fn(leaf_pid, left.pack())
        self._write_page_fn(right_pid, right.pack())
        if old_next != 0:
            nxt = LeafNode.unpack(self.pager.read_page(old_next))
            nxt.prev_leaf = right_pid
            self._write_page_fn(old_next, nxt.pack())

        sep = right.keys[0]
        if not stack:
            new_root = self._alloc_page()
            self._write_page_fn(new_root, InternalNode([sep], [leaf_pid, right_pid]).pack())
            _, pc, fh, _ = self._read_meta()
            self._write_meta(new_root, pc, fh)
            return

        parent_pid, cidx = stack.pop()
        parent = InternalNode.unpack(self.pager.read_page(parent_pid))
        parent.keys.insert(cidx, sep)
        parent.children.insert(cidx + 1, right_pid)
        self._propagate_internal_split(parent_pid, parent, stack)

    # ------------------------------------------------------------------
    # Delete, redistribution (borrow), merge, root collapse
    # ------------------------------------------------------------------

    def _update_parent_sep(
        self,
        parent_pid: int,
        parent: InternalNode,
        sep_idx: int,
        new_sep: bytes,
        upper_stack: List[Tuple[int, int]],
    ) -> None:
        parent.keys[sep_idx] = new_sep
        if parent.used_bytes() <= INTERNAL_DATA_CAP:
            if upper_stack and parent.used_bytes() < INTERNAL_MIN_BYTES:
                self._rebalance_internal(parent_pid, parent, upper_stack)
            else:
                self._write_page_fn(parent_pid, parent.pack())
        else:
            self._propagate_internal_split(parent_pid, parent, upper_stack)

    def _unlink_leaf(self, leaf: LeafNode) -> None:
        if leaf.prev_leaf != 0:
            prev_n = LeafNode.unpack(self.pager.read_page(leaf.prev_leaf))
            prev_n.next_leaf = leaf.next_leaf
            self._write_page_fn(leaf.prev_leaf, prev_n.pack())
        if leaf.next_leaf != 0:
            next_n = LeafNode.unpack(self.pager.read_page(leaf.next_leaf))
            next_n.prev_leaf = leaf.prev_leaf
            self._write_page_fn(leaf.next_leaf, next_n.pack())

    def delete(self, key: bytes) -> bool:
        key = bytes(key)
        _validate_key(key)
        root_pid, _, _, _ = self._read_meta()
        if root_pid == 0:
            return False
        leaf_pid, leaf, stack = self._find_leaf(key)
        idx = bisect_left(leaf.keys, key)
        if idx >= len(leaf.keys) or leaf.keys[idx] != key:
            return False

        leaf.keys.pop(idx)
        leaf.vals.pop(idx)

        # Leaf is root
        if not stack:
            if not leaf.keys:
                self._free_page(leaf_pid)
                _, pc, fh, _ = self._read_meta()
                self._write_meta(0, pc, fh)
            else:
                self._write_page_fn(leaf_pid, leaf.pack())
            return True

        # Non-root leaf still above minimum occupancy: also check if an
        # already-underfull variable-length adjacent sibling can now merge/borrow!
        if leaf.keys and leaf.used_bytes() >= LEAF_MIN_BYTES:
            self._write_page_fn(leaf_pid, leaf.pack())
            parent_pid, cidx = stack[-1]
            parent = InternalNode.unpack(self.pager.read_page(parent_pid))
            for sib_cidx in (cidx - 1, cidx + 1):
                if 0 <= sib_cidx < len(parent.children):
                    spid = parent.children[sib_cidx]
                    sleaf = LeafNode.unpack(self.pager.read_page(spid))
                    if sleaf.used_bytes() < LEAF_MIN_BYTES:
                        if self._rebalance_underfull_leaf(spid, sleaf, list(stack[:-1]), parent_pid, parent, sib_cidx):
                            return True
            return True

        parent_pid, cidx = stack.pop()
        parent = InternalNode.unpack(self.pager.read_page(parent_pid))
        self._rebalance_underfull_leaf(leaf_pid, leaf, stack, parent_pid, parent, cidx, force_write=True)
        return True

    def _rebalance_underfull_leaf(
        self,
        leaf_pid: int,
        leaf: LeafNode,
        stack: List[Tuple[int, int]],
        parent_pid: int,
        parent: InternalNode,
        cidx: int,
        *,
        force_write: bool = False,
    ) -> bool:
        left_pid = parent.children[cidx - 1] if cidx > 0 else 0
        right_pid = parent.children[cidx + 1] if cidx + 1 < len(parent.children) else 0
        left_sib = LeafNode.unpack(self.pager.read_page(left_pid)) if left_pid else None
        right_sib = LeafNode.unpack(self.pager.read_page(right_pid)) if right_pid else None

        # Try borrowing from left sibling (must bring leaf to >= LEAF_MIN_BYTES)
        if left_sib is not None and len(left_sib.keys) >= 2:
            bk, bv = left_sib.keys[-1], left_sib.vals[-1]
            esize = _leaf_entry_size(bk, bv)
            left_after = left_sib.used_bytes() - esize
            leaf_after = leaf.used_bytes() + esize
            if left_after >= LEAF_MIN_BYTES and LEAF_MIN_BYTES <= leaf_after <= LEAF_DATA_CAP:
                left_sib.keys.pop()
                left_sib.vals.pop()
                leaf.keys.insert(0, bk)
                leaf.vals.insert(0, bv)
                self._write_page_fn(left_pid, left_sib.pack())
                self._write_page_fn(leaf_pid, leaf.pack())
                self._update_parent_sep(parent_pid, parent, cidx - 1, leaf.keys[0], stack)
                return True

        # Try borrowing from right sibling (must bring leaf to >= LEAF_MIN_BYTES)
        if right_sib is not None and len(right_sib.keys) >= 2:
            bk, bv = right_sib.keys[0], right_sib.vals[0]
            esize = _leaf_entry_size(bk, bv)
            right_after = right_sib.used_bytes() - esize
            leaf_after = leaf.used_bytes() + esize
            if right_after >= LEAF_MIN_BYTES and LEAF_MIN_BYTES <= leaf_after <= LEAF_DATA_CAP:
                right_sib.keys.pop(0)
                right_sib.vals.pop(0)
                leaf.keys.append(bk)
                leaf.vals.append(bv)
                self._write_page_fn(right_pid, right_sib.pack())
                self._write_page_fn(leaf_pid, leaf.pack())
                self._update_parent_sep(parent_pid, parent, cidx, right_sib.keys[0], stack)
                return True

        # Try merging with left sibling
        if left_sib is not None and left_sib.used_bytes() + leaf.used_bytes() <= LEAF_DATA_CAP:
            left_sib.keys.extend(leaf.keys)
            left_sib.vals.extend(leaf.vals)
            left_sib.next_leaf = leaf.next_leaf
            if leaf.next_leaf != 0:
                nxt = LeafNode.unpack(self.pager.read_page(leaf.next_leaf))
                nxt.prev_leaf = left_pid
                self._write_page_fn(leaf.next_leaf, nxt.pack())
            self._write_page_fn(left_pid, left_sib.pack())
            self._free_page(leaf_pid)
            parent.keys.pop(cidx - 1)
            parent.children.pop(cidx)
            self._rebalance_internal(parent_pid, parent, stack)
            return True

        # Try merging with right sibling
        if right_sib is not None and leaf.used_bytes() + right_sib.used_bytes() <= LEAF_DATA_CAP:
            leaf.keys.extend(right_sib.keys)
            leaf.vals.extend(right_sib.vals)
            leaf.next_leaf = right_sib.next_leaf
            if right_sib.next_leaf != 0:
                nxt = LeafNode.unpack(self.pager.read_page(right_sib.next_leaf))
                nxt.prev_leaf = leaf_pid
                self._write_page_fn(right_sib.next_leaf, nxt.pack())
            self._write_page_fn(leaf_pid, leaf.pack())
            self._free_page(right_pid)
            parent.keys.pop(cidx)
            parent.children.pop(cidx + 1)
            self._rebalance_internal(parent_pid, parent, stack)
            return True

        # Unlikely extreme variable-length case where neither borrow nor merge fits
        if not leaf.keys:
            # If empty and merge didn't fit, allow borrowing 1 entry even if below LEAF_MIN_BYTES
            if left_sib is not None and len(left_sib.keys) >= 2:
                bk, bv = left_sib.keys[-1], left_sib.vals[-1]
                esize = _leaf_entry_size(bk, bv)
                if esize <= LEAF_DATA_CAP:
                    left_sib.keys.pop()
                    left_sib.vals.pop()
                    leaf.keys.insert(0, bk)
                    leaf.vals.insert(0, bv)
                    self._write_page_fn(left_pid, left_sib.pack())
                    self._write_page_fn(leaf_pid, leaf.pack())
                    self._update_parent_sep(parent_pid, parent, cidx - 1, leaf.keys[0], stack)
                    return True
            if right_sib is not None and len(right_sib.keys) >= 2:
                bk, bv = right_sib.keys[0], right_sib.vals[0]
                esize = _leaf_entry_size(bk, bv)
                if esize <= LEAF_DATA_CAP:
                    right_sib.keys.pop(0)
                    right_sib.vals.pop(0)
                    leaf.keys.append(bk)
                    leaf.vals.append(bv)
                    self._write_page_fn(right_pid, right_sib.pack())
                    self._write_page_fn(leaf_pid, leaf.pack())
                    self._update_parent_sep(parent_pid, parent, cidx, right_sib.keys[0], stack)
                    return True
            self._unlink_leaf(leaf)
            self._free_page(leaf_pid)
            sep_idx = cidx - 1 if cidx > 0 else 0
            parent.keys.pop(sep_idx)
            parent.children.pop(cidx)
            self._rebalance_internal(parent_pid, parent, stack)
            return True
        if force_write:
            self._write_page_fn(leaf_pid, leaf.pack())
        return False

    def _rebalance_internal(
        self,
        node_pid: int,
        node: InternalNode,
        stack: List[Tuple[int, int]],
    ) -> None:
        while True:
            if not stack:
                if not node.keys:
                    new_root = node.children[0]
                    self._free_page(node_pid)
                    _, pc, fh, _ = self._read_meta()
                    self._write_meta(new_root, pc, fh)
                else:
                    self._write_page_fn(node_pid, node.pack())
                return

            if node.keys and node.used_bytes() >= INTERNAL_MIN_BYTES:
                self._write_page_fn(node_pid, node.pack())
                # Check if any underfull sibling in parent can now merge/borrow
                parent_pid, _cidx = stack[-1]
                parent = InternalNode.unpack(self.pager.read_page(parent_pid))
                changed = False
                for scidx in range(len(parent.children)):
                    spid = parent.children[scidx]
                    sraw = self.pager.read_page(spid)
                    if sraw[0] == PAGE_INTERNAL:
                        snode = InternalNode.unpack(sraw)
                        if snode.used_bytes() < INTERNAL_MIN_BYTES:
                            if self._try_merge_or_borrow_internal(spid, snode, parent_pid, parent, scidx):
                                changed = True
                                break
                if changed:
                    node_pid, node = parent_pid, parent
                    stack.pop()
                    continue
                return

            parent_pid, cidx = stack.pop()
            parent = InternalNode.unpack(self.pager.read_page(parent_pid))
            left_pid = parent.children[cidx - 1] if cidx > 0 else 0
            right_pid = parent.children[cidx + 1] if cidx + 1 < len(parent.children) else 0
            left_sib = InternalNode.unpack(self.pager.read_page(left_pid)) if left_pid else None
            right_sib = InternalNode.unpack(self.pager.read_page(right_pid)) if right_pid else None

            # Try borrowing from left sibling (must bring node to >= INTERNAL_MIN_BYTES)
            if left_sib is not None and len(left_sib.keys) >= 2:
                sep = parent.keys[cidx - 1]
                lk = left_sib.keys[-1]
                left_after = left_sib.used_bytes() - _int_entry_size(lk)
                node_after = node.used_bytes() + _int_entry_size(sep)
                parent_after = parent.used_bytes() - _int_entry_size(sep) + _int_entry_size(lk)
                if (
                    left_after >= INTERNAL_MIN_BYTES
                    and INTERNAL_MIN_BYTES <= node_after <= INTERNAL_DATA_CAP
                    and parent_after <= INTERNAL_DATA_CAP
                ):
                    left_sib.keys.pop()
                    moved_child = left_sib.children.pop()
                    node.keys.insert(0, sep)
                    node.children.insert(0, moved_child)
                    parent.keys[cidx - 1] = lk
                    self._write_page_fn(left_pid, left_sib.pack())
                    self._write_page_fn(node_pid, node.pack())
                    self._write_page_fn(parent_pid, parent.pack())
                    return

            # Try borrowing from right sibling (must bring node to >= INTERNAL_MIN_BYTES)
            if right_sib is not None and len(right_sib.keys) >= 2:
                sep = parent.keys[cidx]
                rk = right_sib.keys[0]
                right_after = right_sib.used_bytes() - _int_entry_size(rk)
                node_after = node.used_bytes() + _int_entry_size(sep)
                parent_after = parent.used_bytes() - _int_entry_size(sep) + _int_entry_size(rk)
                if (
                    right_after >= INTERNAL_MIN_BYTES
                    and INTERNAL_MIN_BYTES <= node_after <= INTERNAL_DATA_CAP
                    and parent_after <= INTERNAL_DATA_CAP
                ):
                    right_sib.keys.pop(0)
                    moved_child = right_sib.children.pop(0)
                    node.keys.append(sep)
                    node.children.append(moved_child)
                    parent.keys[cidx] = rk
                    self._write_page_fn(right_pid, right_sib.pack())
                    self._write_page_fn(node_pid, node.pack())
                    self._write_page_fn(parent_pid, parent.pack())
                    return

            # Try merging with left sibling
            if left_sib is not None:
                sep = parent.keys[cidx - 1]
                merged_b = left_sib.used_bytes() + _int_entry_size(sep) + node.used_bytes()
                if merged_b <= INTERNAL_DATA_CAP:
                    left_sib.keys.append(sep)
                    left_sib.keys.extend(node.keys)
                    left_sib.children.extend(node.children)
                    self._write_page_fn(left_pid, left_sib.pack())
                    self._free_page(node_pid)
                    parent.keys.pop(cidx - 1)
                    parent.children.pop(cidx)
                    node_pid, node = parent_pid, parent
                    continue

            # Try merging with right sibling
            if right_sib is not None:
                sep = parent.keys[cidx]
                merged_b = node.used_bytes() + _int_entry_size(sep) + right_sib.used_bytes()
                if merged_b <= INTERNAL_DATA_CAP:
                    node.keys.append(sep)
                    node.keys.extend(right_sib.keys)
                    node.children.extend(right_sib.children)
                    self._write_page_fn(node_pid, node.pack())
                    self._free_page(right_pid)
                    parent.keys.pop(cidx)
                    parent.children.pop(cidx + 1)
                    node_pid, node = parent_pid, parent
                    continue

            # Variable-length extreme case where neither borrow nor merge fits
            if node.keys:
                self._write_page_fn(node_pid, node.pack())
            return

    def _try_merge_or_borrow_internal(
        self,
        node_pid: int,
        node: InternalNode,
        parent_pid: int,
        parent: InternalNode,
        cidx: int,
    ) -> bool:
        left_pid = parent.children[cidx - 1] if cidx > 0 else 0
        right_pid = parent.children[cidx + 1] if cidx + 1 < len(parent.children) else 0
        left_sib = InternalNode.unpack(self.pager.read_page(left_pid)) if left_pid else None
        right_sib = InternalNode.unpack(self.pager.read_page(right_pid)) if right_pid else None

        if left_sib is not None and len(left_sib.keys) >= 2:
            sep = parent.keys[cidx - 1]
            lk = left_sib.keys[-1]
            left_after = left_sib.used_bytes() - _int_entry_size(lk)
            node_after = node.used_bytes() + _int_entry_size(sep)
            parent_after = parent.used_bytes() - _int_entry_size(sep) + _int_entry_size(lk)
            if (
                left_after >= INTERNAL_MIN_BYTES
                and INTERNAL_MIN_BYTES <= node_after <= INTERNAL_DATA_CAP
                and parent_after <= INTERNAL_DATA_CAP
            ):
                left_sib.keys.pop()
                moved_child = left_sib.children.pop()
                node.keys.insert(0, sep)
                node.children.insert(0, moved_child)
                parent.keys[cidx - 1] = lk
                self._write_page_fn(left_pid, left_sib.pack())
                self._write_page_fn(node_pid, node.pack())
                self._write_page_fn(parent_pid, parent.pack())
                return True

        if right_sib is not None and len(right_sib.keys) >= 2:
            sep = parent.keys[cidx]
            rk = right_sib.keys[0]
            right_after = right_sib.used_bytes() - _int_entry_size(rk)
            node_after = node.used_bytes() + _int_entry_size(sep)
            parent_after = parent.used_bytes() - _int_entry_size(sep) + _int_entry_size(rk)
            if (
                right_after >= INTERNAL_MIN_BYTES
                and INTERNAL_MIN_BYTES <= node_after <= INTERNAL_DATA_CAP
                and parent_after <= INTERNAL_DATA_CAP
            ):
                right_sib.keys.pop(0)
                moved_child = right_sib.children.pop(0)
                node.keys.append(sep)
                node.children.append(moved_child)
                parent.keys[cidx] = rk
                self._write_page_fn(right_pid, right_sib.pack())
                self._write_page_fn(node_pid, node.pack())
                self._write_page_fn(parent_pid, parent.pack())
                return True

        if left_sib is not None:
            sep = parent.keys[cidx - 1]
            if left_sib.used_bytes() + _int_entry_size(sep) + node.used_bytes() <= INTERNAL_DATA_CAP:
                left_sib.keys.append(sep)
                left_sib.keys.extend(node.keys)
                left_sib.children.extend(node.children)
                self._write_page_fn(left_pid, left_sib.pack())
                self._free_page(node_pid)
                parent.keys.pop(cidx - 1)
                parent.children.pop(cidx)
                return True

        if right_sib is not None:
            sep = parent.keys[cidx]
            if node.used_bytes() + _int_entry_size(sep) + right_sib.used_bytes() <= INTERNAL_DATA_CAP:
                node.keys.append(sep)
                node.keys.extend(right_sib.keys)
                node.children.extend(right_sib.children)
                self._write_page_fn(node_pid, node.pack())
                self._free_page(right_pid)
                parent.keys.pop(cidx)
                parent.children.pop(cidx + 1)
                return True

        return False

    # ------------------------------------------------------------------
    # Full invariant verifier
    # ------------------------------------------------------------------

    def verify_invariants(self) -> None:
        root_pid, page_count, free_head, _ = self._read_meta()
        if page_count < 1:
            raise BPlusTreeInvariantError(f"Invalid page_count={page_count}")

        # 1. Free list integrity (bounded, no cycles)
        free_pages: Set[int] = set()
        fp = free_head
        while fp != 0:
            if fp >= page_count:
                raise BPlusTreeInvariantError(f"Free page {fp} >= page_count {page_count}")
            if fp in free_pages:
                raise BPlusTreeInvariantError(f"Cycle in free list at page {fp}")
            free_pages.add(fp)
            fp = _unpack_free_page(self.pager.read_page(fp))

        if root_pid == 0:
            return
        if root_pid >= page_count or root_pid in free_pages:
            raise BPlusTreeInvariantError(f"Invalid root_page_id={root_pid}")

        live_pages: Set[int] = set()
        leaves_order: List[Tuple[int, LeafNode]] = []
        leaf_depth: Optional[int] = None

        def check_node(
            pid: int,
            depth: int,
            low: Optional[bytes],
            high: Optional[bytes],
            is_root: bool,
        ) -> None:
            nonlocal leaf_depth
            if pid == 0 or pid >= page_count:
                raise BPlusTreeInvariantError(f"Page id {pid} out of range [1, {page_count - 1}]")
            if pid in free_pages:
                raise BPlusTreeInvariantError(f"Live page {pid} is also on free list")
            if pid in live_pages:
                raise BPlusTreeInvariantError(f"Page {pid} reachable via multiple paths (cycle/DAG)")
            live_pages.add(pid)

            raw = self.pager.read_page(pid)
            if len(raw) != PAGE_SIZE:
                raise BPlusTreeInvariantError(f"Page {pid} size {len(raw)} != {PAGE_SIZE}")

            if raw[0] == PAGE_LEAF:
                leaf = LeafNode.unpack(raw)
                if leaf_depth is None:
                    leaf_depth = depth
                elif depth != leaf_depth:
                    raise BPlusTreeInvariantError(
                        f"Unbalanced leaf depth at page {pid}: {depth} != {leaf_depth}"
                    )
                if not is_root and len(leaf.keys) < 1:
                    raise BPlusTreeInvariantError(f"Empty non-root leaf page {pid}")
                if leaf.used_bytes() > LEAF_DATA_CAP:
                    raise BPlusTreeInvariantError(f"Leaf page {pid} exceeds capacity")
                for i, k in enumerate(leaf.keys):
                    if i > 0 and leaf.keys[i - 1] >= k:
                        raise BPlusTreeInvariantError(f"Leaf page {pid} keys not strictly sorted")
                    if low is not None and k < low:
                        raise BPlusTreeInvariantError(f"Leaf {pid} key {k!r} < lower bound {low!r}")
                    if high is not None and k >= high:
                        raise BPlusTreeInvariantError(f"Leaf {pid} key {k!r} >= upper bound {high!r}")
                leaves_order.append((pid, leaf))
                return

            if raw[0] == PAGE_INTERNAL:
                node = InternalNode.unpack(raw)
                if not is_root and len(node.keys) < 1:
                    raise BPlusTreeInvariantError(f"Empty non-root internal page {pid}")
                if len(node.children) != len(node.keys) + 1:
                    raise BPlusTreeInvariantError(f"Internal page {pid} child/key count mismatch")
                if node.used_bytes() > INTERNAL_DATA_CAP:
                    raise BPlusTreeInvariantError(f"Internal page {pid} exceeds capacity")
                for i, k in enumerate(node.keys):
                    if i > 0 and node.keys[i - 1] >= k:
                        raise BPlusTreeInvariantError(f"Internal page {pid} keys not strictly sorted")
                    if low is not None and k < low:
                        raise BPlusTreeInvariantError(f"Internal {pid} sep {k!r} < lower bound {low!r}")
                    if high is not None and k >= high:
                        raise BPlusTreeInvariantError(f"Internal {pid} sep {k!r} >= upper bound {high!r}")

                child_nodes = []
                for i, child_pid in enumerate(node.children):
                    c_low = low if i == 0 else node.keys[i - 1]
                    c_high = high if i == len(node.keys) else node.keys[i]
                    check_node(child_pid, depth + 1, c_low, c_high, False)
                    child_nodes.append((child_pid, self.pager.read_page(child_pid)))

                # Occupancy invariant across siblings of this internal node
                for i, (cpid, craw) in enumerate(child_nodes):
                    if craw[0] == PAGE_LEAF:
                        c = LeafNode.unpack(craw)
                        if c.used_bytes() < LEAF_MIN_BYTES:
                            if i > 0:
                                l = LeafNode.unpack(child_nodes[i - 1][1])
                                if l.used_bytes() + c.used_bytes() <= LEAF_DATA_CAP:
                                    raise BPlusTreeInvariantError(
                                        f"Underfull leaf {cpid} ({c.used_bytes()}B) could merge with left sibling"
                                    )
                                if len(l.keys) >= 2:
                                    es = _leaf_entry_size(l.keys[-1], l.vals[-1])
                                    if l.used_bytes() - es >= LEAF_MIN_BYTES and c.used_bytes() + es <= LEAF_DATA_CAP:
                                        raise BPlusTreeInvariantError(
                                            f"Underfull leaf {cpid} ({c.used_bytes()}B) could borrow from left sibling"
                                        )
                            if i + 1 < len(child_nodes):
                                r = LeafNode.unpack(child_nodes[i + 1][1])
                                if c.used_bytes() + r.used_bytes() <= LEAF_DATA_CAP:
                                    raise BPlusTreeInvariantError(
                                        f"Underfull leaf {cpid} ({c.used_bytes()}B) could merge with right sibling"
                                    )
                                if len(r.keys) >= 2:
                                    es = _leaf_entry_size(r.keys[0], r.vals[0])
                                    if r.used_bytes() - es >= LEAF_MIN_BYTES and c.used_bytes() + es <= LEAF_DATA_CAP:
                                        raise BPlusTreeInvariantError(
                                            f"Underfull leaf {cpid} ({c.used_bytes()}B) could borrow from right sibling"
                                        )
                    elif craw[0] == PAGE_INTERNAL:
                        c = InternalNode.unpack(craw)
                        if c.used_bytes() < INTERNAL_MIN_BYTES:
                            if i > 0:
                                l = InternalNode.unpack(child_nodes[i - 1][1])
                                sep = node.keys[i - 1]
                                if l.used_bytes() + _int_entry_size(sep) + c.used_bytes() <= INTERNAL_DATA_CAP:
                                    raise BPlusTreeInvariantError(
                                        f"Underfull internal {cpid} could merge with left sibling"
                                    )
                                if len(l.keys) >= 2:
                                    lk = l.keys[-1]
                                    if (
                                        l.used_bytes() - _int_entry_size(lk) >= INTERNAL_MIN_BYTES
                                        and c.used_bytes() + _int_entry_size(sep) <= INTERNAL_DATA_CAP
                                        and node.used_bytes() - _int_entry_size(sep) + _int_entry_size(lk) <= INTERNAL_DATA_CAP
                                    ):
                                        raise BPlusTreeInvariantError(
                                            f"Underfull internal {cpid} could borrow from left sibling"
                                        )
                            if i + 1 < len(child_nodes):
                                r = InternalNode.unpack(child_nodes[i + 1][1])
                                sep = node.keys[i]
                                if c.used_bytes() + _int_entry_size(sep) + r.used_bytes() <= INTERNAL_DATA_CAP:
                                    raise BPlusTreeInvariantError(
                                        f"Underfull internal {cpid} could merge with right sibling"
                                    )
                                if len(r.keys) >= 2:
                                    rk = r.keys[0]
                                    if (
                                        r.used_bytes() - _int_entry_size(rk) >= INTERNAL_MIN_BYTES
                                        and c.used_bytes() + _int_entry_size(sep) <= INTERNAL_DATA_CAP
                                        and node.used_bytes() - _int_entry_size(sep) + _int_entry_size(rk) <= INTERNAL_DATA_CAP
                                    ):
                                        raise BPlusTreeInvariantError(
                                            f"Underfull internal {cpid} could borrow from right sibling"
                                        )
                return

            raise BPlusTreeInvariantError(f"Unexpected page type {raw[0]} at live page {pid}")

        check_node(root_pid, 0, None, None, True)

        # Verify exact doubly-linked leaf chain & cross-leaf sorted order
        for i, (lpid, leaf) in enumerate(leaves_order):
            expected_prev = leaves_order[i - 1][0] if i > 0 else 0
            expected_next = leaves_order[i + 1][0] if i + 1 < len(leaves_order) else 0
            if leaf.prev_leaf != expected_prev:
                raise BPlusTreeInvariantError(
                    f"Leaf {lpid} prev_leaf={leaf.prev_leaf} != expected {expected_prev}"
                )
            if leaf.next_leaf != expected_next:
                raise BPlusTreeInvariantError(
                    f"Leaf {lpid} next_leaf={leaf.next_leaf} != expected {expected_next}"
                )
            if i > 0 and leaves_order[i - 1][1].keys and leaf.keys:
                if leaves_order[i - 1][1].keys[-1] >= leaf.keys[0]:
                    raise BPlusTreeInvariantError(
                        f"Cross-leaf sort violation between {leaves_order[i - 1][0]} and {lpid}"
                    )
EOF

cat > storage/db.py <<'EOF'
"""Transactional Database with 3-pass ARIES redo/undo/CLR crash recovery."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from .btree import BPlusTree
from .errors import TxnError
from .pager import (
    PAGE_SIZE,
    FaultInjector,
    Pager,
    get_page_lsn,
    set_page_lsn,
    unpack_meta_page,
)
from .wal import (
    REC_ABORT,
    REC_BEGIN,
    REC_CHECKPOINT,
    REC_CLR,
    REC_COMMIT,
    REC_END,
    REC_PAGE_IMAGE,
    WalManager,
    WalRecord,
)


@dataclass
class RecoveryStats:
    redo_count: int = 0
    undo_count: int = 0
    clr_count: int = 0
    truncated_wal_bytes: int = 0
    committed_txns: int = 0
    aborted_txns: int = 0


def _compute_diff(old_bytes: bytes, new_bytes: bytes) -> Optional[Tuple[int, bytes, bytes]]:
    """Return minimal (offset, before, after) slice ignoring page_lsn bytes [4:12]."""
    if old_bytes == b"\x00" * PAGE_SIZE:
        return 0, old_bytes, new_bytes
    lo: Optional[int] = None
    hi = 0
    for i in range(PAGE_SIZE):
        if 4 <= i < 12:
            continue
        if old_bytes[i] != new_bytes[i]:
            if lo is None:
                lo = i
            hi = i + 1
    if lo is None:
        return None
    return lo, old_bytes[lo:hi], new_bytes[lo:hi]


class Transaction:
    """Single-active-writer database transaction."""

    def __init__(self, db: "Database", txn_id: int, begin_lsn: int) -> None:
        self._db = db
        self.txn_id = txn_id
        self.last_lsn = begin_lsn
        self.active = True

    def _check_active(self) -> None:
        if not self.active:
            raise TxnError(f"Transaction {self.txn_id} is no longer active")

    def put(self, key: bytes, value: bytes) -> None:
        self._check_active()
        self._db._btree.put(key, value)

    def get(self, key: bytes) -> Optional[bytes]:
        self._check_active()
        return self._db._btree.get(key)

    def delete(self, key: bytes) -> bool:
        self._check_active()
        return self._db._btree.delete(key)

    def range_scan(
        self,
        start: Optional[bytes] = None,
        end: Optional[bytes] = None,
        *,
        inclusive_end: bool = False,
    ) -> List[Tuple[bytes, bytes]]:
        self._check_active()
        return self._db._btree.range_scan(start, end, inclusive_end=inclusive_end)

    def commit(self) -> None:
        self._check_active()
        self._db.commit(self)

    def abort(self) -> None:
        self._check_active()
        self._db.abort(self)

    def __enter__(self) -> "Transaction":
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        if self.active:
            if exc_type is None:
                self.commit()
            else:
                self.abort()


class Database:
    """Disk-backed B+Tree database with ARIES-style WAL and crash recovery."""

    def __init__(
        self,
        path: str | Path,
        *,
        buffer_capacity: int = 64,
        fault_injector: Optional[FaultInjector] = None,
        auto_recover: bool = True,
    ) -> None:
        self.path = Path(path)
        self.wal_path = Path(f"{self.path}.wal")
        self.fault_injector = fault_injector
        self._wal = WalManager(self.wal_path, fault_injector=fault_injector)
        self._pager = Pager(
            self.path,
            buffer_capacity=buffer_capacity,
            wal_flush_cb=self._wal.flush_up_to,
            fault_injector=fault_injector,
        )
        self._active_txn: Optional[Transaction] = None
        self._next_txn_id = 1
        self._txn_records: Dict[int, WalRecord] = {}
        self._btree = BPlusTree(self._pager, write_page_fn=self._write_page_logged)
        self.last_recovery_stats: Optional[RecoveryStats] = None
        if auto_recover:
            self.last_recovery_stats = self.recover()

    def _write_page_logged(self, page_id: int, new_bytes: bytes) -> None:
        if self._active_txn is None:
            raise TxnError("Internal error: write outside active transaction")
        old_bytes = bytes(self._pager.read_page(page_id))
        diff = _compute_diff(old_bytes, new_bytes)
        if diff is None:
            return
        offset, before, after = diff
        rec = self._wal.append(
            REC_PAGE_IMAGE,
            self._active_txn.txn_id,
            self._active_txn.last_lsn,
            page_id=page_id,
            offset=offset,
            before_bytes=before,
            after_bytes=after,
        )
        self._txn_records[rec.lsn] = rec
        self._active_txn.last_lsn = rec.lsn
        buf = bytearray(new_bytes)
        set_page_lsn(buf, rec.lsn)
        self._pager.write_page(page_id, buf)

    def begin(self) -> Transaction:
        if self._active_txn is not None:
            raise TxnError("Another transaction is already active")
        txn_id = self._next_txn_id
        self._next_txn_id += 1
        rec = self._wal.append(REC_BEGIN, txn_id, 0)
        self._txn_records = {rec.lsn: rec}
        txn = Transaction(self, txn_id, rec.lsn)
        self._active_txn = txn
        return txn

    def commit(self, txn: Transaction) -> None:
        if txn is not self._active_txn or not txn.active:
            raise TxnError("Transaction is not the active transaction")
        rec = self._wal.append(REC_COMMIT, txn.txn_id, txn.last_lsn)
        txn.last_lsn = rec.lsn
        # Force-log-at-commit (NO-FORCE on data pages)
        self._wal.flush_up_to(rec.lsn)
        end_rec = self._wal.append(REC_END, txn.txn_id, txn.last_lsn)
        txn.last_lsn = end_rec.lsn
        txn.active = False
        self._active_txn = None
        self._txn_records.clear()

    def abort(self, txn: Transaction) -> None:
        if txn is not self._active_txn or not txn.active:
            raise TxnError("Transaction is not the active transaction")
        abort_rec = self._wal.append(REC_ABORT, txn.txn_id, txn.last_lsn)
        txn.last_lsn = abort_rec.lsn
        undo_lsn = abort_rec.prev_lsn
        while undo_lsn != 0:
            rec = self._txn_records.get(undo_lsn)
            if rec is None:
                break
            if rec.rec_type == REC_PAGE_IMAGE:
                clr = self._wal.append(
                    REC_CLR,
                    txn.txn_id,
                    txn.last_lsn,
                    page_id=rec.page_id,
                    offset=rec.offset,
                    after_bytes=rec.before_bytes,
                    undo_next_lsn=rec.prev_lsn,
                )
                txn.last_lsn = clr.lsn
                buf = self._pager.read_page(rec.page_id)
                buf[rec.offset : rec.offset + len(rec.before_bytes)] = rec.before_bytes
                set_page_lsn(buf, clr.lsn)
                self._pager.write_page(rec.page_id, buf)
                undo_lsn = rec.prev_lsn
            elif rec.rec_type == REC_CLR:
                undo_lsn = rec.undo_next_lsn
            else:
                undo_lsn = rec.prev_lsn
        end_rec = self._wal.append(REC_END, txn.txn_id, txn.last_lsn)
        self._wal.flush_up_to(end_rec.lsn)
        txn.last_lsn = end_rec.lsn
        txn.active = False
        self._active_txn = None
        self._txn_records.clear()

    def put(self, key: bytes, value: bytes, txn: Optional[Transaction] = None) -> None:
        if txn is not None:
            txn.put(key, value)
            return
        with self.begin() as t:
            t.put(key, value)

    def get(self, key: bytes, txn: Optional[Transaction] = None) -> Optional[bytes]:
        if txn is not None:
            return txn.get(key)
        return self._btree.get(key)

    def delete(self, key: bytes, txn: Optional[Transaction] = None) -> bool:
        if txn is not None:
            return txn.delete(key)
        with self.begin() as t:
            return t.delete(key)

    def range_scan(
        self,
        start: Optional[bytes] = None,
        end: Optional[bytes] = None,
        *,
        inclusive_end: bool = False,
        txn: Optional[Transaction] = None,
    ) -> List[Tuple[bytes, bytes]]:
        if txn is not None:
            return txn.range_scan(start, end, inclusive_end=inclusive_end)
        return self._btree.range_scan(start, end, inclusive_end=inclusive_end)

    def flush_dirty(self) -> None:
        self._pager.flush_all()

    def checkpoint(self) -> None:
        self._wal.flush()
        self._pager.flush_all()
        rec = self._wal.append(REC_CHECKPOINT, 0, 0)
        self._wal.flush_up_to(rec.lsn)

    def recover(self) -> RecoveryStats:
        """Execute 3-pass ARIES recovery (Analysis, Redo, Undo with CLRs)."""
        stats = RecoveryStats()

        # --- Pass 1: Analysis ---
        scan = self._wal.scan()
        if scan.truncated_bytes > 0:
            self._wal.truncate(scan.valid_end_offset)
            stats.truncated_wal_bytes = scan.truncated_bytes

        self._wal.sync_counters(scan.max_lsn)
        self._next_txn_id = max(self._next_txn_id, scan.max_txn_id + 1)

        if not scan.records:
            self._pager.clear_cache()
            return stats

        records_by_lsn: Dict[int, WalRecord] = {}
        txns: Dict[int, Dict[str, object]] = {}

        for rec in scan.records:
            records_by_lsn[rec.lsn] = rec
            if rec.txn_id == 0:
                continue
            entry = txns.setdefault(
                rec.txn_id,
                {"state": "active", "last_lsn": 0, "undo_next_lsn": 0},
            )
            entry["last_lsn"] = rec.lsn
            if rec.rec_type == REC_BEGIN:
                entry["state"] = "active"
                entry["undo_next_lsn"] = 0
            elif rec.rec_type == REC_PAGE_IMAGE:
                entry["undo_next_lsn"] = rec.lsn
            elif rec.rec_type == REC_CLR:
                entry["undo_next_lsn"] = rec.undo_next_lsn
            elif rec.rec_type == REC_COMMIT:
                entry["state"] = "committed"
            elif rec.rec_type == REC_ABORT:
                entry["state"] = "aborted"
            elif rec.rec_type == REC_END:
                entry["state"] = "ended"

        # --- Pass 2: Redo (repeating history) ---
        redone_pages: Dict[int, bytearray] = {}
        for rec in scan.records:
            if rec.rec_type == REC_PAGE_IMAGE:
                page = redone_pages.get(rec.page_id)
                if page is None:
                    page = self._pager.read_page_direct(rec.page_id)
                if get_page_lsn(page) < rec.lsn:
                    page[rec.offset : rec.offset + len(rec.after_bytes)] = rec.after_bytes
                    set_page_lsn(page, rec.lsn)
                    redone_pages[rec.page_id] = page
                    stats.redo_count += 1
            elif rec.rec_type == REC_CLR:
                page = redone_pages.get(rec.page_id)
                if page is None:
                    page = self._pager.read_page_direct(rec.page_id)
                if get_page_lsn(page) < rec.lsn:
                    page[rec.offset : rec.offset + len(rec.after_bytes)] = rec.after_bytes
                    set_page_lsn(page, rec.lsn)
                    redone_pages[rec.page_id] = page
                    stats.redo_count += 1

        # Persist redone pages (WAL is already durable up to scan.max_lsn)
        for pid in sorted(redone_pages.keys()):
            self._pager.write_page_direct(pid, redone_pages[pid], hook="recovery_page_write")

        # --- Pass 3: Undo losers in reverse LSN order with durable CLRs ---
        losers = {
            tid: info
            for tid, info in txns.items()
            if info["state"] in ("active", "aborted")
        }
        committed_no_end = {
            tid: info
            for tid, info in txns.items()
            if info["state"] == "committed"
        }
        stats.committed_txns = sum(1 for info in txns.values() if info["state"] in ("committed", "ended"))
        stats.aborted_txns = len(losers)

        while True:
            best_tid: Optional[int] = None
            best_lsn = 0
            for tid, info in losers.items():
                ulsn = int(info["undo_next_lsn"])  # type: ignore[arg-type]
                if ulsn > best_lsn:
                    best_lsn = ulsn
                    best_tid = tid
            if best_tid is None or best_lsn == 0:
                break

            info = losers[best_tid]
            rec = records_by_lsn.get(best_lsn)
            if rec is None:
                info["undo_next_lsn"] = 0
                continue

            if rec.rec_type == REC_PAGE_IMAGE:
                clr = self._wal.append(
                    REC_CLR,
                    best_tid,
                    int(info["last_lsn"]),  # type: ignore[arg-type]
                    page_id=rec.page_id,
                    offset=rec.offset,
                    after_bytes=rec.before_bytes,
                    undo_next_lsn=rec.prev_lsn,
                    hook="recovery_wal_append",
                )
                self._wal.flush_up_to(clr.lsn)
                page = self._pager.read_page_direct(rec.page_id)
                page[rec.offset : rec.offset + len(rec.before_bytes)] = rec.before_bytes
                set_page_lsn(page, clr.lsn)
                self._pager.write_page_direct(rec.page_id, page, hook="recovery_page_write")
                info["last_lsn"] = clr.lsn
                info["undo_next_lsn"] = rec.prev_lsn
                stats.undo_count += 1
                stats.clr_count += 1
            elif rec.rec_type == REC_CLR:
                info["undo_next_lsn"] = rec.undo_next_lsn
            else:
                info["undo_next_lsn"] = rec.prev_lsn

        # Write END records for finished losers and committed txns missing END
        last_end_lsn = 0
        for tid, info in losers.items():
            end_rec = self._wal.append(
                REC_END,
                tid,
                int(info["last_lsn"]),  # type: ignore[arg-type]
                hook="recovery_wal_append",
            )
            last_end_lsn = max(last_end_lsn, end_rec.lsn)
        for tid, info in committed_no_end.items():
            end_rec = self._wal.append(
                REC_END,
                tid,
                int(info["last_lsn"]),  # type: ignore[arg-type]
                hook="recovery_wal_append",
            )
            last_end_lsn = max(last_end_lsn, end_rec.lsn)
        if last_end_lsn > 0:
            self._wal.flush_up_to(last_end_lsn)

        self._pager.clear_cache()
        return stats

    def verify_invariants(self) -> None:
        self._btree.verify_invariants()

    def simulate_crash(self) -> None:
        if self._active_txn is not None:
            self._active_txn.active = False
            self._active_txn = None
        self._txn_records.clear()
        self._pager.close(flush=False)
        self._wal.close(flush=False)

    def close(self) -> None:
        if self._active_txn is not None:
            self.abort(self._active_txn)
        self._wal.flush()
        self._pager.close(flush=True)
        self._wal.close(flush=True)
EOF
