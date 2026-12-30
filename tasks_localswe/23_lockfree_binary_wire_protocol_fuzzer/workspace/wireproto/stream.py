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
        self.fatal_error: FatalFramingError | None = None

    @property
    def pending_bytes(self) -> int:
        return len(self._buf)

    def reset(self) -> None:
        self._buf.clear()
        self.fatal_error = None

    def feed(self, chunk: bytes) -> list[Frame]:
        if self.fatal_error is not None:
            raise self.fatal_error
        self._buf.extend(chunk)
        frames: list[Frame] = []
        while self._buf:
            if len(self._buf) < HEADER_SIZE:
                raise FatalFramingError("incomplete frame header")
            _, _, _, length = parse_header(
                self._buf[:HEADER_SIZE], max_frame_size=self.max_frame_size
            )
            total = HEADER_SIZE + length + TRAILER_SIZE
            if len(self._buf) < total:
                break
            raw = bytes(self._buf[:total])
            del self._buf[:total]
            frame = decode_frame(
                raw,
                max_frame_size=self.max_frame_size,
                max_decompressed_size=self.max_decompressed_size,
            )
            frames.append(frame)
        return frames

    def feed_tolerant(self, chunk: bytes) -> tuple[list[Frame], list[ProtocolError]]:
        errors: list[ProtocolError] = []
        frames: list[Frame] = []
        try:
            frames.extend(self.feed(chunk))
        except ProtocolError as exc:
            errors.append(exc)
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
            slot = _StreamSlot(
                recv_window=self.initial_window,
                send_window=self.initial_window,
            )
            self._streams[stream_id] = slot
        return slot

    def send_data(self, stream_id: int, data: bytes, *, end_stream: bool = False) -> list[Frame]:
        if stream_id <= 0 or stream_id > 0xFFFFFFFF:
            raise StreamStateError(f"invalid stream_id: {stream_id}")
        slot = self._get_or_open_stream(stream_id)
        flags = FrameFlag.END_STREAM if end_stream else FrameFlag.NONE
        frame = Frame(
            frame_type=FrameType.DATA,
            stream_id=stream_id,
            payload=data,
            flags=flags,
        )
        self.conn_send_window -= len(data)
        slot.send_window -= len(data)
        if end_stream:
            slot.state = StreamState.CLOSED
        return [frame]

    def grant_credit(self, stream_id: int, delta: int) -> Frame:
        if delta <= 0 or delta > MAX_WINDOW_SIZE:
            raise BackpressureError(f"invalid WINDOW_UPDATE delta: {delta}")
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
            slot = self._get_or_open_stream(sid)
            slot.recv_buf.extend(frame.payload)
            self.conn_recv_window -= len(frame.payload)
            slot.recv_window -= len(frame.payload)
            if frame.flags & FrameFlag.END_STREAM:
                slot.state = StreamState.HALF_CLOSED_REMOTE
        elif ft == FrameType.HEADERS:
            slot = self._get_or_open_stream(sid)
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
                self.conn_send_window += delta
            else:
                slot = self._get_or_open_stream(sid)
                slot.send_window += delta
        elif ft == FrameType.RST_STREAM:
            slot = self._get_or_open_stream(sid)
            slot.state = StreamState.CLOSED
            slot.recv_buf.clear()
        elif ft == FrameType.PING:
            self._control_outbox.append(
                Frame(
                    frame_type=FrameType.PONG,
                    stream_id=0,
                    payload=frame.payload,
                    flags=FrameFlag.ACK,
                )
            )
        elif ft == FrameType.GOAWAY:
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
            data = bytes(slot.recv_buf[:max_bytes])
            del slot.recv_buf[:max_bytes]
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
