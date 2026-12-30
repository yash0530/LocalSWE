#!/usr/bin/env bash
set -euo pipefail

cat <<'EOF' > h2proto/huffman.py
"""RFC 7541 Appendix B canonical Huffman codec with strict padding/EOS validation."""

from __future__ import annotations

from .errors import CompressionError

HUFFMAN_TABLE: tuple[tuple[int, int], ...] = (
    (0x1ff8, 13), (0x7fffd8, 23), (0xfffffe2, 28), (0xfffffe3, 28),
    (0xfffffe4, 28), (0xfffffe5, 28), (0xfffffe6, 28), (0xfffffe7, 28),
    (0xfffffe8, 28), (0xffffea, 24), (0x3ffffffc, 30), (0xfffffe9, 28),
    (0xfffffea, 28), (0x3ffffffd, 30), (0xfffffeb, 28), (0xfffffec, 28),
    (0xfffffed, 28), (0xfffffee, 28), (0xfffffef, 28), (0xffffff0, 28),
    (0xffffff1, 28), (0xffffff2, 28), (0x3ffffffe, 30), (0xffffff3, 28),
    (0xffffff4, 28), (0xffffff5, 28), (0xffffff6, 28), (0xffffff7, 28),
    (0xffffff8, 28), (0xffffff9, 28), (0xffffffa, 28), (0xffffffb, 28),
    (0x14, 6), (0x3f8, 10), (0x3f9, 10), (0xffa, 12),
    (0x1ff9, 13), (0x15, 6), (0xf8, 8), (0x7fa, 11),
    (0x3fa, 10), (0x3fb, 10), (0xf9, 8), (0x7fb, 11),
    (0xfa, 8), (0x16, 6), (0x17, 6), (0x18, 6),
    (0x0, 5), (0x1, 5), (0x2, 5), (0x19, 6),
    (0x1a, 6), (0x1b, 6), (0x1c, 6), (0x1d, 6),
    (0x1e, 6), (0x1f, 6), (0x5c, 7), (0xfb, 8),
    (0x7ffc, 15), (0x20, 6), (0xffb, 12), (0x3fc, 10),
    (0x1ffa, 13), (0x21, 6), (0x5d, 7), (0x5e, 7),
    (0x5f, 7), (0x60, 7), (0x61, 7), (0x62, 7),
    (0x63, 7), (0x64, 7), (0x65, 7), (0x66, 7),
    (0x67, 7), (0x68, 7), (0x69, 7), (0x6a, 7),
    (0x6b, 7), (0x6c, 7), (0x6d, 7), (0x6e, 7),
    (0x6f, 7), (0x70, 7), (0x71, 7), (0x72, 7),
    (0xfc, 8), (0x73, 7), (0xfd, 8), (0x1ffb, 13),
    (0x7fff0, 19), (0x1ffc, 13), (0x3ffc, 14), (0x22, 6),
    (0x7ffd, 15), (0x3, 5), (0x23, 6), (0x4, 5),
    (0x24, 6), (0x5, 5), (0x25, 6), (0x26, 6),
    (0x27, 6), (0x6, 5), (0x74, 7), (0x75, 7),
    (0x28, 6), (0x29, 6), (0x2a, 6), (0x7, 5),
    (0x2b, 6), (0x76, 7), (0x2c, 6), (0x8, 5),
    (0x9, 5), (0x2d, 6), (0x77, 7), (0x78, 7),
    (0x79, 7), (0x7a, 7), (0x7b, 7), (0x7ffe, 15),
    (0x7fc, 11), (0x3ffd, 14), (0x1ffd, 13), (0xffffffc, 28),
    (0xfffe6, 20), (0x3fffd2, 22), (0xfffe7, 20), (0xfffe8, 20),
    (0x3fffd3, 22), (0x3fffd4, 22), (0x3fffd5, 22), (0x7fffd9, 23),
    (0x3fffd6, 22), (0x7fffda, 23), (0x7fffdb, 23), (0x7fffdc, 23),
    (0x7fffdd, 23), (0x7fffde, 23), (0xffffeb, 24), (0x7fffdf, 23),
    (0xffffec, 24), (0xffffed, 24), (0x3fffd7, 22), (0x7fffe0, 23),
    (0xffffee, 24), (0x7fffe1, 23), (0x7fffe2, 23), (0x7fffe3, 23),
    (0x7fffe4, 23), (0x1fffdc, 21), (0x3fffd8, 22), (0x7fffe5, 23),
    (0x3fffd9, 22), (0x7fffe6, 23), (0x7fffe7, 23), (0xffffef, 24),
    (0x3fffda, 22), (0x1fffdd, 21), (0xfffe9, 20), (0x3fffdb, 22),
    (0x3fffdc, 22), (0x7fffe8, 23), (0x7fffe9, 23), (0x1fffde, 21),
    (0x7fffea, 23), (0x3fffdd, 22), (0x3fffde, 22), (0xfffff0, 24),
    (0x1fffdf, 21), (0x3fffdf, 22), (0x7fffeb, 23), (0x7fffec, 23),
    (0x1fffe0, 21), (0x1fffe1, 21), (0x3fffe0, 22), (0x1fffe2, 21),
    (0x7fffed, 23), (0x3fffe1, 22), (0x7fffee, 23), (0x7fffef, 23),
    (0xfffea, 20), (0x3fffe2, 22), (0x3fffe3, 22), (0x3fffe4, 22),
    (0x7ffff0, 23), (0x3fffe5, 22), (0x3fffe6, 22), (0x7ffff1, 23),
    (0x3ffffe0, 26), (0x3ffffe1, 26), (0xfffeb, 20), (0x7fff1, 19),
    (0x3fffe7, 22), (0x7ffff2, 23), (0x3fffe8, 22), (0x1ffffec, 25),
    (0x3ffffe2, 26), (0x3ffffe3, 26), (0x3ffffe4, 26), (0x7ffffde, 27),
    (0x7ffffdf, 27), (0x3ffffe5, 26), (0xfffff1, 24), (0x1ffffed, 25),
    (0x7fff2, 19), (0x1fffe3, 21), (0x3ffffe6, 26), (0x7ffffe0, 27),
    (0x7ffffe1, 27), (0x3ffffe7, 26), (0x7ffffe2, 27), (0xfffff2, 24),
    (0x1fffe4, 21), (0x1fffe5, 21), (0x3ffffe8, 26), (0x3ffffe9, 26),
    (0xffffffd, 28), (0x7ffffe3, 27), (0x7ffffe4, 27), (0x7ffffe5, 27),
    (0xfffec, 20), (0xfffff3, 24), (0xfffed, 20), (0x1fffe6, 21),
    (0x3fffe9, 22), (0x1fffe7, 21), (0x1fffe8, 21), (0x7ffff3, 23),
    (0x3fffea, 22), (0x3fffeb, 22), (0x1ffffee, 25), (0x1ffffef, 25),
    (0xfffff4, 24), (0xfffff5, 24), (0x3ffffea, 26), (0x7ffff4, 23),
    (0x3ffffeb, 26), (0x7ffffe6, 27), (0x3ffffec, 26), (0x3ffffed, 26),
    (0x7ffffe7, 27), (0x7ffffe8, 27), (0x7ffffe9, 27), (0x7ffffea, 27),
    (0x7ffffeb, 27), (0xffffffe, 28), (0x7ffffec, 27), (0x7ffffed, 27),
    (0x7ffffee, 27), (0x7ffffef, 27), (0x7fffff0, 27), (0x3ffffee, 26),
    (0x3fffffff, 30),
)


