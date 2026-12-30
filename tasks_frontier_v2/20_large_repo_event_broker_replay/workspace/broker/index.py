"""Sparse offset index mapping relative record offsets to file byte positions."""

from __future__ import annotations

import struct
from dataclasses import dataclass
from pathlib import Path

_ENTRY_STRUCT = struct.Struct(">QQ")  # relative_offset (8B), file_position (8B)


@dataclass(frozen=True)
class IndexEntry:
    relative_offset: int
    position: int


class SparseOffsetIndex:
    """Sorted in-memory and persistable sparse offset index for one log segment."""

    def __init__(self, base_offset: int, path: Path | None = None) -> None:
        self.base_offset = base_offset
        self.path = path
        self._entries: list[IndexEntry] = []

    def __len__(self) -> int:
        return len(self._entries)

    @property
    def entries(self) -> tuple[IndexEntry, ...]:
        return tuple(self._entries)

    def clear(self) -> None:
        self._entries.clear()

    def append(self, offset: int, position: int) -> None:
        rel = offset - self.base_offset
        if rel < 0:
            raise ValueError(f"offset {offset} below base_offset {self.base_offset}")
        if self._entries and rel <= self._entries[-1].relative_offset:
            raise ValueError(
                f"index offsets must strictly increase: {rel} <= {self._entries[-1].relative_offset}"
            )
        self._entries.append(IndexEntry(relative_offset=rel, position=position))

    def lookup(self, target_offset: int) -> IndexEntry | None:
        """Return the index entry with the greatest offset <= ``target_offset``."""
        if not self._entries:
            return None
        rel = target_offset - self.base_offset
        if rel < self._entries[0].relative_offset:
            return None

        lo = 0
        hi = len(self._entries) - 1
        while lo < hi:
            mid = (lo + hi) // 2
            if self._entries[mid].relative_offset < rel:
                lo = mid + 1
            else:
                hi = mid
        return self._entries[lo]

    def truncate_after_position(self, max_position: int) -> None:
        self._entries = [e for e in self._entries if e.position < max_position]

    def save(self, path: Path | None = None) -> None:
        dest = path or self.path
        if dest is None:
            return
        buf = bytearray()
        for entry in self._entries:
            buf.extend(_ENTRY_STRUCT.pack(entry.relative_offset, entry.position))
        dest.write_bytes(bytes(buf))

    def load(self, path: Path | None = None) -> None:
        src = path or self.path
        self._entries.clear()
        if src is None or not src.is_file():
            return
        raw = src.read_bytes()
        usable = len(raw) - (len(raw) % _ENTRY_STRUCT.size)
        for pos in range(0, usable, _ENTRY_STRUCT.size):
            rel, file_pos = _ENTRY_STRUCT.unpack_from(raw, pos)
            self._entries.append(IndexEntry(relative_offset=rel, position=file_pos))
