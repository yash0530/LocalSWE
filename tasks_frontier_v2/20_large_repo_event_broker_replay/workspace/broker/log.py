"""Multi-segment partitioned append-only log manager."""

from __future__ import annotations

from pathlib import Path

from .records import Record
from .segment import LogSegment


class PartitionLog:
    """Ordered collection of segments for a single ``(topic, partition)``."""

    def __init__(
        self,
        directory: Path,
        *,
        max_segment_bytes: int = 1024,
        index_interval_bytes: int = 128,
    ) -> None:
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.max_segment_bytes = max_segment_bytes
        self.index_interval_bytes = index_interval_bytes
        self.segments: list[LogSegment] = []
        self._load_existing()

    def _load_existing(self) -> None:
        log_files = sorted(self.directory.glob("*.log"))
        self.segments.clear()
        if not log_files:
            self.segments.append(
                LogSegment(
                    self.directory,
                    0,
                    index_interval_bytes=self.index_interval_bytes,
                    sealed=False,
                )
            )
            return
        for idx, lf in enumerate(log_files):
            base = int(lf.stem)
            seg = LogSegment(
                self.directory,
                base,
                index_interval_bytes=self.index_interval_bytes,
                sealed=(idx < len(log_files) - 1),
            )
            self.segments.append(seg)

    @property
    def active_segment(self) -> LogSegment:
        return self.segments[-1]

    @property
    def sealed_segments(self) -> list[LogSegment]:
        return [s for s in self.segments if s.sealed]

    @property
    def log_end_offset(self) -> int:
        return self.active_segment.next_offset

    @property
    def log_start_offset(self) -> int:
        return self.segments[0].base_offset

    def roll_segment(self) -> LogSegment:
        """Seal the active segment and open a new one at ``log_end_offset``."""
        new_base = self.log_end_offset
        self.active_segment.seal()
        seg = LogSegment(
            self.directory,
            new_base,
            index_interval_bytes=self.index_interval_bytes,
            sealed=False,
        )
        self.segments.append(seg)
        return seg

    def append(
        self,
        key: bytes,
        value: bytes | None,
        timestamp_ms: int,
        *,
        producer_id: int = 0,
        producer_seq: int = 0,
        headers: dict[str, bytes] | None = None,
    ) -> Record:
        if (
            self.active_segment.record_count > 0
            and self.active_segment.size_bytes >= self.max_segment_bytes
        ):
            self.roll_segment()
        offset = self.log_end_offset
        rec = Record(
            offset=offset,
            key=key,
            value=value,
            timestamp_ms=timestamp_ms,
            producer_id=producer_id,
            producer_seq=producer_seq,
            headers=dict(headers or {}),
        )
        self.active_segment.append(rec)
        return rec

    def _find_segment_index(self, target_offset: int) -> int:
        lo = 0
        hi = len(self.segments) - 1
        ans = 0
        while lo <= hi:
            mid = (lo + hi) // 2
            if self.segments[mid].base_offset <= target_offset:
                ans = mid
                lo = mid + 1
            else:
                hi = mid - 1
        return ans

    def read_from(self, target_offset: int, max_records: int = 100) -> list[Record]:
        """Read up to ``max_records`` across segment boundaries starting at ``target_offset``."""
        if max_records <= 0:
            return []
        start_idx = self._find_segment_index(target_offset)
        out: list[Record] = []
        for idx in range(start_idx, len(self.segments)):
            if len(out) >= max_records:
                break
            remaining = max_records - len(out)
            chunk = self.segments[idx].read_from(target_offset, remaining)
            out.extend(chunk)
        return out

    def read_all(self) -> list[Record]:
        out: list[Record] = []
        for seg in self.segments:
            out.extend(seg.read_all())
        return out

    def latest_state(self) -> dict[bytes, bytes]:
        """Materialize the current live key->value map (tombstones remove keys)."""
        state: dict[bytes, bytes] = {}
        for rec in self.read_all():
            if rec.is_tombstone:
                state.pop(rec.key, None)
            else:
                state[rec.key] = rec.value  # type: ignore[assignment]
        return state