def _build_decode_trie() -> list[list[int]]:
    # Each node: [child0_idx, child1_idx, symbol] (-1 means none)
    nodes: list[list[int]] = [[-1, -1, -1]]
    for sym, (code, bit_len) in enumerate(HUFFMAN_TABLE):
        node = 0
        for shift in range(bit_len - 1, -1, -1):
            bit = (code >> shift) & 1
            nxt = nodes[node][bit]
            if nxt == -1:
                nxt = len(nodes)
                nodes.append([-1, -1, -1])
                nodes[node][bit] = nxt
            node = nxt
        nodes[node][2] = sym
    return nodes


_TRIE = tuple((a, b, s) for a, b, s in _build_decode_trie())


def huffman_encode(data: bytes) -> bytes:
    """Encode bytes using RFC 7541 Appendix B canonical Huffman code."""
    if not data:
        return b""
    acc = 0
    nbits = 0
    out = bytearray()
    table = HUFFMAN_TABLE
    for byte in data:
        code, bl = table[byte]
        acc = (acc << bl) | code
        nbits += bl
        while nbits >= 8:
            nbits -= 8
            out.append((acc >> nbits) & 0xFF)
    if nbits > 0:
        pad = 8 - nbits
        out.append(((acc << pad) | ((1 << pad) - 1)) & 0xFF)
    return bytes(out)


def huffman_decode(data: bytes) -> bytes:
    """Decode RFC 7541 canonical Huffman bytes.

    Rejects:
    - Any occurrence of the EOS symbol (256)
    - Padding longer than 7 bits
    - Non-all-1s padding
    """
    if not data:
        return b""
    trie = _TRIE
    node = 0
    cur_bits = 0
    all_ones = True
    out = bytearray()
    for byte in data:
        for shift in range(7, -1, -1):
            bit = (byte >> shift) & 1
            nxt = trie[node][bit]
            if nxt == -1:
                raise CompressionError("invalid Huffman code sequence")
            sym = trie[nxt][2]
            if sym >= 0:
                if sym == 256:
                    raise CompressionError("EOS symbol encountered in Huffman data")
                out.append(sym)
                node = 0
                cur_bits = 0
                all_ones = True
            else:
                node = nxt
                cur_bits += 1
                if bit == 0:
                    all_ones = False
    if cur_bits > 7:
        raise CompressionError("Huffman padding exceeds 7 bits")
    if cur_bits > 0 and not all_ones:
        raise CompressionError("invalid Huffman padding (must be all 1-bits)")
    return bytes(out)
EOF

cat <<'EOF' > h2proto/hpack.py
"""RFC 7541 HPACK header compression codec."""

from __future__ import annotations

from .errors import CompressionError
from .huffman import huffman_decode, huffman_encode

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

_STATIC_TABLE_BYTES: tuple[tuple[bytes, bytes], ...] = tuple(
    (n.encode("latin-1"), v.encode("latin-1")) for n, v in STATIC_TABLE
)
_STATIC_LEN = len(_STATIC_TABLE_BYTES)
_MAX_INT_VALUE = (1 << 62) - 1
_MAX_INT_CONT_BYTES = 10


def _to_bytes(val: str | bytes) -> bytes:
    if isinstance(val, bytes):
        return val
    return val.encode("latin-1")


def encode_int(value: int, prefix_bits: int, prefix_mask: int = 0) -> bytes:
    if prefix_bits < 1 or prefix_bits > 8:
        raise ValueError(f"prefix_bits must be in 1..8, got {prefix_bits}")
    if value < 0:
        raise ValueError("HPACK integer must be non-negative")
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
    if prefix_bits < 1 or prefix_bits > 8:
        raise CompressionError(f"invalid prefix_bits: {prefix_bits}")
    n = len(data)
    if offset < 0 or offset >= n:
        raise CompressionError("truncated HPACK integer")
    max_prefix = (1 << prefix_bits) - 1
    value = data[offset] & max_prefix
    offset += 1
    if value < max_prefix:
        return value, offset
    m = 0
    cont = 0
    while offset < n:
        b = data[offset]
        offset += 1
        cont += 1
        if cont > _MAX_INT_CONT_BYTES or m > 56:
            raise CompressionError("HPACK integer overflow")
        add = (b & 0x7F) << m
        if value > _MAX_INT_VALUE - add:
            raise CompressionError("HPACK integer overflow")
        value += add
        if (b & 0x80) == 0:
            return value, offset
        m += 7
    raise CompressionError("truncated multi-byte HPACK integer")


