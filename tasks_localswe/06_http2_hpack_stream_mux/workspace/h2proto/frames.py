"""Starter HTTP/2 binary frame parser/serializer (basic DATA support)."""

from __future__ import annotations

import struct
from dataclasses import dataclass
from enum import IntEnum

from .errors import ErrorCode, H2ConnectionError, IncompleteFrameError

FLAG_END_STREAM = 0x1
FLAG_ACK = 0x1
FLAG_END_HEADERS = 0x4
FLAG_PADDED = 0x8
FLAG_PRIORITY = 0x20


class FrameType(IntEnum):
    DATA = 0x0
    HEADERS = 0x1
    PRIORITY = 0x2
    RST_STREAM = 0x3
    SETTINGS = 0x4
    PUSH_PROMISE = 0x5
    PING = 0x6
    GOAWAY = 0x7
    WINDOW_UPDATE = 0x8
    CONTINUATION = 0x9


class SettingId(IntEnum):
    HEADER_TABLE_SIZE = 0x1
    ENABLE_PUSH = 0x2
    MAX_CONCURRENT_STREAMS = 0x3
    INITIAL_WINDOW_SIZE = 0x4
    MAX_FRAME_SIZE = 0x5
    MAX_HEADER_LIST_SIZE = 0x6


@dataclass
class Frame:
    frame_type: int
    flags: int
    stream_id: int
    payload: bytes = b""


def serialize_frame(frame: Frame) -> bytes:
    length = len(frame.payload)
    header = bytes([(length >> 16) & 0xFF, (length >> 8) & 0xFF, length & 0xFF])
    header += struct.pack("!BBI", int(frame.frame_type), frame.flags & 0xFF, frame.stream_id & 0x7FFFFFFF)
    return header + frame.payload


def parse_frame(data: bytes, offset: int = 0, max_frame_size: int = 16384) -> tuple[Frame, int]:
    if len(data) - offset < 9:
        raise IncompleteFrameError("incomplete frame header")
    length = (data[offset] << 16) | (data[offset + 1] << 8) | data[offset + 2]
    frame_type = data[offset + 3]
    flags = data[offset + 4]
    stream_id = struct.unpack("!I", data[offset + 5 : offset + 9])[0] & 0x7FFFFFFF
    if length > max_frame_size:
        raise H2ConnectionError(ErrorCode.FRAME_SIZE_ERROR, "frame exceeds max_frame_size")
    end = offset + 9 + length
    if len(data) < end:
        raise IncompleteFrameError("incomplete frame payload")
    payload = bytes(data[offset + 9 : end])
    return Frame(frame_type=frame_type, flags=flags, stream_id=stream_id, payload=payload), end
