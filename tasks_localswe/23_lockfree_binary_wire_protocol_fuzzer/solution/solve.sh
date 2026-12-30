#!/usr/bin/env bash
set -euo pipefail

WORK="${M5_WORKSPACE:-$(pwd)}"
cd "$WORK"

cat <<'EOF' > wireproto/varint.py
"""Unsigned and ZigZag signed LEB128 varint codec with strict canonical checks."""
from __future__ import annotations

from .errors import VarintError


def encode_uvarint(value: int, max_bits: int = 64) -> bytes:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError("value must be an int")
    if max_bits <= 0:
        raise ValueError("max_bits must be positive")
    if value < 0 or value >= (1 << max_bits):
        raise ValueError(f"uvarint value {value} out of range [0, 2^{max_bits} - 1]")
    out = bytearray()
    while True:
        byte = value & 0x7F
        value >>= 7
        if value:
            out.append(byte | 0x80)
        else:
            out.append(byte)
            break
    return bytes(out)


def decode_uvarint(
    data: bytes | bytearray | memoryview,
    offset: int = 0,
    max_bits: int = 64,
) -> tuple[int, int]:
    if max_bits <= 0:
        raise ValueError("max_bits must be positive")
    view = memoryview(data)
    if offset < 0 or offset >= len(view):
        raise VarintError("truncated varint")
    max_bytes = (max_bits + 6) // 7
    result = 0
    shift = 0
    pos = offset
    length = len(view)
    count = 0
    while pos < length:
        byte = view[pos]
        pos += 1
        count += 1
        if count > max_bytes:
            raise VarintError(f"varint exceeds {max_bits}-bit limit")
        payload = byte & 0x7F
        is_last = (byte & 0x80) == 0
        if is_last:
            # Non-minimal (overlong) encoding: multi-byte varint ending in 0x00.
            if count > 1 and payload == 0:
                raise VarintError("non-minimal (overlong) varint encoding")
            if shift + 7 > max_bits:
                rem_bits = max_bits - shift
                if payload >= (1 << rem_bits):
                    raise VarintError(f"varint overflow beyond {max_bits} bits")
            result |= payload << shift
            return result, pos
        result |= payload << shift
        shift += 7
    raise VarintError("truncated varint")