def encode_string(value: str | bytes, huffman: bool = False) -> bytes:
    raw = _to_bytes(value)
    if huffman:
        enc = huffman_encode(raw)
        return encode_int(len(enc), 7, 0x80) + enc
    return encode_int(len(raw), 7, 0x00) + raw


def decode_string(data: bytes, offset: int) -> tuple[bytes, int]:
    if offset < 0 or offset >= len(data):
        raise CompressionError("truncated HPACK string")
    is_huffman = bool(data[offset] & 0x80)
    length, offset = decode_int(data, offset, 7)
    if length > len(data) - offset:
        raise CompressionError("truncated HPACK string payload")
    raw = bytes(data[offset : offset + length])
    end = offset + length
    if is_huffman:
        return huffman_decode(raw), end
    return raw, end


class DynamicTable:
    """RFC 7541 §4 dynamic header table with FIFO eviction and 32-octet overhead."""

    def __init__(self, max_size: int = 4096) -> None:
        if max_size < 0:
            raise CompressionError("negative dynamic table max size")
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

    def _evict(self) -> None:
        while self._size > self._max_size and self._entries:
            n, v = self._entries.pop()
            self._size -= len(n) + len(v) + 32

    def add(self, name: bytes | str, value: bytes | str) -> None:
        nb = _to_bytes(name)
        vb = _to_bytes(value)
        entry_size = len(nb) + len(vb) + 32
        if entry_size > self._max_size:
            self._entries.clear()
            self._size = 0
            return
        while self._size + entry_size > self._max_size and self._entries:
            on, ov = self._entries.pop()
            self._size -= len(on) + len(ov) + 32
        self._entries.insert(0, (nb, vb))
        self._size += entry_size

    def get(self, index: int) -> tuple[bytes, bytes]:
        if index < 1 or index > len(self._entries):
            raise CompressionError(f"dynamic table index out of range: {index}")
        return self._entries[index - 1]

    def set_max_size(self, new_size: int) -> None:
        if new_size < 0:
            raise CompressionError("negative dynamic table max size")
        self._max_size = new_size
        self._evict()


class Encoder:
    """RFC 7541 HPACK header block encoder."""

    def __init__(self, max_table_size: int = 4096, use_huffman: bool = False) -> None:
        self.dynamic_table = DynamicTable(max_table_size)
        self.use_huffman = use_huffman
        self._peer_max_table_size = max_table_size
        self._pending_min: int | None = None
        self._pending_final: int | None = None

    def set_max_table_size(self, new_size: int) -> None:
        if new_size < 0:
            raise ValueError("max_table_size must be non-negative")
        self._peer_max_table_size = new_size
        self.dynamic_table.set_max_size(new_size)
        if self._pending_min is None:
            self._pending_min = new_size
        elif new_size < self._pending_min:
            self._pending_min = new_size
        self._pending_final = new_size

    def _find_exact(self, name: bytes, value: bytes) -> int | None:
        for i, (sn, sv) in enumerate(_STATIC_TABLE_BYTES, start=1):
            if sn == name and sv == value:
                return i
        for i, (dn, dv) in enumerate(self.dynamic_table._entries, start=_STATIC_LEN + 1):
            if dn == name and dv == value:
                return i
        return None

    def _find_name(self, name: bytes) -> int | None:
        for i, (sn, _) in enumerate(_STATIC_TABLE_BYTES, start=1):
            if sn == name:
                return i
        for i, (dn, _) in enumerate(self.dynamic_table._entries, start=_STATIC_LEN + 1):
            if dn == name:
                return i
        return None

    def encode(
        self,
        headers: list[tuple[bytes | str, bytes | str]],
        *,
        never_index: set[bytes | str] | None = None,
        indexing: str = "incremental",
    ) -> bytes:
        if indexing not in ("incremental", "without", "never"):
            raise ValueError(f"invalid indexing mode: {indexing!r}")
        never_set = {_to_bytes(k) for k in never_index} if never_index else set()
        out = bytearray()

        # RFC 7541 §4.2: emit dynamic table size updates at the start of the block
        if self._pending_min is not None:
            out.extend(encode_int(self._pending_min, 5, 0x20))
            if self._pending_final is not None and self._pending_final != self._pending_min:
                out.extend(encode_int(self._pending_final, 5, 0x20))
            self._pending_min = None
            self._pending_final = None

        huff = self.use_huffman
        for raw_name, raw_val in headers:
            name = _to_bytes(raw_name)
            val = _to_bytes(raw_val)

            mode = "never" if name in never_set else indexing

            if mode == "incremental":
                idx = self._find_exact(name, val)
                if idx is not None:
                    out.extend(encode_int(idx, 7, 0x80))
                    continue
                name_idx = self._find_name(name)
                if name_idx is not None:
                    out.extend(encode_int(name_idx, 6, 0x40))
                else:
                    out.append(0x40)
                    out.extend(encode_string(name, huff))
                out.extend(encode_string(val, huff))
                self.dynamic_table.add(name, val)
            elif mode == "without":
                name_idx = self._find_name(name)
                if name_idx is not None:
                    out.extend(encode_int(name_idx, 4, 0x00))
                else:
                    out.append(0x00)
                    out.extend(encode_string(name, huff))
                out.extend(encode_string(val, huff))
            else:  # never
                name_idx = self._find_name(name)
                if name_idx is not None:
                    out.extend(encode_int(name_idx, 4, 0x10))
                else:
                    out.append(0x10)
                    out.extend(encode_string(name, huff))
                out.extend(encode_string(val, huff))

        return bytes(out)


