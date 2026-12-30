"""Hidden verification suite for h2proto:
- ALL RFC 7541 Appendix C byte-for-byte test vectors (C.1, C.2, C.3, C.4, C.5, C.6)
- RFC 7541 Appendix B Huffman malformed-padding and EOS attacks
- Multi-byte prefix integer overflow / DoS guards
- Dynamic table eviction, oversized entry clearing, and §4.2 size-update ordering traps
- RFC 7540 HEADERS/CONTINUATION interleaving rejection
- SETTINGS ACK, INITIAL_WINDOW_SIZE delta & negative send windows, overflow detection
- RST_STREAM, GOAWAY, DATA padding flow-control, stream state-machine error codes
"""

from __future__ import annotations

import struct

import pytest

from h2proto import (
    DEFAULT_INITIAL_WINDOW_SIZE,
    FLAG_ACK,
    FLAG_END_HEADERS,
    FLAG_END_STREAM,
    FLAG_PADDED,
    FLAG_PRIORITY,
    HUFFMAN_TABLE,
    MAX_WINDOW_SIZE,
    CompressionError,
    DataReceived,
    Decoder,
    DynamicTable,
    Encoder,
    ErrorCode,
    Frame,
    FrameType,
    GoAwayReceived,
    H2Connection,
    H2ConnectionError,
    H2StreamError,
    HeadersReceived,
    IncompleteFrameError,
    PingReceived,
    SettingId,
    SettingsChanged,
    StreamReset,
    StreamState,
    WindowUpdated,
    decode_int,
    decode_string,
    encode_int,
    encode_string,
    huffman_decode,
    huffman_encode,
    parse_frame,
    serialize_frame,
)


def _hx(s: str) -> bytes:
    return bytes.fromhex(s.replace(" ", "").replace("\n", ""))


# ---------------------------------------------------------------------------
# 1. RFC 7541 Appendix C.1 — Integer Representation Examples
# ---------------------------------------------------------------------------


def test_rfc7541_c1_integers():
    # C.1.1: 10 using 5-bit prefix -> 00001010 (0x0a)
    assert encode_int(10, 5) == b"\x0a"
    assert decode_int(b"\x0a", 0, 5) == (10, 1)

    # C.1.2: 1337 using 5-bit prefix -> 1f 9a 0a
    assert encode_int(1337, 5) == _hx("1f9a0a")
    assert decode_int(_hx("1f9a0a"), 0, 5) == (1337, 3)

    # C.1.3: 42 starting at octet boundary (8-bit prefix) -> 2a
    assert encode_int(42, 8) == b"\x2a"
    assert decode_int(b"\x2a", 0, 8) == (42, 1)


def test_integer_overflow_and_dos_guards():
    # Non-minimal / huge continuation attack (100 continuation bytes)
    dos_bytes = bytes([0x1F]) + bytes([0xFF] * 100) + bytes([0x01])
    with pytest.raises(CompressionError):
        decode_int(dos_bytes, 0, 5)

    # Zero-padded endless continuation attack
    dos_zeros = bytes([0x7F]) + bytes([0x80] * 50) + bytes([0x00])
    with pytest.raises(CompressionError):
        decode_int(dos_zeros, 0, 7)

    # Truncated multi-byte integer
    with pytest.raises(CompressionError):
        decode_int(bytes([0x1F, 0x9A]), 0, 5)

    # Empty buffer
    with pytest.raises(CompressionError):
        decode_int(b"", 0, 5)

    # Invalid prefix_bits
    with pytest.raises(CompressionError):
        decode_int(b"\x01", 0, 0)
    with pytest.raises(CompressionError):
        decode_int(b"\x01", 0, 9)


# ---------------------------------------------------------------------------
# 2. RFC 7541 Appendix C.2 — Header Field Representation Examples
# ---------------------------------------------------------------------------


