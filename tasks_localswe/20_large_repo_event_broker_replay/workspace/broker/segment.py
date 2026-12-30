"""Append-only disk-backed log segment paired with a sparse offset index."""

from __future__ import annotations

from pathlib import Path

from .crc import pack_frame, read_frame_at
from .index import SparseOffsetIndex
from .records import CorruptRecordError, Record


class LogSegment:
    """Single immutable-once-sealed log segment (``.log`` + ``.idx``)."""

    def __init__(
        self,
        directory: Path,
        base_offset: int,
        *,
        index_interval_bytes: int = 128,
        sealed: bool = False,
    ) -> None:
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.base_offset = base_offset
        self.index_interval_bytes = index_interval_bytes
        self.sealed = sealed
        stem = f"{base_offset:020d}"
        self.log_path = self.directory / f"{stem}.log"
        self.index_path = self.directory / f"{stem}.idx"
        self.index = SparseOffsetIndex(base_offset, path=self.index_path)

        if not self.log_path.exists():
            self.log_path.touch()
        self._size = self.log_path.stat().st_size
        self._bytes_since_index = index_interval_bytes
        self._next_offset = base_offset
        self._record_count = 0

        if self.index_path.exists() and self._size > 0:
            self.index.load()
            self._refresh_tail_metadata()
        elif self._size > 0:
            self.rebuild_index()

    @property
    def size_bytes(self) -> int:
        return self._size

    @property
    def next_offset(self) -> int:
        return self._next_offset

    @property
    def record_count(self) -> int:
        return self._record_count

    def _refresh_tail_metadata(self) -> None:
        data = self.log_path.read_bytes()
        pos = 0
        count = 0
        last_offset = self.base_offset - 1
        while pos < len(data):
            payload, next_pos, status = read_frame_at(data, pos)
            if status != "ok" or payload is None:
                break
            try:
                rec = Record.decode(payload)
            except CorruptRecordError:
                break
            last_offset = rec.offset
            count += 1
            pos = next_pos
        self._size = len(data)
        self._next_offset = max(self.base_offset, last_offset + 1)
        self._record_count = count

    def append(self, record: Record) -> int:
        """Append ``record`` to the segment and return its assigned offset."""
        if self.sealed:
            raise RuntimeError(f"cannot append to sealed segment {self.base_offset}")
        if record.offset != self._next_offset:
            raise ValueError(f"expected offset {self._next_offset}, got {record.offset}")

        frame = pack_frame(record.encode())
        write_pos = self._size
        with self.log_path.open("ab") as fh:
            fh.write(frame)
            fh.flush()

        if self._bytes_since_index >= self.index_interval_bytes or len(self.index) == 0:
            self.index.append(record.offset, write_pos)
            self._bytes_since_index = 0
            self.index.save()
        self._bytes_since_index += len(frame)
        self._size += len(frame)
        self._next_offset += 1
        self._record_count += 1
        return record.offset

    def append_preserved(self, record: Record) -> None:
        """Append a record preserving its original offset (used during compaction)."""
        frame = pack_frame(record.encode())
        write_pos = self._size
        with self.log_path.open("ab") as fh:
            fh.write(frame)
            fh.flush()
        if self._bytes_since_index >= self.index_interval_bytes or len(self.index) == 0:
            self.index.append(record.offset, write_pos)
            self._bytes_since_index = 0
        self._bytes_since_index += len(frame)
        self._size += len(frame)
        self._next_offset = max(self._next_offset, record.offset + 1)
        self._record_count += 1

    def read_from(self, target_offset: int, max_records: int = 100) -> list[Record]:
        """Read up to ``max_records`` with ``record.offset >= target_offset``."""
        if self._size == 0 or max_records <= 0:
            return []
        entry = self.index.lookup(target_offset)
        pos = entry.position if entry is not None else 0
        data = self.log_path.read_bytes()
        out: list[Record] = []
        while pos < len(data) and len(out) < max_records:
            payload, next_pos, status = read_frame_at(data, pos)
            if status == "eof":
                break
            if status != "ok" or payload is None:
                raise CorruptRecordError(f"corrupt frame at pos {pos} in {self.log_path}: {status}")
            rec = Record.decode(payload)
            if rec.offset >= target_offset:
                out.append(rec)
            pos = next_pos
        return out

    def read_all(self) -> list[Record]:
        """Sequentially read every valid record in this segment."""
        if self._size == 0:
            return []
        data = self.log_path.read_bytes()
        pos = 0
        out: list[Record] = []
        while pos < len(data):
            payload, next_pos, status = read_frame_at(data, pos)
            if status == "eof":
                break
            if status != "ok" or payload is None:
                raise CorruptRecordError(f"corrupt frame at pos {pos} in {self.log_path}: {status}")
            out.append(Record.decode(payload))
            pos = next_pos
        return out

    def rebuild_index(self) -> None:
        """Rebuild sparse offset index from the on-disk log file."""
        self.index.clear()
        data = self.log_path.read_bytes()
        pos = 0
        bytes_since = self.index_interval_bytes
        count = 0
        last_offset = self.base_offset - 1
        while pos < len(data):
            payload, next_pos, status = read_frame_at(data, pos)
            if status != "ok" or payload is None:
                break
            rec = Record.decode(payload)
            if bytes_since >= self.index_interval_bytes or len(self.index) == 0:
                self.index.append(rec.offset, pos)
                bytes_since = 0
            bytes_since += next_pos - pos
            last_offset = rec.offset
            count += 1
            pos = next_pos
        self._size = len(data)
        self._bytes_since_index = bytes_since
        self._record_count = count
        self._next_offset = max(self.base_offset, last_offset + 1)
        self.index.save()

    def seal(self) -> None:
        self.sealed = True
        self.index.save()

    def delete_files(self) -> None:
        self.log_path.unlink(missing_ok=True)
        self.index_path.unlink(missing_ok=True)
