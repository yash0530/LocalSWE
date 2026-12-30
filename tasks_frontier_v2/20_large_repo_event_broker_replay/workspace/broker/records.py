"""Core record structures, errors, and binary encoding/decoding."""

from __future__ import annotations

import struct
from dataclasses import dataclass, field

RECORD_VERSION = 1
FLAG_TOMBSTONE = 0x01
FLAG_IDEMPOTENT = 0x02

# version(B), flags(B), offset(Q), timestamp_ms(Q), producer_id(Q), producer_seq(I), key_len(I), val_len(I)
_META_STRUCT = struct.Struct(">BBQQQIII")


class BrokerError(Exception):
    """Base exception for broker failures."""


class CorruptRecordError(BrokerError):
    """Raised when a segment frame fails magic/CRC/decoding validation."""


class StaleGenerationError(BrokerError):
    """Raised when a consumer commit or action uses a fenced generation/owner."""


class BackpressureError(BrokerError):
    """Raised when inflight credit budget is exhausted."""


class SequenceOutOfOrderError(BrokerError):
    """Raised on invalid producer sequence progression."""


@dataclass(frozen=True, order=True)
class TopicPartition:
    topic: str
    partition: int


@dataclass(frozen=True)
class Record:
    offset: int
    key: bytes
    value: bytes | None
    timestamp_ms: int
    producer_id: int = 0
    producer_seq: int = 0
    headers: dict[str, bytes] = field(default_factory=dict)

    @property
    def is_tombstone(self) -> bool:
        return self.value is None

    def encode(self) -> bytes:
        flags = 0
        if self.value is None:
            flags |= FLAG_TOMBSTONE
            val_bytes = b""
        else:
            val_bytes = self.value
        if self.producer_id > 0:
            flags |= FLAG_IDEMPOTENT

        hdr_count = len(self.headers)
        meta = _META_STRUCT.pack(
            RECORD_VERSION,
            flags,
            self.offset,
            self.timestamp_ms,
            self.producer_id,
            self.producer_seq,
            len(self.key),
            len(val_bytes),
        )
        parts = [meta, self.key, val_bytes, struct.pack(">H", hdr_count)]
        for hk, hv in sorted(self.headers.items()):
            hk_b = hk.encode("utf-8")
            parts.append(struct.pack(">HI", len(hk_b), len(hv)))
            parts.append(hk_b)
            parts.append(hv)
        return b"".join(parts)

    @classmethod
    def decode(cls, payload: bytes) -> Record:
        if len(payload) < _META_STRUCT.size + 2:
            raise CorruptRecordError("record payload shorter than header")
        (
            version,
            flags,
            offset,
            timestamp_ms,
            producer_id,
            producer_seq,
            key_len,
            val_len,
        ) = _META_STRUCT.unpack_from(payload, 0)
        if version != RECORD_VERSION:
            raise CorruptRecordError(f"unsupported record version {version}")
        pos = _META_STRUCT.size
        end_key = pos + key_len
        end_val = end_key + val_len
        if end_val + 2 > len(payload):
            raise CorruptRecordError("record payload truncated in key/value")
        key = payload[pos:end_key]
        raw_val = payload[end_key:end_val]
        value: bytes | None = None if (flags & FLAG_TOMBSTONE) else raw_val
        pos = end_val

        (hdr_count,) = struct.unpack_from(">H", payload, pos)
        pos += 2
        headers: dict[str, bytes] = {}
        for _ in range(hdr_count):
            if pos + 6 > len(payload):
                raise CorruptRecordError("record payload truncated in header length")
            hk_len, hv_len = struct.unpack_from(">HI", payload, pos)
            pos += 6
            if pos + hk_len + hv_len > len(payload):
                raise CorruptRecordError("record payload truncated in header body")
            hk = payload[pos : pos + hk_len].decode("utf-8")
            pos += hk_len
            hv = payload[pos : pos + hv_len]
            pos += hv_len
            headers[hk] = hv

        if pos != len(payload):
            raise CorruptRecordError(f"trailing bytes in record payload: {len(payload) - pos}")

        return cls(
            offset=offset,
            key=key,
            value=value,
            timestamp_ms=timestamp_ms,
            producer_id=producer_id,
            producer_seq=producer_seq,
            headers=headers,
        )
