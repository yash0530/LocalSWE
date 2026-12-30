"""HTTP/2 and HPACK error definitions (RFC 7540 §7)."""

from __future__ import annotations

from enum import IntEnum


class ErrorCode(IntEnum):
    NO_ERROR = 0x0
    PROTOCOL_ERROR = 0x1
    INTERNAL_ERROR = 0x2
    FLOW_CONTROL_ERROR = 0x3
    SETTINGS_TIMEOUT = 0x4
    STREAM_CLOSED = 0x5
    FRAME_SIZE_ERROR = 0x6
    REFUSED_STREAM = 0x7
    CANCEL = 0x8
    COMPRESSION_ERROR = 0x9
    CONNECT_ERROR = 0xA
    ENHANCE_YOUR_CALM = 0xB
    INADEQUATE_SECURITY = 0xC
    HTTP_1_1_REQUIRED = 0xD


class H2Error(Exception):
    """Base error for HTTP/2 protocol violations."""

    def __init__(self, code: ErrorCode, message: str = "", stream_id: int | None = None) -> None:
        self.code = ErrorCode(code)
        self.stream_id = stream_id
        super().__init__(message or self.code.name)


class H2ConnectionError(H2Error):
    """Connection-level HTTP/2 error."""

    def __init__(self, code: ErrorCode = ErrorCode.PROTOCOL_ERROR, message: str = "") -> None:
        super().__init__(code, message, stream_id=0)


class H2StreamError(H2Error):
    """Stream-level HTTP/2 error."""

    def __init__(self, code: ErrorCode, stream_id: int, message: str = "") -> None:
        super().__init__(code, message, stream_id=stream_id)


class CompressionError(H2ConnectionError):
    """HPACK or Huffman decoding error (RFC 7541)."""

    def __init__(self, message: str = "compression error") -> None:
        super().__init__(ErrorCode.COMPRESSION_ERROR, message)


class FrameError(H2ConnectionError):
    """Malformed HTTP/2 frame error."""

    def __init__(self, message: str = "frame error", code: ErrorCode = ErrorCode.FRAME_SIZE_ERROR) -> None:
        super().__init__(code, message)


class IncompleteFrameError(ValueError):
    """Raised when a buffer does not yet contain a complete HTTP/2 frame."""
