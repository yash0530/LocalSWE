"""Binary frame codec, CRC-32C integrity, TLV payloads, and decompression."""
from __future__ import annotations

import struct
import zlib
from collections.abc import Sequence
from dataclasses import dataclass
from enum import IntEnum, IntFlag

from .errors import DecompressionError, FatalFramingError, MalformedFrameError
from .varint import decode_uvarint, encode_uvarint

MAGIC = b"WP"
VERSION = 1
HEADER_FORMAT = "!2sBBBBHII"
HEADER_SIZE = struct.calcsize(HEADER_FORMAT)
TRAILER_FORMAT = "!I"
TRAILER_SIZE = struct.calcsize(TRAILER_FORMAT)
DEFAULT_MAX_FRAME_SIZE = 1024 * 1024
DEFAULT_MAX_DECOMPRESSED_SIZE = 1024 * 1024


class FrameType(IntEnum):
    DATA = 1
    HEADERS = 2
    RST_STREAM = 3
    PING = 4
    PONG = 5
    WINDOW_UPDATE = 6
    GOAWAY = 7


class FrameFlag(IntFlag):
    NONE = 0x00
    END_STREAM = 0x01
    COMPRESSED = 0x02
    ACK = 0x04


_VALID_FLAGS = int(FrameFlag.END_STREAM | FrameFlag.COMPRESSED | FrameFlag.ACK)
_CRC32C_POLY = 0x82F63B78


def _build_crc32c_table() -> list[int]:
    table: list[int] = []
    for i in range(256):
        crc = i
        for _ in range(8):
            if crc & 1:
                crc = (crc >> 1) ^ _CRC32C_POLY
            else:
                crc >>= 1
        table.append(crc)
    return table


_CRC32C_TABLE = _build_crc32c_table()


def crc32c(data: bytes | bytearray | memoryview, initial: int = 0) -> int:
    crc = initial ^ 0xFFFFFFFF
    table = _CRC32C_TABLE
    for b in data:
        crc = table[(crc ^ b) & 0xFF] ^ (crc >> 8)
    return (crc ^ 0xFFFFFFFF) & 0xFFFFFFFF


@dataclass(frozen=True)
class TLVField:
    tag: int
    value: bytes


@dataclass(frozen=True)
class Frame:
    frame_type: FrameType
    stream_id: int
    payload: bytes = b""
    flags: FrameFlag = FrameFlag.NONE


def encode_tlvs(fields: Sequence[TLVField]) -> bytes:
    buf = bytearray()
    for field in fields:
        buf.extend(encode_uvarint(field.tag))
        buf.extend(encode_uvarint(len(field.value)))
        buf.extend(field.value)
    return bytes(buf)


def decode_tlvs(
    data: bytes | bytearray | memoryview,
    *,
    max_fields: int = 1024,
    max_value_size: int = 1024 * 1024,
) -> list[TLVField]:
    view = memoryview(data)
    offset = 0
    fields: list[TLVField] = []
    while offset < len(view):
        tag, offset = decode_uvarint(view, offset)
        length, offset = decode_uvarint(view, offset)
        if offset + length > len(view):
            raise MalformedFrameError("truncated TLV value")
        fields.append(TLVField(tag=tag, value=bytes(view[offset : offset + length])))
        offset += length
    return fields


def decompress_bounded(data: bytes | bytearray | memoryview, max_output: int) -> bytes:
    if max_output < 0:
        raise ValueError("max_output must be non-negative")
    try:
        out = zlib.decompress(bytes(data))
    except zlib.error as exc:
        raise DecompressionError(f"invalid zlib payload: {exc}") from exc
    if len(out) > max_output:
        raise DecompressionError("decompressed payload exceeds max_output")
    return out


def validate_stream_id(frame_type: FrameType, stream_id: int) -> None:
    if frame_type in (FrameType.PING, FrameType.PONG, FrameType.GOAWAY):
        if stream_id != 0:
            raise MalformedFrameError(f"{frame_type.name} requires stream_id == 0")
    elif frame_type in (FrameType.DATA, FrameType.HEADERS, FrameType.RST_STREAM):
        if stream_id == 0:
            raise MalformedFrameError(f"{frame_type.name} requires stream_id > 0")