def test_rfc7541_c2_representations():
    # C.2.1: Literal Header Field with Indexing
    dec = Decoder()
    b_c21 = _hx("400a 6375 7374 6f6d 2d6b 6579 0d63 7573 746f 6d2d 6865 6164 6572")
    assert dec.decode(b_c21) == [("custom-key", "custom-header")]
    assert dec.dynamic_table.entries == [(b"custom-key", b"custom-header")]
    assert dec.dynamic_table.size == 55

    # C.2.2: Literal Header Field without Indexing
    dec2 = Decoder()
    b_c22 = _hx("040c 2f73 616d 706c 652f 7061 7468")
    assert dec2.decode(b_c22) == [(":path", "/sample/path")]
    assert dec2.dynamic_table.entries == []
    assert dec2.dynamic_table.size == 0

    # C.2.3: Literal Header Field Never Indexed
    dec3 = Decoder()
    b_c23 = _hx("1008 7061 7373 776f 7264 0673 6563 7265 74")
    assert dec3.decode(b_c23) == [("password", "secret")]
    assert dec3.dynamic_table.entries == []

    # C.2.4: Indexed Header Field (:method: GET)
    dec4 = Decoder()
    assert dec4.decode(_hx("82")) == [(":method", "GET")]


# ---------------------------------------------------------------------------
# 3. RFC 7541 Appendix C.3 — Request Examples without Huffman Coding
# ---------------------------------------------------------------------------


def test_rfc7541_c3_requests_without_huffman():
    r1_hex = _hx("8286 8441 0f77 7777 2e65 7861 6d70 6c65 2e63 6f6d")
    r2_hex = _hx("8286 84be 5808 6e6f 2d63 6163 6865")
    r3_hex = _hx(
        "8287 85bf 400a 6375 7374 6f6d 2d6b 6579 0c63 7573 746f 6d2d 7661 6c75 65"
    )

    h1 = [(":method", "GET"), (":scheme", "http"), (":path", "/"), (":authority", "www.example.com")]
    h2 = [(":method", "GET"), (":scheme", "http"), (":path", "/"), (":authority", "www.example.com"), ("cache-control", "no-cache")]
    h3 = [(":method", "GET"), (":scheme", "https"), (":path", "/index.html"), (":authority", "www.example.com"), ("custom-key", "custom-value")]

    enc = Encoder(use_huffman=False)
    dec = Decoder()

    assert enc.encode(h1) == r1_hex
    assert dec.decode(r1_hex) == h1
    assert dec.dynamic_table.size == 57

    assert enc.encode(h2) == r2_hex
    assert dec.decode(r2_hex) == h2
    assert dec.dynamic_table.size == 110

    assert enc.encode(h3) == r3_hex
    assert dec.decode(r3_hex) == h3
    assert dec.dynamic_table.size == 164
    assert enc.dynamic_table.entries == dec.dynamic_table.entries


# ---------------------------------------------------------------------------
# 4. RFC 7541 Appendix C.4 — Request Examples with Huffman Coding
# ---------------------------------------------------------------------------


def test_rfc7541_c4_requests_with_huffman():
    r1_hex = _hx("8286 8441 8cf1 e3c2 e5f2 3a6b a0ab 90f4 ff")
    r2_hex = _hx("8286 84be 5886 a8eb 1064 9cbf")
    r3_hex = _hx("8287 85bf 4088 25a8 49e9 5ba9 7d7f 8925 a849 e95b b8e8 b4bf")

    h1 = [(":method", "GET"), (":scheme", "http"), (":path", "/"), (":authority", "www.example.com")]
    h2 = [(":method", "GET"), (":scheme", "http"), (":path", "/"), (":authority", "www.example.com"), ("cache-control", "no-cache")]
    h3 = [(":method", "GET"), (":scheme", "https"), (":path", "/index.html"), (":authority", "www.example.com"), ("custom-key", "custom-value")]

    enc = Encoder(use_huffman=True)
    dec = Decoder()

    assert enc.encode(h1) == r1_hex
    assert dec.decode(r1_hex) == h1
    assert enc.encode(h2) == r2_hex
    assert dec.decode(r2_hex) == h2
    assert enc.encode(h3) == r3_hex
    assert dec.decode(r3_hex) == h3


# ---------------------------------------------------------------------------
# 5. RFC 7541 Appendix C.5 — Response Examples without Huffman Coding (max=256)
# ---------------------------------------------------------------------------


