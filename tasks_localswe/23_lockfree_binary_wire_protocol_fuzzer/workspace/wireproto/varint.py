"""Unsigned and ZigZag signed LEB128 varint codec."""
from __future__ import annotations

from .errors import VarintError


def encode_uvarint(value: int, max_bits: int = 64) -> bytes:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError("value must be an int")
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
    view = memoryview(data)
    if offset < 0 or offset >= len(view):
        raise VarintError("truncated varint")
    result = 0
    shift = 0
    pos = offset
    while pos < len(view):
        byte = view[pos]
        pos += 1
        result |= (byte & 0x7F) << shift
        if (byte & 0x80) == 0:
            return result, pos
        shift += 7
    raise VarintError("truncated varint")


def zigzag_encode(value: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError("value must be an int")
    if value < -(1 << 63) or value >= (1 << 63):
        raise ValueError(f"signed int64 value {value} out of range")
    return (value << 1) ^ (value >> 63)


def zigzag_decode(raw: int) -> int:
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