def zigzag_encode(value: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError("value must be an int")
    if value < -(1 << 63) or value >= (1 << 63):
        raise ValueError(f"signed int64 value {value} out of range")
    return (value << 1) ^ (value >> 63)


def zigzag_decode(raw: int) -> int:
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise TypeError("raw must be an int")
    if raw < 0 or raw >= (1 << 64):
        raise ValueError(f"zigzag raw value {raw} out of uint64 range")
    return (raw >> 1) ^ -(raw & 1)


def encode_svarint(value: int) -> bytes:
    return encode_uvarint(zigzag_encode(value), max_bits=64)


def decode_svarint(
    data: bytes | bytearray | memoryview,
    offset: int = 0,
) -> tuple[int, int]:
    raw, next_offset = decode_uvarint(data, offset, max_bits=64)
    return zigzag_decode(raw), next_offset
EOF

cat <<'EOF' > wireproto/codec.py
"""Binary frame codec, CRC-32C integrity, TLV payloads, and bounded decompression."""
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


def _build_crc32c_table() -> tuple[int, ...]:
    table: list[int] = []
    for i in range(256):
        crc = i
        for _ in range(8):
            if crc & 1:
                crc = (crc >> 1) ^ _CRC32C_POLY
            else:
                crc >>= 1
        table.append(crc)
    return tuple(table)


_CRC32C_TABLE = _build_crc32c_table()


def crc32c(data: bytes | bytearray | memoryview, initial: int = 0) -> int:
    crc = (initial ^ 0xFFFFFFFF) & 0xFFFFFFFF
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
        if not isinstance(field.value, (bytes, bytearray, memoryview)):
            raise TypeError("TLV value must be bytes-like")
        buf.extend(encode_uvarint(field.tag, max_bits=64))
        buf.extend(encode_uvarint(len(field.value), max_bits=64))
        buf.extend(field.value)
    return bytes(buf)


def decode_tlvs(
    data: bytes | bytearray | memoryview,
    *,
    max_fields: int = 1024,
    max_value_size: int = 1024 * 1024,
) -> list[TLVField]:
    if max_fields < 0 or max_value_size < 0:
        raise ValueError("limits must be non-negative")
    view = memoryview(data)
    total_len = len(view)
    offset = 0
    fields: list[TLVField] = []
    while offset < total_len:
        if len(fields) >= max_fields:
            raise MalformedFrameError(f"TLV field count exceeds max_fields={max_fields}")
        tag, offset = decode_uvarint(view, offset, max_bits=64)
        length, offset = decode_uvarint(view, offset, max_bits=64)
        if length > max_value_size:
            raise MalformedFrameError(
                f"TLV value size {length} exceeds max_value_size={max_value_size}"
            )
        remaining = total_len - offset
        if length > remaining:
            raise MalformedFrameError("truncated TLV value")
        fields.append(TLVField(tag=tag, value=bytes(view[offset : offset + length])))
        offset += length
    return fields


def decompress_bounded(data: bytes | bytearray | memoryview, max_output: int) -> bytes:
    if max_output < 0:
        raise ValueError("max_output must be non-negative")
    view = memoryview(data)
    if len(view) == 0:
        raise DecompressionError("empty compressed payload")
    dec = zlib.decompressobj()
    chunks: list[bytes] = []
    total_out = 0
    pos = 0
    in_chunk_size = 4096
    try:
        while pos < len(view):
            end = min(pos + in_chunk_size, len(view))
            chunk_in = bytes(view[pos:end])
            pos = end
            while chunk_in:
                remaining = max_output - total_out
                if remaining < 0:
                    raise DecompressionError(
                        f"decompressed payload exceeds max_output={max_output}"
                    )
                piece = dec.decompress(chunk_in, remaining + 1)
                total_out += len(piece)
                if total_out > max_output:
                    raise DecompressionError(
                        f"decompressed payload exceeds max_output={max_output}"
                    )
                if piece:
                    chunks.append(piece)
                chunk_in = dec.unconsumed_tail
                if dec.eof:
                    if dec.unused_data or pos < len(view):
                        raise DecompressionError("trailing data after zlib stream")
                    return b"".join(chunks)
                if chunk_in and total_out >= max_output:
                    raise DecompressionError(
                        f"decompressed payload exceeds max_output={max_output}"
                    )
        if not dec.eof:
            remaining = max_output - total_out
            tail = dec.flush(max(1, remaining + 1))
            total_out += len(tail)
            if total_out > max_output:
                raise DecompressionError(
                    f"decompressed payload exceeds max_output={max_output}"
                )
            if tail:
                chunks.append(tail)
        if not dec.eof:
            raise DecompressionError("truncated zlib stream")
        if dec.unused_data:
            raise DecompressionError("trailing data after zlib stream")
    except zlib.error as exc:
        raise DecompressionError(f"invalid zlib payload: {exc}") from exc
    return b"".join(chunks)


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
    if not isinstance(frame.frame_type, FrameType):
        frame_type = FrameType(frame.frame_type)
    else:
        frame_type = frame.frame_type
    if frame.stream_id < 0 or frame.stream_id > 0xFFFFFFFF:
        raise ValueError(f"stream_id {frame.stream_id} out of uint32 range")
    raw_flags = int(frame.flags)
    if raw_flags & ~_VALID_FLAGS:
        raise ValueError(f"invalid reserved flags: {raw_flags:#x}")
    flags = FrameFlag(raw_flags)
    validate_stream_id(frame_type, frame.stream_id)
    wire_payload = bytes(frame.payload)
    if compress or (flags & FrameFlag.COMPRESSED):
        wire_payload = zlib.compress(wire_payload)
        flags |= FrameFlag.COMPRESSED
    if len(wire_payload) > max_frame_size:
        raise ValueError(f"frame payload size {len(wire_payload)} exceeds {max_frame_size}")
    header = struct.pack(
        HEADER_FORMAT,
        MAGIC,
        VERSION,
        int(frame_type),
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
    if raw_flags & ~_VALID_FLAGS:
        raise FatalFramingError(f"non-zero reserved flag bits: {raw_flags:#x}")
    if reserved != 0 or hdr_reserved != 0:
        raise FatalFramingError(
            f"non-zero reserved header bytes: reserved={reserved}, hdr_reserved={hdr_reserved}"
        )
    if length > max_frame_size:
        raise FatalFramingError(f"frame length {length} exceeds max {max_frame_size}")
    return frame_type, FrameFlag(raw_flags), stream_id, length


def decode_frame(
    raw: bytes | bytearray | memoryview,
    *,
    max_frame_size: int = DEFAULT_MAX_FRAME_SIZE,
    max_decompressed_size: int = DEFAULT_MAX_DECOMPRESSED_SIZE,
) -> Frame:
    view = memoryview(raw)
    if len(view) < HEADER_SIZE + TRAILER_SIZE:
        raise FatalFramingError("frame shorter than header + trailer")
    frame_type, flags, stream_id, length = parse_header(
        view[:HEADER_SIZE], max_frame_size=max_frame_size
    )
    expected = HEADER_SIZE + length + TRAILER_SIZE
    if len(view) != expected:
        raise FatalFramingError(f"frame size mismatch: got {len(view)}, expected {expected}")
    payload_end = HEADER_SIZE + length
    (wire_crc,) = struct.unpack(TRAILER_FORMAT, view[payload_end:expected])
    calc_crc = crc32c(view[:payload_end])
    if wire_crc != calc_crc:
        raise MalformedFrameError(
            f"CRC32C mismatch: wire={wire_crc:#010x}, computed={calc_crc:#010x}"
        )
    validate_stream_id(frame_type, stream_id)
    wire_payload = view[HEADER_SIZE:payload_end]
    if flags & FrameFlag.COMPRESSED:
        payload = decompress_bounded(wire_payload, max_decompressed_size)
    else:
        payload = bytes(wire_payload)
    return Frame(frame_type=frame_type, stream_id=stream_id, payload=payload, flags=flags)
EOF

cat <<'EOF' > wireproto/stream.py
"""Streaming incremental decoder and multiplexed credit-based session."""
from __future__ import annotations

import struct
from dataclasses import dataclass, field
from enum import Enum

from .codec import (
    DEFAULT_MAX_DECOMPRESSED_SIZE,
    DEFAULT_MAX_FRAME_SIZE,
    HEADER_SIZE,
    TRAILER_SIZE,
    Frame,
    FrameFlag,
    FrameType,
    decode_frame,
    parse_header,
)
from .errors import (
    BackpressureError,
    FatalFramingError,
    MalformedFrameError,
    ProtocolError,
    StreamStateError,
)

MAX_WINDOW_SIZE = 0x7FFFFFFF


class StreamState(Enum):
    OPEN = "open"
    HALF_CLOSED_REMOTE = "half_closed_remote"
    CLOSED = "closed"


class StreamDecoder:
    def __init__(
        self,
        *,
        max_frame_size: int = DEFAULT_MAX_FRAME_SIZE,
        max_decompressed_size: int = DEFAULT_MAX_DECOMPRESSED_SIZE,
    ) -> None:
        self.max_frame_size = max_frame_size
        self.max_decompressed_size = max_decompressed_size
        self._buf = bytearray()
        self._pos = 0
        self.fatal_error: FatalFramingError | None = None

    @property
    def pending_bytes(self) -> int:
        return len(self._buf) - self._pos

    def reset(self) -> None:
        self._buf.clear()
        self._pos = 0
        self.fatal_error = None

    def _compact(self) -> None:
        if self._pos >= len(self._buf):
            self._buf.clear()
            self._pos = 0
        elif self._pos >= 4096 and self._pos * 2 >= len(self._buf):
            del self._buf[: self._pos]
            self._pos = 0

    def _latch_fatal(self, exc: FatalFramingError) -> FatalFramingError:
        self.fatal_error = exc
        self._buf.clear()
        self._pos = 0
        return exc

    def _decode_one(self) -> Frame | None:
        pending = len(self._buf) - self._pos
        if pending < HEADER_SIZE:
            return None
        header_bytes = bytes(self._buf[self._pos : self._pos + HEADER_SIZE])
        try:
            _, _, _, length = parse_header(
                header_bytes,
                max_frame_size=self.max_frame_size,
            )
        except FatalFramingError as exc:
            raise self._latch_fatal(exc) from exc
        total = HEADER_SIZE + length + TRAILER_SIZE
        if pending < total:
            return None
        raw = bytes(self._buf[self._pos : self._pos + total])
        # Advance cursor before validating payload/CRC so recoverable errors stay in sync.
        self._pos += total
        self._compact()
        try:
            return decode_frame(
                raw,
                max_frame_size=self.max_frame_size,
                max_decompressed_size=self.max_decompressed_size,
            )
        except FatalFramingError as exc:
            raise self._latch_fatal(exc) from exc

    def feed(self, chunk: bytes) -> list[Frame]:
        if self.fatal_error is not None:
            raise self.fatal_error
        if chunk:
            self._buf.extend(chunk)
        frames: list[Frame] = []
        while True:
            frame = self._decode_one()
            if frame is None:
                break
            frames.append(frame)
        return frames

    def feed_tolerant(self, chunk: bytes) -> tuple[list[Frame], list[ProtocolError]]:
        frames: list[Frame] = []
        errors: list[ProtocolError] = []
        if self.fatal_error is not None:
            errors.append(self.fatal_error)
            return frames, errors
        if chunk:
            self._buf.extend(chunk)
        while True:
            try:
                frame = self._decode_one()
            except FatalFramingError as exc:
                errors.append(exc)
                break
            except MalformedFrameError as exc:
                errors.append(exc)
                continue
            if frame is None:
                break
            frames.append(frame)
        return frames, errors


@dataclass
class _StreamSlot:
    state: StreamState = StreamState.OPEN
    recv_buf: bytearray = field(default_factory=bytearray)
    recv_window: int = 65536
    send_window: int = 65536
    headers: list[bytes] = field(default_factory=list)


class MultiplexedSession:
    def __init__(
        self,
        *,
        initial_window: int = 65536,
        max_concurrent_streams: int = 128,
        max_frame_size: int = DEFAULT_MAX_FRAME_SIZE,
        max_decompressed_size: int = DEFAULT_MAX_DECOMPRESSED_SIZE,
    ) -> None:
        if initial_window <= 0 or initial_window > MAX_WINDOW_SIZE:
            raise ValueError("initial_window out of valid range")
        if max_concurrent_streams <= 0:
            raise ValueError("max_concurrent_streams must be > 0")
        self.initial_window = initial_window
        self.max_concurrent_streams = max_concurrent_streams
        self.max_frame_size = max_frame_size
        self.decoder = StreamDecoder(
            max_frame_size=max_frame_size,
            max_decompressed_size=max_decompressed_size,
        )
        self.conn_recv_window = initial_window
        self.conn_send_window = initial_window
        self._streams: dict[int, _StreamSlot] = {}
        self._control_outbox: list[Frame] = []
        self.goaway_received = False
        self.last_stream_id = 0

    def _get_or_open_stream(self, stream_id: int) -> _StreamSlot:
        slot = self._streams.get(stream_id)
        if slot is None:
            if self.active_streams >= self.max_concurrent_streams:
                raise StreamStateError(
                    f"max_concurrent_streams ({self.max_concurrent_streams}) exceeded"
                )
            slot = _StreamSlot(
                recv_window=self.initial_window,
                send_window=self.initial_window,
            )
            self._streams[stream_id] = slot
        return slot

    def send_data(self, stream_id: int, data: bytes, *, end_stream: bool = False) -> list[Frame]:
        if stream_id <= 0 or stream_id > 0xFFFFFFFF:
            raise StreamStateError(f"invalid stream_id: {stream_id}")
        slot = self._streams.get(stream_id)
        if slot is None:
            if self.active_streams >= self.max_concurrent_streams:
                raise StreamStateError(
                    f"max_concurrent_streams ({self.max_concurrent_streams}) exceeded"
                )
            avail_stream_win = self.initial_window
        else:
            if slot.state == StreamState.CLOSED:
                raise StreamStateError(f"stream {stream_id} is closed")
            avail_stream_win = slot.send_window
        n = len(data)
        if n > self.conn_send_window or n > avail_stream_win:
            raise BackpressureError(
                f"insufficient send credit for stream {stream_id}: need {n}, "
                f"conn={self.conn_send_window}, stream={avail_stream_win}"
            )
        if slot is None:
            slot = self._get_or_open_stream(stream_id)
        frames: list[Frame] = []
        if n == 0:
            flags = FrameFlag.END_STREAM if end_stream else FrameFlag.NONE
            frames.append(
                Frame(
                    frame_type=FrameType.DATA,
                    stream_id=stream_id,
                    payload=b"",
                    flags=flags,
                )
            )
        else:
            offset = 0
            while offset < n:
                end = min(offset + self.max_frame_size, n)
                is_last = end == n
                flags = FrameFlag.END_STREAM if (end_stream and is_last) else FrameFlag.NONE
                frames.append(
                    Frame(
                        frame_type=FrameType.DATA,
                        stream_id=stream_id,
                        payload=bytes(data[offset:end]),
                        flags=flags,
                    )
                )
                offset = end
        self.conn_send_window -= n
        slot.send_window -= n
        if end_stream:
            slot.state = StreamState.CLOSED
        return frames

    def grant_credit(self, stream_id: int, delta: int) -> Frame:
        if stream_id < 0 or stream_id > 0xFFFFFFFF:
            raise StreamStateError(f"invalid stream_id: {stream_id}")
        if isinstance(delta, bool) or not isinstance(delta, int):
            raise TypeError("delta must be an int")
        if delta <= 0 or delta > MAX_WINDOW_SIZE:
            raise BackpressureError(f"invalid WINDOW_UPDATE delta: {delta}")
        if stream_id == 0:
            if self.conn_recv_window + delta > MAX_WINDOW_SIZE:
                raise BackpressureError("connection receive window overflow")
            self.conn_recv_window += delta
        else:
            slot = self._streams.get(stream_id)
            if slot is None:
                raise StreamStateError(f"unknown stream_id: {stream_id}")
            if slot.recv_window + delta > MAX_WINDOW_SIZE:
                raise BackpressureError(f"stream {stream_id} receive window overflow")
            slot.recv_window += delta
        return Frame(
            frame_type=FrameType.WINDOW_UPDATE,
            stream_id=stream_id,
            payload=struct.pack("!I", delta),
        )

    def receive_bytes(self, chunk: bytes) -> list[Frame]:
        frames = self.decoder.feed(chunk)
        for frame in frames:
            self.receive_frame(frame)
        return frames

    def receive_frame(self, frame: Frame) -> None:
        ft = frame.frame_type
        sid = frame.stream_id
        if ft == FrameType.DATA:
            if sid <= 0:
                raise MalformedFrameError("DATA requires stream_id > 0")
            slot = self._streams.get(sid)
            if slot is None:
                slot = self._get_or_open_stream(sid)
            elif slot.state in (StreamState.HALF_CLOSED_REMOTE, StreamState.CLOSED):
                raise StreamStateError(f"DATA received on {slot.state.value} stream {sid}")
            n = len(frame.payload)
            if n > self.conn_recv_window or n > slot.recv_window:
                raise BackpressureError(
                    f"receive window exceeded on stream {sid}: got {n}, "
                    f"conn={self.conn_recv_window}, stream={slot.recv_window}"
                )
            slot.recv_buf.extend(frame.payload)
            self.conn_recv_window -= n
            slot.recv_window -= n
            if frame.flags & FrameFlag.END_STREAM:
                slot.state = StreamState.HALF_CLOSED_REMOTE
        elif ft == FrameType.HEADERS:
            if sid <= 0:
                raise MalformedFrameError("HEADERS requires stream_id > 0")
            slot = self._streams.get(sid)
            if slot is None:
                slot = self._get_or_open_stream(sid)
            elif slot.state in (StreamState.HALF_CLOSED_REMOTE, StreamState.CLOSED):
                raise StreamStateError(f"HEADERS received on {slot.state.value} stream {sid}")
            slot.headers.append(frame.payload)
            if frame.flags & FrameFlag.END_STREAM:
                slot.state = StreamState.HALF_CLOSED_REMOTE
        elif ft == FrameType.WINDOW_UPDATE:
            if len(frame.payload) != 4:
                raise MalformedFrameError("WINDOW_UPDATE payload must be 4 bytes")
            (delta,) = struct.unpack("!I", frame.payload)
            if delta == 0:
                raise MalformedFrameError("WINDOW_UPDATE delta must be > 0")
            if sid == 0:
                if self.conn_send_window + delta > MAX_WINDOW_SIZE:
                    raise BackpressureError("connection send window overflow")
                self.conn_send_window += delta
            else:
                slot = self._streams.get(sid)
                if slot is None:
                    slot = self._get_or_open_stream(sid)
                if slot.send_window + delta > MAX_WINDOW_SIZE:
                    raise BackpressureError(f"stream {sid} send window overflow")
                slot.send_window += delta
        elif ft == FrameType.RST_STREAM:
            if sid <= 0:
                raise MalformedFrameError("RST_STREAM requires stream_id > 0")
            slot = self._streams.get(sid)
            if slot is not None:
                slot.state = StreamState.CLOSED
                slot.recv_buf.clear()
        elif ft == FrameType.PING:
            if sid != 0:
                raise MalformedFrameError("PING requires stream_id == 0")
            if not (frame.flags & FrameFlag.ACK):
                self._control_outbox.append(
                    Frame(
                        frame_type=FrameType.PONG,
                        stream_id=0,
                        payload=frame.payload,
                        flags=FrameFlag.ACK,
                    )
                )
        elif ft == FrameType.PONG:
            if sid != 0:
                raise MalformedFrameError("PONG requires stream_id == 0")
        elif ft == FrameType.GOAWAY:
            if sid != 0:
                raise MalformedFrameError("GOAWAY requires stream_id == 0")
            self.goaway_received = True
            if len(frame.payload) >= 4:
                (self.last_stream_id,) = struct.unpack("!I", frame.payload[:4])

    def read_stream(self, stream_id: int, max_bytes: int | None = None) -> tuple[bytes, bool]:
        slot = self._streams.get(stream_id)
        if slot is None:
            raise StreamStateError(f"unknown stream_id: {stream_id}")
        if max_bytes is None or max_bytes >= len(slot.recv_buf):
            data = bytes(slot.recv_buf)
            slot.recv_buf.clear()
        else:
            if max_bytes < 0:
                raise ValueError("max_bytes must be non-negative")
            data = bytes(slot.recv_buf[:max_bytes])
            del slot.recv_buf[:max_bytes]
        consumed = len(data)
        if consumed > 0:
            new_conn = min(MAX_WINDOW_SIZE, self.conn_recv_window + consumed)
            conn_delta = new_conn - self.conn_recv_window
            self.conn_recv_window = new_conn
            if conn_delta > 0:
                self._control_outbox.append(
                    Frame(
                        frame_type=FrameType.WINDOW_UPDATE,
                        stream_id=0,
                        payload=struct.pack("!I", conn_delta),
                    )
                )
            if slot.state == StreamState.OPEN:
                new_stream = min(MAX_WINDOW_SIZE, slot.recv_window + consumed)
                stream_delta = new_stream - slot.recv_window
                slot.recv_window = new_stream
                if stream_delta > 0:
                    self._control_outbox.append(
                        Frame(
                            frame_type=FrameType.WINDOW_UPDATE,
                            stream_id=stream_id,
                            payload=struct.pack("!I", stream_delta),
                        )
                    )
        eof = slot.state in (StreamState.HALF_CLOSED_REMOTE, StreamState.CLOSED) and not slot.recv_buf
        return data, eof

    def close_stream(self, stream_id: int) -> None:
        self._streams.pop(stream_id, None)

    def drain_control_frames(self) -> list[Frame]:
        out = self._control_outbox
        self._control_outbox = []
        return out

    def stream_state(self, stream_id: int) -> StreamState:
        slot = self._streams.get(stream_id)
        if slot is None:
            raise StreamStateError(f"unknown stream_id: {stream_id}")
        return slot.state

    @property
    def active_streams(self) -> int:
        return sum(1 for s in self._streams.values() if s.state != StreamState.CLOSED)
EOF

cat <<'EOF' > wireproto/pool.py
"""Thread-safe fair connection pool using per-tenant Start-Time Fair Queueing."""
from __future__ import annotations

import threading
import time
from collections import deque
from dataclasses import dataclass, field

from .errors import PoolExhaustedError


@dataclass
class _Waiter:
    tenant_id: str
    request_id: str
    seq: int
    event: threading.Event | None = None
    assigned: list[str | None] = field(default_factory=list)
    cancelled: bool = False


class ConnectionPool:
    def __init__(
        self,
        max_connections: int,
        *,
        max_queue_size: int = 1024,
        max_per_tenant: int | None = None,
    ) -> None:
        if max_connections <= 0:
            raise ValueError("max_connections must be > 0")
        if max_queue_size < 0:
            raise ValueError("max_queue_size must be >= 0")
        if max_per_tenant is not None and max_per_tenant <= 0:
            raise ValueError("max_per_tenant must be > 0")
        self.max_connections = max_connections
        self.max_queue_size = max_queue_size
        self.max_per_tenant = max_per_tenant
        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)
        self._idle: deque[str] = deque(f"conn-{i}" for i in range(max_connections))
        self._in_use: dict[str, str] = {}
        self._tenant_active: dict[str, int] = {}
        self._tenant_queues: dict[str, deque[_Waiter]] = {}
        self._tenant_tag: dict[str, int] = {}
        self._global_min_tag: int = 0
        self._queued_total: int = 0
        self._seq: int = 0
        self._granted: dict[str, int] = {}

    @property
    def active_count(self) -> int:
        with self._lock:
            return len(self._in_use)

    @property
    def idle_count(self) -> int:
        with self._lock:
            return len(self._idle)

    @property
    def queued_count(self) -> int:
        with self._lock:
            return self._queued_total

    def _next_seq(self) -> int:
        self._seq += 1
        return self._seq

    def _tenant_eligible(self, tenant_id: str) -> bool:
        if self.max_per_tenant is None:
            return True
        return self._tenant_active.get(tenant_id, 0) < self.max_per_tenant

    def _record_grant(self, tenant_id: str, conn_id: str, *, from_queue: bool) -> None:
        self._in_use[conn_id] = tenant_id
        self._tenant_active[tenant_id] = self._tenant_active.get(tenant_id, 0) + 1
        self._granted[tenant_id] = self._granted.get(tenant_id, 0) + 1
        cur_tag = max(self._tenant_tag.get(tenant_id, 0), self._global_min_tag)
        if from_queue:
            self._global_min_tag = max(self._global_min_tag, cur_tag)
        self._tenant_tag[tenant_id] = cur_tag + 1

    def _enqueue_locked(self, waiter: _Waiter) -> None:
        if self._queued_total >= self.max_queue_size:
            raise PoolExhaustedError("connection pool queue full")
        q = self._tenant_queues.get(waiter.tenant_id)
        if q is None:
            q = deque()
            self._tenant_queues[waiter.tenant_id] = q
            self._tenant_tag[waiter.tenant_id] = max(
                self._tenant_tag.get(waiter.tenant_id, 0), self._global_min_tag
            )
        q.append(waiter)
        self._queued_total += 1

    def _pop_fairest_waiter_locked(self) -> _Waiter | None:
        best_tenant: str | None = None
        best_key: tuple[int, int] | None = None
        empty_tenants: list[str] = []
        for tenant_id, q in self._tenant_queues.items():
            while q and q[0].cancelled:
                q.popleft()
            if not q:
                empty_tenants.append(tenant_id)
                continue
            if not self._tenant_eligible(tenant_id):
                continue
            key = (self._tenant_tag.get(tenant_id, self._global_min_tag), q[0].seq)
            if best_key is None or key < best_key:
                best_key = key
                best_tenant = tenant_id
        for t in empty_tenants:
            del self._tenant_queues[t]
        if best_tenant is None:
            return None
        q = self._tenant_queues[best_tenant]
        waiter = q.popleft()
        self._queued_total -= 1
        if not q:
            del self._tenant_queues[best_tenant]
        return waiter

    def _can_take_idle_now_locked(self, tenant_id: str) -> bool:
        if not self._idle or not self._tenant_eligible(tenant_id):
            return False
        # Do not let a new caller barge ahead of an already-eligible queued waiter.
        if self._tenant_queues.get(tenant_id):
            return False
        my_tag = max(self._tenant_tag.get(tenant_id, 0), self._global_min_tag)
        for other_t, q in self._tenant_queues.items():
            if not q or not self._tenant_eligible(other_t):
                continue
            if self._tenant_tag.get(other_t, self._global_min_tag) <= my_tag:
                return False
        return True

    def request(self, tenant_id: str, request_id: str | None = None) -> str | None:
        with self._cond:
            seq = self._next_seq()
            rid = request_id if request_id is not None else f"req-{seq}"
            if self._can_take_idle_now_locked(tenant_id):
                conn_id = self._idle.popleft()
                self._record_grant(tenant_id, conn_id, from_queue=False)
                return conn_id
            waiter = _Waiter(tenant_id=tenant_id, request_id=rid, seq=seq)
            self._enqueue_locked(waiter)
            return None

    def release(self, conn_id: str) -> tuple[str, str] | None:
        with self._cond:
            if conn_id not in self._in_use:
                raise ValueError(f"connection {conn_id} is not in use")
            old_tenant = self._in_use.pop(conn_id)
            remaining = self._tenant_active.get(old_tenant, 1) - 1
            if remaining <= 0:
                self._tenant_active.pop(old_tenant, None)
            else:
                self._tenant_active[old_tenant] = remaining
            waiter = self._pop_fairest_waiter_locked()
            if waiter is not None:
                self._record_grant(waiter.tenant_id, conn_id, from_queue=True)
                if waiter.event is not None:
                    waiter.assigned.append(conn_id)
                    waiter.event.set()
                self._cond.notify_all()
                return (waiter.tenant_id, waiter.request_id)
            self._idle.append(conn_id)
            self._cond.notify_all()
            return None

    def acquire(self, tenant_id: str, timeout: float = 1.0) -> str:
        deadline = time.monotonic() + timeout
        with self._cond:
            if self._can_take_idle_now_locked(tenant_id):
                conn_id = self._idle.popleft()
                self._record_grant(tenant_id, conn_id, from_queue=False)
                return conn_id
            seq = self._next_seq()
            event = threading.Event()
            waiter = _Waiter(
                tenant_id=tenant_id,
                request_id=f"req-{seq}",
                seq=seq,
                event=event,
            )
            self._enqueue_locked(waiter)
            while True:
                if waiter.assigned:
                    return waiter.assigned[0]  # type: ignore[return-value]
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    if waiter.assigned:
                        return waiter.assigned[0]  # type: ignore[return-value]
                    if not waiter.cancelled:
                        waiter.cancelled = True
                        self._queued_total -= 1
                        q = self._tenant_queues.get(tenant_id)
                        if q is not None:
                            try:
                                q.remove(waiter)
                            except ValueError:
                                pass
                            if not q:
                                del self._tenant_queues[tenant_id]
                    raise PoolExhaustedError("acquire timed out")
                self._cond.wait(timeout=remaining)

    def stats(self) -> dict:
        with self._lock:
            return {
                "active": len(self._in_use),
                "idle": len(self._idle),
                "queued": self._queued_total,
                "active_by_tenant": dict(self._tenant_active),
                "granted_by_tenant": dict(self._granted),
            }
EOF
