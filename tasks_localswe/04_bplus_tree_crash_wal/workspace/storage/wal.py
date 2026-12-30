"""Binary Write-Ahead Log (starter implementation)."""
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
    if total_len != len(raw):
        return None
    payload = raw[HDR_SIZE:-CRC_SIZE]
    if rec_type == REC_PAGE_IMAGE:
        if len(payload) < IMG_HDR_SIZE:
            return None
        page_id, offset, data_len = struct.unpack_from(IMG_HDR_FMT, payload, 0)
        if len(payload) != IMG_HDR_SIZE + 2 * data_len:
            return None
        start = IMG_HDR_SIZE
        before = payload[start : start + data_len]
        after = payload[start + data_len :]
        return WalRecord(lsn, prev_lsn, txn_id, rec_type, page_id, offset, before, after, 0)
    if rec_type == REC_CLR:
        if len(payload) < CLR_HDR_SIZE:
            return None
        page_id, offset, data_len, undo_next = struct.unpack_from(CLR_HDR_FMT, payload, 0)
        if len(payload) != CLR_HDR_SIZE + data_len:
            return None
        redo = payload[CLR_HDR_SIZE:]
        return WalRecord(lsn, prev_lsn, txn_id, rec_type, page_id, offset, b"", redo, undo_next)
    return WalRecord(lsn, prev_lsn, txn_id, rec_type)


class WalManager:
    """Append-only WAL file manager (starter implementation)."""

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
            raise CrashInjectedError(f"Injected crash at op={hook}")
        os.lseek(self._fd, self._end_offset, os.SEEK_SET)
        os.write(self._fd, raw)
        self._end_offset += len(raw)
        self._next_lsn += 1
        return rec

    def flush_up_to(self, lsn: int) -> None:
        self._ensure_open()
        if lsn <= self._flushed_lsn:
            return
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
        while pos + MIN_REC_SIZE <= len(data):
            total_len = struct.unpack_from("<I", data, pos)[0]
            if total_len < MIN_REC_SIZE or total_len > MAX_REC_SIZE or pos + total_len > len(data):
                break
            rec = _decode_record(data[pos : pos + total_len])
            if rec is None:
                break
            res.records.append(rec)
            res.max_lsn = max(res.max_lsn, rec.lsn)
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
