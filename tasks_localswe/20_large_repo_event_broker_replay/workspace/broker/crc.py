"""CRC32 checksums and frame integrity helpers for segment files."""

from __future__ import annotations

import struct
import zlib

FRAME_MAGIC = b"BRK1"
FRAME_HEADER_STRUCT = struct.Struct(">4sII")  # magic (4B), crc32 (4B), payload_len (4B)
FRAME_HEADER_SIZE = FRAME_HEADER_STRUCT.size


def compute_crc32(data: bytes) -> int:
    """Return unsigned 32-bit CRC32 checksum of ``data``."""
    return zlib.crc32(data) & 0xFFFFFFFF


def pack_frame(payload: bytes) -> bytes:
    """Wrap raw record payload bytes in a checksummed binary frame."""
    crc = compute_crc32(payload)
    return FRAME_HEADER_STRUCT.pack(FRAME_MAGIC, crc, len(payload)) + payload


def parse_frame_header(header_bytes: bytes) -> tuple[bytes, int, int]:
    """Unpack ``(magic, crc32, payload_len)`` from a 12-byte header."""
    if len(header_bytes) != FRAME_HEADER_SIZE:
        raise ValueError(f"expected {FRAME_HEADER_SIZE} header bytes, got {len(header_bytes)}")
    magic, expected_crc, payload_len = FRAME_HEADER_STRUCT.unpack(header_bytes)
    return magic, expected_crc, payload_len


def verify_frame_payload(expected_crc: int, payload: bytes) -> bool:
    """Return True iff ``payload`` matches ``expected_crc``."""
    return compute_crc32(payload) == expected_crc


def read_frame_at(buf: bytes, pos: int) -> tuple[bytes | None, int, str]:
    """Inspect one frame starting at ``pos`` in ``buf``.

    Returns ``(payload, next_pos, status)`` where ``status`` is one of:
    - ``"ok"``: valid complete frame
    - ``"eof"``: exact clean EOF at frame boundary
    - ``"truncated"``: incomplete header or payload at EOF
    - ``"bad_magic"``: header magic mismatch
    - ``"bad_crc"``: payload CRC32 mismatch
    """
    remaining = len(buf) - pos
    if remaining == 0:
        return None, pos, "eof"
    if remaining < FRAME_HEADER_SIZE:
        return None, pos, "truncated"
    magic, expected_crc, payload_len = parse_frame_header(buf[pos : pos + FRAME_HEADER_SIZE])
    if magic != FRAME_MAGIC:
        return None, pos, "bad_magic"
    if payload_len > len(buf) - pos - FRAME_HEADER_SIZE:
        return None, pos, "truncated"
    start = pos + FRAME_HEADER_SIZE
    payload = buf[start : start + payload_len]
    if not verify_frame_payload(expected_crc, payload):
        return None, pos, "bad_crc"
    return payload, start + payload_len, "ok"
