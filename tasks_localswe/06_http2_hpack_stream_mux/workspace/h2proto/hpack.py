"""Starter HPACK codec (static table only, incomplete dynamic/integer handling)."""

from __future__ import annotations

from .errors import CompressionError

STATIC_TABLE: tuple[tuple[str, str], ...] = (
    (':authority', ''),
    (':method', 'GET'),
    (':method', 'POST'),
    (':path', '/'),
    (':path', '/index.html'),
    (':scheme', 'http'),
    (':scheme', 'https'),
    (':status', '200'),
    (':status', '204'),
    (':status', '206'),
    (':status', '304'),
    (':status', '400'),
    (':status', '404'),
    (':status', '500'),
    ('accept-charset', ''),
    ('accept-encoding', 'gzip, deflate'),
    ('accept-language', ''),
    ('accept-ranges', ''),
    ('accept', ''),
    ('access-control-allow-origin', ''),
    ('age', ''),
    ('allow', ''),
    ('authorization', ''),
    ('cache-control', ''),
    ('content-disposition', ''),
    ('content-encoding', ''),
    ('content-language', ''),
    ('content-length', ''),
    ('content-location', ''),
    ('content-range', ''),
    ('content-type', ''),
    ('cookie', ''),
    ('date', ''),
    ('etag', ''),
    ('expect', ''),
    ('expires', ''),
    ('from', ''),
    ('host', ''),
    ('if-match', ''),
    ('if-modified-since', ''),
    ('if-none-match', ''),
    ('if-range', ''),
    ('if-unmodified-since', ''),
    ('last-modified', ''),
    ('link', ''),
    ('location', ''),
    ('max-forwards', ''),
    ('proxy-authenticate', ''),
    ('proxy-authorization', ''),
    ('range', ''),
    ('referer', ''),
    ('refresh', ''),
    ('retry-after', ''),
    ('server', ''),
    ('set-cookie', ''),
    ('strict-transport-security', ''),
    ('transfer-encoding', ''),
    ('user-agent', ''),
    ('vary', ''),
    ('via', ''),
    ('www-authenticate', ''),
)


def encode_int(value: int, prefix_bits: int, prefix_mask: int = 0) -> bytes:
    max_prefix = (1 << prefix_bits) - 1
    if value < max_prefix:
        return bytes([prefix_mask | value])
    out = bytearray([prefix_mask | max_prefix])
    value -= max_prefix
    while value >= 128:
        out.append((value & 0x7F) | 0x80)
        value >>= 7
    out.append(value)
    return bytes(out)


def decode_int(data: bytes, offset: int, prefix_bits: int) -> tuple[int, int]:
    if offset >= len(data):
        raise CompressionError("truncated integer")
    max_prefix = (1 << prefix_bits) - 1
    value = data[offset] & max_prefix
    offset += 1
    if value < max_prefix:
        return value, offset
    m = 0
    while offset < len(data):
        b = data[offset]
        offset += 1
        value += (b & 0x7F) << m
        m += 7
        if (b & 0x80) == 0:
            return value, offset
    raise CompressionError("truncated multi-byte integer")


def encode_string(value: str | bytes, huffman: bool = False) -> bytes:
    raw = value.encode("latin-1") if isinstance(value, str) else value
    return encode_int(len(raw), 7, 0) + raw


def decode_string(data: bytes, offset: int) -> tuple[bytes, int]:
    length, offset = decode_int(data, offset, 7)
    end = offset + length
    if end > len(data):
        raise CompressionError("truncated string")
    return bytes(data[offset:end]), end


class DynamicTable:
    def __init__(self, max_size: int = 4096) -> None:
        self._max_size = max_size
        self._entries: list[tuple[bytes, bytes]] = []
        self._size = 0

    @property
    def max_size(self) -> int:
        return self._max_size

    @property
    def size(self) -> int:
        return self._size

    @property
    def entries(self) -> list[tuple[bytes, bytes]]:
        return list(self._entries)

    def add(self, name: bytes, value: bytes) -> None:
        entry_size = len(name) + len(value) + 32
        self._entries.insert(0, (name, value))
        self._size += entry_size

    def get(self, index: int) -> tuple[bytes, bytes]:
        if index < 1 or index > len(self._entries):
            raise CompressionError("dynamic table index out of range")
        return self._entries[index - 1]

    def set_max_size(self, new_size: int) -> None:
        self._max_size = new_size


class Encoder:
    def __init__(self, max_table_size: int = 4096, use_huffman: bool = False) -> None:
        self.dynamic_table = DynamicTable(max_table_size)
        self.use_huffman = use_huffman

    def set_max_table_size(self, new_size: int) -> None:
        self.dynamic_table.set_max_size(new_size)

    def encode(
        self,
        headers: list[tuple[bytes | str, bytes | str]],
        *,
        never_index: set[bytes | str] | None = None,
        indexing: str = "incremental",
    ) -> bytes:
        raise NotImplementedError("Encoder.encode not implemented")


class Decoder:
    def __init__(self, max_table_size: int = 4096) -> None:
        self.dynamic_table = DynamicTable(max_table_size)
        self.max_allowed_table_size = max_table_size

    def set_max_allowed_table_size(self, new_cap: int) -> None:
        self.max_allowed_table_size = new_cap

    def decode_raw(self, block: bytes) -> list[tuple[bytes, bytes]]:
        out: list[tuple[bytes, bytes]] = []
        offset = 0
        n = len(block)
        while offset < n:
            b = block[offset]
            if b & 0x80:
                idx, offset = decode_int(block, offset, 7)
                if idx == 0 or idx > len(STATIC_TABLE):
                    raise CompressionError("invalid static index")
                name, val = STATIC_TABLE[idx - 1]
                out.append((name.encode("latin-1"), val.encode("latin-1")))
            else:
                raise CompressionError("unsupported HPACK representation")
        return out

    def decode(self, block: bytes) -> list[tuple[str, str]]:
        return [(n.decode("latin-1"), v.decode("latin-1")) for n, v in self.decode_raw(block)]