class Decoder:
    """RFC 7541 HPACK header block decoder with strict §4.2 enforcement."""

    def __init__(self, max_table_size: int = 4096) -> None:
        self.dynamic_table = DynamicTable(max_table_size)
        self.max_allowed_table_size = max_table_size

    def set_max_allowed_table_size(self, new_cap: int) -> None:
        if new_cap < 0:
            raise CompressionError("negative max_allowed_table_size")
        self.max_allowed_table_size = new_cap
        if self.dynamic_table.max_size > new_cap:
            self.dynamic_table.set_max_size(new_cap)

    def _lookup(self, index: int) -> tuple[bytes, bytes]:
        if index < 1:
            raise CompressionError("HPACK table index 0 is invalid")
        if index <= _STATIC_LEN:
            return _STATIC_TABLE_BYTES[index - 1]
        dyn_idx = index - _STATIC_LEN
        return self.dynamic_table.get(dyn_idx)

    def decode_raw(self, block: bytes) -> list[tuple[bytes, bytes]]:
        out: list[tuple[bytes, bytes]] = []
        offset = 0
        n = len(block)
        allow_size_update = True
        while offset < n:
            b = block[offset]
            if b & 0x80:
                # §6.1 Indexed Header Field
                allow_size_update = False
                idx, offset = decode_int(block, offset, 7)
                if idx == 0:
                    raise CompressionError("indexed header field cannot reference index 0")
                out.append(self._lookup(idx))
            elif b & 0x40:
                # §6.2.1 Literal Header Field with Incremental Indexing
                allow_size_update = False
                idx, offset = decode_int(block, offset, 6)
                if idx == 0:
                    name, offset = decode_string(block, offset)
                else:
                    name = self._lookup(idx)[0]
                val, offset = decode_string(block, offset)
                self.dynamic_table.add(name, val)
                out.append((name, val))
            elif (b & 0xE0) == 0x20:
                # §6.3 Dynamic Table Size Update
                if not allow_size_update:
                    raise CompressionError("dynamic table size update must occur at start of header block")
                new_size, offset = decode_int(block, offset, 5)
                if new_size > self.max_allowed_table_size:
                    raise CompressionError(
                        f"dynamic table size update {new_size} exceeds cap {self.max_allowed_table_size}"
                    )
                self.dynamic_table.set_max_size(new_size)
            else:
                # §6.2.2 Without Indexing (0000xxxx) or §6.2.3 Never Indexed (0001xxxx)
                allow_size_update = False
                idx, offset = decode_int(block, offset, 4)
                if idx == 0:
                    name, offset = decode_string(block, offset)
                else:
                    name = self._lookup(idx)[0]
                val, offset = decode_string(block, offset)
                out.append((name, val))
        return out

    def decode(self, block: bytes) -> list[tuple[str, str]]:
        return [(n.decode("latin-1"), v.decode("latin-1")) for n, v in self.decode_raw(block)]
EOF

cat <<'EOF' > h2proto/frames.py
"""RFC 7540 HTTP/2 binary frame parser, serializer, and validators."""

from __future__ import annotations

import struct
from dataclasses import dataclass
from enum import IntEnum

from .errors import ErrorCode, H2ConnectionError, H2StreamError, IncompleteFrameError

FLAG_END_STREAM = 0x1
FLAG_ACK = 0x1
FLAG_END_HEADERS = 0x4
FLAG_PADDED = 0x8
FLAG_PRIORITY = 0x20

MIN_MAX_FRAME_SIZE = 16384
MAX_MAX_FRAME_SIZE = 16777215  # 2^24 - 1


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
    if length > MAX_MAX_FRAME_SIZE:
        raise H2ConnectionError(ErrorCode.FRAME_SIZE_ERROR, "frame payload too large")
    header = bytes([(length >> 16) & 0xFF, (length >> 8) & 0xFF, length & 0xFF])
    header += struct.pack("!BBI", int(frame.frame_type), frame.flags & 0xFF, frame.stream_id & 0x7FFFFFFF)
    return header + frame.payload


def parse_data_payload(frame: Frame) -> bytes:
    payload = frame.payload
    if frame.flags & FLAG_PADDED:
        if len(payload) < 1:
            raise H2ConnectionError(ErrorCode.PROTOCOL_ERROR, "padded DATA missing pad length")
        pad_len = payload[0]
        if pad_len >= len(payload):
            raise H2ConnectionError(ErrorCode.PROTOCOL_ERROR, "DATA padding length >= payload length")
        return payload[1 : len(payload) - pad_len]
    return payload


def parse_headers_payload(frame: Frame) -> bytes:
    payload = frame.payload
    offset = 0
    pad_len = 0
    if frame.flags & FLAG_PADDED:
        if len(payload) < 1:
            raise H2ConnectionError(ErrorCode.PROTOCOL_ERROR, "padded HEADERS missing pad length")
        pad_len = payload[0]
        offset = 1
    if frame.flags & FLAG_PRIORITY:
        if len(payload) - offset < 5:
            raise H2ConnectionError(ErrorCode.FRAME_SIZE_ERROR, "HEADERS PRIORITY truncated")
        dep = struct.unpack("!I", payload[offset : offset + 4])[0] & 0x7FFFFFFF
        if dep == frame.stream_id:
            raise H2ConnectionError(ErrorCode.PROTOCOL_ERROR, "HEADERS stream depends on itself")
        offset += 5
    remaining = len(payload) - offset
    if pad_len > remaining:
        raise H2ConnectionError(ErrorCode.PROTOCOL_ERROR, "HEADERS pad length exceeds payload")
    return payload[offset : len(payload) - pad_len] if pad_len else payload[offset:]


def parse_priority_payload(frame: Frame) -> tuple[bool, int, int]:
    if len(frame.payload) != 5:
        raise H2ConnectionError(ErrorCode.FRAME_SIZE_ERROR, "PRIORITY frame must be 5 bytes")
    raw_dep, weight = struct.unpack("!IB", frame.payload)
    exclusive = bool(raw_dep & 0x80000000)
    dep = raw_dep & 0x7FFFFFFF
    if dep == frame.stream_id:
        raise H2ConnectionError(ErrorCode.PROTOCOL_ERROR, "PRIORITY stream depends on itself")
    return exclusive, dep, weight + 1


