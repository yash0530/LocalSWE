"""Smoke tests for h2proto basic static table and DATA framing."""

from __future__ import annotations

from h2proto import (
    STATIC_TABLE,
    Decoder,
    Frame,
    FrameType,
    parse_frame,
    serialize_frame,
)


def test_static_table_entries():
    assert len(STATIC_TABLE) == 61
    assert STATIC_TABLE[0] == (":authority", "")
    assert STATIC_TABLE[1] == (":method", "GET")
    assert STATIC_TABLE[7] == (":status", "200")
    assert STATIC_TABLE[60] == ("www-authenticate", "")


def test_decode_indexed_static_headers():
    # :method: GET (2 -> 0x82), :path: / (4 -> 0x84), :scheme: https (7 -> 0x87)
    block = bytes([0x82, 0x84, 0x87])
    dec = Decoder()
    assert dec.decode(block) == [
        (":method", "GET"),
        (":path", "/"),
        (":scheme", "https"),
    ]


def test_data_frame_roundtrip():
    frame = Frame(FrameType.DATA, flags=0x01, stream_id=1, payload=b"hello")
    raw = serialize_frame(frame)
    assert len(raw) == 9 + 5
    parsed, next_off = parse_frame(raw)
    assert next_off == len(raw)
    assert parsed.frame_type == FrameType.DATA
    assert parsed.flags == 0x01
    assert parsed.stream_id == 1
    assert parsed.payload == b"hello"