def test_rfc7541_c5_responses_without_huffman():
    r1_hex = _hx(
        "4803 3330 3258 0770 7269 7661 7465 611d"
        "4d6f 6e2c 2032 3120 4f63 7420 3230 3133"
        "2032 303a 3133 3a32 3120 474d 546e 1768"
        "7474 7073 3a2f 2f77 7777 2e65 7861 6d70"
        "6c65 2e63 6f6d"
    )
    r2_hex = _hx("4803 3330 37c1 c0bf")
    r3_hex = _hx(
        "88c1 611d 4d6f 6e2c 2032 3120 4f63 7420"
        "3230 3133 2032 303a 3133 3a32 3220 474d"
        "54c0 5a04 677a 6970 7738 666f 6f3d 4153"
        "444a 4b48 514b 425a 584f 5157 454f 5049"
        "5541 5851 5745 4f49 553b 206d 6178 2d61"
        "6765 3d33 3630 303b 2076 6572 7369 6f6e"
        "3d31"
    )

    h1 = [
        (":status", "302"),
        ("cache-control", "private"),
        ("date", "Mon, 21 Oct 2013 20:13:21 GMT"),
        ("location", "https://www.example.com"),
    ]
    h2 = [
        (":status", "307"),
        ("cache-control", "private"),
        ("date", "Mon, 21 Oct 2013 20:13:21 GMT"),
        ("location", "https://www.example.com"),
    ]
    h3 = [
        (":status", "200"),
        ("cache-control", "private"),
        ("date", "Mon, 21 Oct 2013 20:13:22 GMT"),
        ("location", "https://www.example.com"),
        ("content-encoding", "gzip"),
        ("set-cookie", "foo=ASDJKHQKBZXOQWEOPIUAXQWEOIU; max-age=3600; version=1"),
    ]

    enc = Encoder(max_table_size=256, use_huffman=False)
    dec = Decoder(max_table_size=256)

    assert enc.encode(h1) == r1_hex
    assert dec.decode(r1_hex) == h1
    assert dec.dynamic_table.size == 222

    assert enc.encode(h2) == r2_hex
    assert dec.decode(r2_hex) == h2
    assert dec.dynamic_table.size == 222

    assert enc.encode(h3) == r3_hex
    assert dec.decode(r3_hex) == h3
    assert dec.dynamic_table.size == 215
    assert len(dec.dynamic_table.entries) == 3


# ---------------------------------------------------------------------------
# 6. RFC 7541 Appendix C.6 — Response Examples with Huffman Coding (max=256)
# ---------------------------------------------------------------------------


def test_rfc7541_c6_responses_with_huffman():
    r1_hex = _hx(
        "4882 6402 5885 aec3 771a 4b61 96d0 7abe"
        "9410 54d4 44a8 2005 9504 0b81 66e0 82a6"
        "2d1b ff6e 919d 29ad 1718 63c7 8f0b 97c8"
        "e9ae 82ae 43d3"
    )
    r2_hex = _hx("4883 640e ffc1 c0bf")
    r3_hex = _hx(
        "88c1 6196 d07a be94 1054 d444 a820 0595"
        "040b 8166 e084 a62d 1bff c05a 839b d9ab"
        "77ad 94e7 821d d7f2 e6c7 b335 dfdf cd5b"
        "3960 d5af 2708 7f36 72c1 ab27 0fb5 291f"
        "9587 3160 65c0 03ed 4ee5 b106 3d50 07"
    )

    h1 = [
        (":status", "302"),
        ("cache-control", "private"),
        ("date", "Mon, 21 Oct 2013 20:13:21 GMT"),
        ("location", "https://www.example.com"),
    ]
    h2 = [
        (":status", "307"),
        ("cache-control", "private"),
        ("date", "Mon, 21 Oct 2013 20:13:21 GMT"),
        ("location", "https://www.example.com"),
    ]
    h3 = [
        (":status", "200"),
        ("cache-control", "private"),
        ("date", "Mon, 21 Oct 2013 20:13:22 GMT"),
        ("location", "https://www.example.com"),
        ("content-encoding", "gzip"),
        ("set-cookie", "foo=ASDJKHQKBZXOQWEOPIUAXQWEOIU; max-age=3600; version=1"),
    ]

    enc = Encoder(max_table_size=256, use_huffman=True)
    dec = Decoder(max_table_size=256)

    assert enc.encode(h1) == r1_hex
    assert dec.decode(r1_hex) == h1
    assert enc.encode(h2) == r2_hex
    assert dec.decode(r2_hex) == h2
    assert enc.encode(h3) == r3_hex
    assert dec.decode(r3_hex) == h3


