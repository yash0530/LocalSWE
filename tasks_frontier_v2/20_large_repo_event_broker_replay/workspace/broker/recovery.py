"""Startup crash recovery and segment tail repair."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from .crc import read_frame_at
from .log import PartitionLog
from .records import Record
from .segment import LogSegment


@dataclass(frozen=True)
class RecoveryReport:
    segment_path: Path
    valid_records: int
    original_bytes: int
    truncated_to_bytes: int
    status: str  # clean | repaired_crc | repaired_magic | repaired_truncated


def recover_segment(segment: LogSegment) -> RecoveryReport:
    """Validate frames in ``segment`` and repair corrupt or partial tail bytes."""
    data = segment.log_path.read_bytes()
    original_size = len(data)
    pos = 0
    prev_frame_pos = 0
    valid_records = 0

    while pos < original_size:
        payload, next_pos, status = read_frame_at(data, pos)
        if status == "eof":
            break
        if status == "truncated":
            segment.rebuild_index()
            return RecoveryReport(
                segment_path=segment.log_path,
                valid_records=valid_records,
                original_bytes=original_size,
                truncated_to_bytes=original_size,
                status="repaired_truncated",
            )
        if status in ("bad_crc", "bad_magic"):
            truncate_at = prev_frame_pos if valid_records > 0 else 0
            with segment.log_path.open("r+b") as fh:
                fh.truncate(truncate_at)
                fh.flush()
            segment.rebuild_index()
            return RecoveryReport(
                segment_path=segment.log_path,
                valid_records=max(0, valid_records - 1) if valid_records > 0 else 0,
                original_bytes=original_size,
                truncated_to_bytes=truncate_at,
                status=f"repaired_{status.removeprefix('bad_')}",
            )
        assert payload is not None
        try:
            Record.decode(payload)
        except Exception:
            truncate_at = prev_frame_pos if valid_records > 0 else 0
            with segment.log_path.open("r+b") as fh:
                fh.truncate(truncate_at)
                fh.flush()
            segment.rebuild_index()
            return RecoveryReport(
                segment_path=segment.log_path,
                valid_records=max(0, valid_records - 1) if valid_records > 0 else 0,
                original_bytes=original_size,
                truncated_to_bytes=truncate_at,
                status="repaired_crc",
            )
        prev_frame_pos = pos
        valid_records += 1
        pos = next_pos

    segment.rebuild_index()
    return RecoveryReport(
        segment_path=segment.log_path,
        valid_records=valid_records,
        original_bytes=original_size,
        truncated_to_bytes=original_size,
        status="clean",
    )


def recover_partition_log(log: PartitionLog) -> list[RecoveryReport]:
    """Recover every segment in ``log`` and return per-segment repair reports."""
    reports: list[RecoveryReport] = []
    for seg in log.segments:
        reports.append(recover_segment(seg))
    return reports
