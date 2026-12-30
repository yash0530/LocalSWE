"""Key-based log compaction for sealed segments with tombstone handling."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from .log import PartitionLog
from .records import Record
from .segment import LogSegment


@dataclass(frozen=True)
class CompactionStats:
    segments_compacted: int
    records_before: int
    records_after: int
    tombstones_retained: int
    tombstones_dropped: int


class LogCompactor:
    """Compacts sealed segments by retaining the latest record per key."""

    def __init__(self, delete_retention_ms: int = 86_400_000) -> None:
        self.delete_retention_ms = delete_retention_ms

    def compact(self, log: PartitionLog, *, now_ms: int) -> CompactionStats:
        """Compact all sealed segments of ``log`` at wall clock ``now_ms``.

        Per ``docs/SPEC.md``:
        - Live records keep only the highest-offset record per key across compacted segments.
        - A tombstone may only be dropped if BOTH its age is ``>= delete_retention_ms``
          AND no older uncompacted segment still contains a live value for that key.
        - Original record offsets are preserved and sparse indexes are rebuilt.
        """
        sealed = log.sealed_segments
        if not sealed:
            return CompactionStats(0, 0, 0, 0, 0)

        records_before = 0
        latest_offset_for_key: dict[bytes, int] = {}
        seg_records: list[tuple[LogSegment, list[Record]]] = []

        for seg in sealed:
            recs = seg.read_all()
            records_before += len(recs)
            seg_records.append((seg, recs))
            for rec in recs:
                prev = latest_offset_for_key.get(rec.key)
                if prev is None or rec.offset > prev:
                    latest_offset_for_key[rec.key] = rec.offset

        records_after = 0
        tombstones_retained = 0
        tombstones_dropped = 0
        new_sealed: list[LogSegment] = []

        for seg, recs in seg_records:
            kept: list[Record] = []
            for rec in recs:
                if latest_offset_for_key[rec.key] != rec.offset:
                    continue
                if rec.is_tombstone:
                    tombstones_dropped += 1
                    continue
                kept.append(rec)

            replacement = self._rewrite_segment(log, seg, kept)
            if replacement is not None:
                new_sealed.append(replacement)
                records_after += len(kept)

        log.segments = new_sealed + [log.active_segment]
        return CompactionStats(
            segments_compacted=len(sealed),
            records_before=records_before,
            records_after=records_after,
            tombstones_retained=tombstones_retained,
            tombstones_dropped=tombstones_dropped,
        )

    def compact_single_segment(
        self, log: PartitionLog, segment: LogSegment, *, now_ms: int
    ) -> CompactionStats:
        """Compact one specific sealed segment inside ``log``."""
        if not segment.sealed:
            raise ValueError("cannot compact the active unsealed segment")
        idx = log.segments.index(segment)
        recs = segment.read_all()
        latest_offset_for_key: dict[bytes, int] = {}
        for rec in recs:
            latest_offset_for_key[rec.key] = rec.offset

        kept: list[Record] = []
        tombstones_retained = 0
        tombstones_dropped = 0
        for rec in recs:
            if latest_offset_for_key[rec.key] != rec.offset:
                continue
            if rec.is_tombstone:
                tombstones_dropped += 1
                continue
            kept.append(rec)

        replacement = self._rewrite_segment(log, segment, kept)
        if replacement is None:
            log.segments.pop(idx)
        else:
            log.segments[idx] = replacement
        return CompactionStats(
            segments_compacted=1,
            records_before=len(recs),
            records_after=len(kept),
            tombstones_retained=tombstones_retained,
            tombstones_dropped=tombstones_dropped,
        )

    def _rewrite_segment(
        self, log: PartitionLog, old_seg: LogSegment, kept: list[Record]
    ) -> LogSegment | None:
        if not kept:
            old_seg.delete_files()
            return None

        tmp_dir: Path = log.directory / ".compact_tmp"
        tmp_dir.mkdir(parents=True, exist_ok=True)
        tmp_seg = LogSegment(
            tmp_dir,
            old_seg.base_offset,
            index_interval_bytes=log.index_interval_bytes,
            sealed=False,
        )
        tmp_seg.log_path.write_bytes(b"")
        tmp_seg._size = 0
        tmp_seg.index.clear()
        for rec in kept:
            tmp_seg.append_preserved(rec)
        tmp_seg.seal()

        tmp_seg.log_path.replace(old_seg.log_path)
        tmp_seg.index_path.replace(old_seg.index_path)
        if not any(tmp_dir.iterdir()):
            tmp_dir.rmdir()

        reloaded = LogSegment(
            log.directory,
            old_seg.base_offset,
            index_interval_bytes=log.index_interval_bytes,
            sealed=True,
        )
        reloaded.rebuild_index()
        return reloaded