# ---------------------------------------------------------------------------
# 7. Huffman Malformed Padding & EOS Attacks
# ---------------------------------------------------------------------------


def test_huffman_table_and_roundtrip_all_bytes():
    assert len(HUFFMAN_TABLE) == 257
    all_bytes = bytes(range(256))
    enc = huffman_encode(all_bytes)
    assert huffman_decode(enc) == all_bytes
    assert huffman_decode(b"") == b""
    assert huffman_encode(b"") == b""


def test_huffman_padding_and_eos_attacks():
    # Extra 0xFF byte after valid string -> >7 bits of padding!
    valid = huffman_encode(b"a")  # 'a' is 5 bits + 3 bits of 1-padding = 1 byte
    with pytest.raises(CompressionError):
        huffman_decode(valid + b"\xff")

    # Padding containing a 0 bit (non-EOS prefix)
    # 'a' is 00011 (5 bits); pad with 000 instead of 111
    with pytest.raises(CompressionError):
        huffman_decode(bytes([0b00011_000]))

    # Padding containing 101
    with pytest.raises(CompressionError):
        huffman_decode(bytes([0b00011_101]))

    # Explicit EOS symbol (30 ones)
    with pytest.raises(CompressionError):
        huffman_decode(bytes([0xFF, 0xFF, 0xFF, 0xFF]))

    # String longer than remaining buffer
    with pytest.raises(CompressionError):
        decode_string(bytes([0x85, 0x01, 0x02]), 0)

    # Roundtrip via encode_string/decode_string with Huffman
    s = encode_string(b"www.example.com", huffman=True)
    assert decode_string(s, 0) == (b"www.example.com", len(s))


# ---------------------------------------------------------------------------
# 8. Dynamic Table Resize Traps & §4.2 Ordering Enforcement
# ---------------------------------------------------------------------------


def test_dynamic_table_oversized_entry_clears_table():
    dt = DynamicTable(max_size=100)
    dt.add(b"a", b"b")  # size 34
    assert dt.size == 34
    dt.add(b"x" * 80, b"y")  # size 113 > 100 -> must clear table!
    assert dt.size == 0
    assert dt.entries == []


def test_dynamic_table_size_update_rules():
    # Size update at start of block is allowed
    dec = Decoder(max_table_size=4096)
    block = encode_int(128, 5, 0x20) + _hx("82")
    assert dec.decode(block) == [(":method", "GET")]
    assert dec.dynamic_table.max_size == 128

    # Size update AFTER a header field must raise CompressionError (§4.2)
    bad_block = _hx("82") + encode_int(64, 5, 0x20)
    with pytest.raises(CompressionError):
        dec.decode(bad_block)

    # Size update exceeding SETTINGS_HEADER_TABLE_SIZE cap must raise CompressionError
    dec2 = Decoder(max_table_size=256)
    with pytest.raises(CompressionError):
        dec2.decode(encode_int(257, 5, 0x20))

    # Indexed header field with index 0 must raise CompressionError
    with pytest.raises(CompressionError):
        dec2.decode(bytes([0x80]))

    # Out-of-range dynamic index must raise CompressionError
    with pytest.raises(CompressionError):
        dec2.decode(bytes([0x80 | 62]))

    # Encoder emitting min then final when shrunk and raised before next block
    enc = Encoder(max_table_size=4096)
    enc.set_max_table_size(128)
    enc.set_max_table_size(512)
    out = enc.encode([(":method", "GET")])
    assert out == encode_int(128, 5, 0x20) + encode_int(512, 5, 0x20) + bytes([0x82])
    dec3 = Decoder(max_table_size=4096)
    assert dec3.decode(out) == [(":method", "GET")]
    assert dec3.dynamic_table.max_size == 512

    # Never-indexed mode
    enc4 = Encoder()
    nv = enc4.encode([("authorization", "Bearer secret")], never_index={"authorization"})
    assert (nv[0] & 0xF0) == 0x10
    assert dec3.decode(nv) == [("authorization", "Bearer secret")]