def parse_rst_stream_payload(frame: Frame) -> ErrorCode:
    if len(frame.payload) != 4:
        raise H2ConnectionError(ErrorCode.FRAME_SIZE_ERROR, "RST_STREAM frame must be 4 bytes")
    code = struct.unpack("!I", frame.payload)[0]
    try:
        return ErrorCode(code)
    except ValueError:
        return ErrorCode.INTERNAL_ERROR


def parse_settings_payload(frame: Frame) -> dict[int, int]:
    if frame.flags & FLAG_ACK:
        if len(frame.payload) != 0:
            raise H2ConnectionError(ErrorCode.FRAME_SIZE_ERROR, "SETTINGS ACK must have empty payload")
        return {}
    if len(frame.payload) % 6 != 0:
        raise H2ConnectionError(ErrorCode.FRAME_SIZE_ERROR, "SETTINGS payload length must be multiple of 6")
    out: dict[int, int] = {}
    for off in range(0, len(frame.payload), 6):
        sid, val = struct.unpack("!HI", frame.payload[off : off + 6])
        if sid == SettingId.ENABLE_PUSH and val not in (0, 1):
            raise H2ConnectionError(ErrorCode.PROTOCOL_ERROR, "ENABLE_PUSH must be 0 or 1")
        if sid == SettingId.INITIAL_WINDOW_SIZE and val > 0x7FFFFFFF:
            raise H2ConnectionError(ErrorCode.FLOW_CONTROL_ERROR, "INITIAL_WINDOW_SIZE exceeds 2^31-1")
        if sid == SettingId.MAX_FRAME_SIZE and not (MIN_MAX_FRAME_SIZE <= val <= MAX_MAX_FRAME_SIZE):
            raise H2ConnectionError(ErrorCode.PROTOCOL_ERROR, "MAX_FRAME_SIZE out of valid range")
        out[sid] = val
    return out


def parse_goaway_payload(frame: Frame) -> tuple[int, ErrorCode, bytes]:
    if len(frame.payload) < 8:
        raise H2ConnectionError(ErrorCode.FRAME_SIZE_ERROR, "GOAWAY frame must be at least 8 bytes")
    last_sid, raw_code = struct.unpack("!II", frame.payload[:8])
    last_sid &= 0x7FFFFFFF
    try:
        code = ErrorCode(raw_code)
    except ValueError:
        code = ErrorCode.INTERNAL_ERROR
    return last_sid, code, bytes(frame.payload[8:])


def parse_window_update_payload(frame: Frame) -> int:
    if len(frame.payload) != 4:
        raise H2ConnectionError(ErrorCode.FRAME_SIZE_ERROR, "WINDOW_UPDATE frame must be 4 bytes")
    inc = struct.unpack("!I", frame.payload)[0] & 0x7FFFFFFF
    if inc == 0:
        if frame.stream_id == 0:
            raise H2ConnectionError(ErrorCode.PROTOCOL_ERROR, "WINDOW_UPDATE increment cannot be 0")
        raise H2StreamError(ErrorCode.PROTOCOL_ERROR, frame.stream_id, "WINDOW_UPDATE increment cannot be 0")
    return inc


def validate_frame(frame: Frame) -> None:
    ft = frame.frame_type
    sid = frame.stream_id
    if ft == FrameType.DATA:
        if sid == 0:
            raise H2ConnectionError(ErrorCode.PROTOCOL_ERROR, "DATA frame on stream 0")
        parse_data_payload(frame)
    elif ft == FrameType.HEADERS:
        if sid == 0:
            raise H2ConnectionError(ErrorCode.PROTOCOL_ERROR, "HEADERS frame on stream 0")
        parse_headers_payload(frame)
    elif ft == FrameType.PRIORITY:
        if sid == 0:
            raise H2ConnectionError(ErrorCode.PROTOCOL_ERROR, "PRIORITY frame on stream 0")
        parse_priority_payload(frame)
    elif ft == FrameType.RST_STREAM:
        if sid == 0:
            raise H2ConnectionError(ErrorCode.PROTOCOL_ERROR, "RST_STREAM frame on stream 0")
        parse_rst_stream_payload(frame)
    elif ft == FrameType.SETTINGS:
        if sid != 0:
            raise H2ConnectionError(ErrorCode.PROTOCOL_ERROR, "SETTINGS frame must use stream 0")
        parse_settings_payload(frame)
    elif ft == FrameType.PUSH_PROMISE:
        if sid == 0:
            raise H2ConnectionError(ErrorCode.PROTOCOL_ERROR, "PUSH_PROMISE frame on stream 0")
    elif ft == FrameType.PING:
        if sid != 0:
            raise H2ConnectionError(ErrorCode.PROTOCOL_ERROR, "PING frame must use stream 0")
        if len(frame.payload) != 8:
            raise H2ConnectionError(ErrorCode.FRAME_SIZE_ERROR, "PING frame must be 8 bytes")
    elif ft == FrameType.GOAWAY:
        if sid != 0:
            raise H2ConnectionError(ErrorCode.PROTOCOL_ERROR, "GOAWAY frame must use stream 0")
        parse_goaway_payload(frame)
    elif ft == FrameType.WINDOW_UPDATE:
        parse_window_update_payload(frame)
    elif ft == FrameType.CONTINUATION:
        if sid == 0:
            raise H2ConnectionError(ErrorCode.PROTOCOL_ERROR, "CONTINUATION frame on stream 0")
    # Unknown frame types are ignored per RFC 7540 §4.1.


def parse_frame(data: bytes, offset: int = 0, max_frame_size: int = MIN_MAX_FRAME_SIZE) -> tuple[Frame, int]:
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
    frame = Frame(frame_type=frame_type, flags=flags, stream_id=stream_id, payload=payload)
    validate_frame(frame)
    return frame, end
EOF

cat <<'EOF' > h2proto/conn.py
"""RFC 7540 HTTP/2 stream multiplexer and flow-control state machine."""

from __future__ import annotations

import struct
from dataclasses import dataclass, field
from enum import Enum

