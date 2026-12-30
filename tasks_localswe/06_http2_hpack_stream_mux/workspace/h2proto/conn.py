"""Starter HTTP/2 connection / stream state machine (stub)."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum

from .errors import ErrorCode, H2ConnectionError
from .frames import Frame

DEFAULT_INITIAL_WINDOW_SIZE = 65535
MAX_WINDOW_SIZE = 0x7FFFFFFF


class StreamState(Enum):
    IDLE = "idle"
    RESERVED_LOCAL = "reserved_local"
    RESERVED_REMOTE = "reserved_remote"
    OPEN = "open"
    HALF_CLOSED_LOCAL = "half_closed_local"
    HALF_CLOSED_REMOTE = "half_closed_remote"
    CLOSED = "closed"


@dataclass
class Stream:
    stream_id: int
    state: StreamState = StreamState.IDLE
    local_window: int = DEFAULT_INITIAL_WINDOW_SIZE
    remote_window: int = DEFAULT_INITIAL_WINDOW_SIZE
    headers: list[tuple[str, str]] = field(default_factory=list)
    data: bytearray = field(default_factory=bytearray)


@dataclass
class HeadersReceived:
    stream_id: int
    headers: list[tuple[str, str]]
    end_stream: bool


@dataclass
class DataReceived:
    stream_id: int
    data: bytes
    end_stream: bool


@dataclass
class StreamReset:
    stream_id: int
    error_code: ErrorCode


@dataclass
class SettingsChanged:
    settings: dict[int, int]
    ack: bool


@dataclass
class PingReceived:
    data: bytes
    ack: bool


@dataclass
class GoAwayReceived:
    last_stream_id: int
    error_code: ErrorCode
    debug_data: bytes


@dataclass
class WindowUpdated:
    stream_id: int
    delta: int


class H2Connection:
    def __init__(self, role: str = "server") -> None:
        self.role = role
        self.streams: dict[int, Stream] = {}
        self.local_window = DEFAULT_INITIAL_WINDOW_SIZE
        self.remote_window = DEFAULT_INITIAL_WINDOW_SIZE
        self.local_settings: dict[int, int] = {}
        self.remote_settings: dict[int, int] = {}
        self.goaway_received = False
        self.last_goaway_stream_id: int | None = None

    def receive_frame(self, frame: Frame) -> list[object]:
        raise H2ConnectionError(ErrorCode.INTERNAL_ERROR, "H2Connection not implemented")

    def receive_bytes(self, data: bytes) -> list[object]:
        raise H2ConnectionError(ErrorCode.INTERNAL_ERROR, "H2Connection not implemented")

    def data_to_send(self) -> bytes:
        return b""

    def send_headers(self, stream_id: int, headers: list[tuple[str | bytes, str | bytes]], end_stream: bool = False, max_frame_size: int | None = None) -> bytes:
        raise NotImplementedError

    def send_data(self, stream_id: int, data: bytes, end_stream: bool = False) -> bytes:
        raise NotImplementedError

    def send_settings(self, settings: dict[int, int]) -> bytes:
        raise NotImplementedError

    def send_window_update(self, stream_id: int, increment: int) -> bytes:
        raise NotImplementedError

    def send_rst_stream(self, stream_id: int, error_code: ErrorCode) -> bytes:
        raise NotImplementedError

    def send_goaway(self, last_stream_id: int, error_code: ErrorCode, debug_data: bytes = b"") -> bytes:
        raise NotImplementedError

    def send_ping(self, data: bytes, ack: bool = False) -> bytes:
        raise NotImplementedError