def encode_frame(
    frame: Frame,
    *,
    max_frame_size: int = DEFAULT_MAX_FRAME_SIZE,
    compress: bool = False,
) -> bytes:
    if frame.stream_id < 0 or frame.stream_id > 0xFFFFFFFF:
        raise ValueError(f"stream_id {frame.stream_id} out of uint32 range")
    flags = FrameFlag(frame.flags)
    if int(flags) & ~_VALID_FLAGS:
        raise ValueError(f"invalid reserved flags: {int(flags):#x}")
    validate_stream_id(frame.frame_type, frame.stream_id)
    wire_payload = frame.payload
    if compress or (flags & FrameFlag.COMPRESSED):
        wire_payload = zlib.compress(frame.payload)
        flags |= FrameFlag.COMPRESSED
    if len(wire_payload) > max_frame_size:
        raise ValueError(f"frame payload size {len(wire_payload)} exceeds {max_frame_size}")
    header = struct.pack(
        HEADER_FORMAT,
        MAGIC,
        VERSION,
        int(frame.frame_type),
        int(flags),
        0,
        0,
        frame.stream_id,
        len(wire_payload),
    )
    body = header + wire_payload
    checksum = crc32c(body)
    return body + struct.pack(TRAILER_FORMAT, checksum)


def parse_header(
    header_bytes: bytes | bytearray | memoryview,
    *,
    max_frame_size: int = DEFAULT_MAX_FRAME_SIZE,
) -> tuple[FrameType, FrameFlag, int, int]:
    if len(header_bytes) != HEADER_SIZE:
        raise FatalFramingError("invalid header length")
    magic, version, raw_type, raw_flags, reserved, hdr_reserved, stream_id, length = struct.unpack(
        HEADER_FORMAT, header_bytes
    )
    if magic != MAGIC:
        raise FatalFramingError(f"bad frame magic: {magic!r}")
    if version != VERSION:
        raise FatalFramingError(f"unsupported protocol version: {version}")
    try:
        frame_type = FrameType(raw_type)
    except ValueError as exc:
        raise FatalFramingError(f"unknown frame type: {raw_type}") from exc
    if length > max_frame_size:
        raise FatalFramingError(f"frame length {length} exceeds max {max_frame_size}")
    return frame_type, FrameFlag(raw_flags), stream_id, length


def decode_frame(
    raw: bytes | bytearray | memoryview,
    *,
    max_frame_size: int = DEFAULT_MAX_FRAME_SIZE,
    max_decompressed_size: int = DEFAULT_MAX_DECOMPRESSED_SIZE,
) -> Frame:
    if len(raw) < HEADER_SIZE + TRAILER_SIZE:
        raise FatalFramingError("frame shorter than header + trailer")
    frame_type, flags, stream_id, length = parse_header(
        raw[:HEADER_SIZE], max_frame_size=max_frame_size
    )
    expected = HEADER_SIZE + length + TRAILER_SIZE
    if len(raw) != expected:
        raise FatalFramingError(f"frame size mismatch: got {len(raw)}, expected {expected}")
    payload_end = HEADER_SIZE + length
    wire_payload = bytes(raw[HEADER_SIZE:payload_end])
    (wire_crc,) = struct.unpack(TRAILER_FORMAT, raw[payload_end:expected])
    calc_crc = crc32c(raw[:payload_end])
    if wire_crc != calc_crc:
        raise MalformedFrameError(
            f"CRC32C mismatch: wire={wire_crc:#010x}, computed={calc_crc:#010x}"
        )
    validate_stream_id(frame_type, stream_id)
    if flags & FrameFlag.COMPRESSED:
        payload = decompress_bounded(wire_payload, max_decompressed_size)
    else:
        payload = wire_payload
    return Frame(frame_type=frame_type, stream_id=stream_id, payload=payload, flags=flags)