# ---------------------------------------------------------------------------
# 9. Frame Parsing, Interleaving, CONTINUATION, SETTINGS, Flow Control, State Machine
# ---------------------------------------------------------------------------


def test_frame_validation_rules():
    # Reserved top bit of stream ID must be ignored
    raw = serialize_frame(Frame(FrameType.DATA, 0, 1, b"x"))
    raw = raw[:5] + bytes([raw[5] | 0x80]) + raw[6:]
    f, _ = parse_frame(raw)
    assert f.stream_id == 1

    # Incomplete header / payload
    with pytest.raises(IncompleteFrameError):
        parse_frame(b"\x00\x00\x01")
    with pytest.raises(IncompleteFrameError):
        parse_frame(raw[:-1])

    # Frame exceeding max_frame_size
    big = serialize_frame(Frame(FrameType.DATA, 0, 1, b"a" * 100))
    with pytest.raises(H2ConnectionError) as exc:
        parse_frame(big, max_frame_size=50)
    assert exc.value.code == ErrorCode.FRAME_SIZE_ERROR

    # DATA on stream 0
    with pytest.raises(H2ConnectionError) as exc:
        parse_frame(serialize_frame(Frame(FrameType.DATA, 0, 0, b"x")))
    assert exc.value.code == ErrorCode.PROTOCOL_ERROR

    # DATA with bad padding
    with pytest.raises(H2ConnectionError) as exc:
        parse_frame(serialize_frame(Frame(FrameType.DATA, FLAG_PADDED, 1, bytes([5, 1, 2]))))
    assert exc.value.code == ErrorCode.PROTOCOL_ERROR

    # PRIORITY self-dependency
    with pytest.raises(H2ConnectionError) as exc:
        parse_frame(serialize_frame(Frame(FrameType.PRIORITY, 0, 3, struct.pack("!IB", 3, 10))))
    assert exc.value.code == ErrorCode.PROTOCOL_ERROR

    # SETTINGS ACK non-empty
    with pytest.raises(H2ConnectionError) as exc:
        parse_frame(serialize_frame(Frame(FrameType.SETTINGS, FLAG_ACK, 0, b"\x00")))
    assert exc.value.code == ErrorCode.FRAME_SIZE_ERROR

    # SETTINGS bad INITIAL_WINDOW_SIZE (> 2^31 - 1)
    with pytest.raises(H2ConnectionError) as exc:
        parse_frame(serialize_frame(Frame(FrameType.SETTINGS, 0, 0, struct.pack("!HI", SettingId.INITIAL_WINDOW_SIZE, 0x80000000))))
    assert exc.value.code == ErrorCode.FLOW_CONTROL_ERROR

    # WINDOW_UPDATE zero increment: connection error on stream 0, stream error on stream > 0
    with pytest.raises(H2ConnectionError) as exc:
        parse_frame(serialize_frame(Frame(FrameType.WINDOW_UPDATE, 0, 0, struct.pack("!I", 0))))
    assert exc.value.code == ErrorCode.PROTOCOL_ERROR
    with pytest.raises(H2StreamError) as exc_s:
        parse_frame(serialize_frame(Frame(FrameType.WINDOW_UPDATE, 0, 1, struct.pack("!I", 0))))
    assert exc_s.value.code == ErrorCode.PROTOCOL_ERROR
    assert exc_s.value.stream_id == 1

    # Unknown frame type is ignored cleanly
    uf, _ = parse_frame(serialize_frame(Frame(0xFE, 0, 0, b"ext")))
    assert uf.frame_type == 0xFE