from .errors import ErrorCode, H2ConnectionError, H2StreamError, IncompleteFrameError
from .frames import (
    FLAG_ACK,
    FLAG_END_HEADERS,
    FLAG_END_STREAM,
    Frame,
    FrameType,
    MIN_MAX_FRAME_SIZE,
    SettingId,
    parse_data_payload,
    parse_frame,
    parse_goaway_payload,
    parse_headers_payload,
    parse_rst_stream_payload,
    parse_settings_payload,
    parse_window_update_payload,
    serialize_frame,
    validate_frame,
)
from .hpack import Decoder, Encoder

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
    """HTTP/2 connection state machine enforcing RFC 7540 & RFC 7541."""

    def __init__(self, role: str = "server") -> None:
        if role not in ("server", "client"):
            raise ValueError(f"role must be 'server' or 'client', got {role!r}")
        self.role = role
        self.streams: dict[int, Stream] = {}
        self.local_window = DEFAULT_INITIAL_WINDOW_SIZE
        self.remote_window = DEFAULT_INITIAL_WINDOW_SIZE
        self.local_settings: dict[int, int] = {
            SettingId.HEADER_TABLE_SIZE: 4096,
            SettingId.ENABLE_PUSH: 1,
            SettingId.INITIAL_WINDOW_SIZE: DEFAULT_INITIAL_WINDOW_SIZE,
            SettingId.MAX_FRAME_SIZE: MIN_MAX_FRAME_SIZE,
        }
        self.remote_settings: dict[int, int] = {
            SettingId.HEADER_TABLE_SIZE: 4096,
            SettingId.ENABLE_PUSH: 1,
            SettingId.INITIAL_WINDOW_SIZE: DEFAULT_INITIAL_WINDOW_SIZE,
            SettingId.MAX_FRAME_SIZE: MIN_MAX_FRAME_SIZE,
        }
        self.encoder = Encoder(max_table_size=4096)
        self.decoder = Decoder(max_table_size=4096)
        self.last_peer_stream_id = 0
        self.goaway_received = False
        self.last_goaway_stream_id: int | None = None
        self._pending_header_stream_id: int | None = None
        self._pending_header_fragments: bytearray = bytearray()
        self._pending_header_end_stream: bool = False
        self._outbound = bytearray()
        self._recv_buf = bytearray()

    def data_to_send(self) -> bytes:
        out = bytes(self._outbound)
        self._outbound.clear()
        return out

    def _is_peer_initiated(self, stream_id: int) -> bool:
        if self.role == "server":
            return (stream_id % 2) == 1
        return (stream_id % 2) == 0

    def _get_or_check_stream_open(self, stream_id: int) -> Stream:
        if not self._is_peer_initiated(stream_id):
            raise H2ConnectionError(ErrorCode.PROTOCOL_ERROR, f"invalid peer stream id parity: {stream_id}")
        if stream_id <= self.last_peer_stream_id:
            raise H2ConnectionError(ErrorCode.PROTOCOL_ERROR, f"stream id {stream_id} not monotonically increasing")
        self.last_peer_stream_id = stream_id
        s = Stream(
            stream_id=stream_id,
            state=StreamState.IDLE,
            local_window=self.local_settings.get(SettingId.INITIAL_WINDOW_SIZE, DEFAULT_INITIAL_WINDOW_SIZE),
            remote_window=self.remote_settings.get(SettingId.INITIAL_WINDOW_SIZE, DEFAULT_INITIAL_WINDOW_SIZE),
        )
        self.streams[stream_id] = s
        return s

    def _finish_header_block(self, stream_id: int, end_stream: bool) -> list[object]:
        block = bytes(self._pending_header_fragments)
        self._pending_header_stream_id = None
        self._pending_header_fragments.clear()
        self._pending_header_end_stream = False

        headers = self.decoder.decode(block)
        stream = self.streams.get(stream_id)
        if stream is None:
            stream = self._get_or_check_stream_open(stream_id)
            stream.state = StreamState.HALF_CLOSED_REMOTE if end_stream else StreamState.OPEN
        elif stream.state in (StreamState.OPEN, StreamState.HALF_CLOSED_LOCAL):
            if end_stream:
                stream.state = (
                    StreamState.HALF_CLOSED_REMOTE
                    if stream.state == StreamState.OPEN
                    else StreamState.CLOSED
                )
        elif stream.state in (StreamState.HALF_CLOSED_REMOTE, StreamState.CLOSED):
            raise H2ConnectionError(ErrorCode.STREAM_CLOSED, f"HEADERS on closed stream {stream_id}")
        else:
            raise H2ConnectionError(ErrorCode.PROTOCOL_ERROR, f"HEADERS in invalid stream state {stream.state}")

        stream.headers.extend(headers)
        return [HeadersReceived(stream_id=stream_id, headers=headers, end_stream=end_stream)]

    def receive_bytes(self, data: bytes) -> list[object]:
        self._recv_buf.extend(data)
        events: list[object] = []
        max_fs = self.local_settings.get(SettingId.MAX_FRAME_SIZE, MIN_MAX_FRAME_SIZE)
        offset = 0
        while offset < len(self._recv_buf):
            try:
                frame, offset = parse_frame(bytes(self._recv_buf), offset, max_frame_size=max_fs)
            except IncompleteFrameError:
                break
            events.extend(self.receive_frame(frame))
            max_fs = self.local_settings.get(SettingId.MAX_FRAME_SIZE, MIN_MAX_FRAME_SIZE)
        if offset > 0:
            del self._recv_buf[:offset]
        return events

    def receive_frame(self, frame: Frame) -> list[object]:
        # RFC 7540 §6.10: While a header block is open, NO other frame type or stream ID may interleave.
        if self._pending_header_stream_id is not None:
            if frame.frame_type != FrameType.CONTINUATION or frame.stream_id != self._pending_header_stream_id:
                raise H2ConnectionError(
                    ErrorCode.PROTOCOL_ERROR,
                    "interleaved frame received before CONTINUATION END_HEADERS",
                )

        max_fs = self.local_settings.get(SettingId.MAX_FRAME_SIZE, MIN_MAX_FRAME_SIZE)
        if len(frame.payload) > max_fs:
            raise H2ConnectionError(ErrorCode.FRAME_SIZE_ERROR, "frame exceeds local MAX_FRAME_SIZE")

        validate_frame(frame)
        ft = frame.frame_type
        sid = frame.stream_id

        if ft == FrameType.HEADERS:
            frag = parse_headers_payload(frame)
            existing = self.streams.get(sid)
            if existing is None:
                # Validate stream ID parity & monotonicity right away on HEADERS
                if not self._is_peer_initiated(sid):
                    raise H2ConnectionError(ErrorCode.PROTOCOL_ERROR, f"invalid peer stream id parity: {sid}")
                if sid <= self.last_peer_stream_id:
                    raise H2ConnectionError(ErrorCode.STREAM_CLOSED, f"HEADERS on closed/skipped stream {sid}")
            elif existing.state in (StreamState.HALF_CLOSED_REMOTE, StreamState.CLOSED):
                raise H2ConnectionError(ErrorCode.STREAM_CLOSED, f"HEADERS on closed stream {sid}")

            end_stream = bool(frame.flags & FLAG_END_STREAM)
            self._pending_header_stream_id = sid
            self._pending_header_fragments = bytearray(frag)
            self._pending_header_end_stream = end_stream
            if frame.flags & FLAG_END_HEADERS:
                return self._finish_header_block(sid, end_stream)
            return []

        if ft == FrameType.CONTINUATION:
            if self._pending_header_stream_id is None:
                raise H2ConnectionError(ErrorCode.PROTOCOL_ERROR, "unexpected CONTINUATION frame")
            self._pending_header_fragments.extend(frame.payload)
            if frame.flags & FLAG_END_HEADERS:
                return self._finish_header_block(sid, self._pending_header_end_stream)
            return []

        if ft == FrameType.DATA:
            data = parse_data_payload(frame)
            total_len = len(frame.payload)  # RFC 7540 §6.9.1: padding counts toward flow control
            stream = self.streams.get(sid)
            if stream is None or stream.state == StreamState.IDLE:
                raise H2ConnectionError(ErrorCode.PROTOCOL_ERROR, f"DATA on idle stream {sid}")
            if stream.state in (StreamState.HALF_CLOSED_REMOTE, StreamState.CLOSED):
                raise H2StreamError(ErrorCode.STREAM_CLOSED, sid, f"DATA on closed stream {sid}")

            self.local_window -= total_len
            if self.local_window < 0:
                raise H2ConnectionError(ErrorCode.FLOW_CONTROL_ERROR, "connection receive window exhausted")
            stream.local_window -= total_len
            if stream.local_window < 0:
                raise H2StreamError(ErrorCode.FLOW_CONTROL_ERROR, sid, "stream receive window exhausted")

            stream.data.extend(data)
            end_stream = bool(frame.flags & FLAG_END_STREAM)
            if end_stream:
                stream.state = (
                    StreamState.HALF_CLOSED_REMOTE
                    if stream.state == StreamState.OPEN
                    else StreamState.CLOSED
                )
            return [DataReceived(stream_id=sid, data=data, end_stream=end_stream)]

        if ft == FrameType.SETTINGS:
            if frame.flags & FLAG_ACK:
                return [SettingsChanged(settings={}, ack=True)]
            settings = parse_settings_payload(frame)
            if SettingId.INITIAL_WINDOW_SIZE in settings:
                old_iws = self.remote_settings.get(SettingId.INITIAL_WINDOW_SIZE, DEFAULT_INITIAL_WINDOW_SIZE)
                new_iws = settings[SettingId.INITIAL_WINDOW_SIZE]
                delta = new_iws - old_iws
                for st in self.streams.values():
                    if st.state in (StreamState.OPEN, StreamState.HALF_CLOSED_LOCAL, StreamState.HALF_CLOSED_REMOTE):
                        updated = st.remote_window + delta
                        if updated > MAX_WINDOW_SIZE:
                            raise H2ConnectionError(
                                ErrorCode.FLOW_CONTROL_ERROR,
                                "INITIAL_WINDOW_SIZE update overflows stream window",
                            )
                        st.remote_window = updated
            if SettingId.HEADER_TABLE_SIZE in settings:
                self.encoder.set_max_table_size(settings[SettingId.HEADER_TABLE_SIZE])
            self.remote_settings.update(settings)
            # Queue automatic SETTINGS ACK
            self._outbound.extend(serialize_frame(Frame(FrameType.SETTINGS, FLAG_ACK, 0, b"")))
            return [SettingsChanged(settings=settings, ack=False)]

        if ft == FrameType.PING:
            ack = bool(frame.flags & FLAG_ACK)
            if not ack:
                self._outbound.extend(serialize_frame(Frame(FrameType.PING, FLAG_ACK, 0, frame.payload)))
            return [PingReceived(data=frame.payload, ack=ack)]

        if ft == FrameType.WINDOW_UPDATE:
            inc = parse_window_update_payload(frame)
            if sid == 0:
                if self.remote_window + inc > MAX_WINDOW_SIZE:
                    raise H2ConnectionError(ErrorCode.FLOW_CONTROL_ERROR, "connection send window overflow")
                self.remote_window += inc
                return [WindowUpdated(stream_id=0, delta=inc)]
            stream = self.streams.get(sid)
            if stream is None or stream.state == StreamState.IDLE:
                raise H2ConnectionError(ErrorCode.PROTOCOL_ERROR, f"WINDOW_UPDATE on idle stream {sid}")
            if stream.state == StreamState.CLOSED:
                return []
            if stream.remote_window + inc > MAX_WINDOW_SIZE:
                raise H2StreamError(ErrorCode.FLOW_CONTROL_ERROR, sid, "stream send window overflow")
            stream.remote_window += inc
            return [WindowUpdated(stream_id=sid, delta=inc)]

        if ft == FrameType.RST_STREAM:
            err = parse_rst_stream_payload(frame)
            stream = self.streams.get(sid)
            if stream is None or stream.state == StreamState.IDLE:
                raise H2ConnectionError(ErrorCode.PROTOCOL_ERROR, f"RST_STREAM on idle stream {sid}")
            stream.state = StreamState.CLOSED
            return [StreamReset(stream_id=sid, error_code=err)]

        if ft == FrameType.GOAWAY:
            last_sid, err, debug = parse_goaway_payload(frame)
            self.goaway_received = True
            self.last_goaway_stream_id = last_sid
            return [GoAwayReceived(last_stream_id=last_sid, error_code=err, debug_data=debug)]

        # PRIORITY and unknown frame types produce no events.
        return []

    def send_headers(
        self,
        stream_id: int,
        headers: list[tuple[str | bytes, str | bytes]],
        end_stream: bool = False,
        max_frame_size: int | None = None,
    ) -> bytes:
        block = self.encoder.encode(headers)
        limit = max_frame_size or self.remote_settings.get(SettingId.MAX_FRAME_SIZE, MIN_MAX_FRAME_SIZE)
        stream = self.streams.get(stream_id)
        if stream is None:
            stream = Stream(
                stream_id=stream_id,
                state=StreamState.HALF_CLOSED_LOCAL if end_stream else StreamState.OPEN,
                local_window=self.local_settings.get(SettingId.INITIAL_WINDOW_SIZE, DEFAULT_INITIAL_WINDOW_SIZE),
                remote_window=self.remote_settings.get(SettingId.INITIAL_WINDOW_SIZE, DEFAULT_INITIAL_WINDOW_SIZE),
            )
            self.streams[stream_id] = stream
        elif end_stream:
            stream.state = (
                StreamState.CLOSED
                if stream.state == StreamState.HALF_CLOSED_REMOTE
                else StreamState.HALF_CLOSED_LOCAL
            )

        out = bytearray()
        first_chunk = block[:limit]
        rest = block[limit:]
        flags = (FLAG_END_STREAM if end_stream else 0) | (FLAG_END_HEADERS if not rest else 0)
        out.extend(serialize_frame(Frame(FrameType.HEADERS, flags, stream_id, first_chunk)))
        while rest:
            chunk = rest[:limit]
            rest = rest[limit:]
            cflags = FLAG_END_HEADERS if not rest else 0
            out.extend(serialize_frame(Frame(FrameType.CONTINUATION, cflags, stream_id, chunk)))
        return bytes(out)

    def send_data(self, stream_id: int, data: bytes, end_stream: bool = False) -> bytes:
        stream = self.streams.get(stream_id)
        if stream is None:
            raise H2ConnectionError(ErrorCode.PROTOCOL_ERROR, f"unknown stream {stream_id}")
        length = len(data)
        if length > 0:
            if self.remote_window - length < 0:
                raise H2ConnectionError(ErrorCode.FLOW_CONTROL_ERROR, "connection send window exhausted")
            if stream.remote_window - length < 0:
                raise H2StreamError(ErrorCode.FLOW_CONTROL_ERROR, stream_id, "stream send window exhausted")
            self.remote_window -= length
            stream.remote_window -= length
        if end_stream:
            stream.state = (
                StreamState.CLOSED
                if stream.state == StreamState.HALF_CLOSED_REMOTE
                else StreamState.HALF_CLOSED_LOCAL
            )
        flags = FLAG_END_STREAM if end_stream else 0
        return serialize_frame(Frame(FrameType.DATA, flags, stream_id, data))

    def send_settings(self, settings: dict[int, int]) -> bytes:
        payload = bytearray()
        for sid, val in settings.items():
            payload.extend(struct.pack("!HI", int(sid), int(val)))
            self.local_settings[int(sid)] = int(val)
            if int(sid) == SettingId.HEADER_TABLE_SIZE:
                self.decoder.set_max_allowed_table_size(int(val))
        return serialize_frame(Frame(FrameType.SETTINGS, 0, 0, bytes(payload)))

    def send_window_update(self, stream_id: int, increment: int) -> bytes:
        if increment <= 0 or increment > MAX_WINDOW_SIZE:
            raise ValueError("WINDOW_UPDATE increment must be in 1..2^31-1")
        if stream_id == 0:
            if self.local_window + increment > MAX_WINDOW_SIZE:
                raise H2ConnectionError(ErrorCode.FLOW_CONTROL_ERROR, "local connection window overflow")
            self.local_window += increment
        else:
            stream = self.streams.get(stream_id)
            if stream is None:
                raise H2ConnectionError(ErrorCode.PROTOCOL_ERROR, f"unknown stream {stream_id}")
            if stream.local_window + increment > MAX_WINDOW_SIZE:
                raise H2StreamError(ErrorCode.FLOW_CONTROL_ERROR, stream_id, "local stream window overflow")
            stream.local_window += increment
        return serialize_frame(Frame(FrameType.WINDOW_UPDATE, 0, stream_id, struct.pack("!I", increment)))

    def send_rst_stream(self, stream_id: int, error_code: ErrorCode) -> bytes:
        if stream_id in self.streams:
            self.streams[stream_id].state = StreamState.CLOSED
        return serialize_frame(Frame(FrameType.RST_STREAM, 0, stream_id, struct.pack("!I", int(error_code))))

    def send_goaway(self, last_stream_id: int, error_code: ErrorCode, debug_data: bytes = b"") -> bytes:
        payload = struct.pack("!II", last_stream_id & 0x7FFFFFFF, int(error_code)) + debug_data
        return serialize_frame(Frame(FrameType.GOAWAY, 0, 0, payload))

    def send_ping(self, data: bytes, ack: bool = False) -> bytes:
        if len(data) != 8:
            raise ValueError("PING payload must be exactly 8 bytes")
        return serialize_frame(Frame(FrameType.PING, FLAG_ACK if ack else 0, 0, data))
EOF
