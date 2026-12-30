"""Disk-backed 512-byte-page B+Tree (starter implementation)."""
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
    get_page_lsn,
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


@dataclass
class LeafNode:
    keys: List[bytes]
    vals: List[bytes]
    next_leaf: int = 0
    prev_leaf: int = 0
    page_lsn: int = 0

    def used_bytes(self) -> int:
        return sum(4 + len(k) + len(v) for k, v in zip(self.keys, self.vals))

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
            klen, vlen = struct.unpack_from("<HH", page, off)
            off += 4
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
        return sum(6 + len(k) for k in self.keys)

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
            klen, child = struct.unpack_from("<HI", page, off)
            off += 6
            keys.append(bytes(page[off : off + klen]))
            off += klen
            children.append(child)
        return cls(keys, children, lsn)


WritePageFn = Callable[[int, bytes], None]


class BPlusTree:
    """Disk-backed B+Tree over 512-byte pages (starter implementation)."""

    def __init__(self, pager: Pager, write_page_fn: Optional[WritePageFn] = None) -> None:
        self.pager = pager
        self._write_page_fn = write_page_fn or pager.write_page

    def _read_meta(self) -> Tuple[int, int, int, int]:
        return unpack_meta_page(self.pager.read_page(0))

    def _write_meta(self, root_pid: int, page_count: int, free_head: int) -> None:
        self._write_page_fn(0, pack_meta_page(root_pid, page_count, free_head))

    def _alloc_page(self) -> int:
        root_pid, page_count, free_head, _ = self._read_meta()
        pid = page_count
        self._write_meta(root_pid, page_count + 1, free_head)
        return pid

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

        # Split leaf node at midpoint
        mid = len(leaf.keys) // 2
        right_pid = self._alloc_page()
        right = LeafNode(leaf.keys[mid:], leaf.vals[mid:], next_leaf=leaf.next_leaf, prev_leaf=leaf_pid)
        leaf.keys = leaf.keys[:mid]
        leaf.vals = leaf.vals[:mid]
        leaf.next_leaf = right_pid
        self._write_page_fn(leaf_pid, leaf.pack())
        self._write_page_fn(right_pid, right.pack())

        sep = right.keys[0]
        if not stack:
            new_root = self._alloc_page()
            self._write_page_fn(new_root, InternalNode([sep], [leaf_pid, right_pid]).pack())
            _, pc, fh, _ = self._read_meta()
            self._write_meta(new_root, pc, fh)
            return

        parent_pid, cidx = stack[-1]
        parent = InternalNode.unpack(self.pager.read_page(parent_pid))
        parent.keys.insert(cidx, sep)
        parent.children.insert(cidx + 1, right_pid)
        self._write_page_fn(parent_pid, parent.pack())

    def delete(self, key: bytes) -> bool:
        key = bytes(key)
        _validate_key(key)
        root_pid, _, _, _ = self._read_meta()
        if root_pid == 0:
            return False
        leaf_pid, leaf, _ = self._find_leaf(key)
        idx = bisect_left(leaf.keys, key)
        if idx >= len(leaf.keys) or leaf.keys[idx] != key:
            return False
        leaf.keys.pop(idx)
        leaf.vals.pop(idx)
        self._write_page_fn(leaf_pid, leaf.pack())
        return True

    def verify_invariants(self) -> None:
        root_pid, page_count, _free_head, _ = self._read_meta()
        if root_pid == 0:
            return
        if root_pid >= page_count:
            raise BPlusTreeInvariantError(f"root_page_id {root_pid} >= page_count {page_count}")
        # Minimal starter check
        seen: Set[int] = set()
        stack = [root_pid]
        while stack:
            pid = stack.pop()
            if pid in seen:
                raise BPlusTreeInvariantError(f"Cycle detected at page {pid}")
            seen.add(pid)
            raw = self.pager.read_page(pid)
            if raw[0] == PAGE_LEAF:
                leaf = LeafNode.unpack(raw)
                for i in range(1, len(leaf.keys)):
                    if leaf.keys[i - 1] >= leaf.keys[i]:
                        raise BPlusTreeInvariantError("Leaf keys not strictly sorted")
            elif raw[0] == PAGE_INTERNAL:
                node = InternalNode.unpack(raw)
                stack.extend(node.children)