def test_continuation_reassembly_and_interleaving():
    client = H2Connection(role="client")
    server = H2Connection(role="server")

    headers = [
        (":method", "GET"),
        (":scheme", "https"),
        (":path", "/resource"),
        ("x-long", "a" * 80),
    ]
    raw = client.send_headers(1, headers, end_stream=False, max_frame_size=12)
    # Must have produced HEADERS + >=1 CONTINUATION frames
    events = server.receive_bytes(raw)
    assert len(events) == 1
    assert isinstance(events[0], HeadersReceived)
    assert events[0].stream_id == 1
    assert events[0].headers == headers
    assert server.streams[1].state == StreamState.OPEN

    # Interleaving PING during open CONTINUATION MUST fail with PROTOCOL_ERROR
    server2 = H2Connection(role="server")
    enc = Encoder()
    hblock = enc.encode([(":method", "GET"), (":path", "/"), ("x-pad", "b" * 30)])
    server2.receive_frame(Frame(FrameType.HEADERS, 0, 1, hblock[:5]))
    with pytest.raises(H2ConnectionError) as exc:
        server2.receive_frame(Frame(FrameType.PING, 0, 0, b"12345678"))
    assert exc.value.code == ErrorCode.PROTOCOL_ERROR

    # Interleaving CONTINUATION on a DIFFERENT stream MUST fail with PROTOCOL_ERROR
    server3 = H2Connection(role="server")
    server3.receive_frame(Frame(FrameType.HEADERS, 0, 1, hblock[:5]))
    with pytest.raises(H2ConnectionError) as exc:
        server3.receive_frame(Frame(FrameType.CONTINUATION, FLAG_END_HEADERS, 3, hblock[5:]))
    assert exc.value.code == ErrorCode.PROTOCOL_ERROR

    # Unexpected CONTINUATION when no header block is open
    server4 = H2Connection(role="server")
    with pytest.raises(H2ConnectionError) as exc:
        server4.receive_frame(Frame(FrameType.CONTINUATION, FLAG_END_HEADERS, 1, b"\x82"))
    assert exc.value.code == ErrorCode.PROTOCOL_ERROR


def test_settings_window_delta_negative_and_overflow():
    server = H2Connection(role="server")
    client = H2Connection(role="client")

    # Open stream 1 from client -> server
    req = client.send_headers(1, [(":method", "GET"), (":path", "/")], end_stream=False)
    server.receive_bytes(req)

    # Server sends 1000 bytes of DATA on stream 1
    resp_h = server.send_headers(1, [(":status", "200")])
    client.receive_bytes(resp_h)
    server.send_data(1, b"x" * 1000)
    assert server.streams[1].remote_window == DEFAULT_INITIAL_WINDOW_SIZE - 1000

    # Peer lowers INITIAL_WINDOW_SIZE to 500 -> stream 1 remote_window becomes -500 (LEGAL per RFC 7540 §6.9.2!)
    ev = server.receive_frame(
        Frame(FrameType.SETTINGS, 0, 0, struct.pack("!HI", SettingId.INITIAL_WINDOW_SIZE, 500))
    )
    assert isinstance(ev[0], SettingsChanged) and not ev[0].ack
    assert server.streams[1].remote_window == -500

    # Server must have queued a SETTINGS ACK
    ack_bytes = server.data_to_send()
    ack_frame, _ = parse_frame(ack_bytes)
    assert ack_frame.frame_type == FrameType.SETTINGS and (ack_frame.flags & FLAG_ACK)

    # Sending DATA while remote_window is negative fails with FLOW_CONTROL_ERROR
    with pytest.raises(H2StreamError) as exc_s:
        server.send_data(1, b"y")
    assert exc_s.value.code == ErrorCode.FLOW_CONTROL_ERROR

    # Peer restores window via WINDOW_UPDATE (+600 -> +100)
    ev2 = server.receive_frame(Frame(FrameType.WINDOW_UPDATE, 0, 1, struct.pack("!I", 600)))
    assert isinstance(ev2[0], WindowUpdated) and ev2[0].delta == 600
    assert server.streams[1].remote_window == 100

    # Connection WINDOW_UPDATE overflow -> H2ConnectionError(FLOW_CONTROL_ERROR)
    with pytest.raises(H2ConnectionError) as exc_c:
        server.receive_frame(Frame(FrameType.WINDOW_UPDATE, 0, 0, struct.pack("!I", MAX_WINDOW_SIZE)))
    assert exc_c.value.code == ErrorCode.FLOW_CONTROL_ERROR

    # Stream WINDOW_UPDATE overflow -> H2StreamError(FLOW_CONTROL_ERROR)
    with pytest.raises(H2StreamError) as exc_st:
        server.receive_frame(Frame(FrameType.WINDOW_UPDATE, 0, 1, struct.pack("!I", MAX_WINDOW_SIZE)))
    assert exc_st.value.code == ErrorCode.FLOW_CONTROL_ERROR


