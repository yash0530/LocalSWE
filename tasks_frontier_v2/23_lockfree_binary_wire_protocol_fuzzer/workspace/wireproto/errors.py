"""Exception hierarchy for the wireproto binary RPC/TLV protocol."""


class ProtocolError(Exception):
    """Base exception for all wire protocol errors."""


class FatalFramingError(ProtocolError):
    """Unrecoverable framing error; decoder cannot continue without reset."""


class MalformedFrameError(ProtocolError):
    """Recoverable error scoped to a single frame or payload."""


class VarintError(MalformedFrameError):
    """Invalid, truncated, non-minimal, or overflowing LEB128 varint."""


class DecompressionError(FatalFramingError):
    """Corrupt compressed payload or decompression-bomb limit exceeded."""


class BackpressureError(ProtocolError):
    """Flow-control credit window exhausted or overflowed."""


class StreamStateError(ProtocolError):
    """Invalid stream lifecycle state transition or limit exceeded."""


class PoolExhaustedError(ProtocolError):
    """Connection pool queue full or acquire timed out."""