def test_rst_stream_goaway_ping_and_state_machine():
    server = H2Connection(role="server")
    client = H2Connection(role="client")

    # Even stream ID from client on server role -> PROTOCOL_ERROR
    with pytest.raises(H2ConnectionError) as exc:
        server.receive_frame(Frame(FrameType.HEADERS, FLAG_END_HEADERS, 2, bytes([0x82])))
    assert exc.value.code == ErrorCode.PROTOCOL_ERROR

    # DATA on IDLE stream -> PROTOCOL_ERROR
    with pytest.raises(H2ConnectionError) as exc:
        server.receive_frame(Frame(FrameType.DATA, 0, 1, b"abc"))
    assert exc.value.code == ErrorCode.PROTOCOL_ERROR

    # RST_STREAM on IDLE stream -> PROTOCOL_ERROR
    with pytest.raises(H2ConnectionError) as exc:
        server.receive_frame(Frame(FrameType.RST_STREAM, 0, 1, struct.pack("!I", ErrorCode.CANCEL)))
    assert exc.value.code == ErrorCode.PROTOCOL_ERROR

    # WINDOW_UPDATE on IDLE stream -> PROTOCOL_ERROR
    with pytest.raises(H2ConnectionError) as exc:
        server.receive_frame(Frame(FrameType.WINDOW_UPDATE, 0, 1, struct.pack("!I", 10)))
    assert exc.value.code == ErrorCode.PROTOCOL_ERROR

    # Open stream 1, send padded DATA (padding counts toward local_window!)
    server.receive_bytes(client.send_headers(1, [(":method", "POST"), (":path", "/upload")]))
    padded_payload = bytes([4]) + b"hello" + b"\x00" * 4  # 10 bytes total payload
    ev = server.receive_frame(Frame(FrameType.DATA, FLAG_PADDED | FLAG_END_STREAM, 1, padded_payload))
    assert isinstance(ev[0], DataReceived) and ev[0].data == b"hello" and ev[0].end_stream
    assert server.local_window == DEFAULT_INITIAL_WINDOW_SIZE - len(padded_payload)
    assert server.streams[1].state == StreamState.HALF_CLOSED_REMOTE

    # Subsequent DATA on HALF_CLOSED_REMOTE -> STREAM_CLOSED
    with pytest.raises(H2StreamError) as exc_sc:
        server.receive_frame(Frame(FrameType.DATA, 0, 1, b"more"))
    assert exc_sc.value.code == ErrorCode.STREAM_CLOSED

    # Open stream 3, reset it via RST_STREAM
    server.receive_bytes(client.send_headers(3, [(":method", "GET"), (":path", "/cancel")]))
    ev_r = server.receive_frame(Frame(FrameType.RST_STREAM, 0, 3, struct.pack("!I", ErrorCode.CANCEL)))
    assert isinstance(ev_r[0], StreamReset) and ev_r[0].error_code == ErrorCode.CANCEL
    assert server.streams[3].state == StreamState.CLOSED

    # PING echoes ACK
    ev_p = server.receive_frame(Frame(FrameType.PING, 0, 0, b"ABCDEFGH"))
    assert isinstance(ev_p[0], PingReceived) and not ev_p[0].ack
    ping_ack, _ = parse_frame(server.data_to_send())
    assert ping_ack.frame_type == FrameType.PING and (ping_ack.flags & FLAG_ACK) and ping_ack.payload == b"ABCDEFGH"

    # GOAWAY sets flag and emits event
    ev_g = server.receive_frame(
        Frame(FrameType.GOAWAY, 0, 0, struct.pack("!II", 3, ErrorCode.NO_ERROR) + b"bye")
    )
    assert isinstance(ev_g[0], GoAwayReceived)
    assert ev_g[0].last_stream_id == 3
    assert ev_g[0].error_code == ErrorCode.NO_ERROR
    assert ev_g[0].debug_data == b"bye"
    assert server.goaway_received is True
