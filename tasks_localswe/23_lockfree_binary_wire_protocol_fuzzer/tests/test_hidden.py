from __future__ import annotations

import random
import struct
import threading
import time
import zlib

import pytest

from wireproto import (
    HEADER_SIZE,
    MAGIC,
    TRAILER_SIZE,
    VERSION,
    BackpressureError,
    ConnectionPool,
    DecompressionError,
    FatalFramingError,
    Frame,
    FrameFlag,
    FrameType,
    MalformedFrameError,
    MultiplexedSession,
    PoolExhaustedError,
    StreamDecoder,
    StreamState,
    StreamStateError,
    TLVField,
    VarintError,
    crc32c,
    decode_frame,
    decode_svarint,
    decode_tlvs,
    decode_uvarint,
    decompress_bounded,
    encode_frame,
    encode_svarint,
    encode_tlvs,
    encode_uvarint,
    zigzag_decode,
    zigzag_encode,
)


def _raw_frame(
    frame_type: int = int(FrameType.DATA),
    flags: int = 0,
    stream_id: int = 1,
    payload: bytes = b"ok",
    magic: bytes = MAGIC,
    version: int = VERSION,
    reserved: int = 0,
    hdr_reserved: int = 0,
    override_length: int | None = None,
    corrupt_crc: bool = False,
) -> bytes:
    length = len(payload) if override_length is None else override_length
    header = struct.pack(
        "!2sBBBBHII",
        magic,
        version,
        frame_type,
        flags,
        reserved,
        hdr_reserved,
        stream_id,
        length,
    )
    body = header + payload
    crc = crc32c(body)
    if corrupt_crc:
        crc ^= 0xDEADBEEF
    return body + struct.pack("!I", crc)


# ---------------------------------------------------------------------------
# Varint canonical / overflow / fuzz tests
# ---------------------------------------------------------------------------


def test_uvarint_boundaries():
    values = [
        0,
        1,
        127,
        128,
        16383,
        16384,
        (1 << 21) - 1,
        1 << 21,
        (1 << 56) - 1,
        1 << 56,
        (1 << 63) - 1,
        1 << 63,
        (1 << 64) - 1,
    ]
    for v in values:
        enc = encode_uvarint(v)
        assert len(enc) <= 10
        dec, off = decode_uvarint(enc)
        assert dec == v and off == len(enc)


@pytest.mark.parametrize(
    "bad",
    [
        b"",
        b"\x80",
        b"\x80\x00",
        b"\x81\x00",
        b"\x80\x80\x00",
        b"\xff\x80\x00",
        b"\x80\x80\x80\x80\x80\x80\x80\x80\x80\x00",
        b"\x80\x80\x80\x80\x80\x80\x80\x80\x80\x02",  # 1 << 64
        b"\xff\xff\xff\xff\xff\xff\xff\xff\xff\x7f",  # > uint64 max
        b"\x80\x80\x80\x80\x80\x80\x80\x80\x80\x80\x01",  # 11 bytes
    ],
)
def test_uvarint_rejects_noncanonical_and_overflow(bad: bytes):
    with pytest.raises(VarintError):
        decode_uvarint(bad)


def test_uvarint_max_bits_custom():
    assert encode_uvarint(255, max_bits=8) == b"\xff\x01"
    assert decode_uvarint(b"\xff\x01", max_bits=8) == (255, 2)
    with pytest.raises(VarintError):
        decode_uvarint(b"\x80\x02", max_bits=8)  # 256 overflows 8 bits
    with pytest.raises(VarintError):
        decode_uvarint(b"\x81\x00", max_bits=8)  # overlong
    with pytest.raises(ValueError):
        encode_uvarint(256, max_bits=8)
    with pytest.raises(ValueError):
        encode_uvarint(-1)


def test_uvarint_offset_and_trailing_bytes():
    buf = b"\xaa\xbb" + encode_uvarint(300) + encode_uvarint(42) + b"\xff"
    v1, off = decode_uvarint(buf, 2)
    v2, off = decode_uvarint(buf, off)
    assert (v1, v2) == (300, 42)
    assert buf[off:] == b"\xff"


def test_uvarint_fuzz_roundtrip_and_nonminimal_reject():
    rng = random.Random(2026)
    for _ in range(200):
        v = rng.getrandbits(rng.randint(1, 64))
        enc = encode_uvarint(v)
        assert decode_uvarint(enc) == (v, len(enc))
        # Append a redundant continuation 0x00 byte (non-minimal!)
        if len(enc) < 10:
            non_min = enc[:-1] + bytes([enc[-1] | 0x80, 0x00])
            with pytest.raises(VarintError):
                decode_uvarint(non_min)


def test_svarint_zigzag_edges():
    for sv in (0, -1, 1, -2, 2, -(1 << 31), (1 << 31) - 1, -(1 << 63), (1 << 63) - 1):
        zz = zigzag_encode(sv)
        assert zigzag_decode(zz) == sv
        enc = encode_svarint(sv)
        dec, off = decode_svarint(enc)
        assert dec == sv and off == len(enc)
    with pytest.raises(ValueError):
        encode_svarint(1 << 63)
    with pytest.raises(ValueError):
        encode_svarint(-(1 << 63) - 1)
    with pytest.raises(VarintError):
        decode_svarint(b"\x80\x00")


# ---------------------------------------------------------------------------
# CRC32C, Header Validation, TLV, and Decompression Bomb tests
# ---------------------------------------------------------------------------


def test_crc32c_incremental_and_vectors():
    assert crc32c(b"") == 0
    assert crc32c(b"123456789") == 0xE3069283
    part1 = crc32c(b"1234")
    assert crc32c(b"56789", initial=part1) == 0xE3069283


@pytest.mark.parametrize(
    "kwargs",
    [
        {"magic": b"XX"},
        {"version": 2},
        {"frame_type": 99},
        {"frame_type": 0},
        {"flags": 0x08},
        {"flags": 0x80},
        {"reserved": 1},
        {"hdr_reserved": 1},
        {"override_length": 1024 * 1024 + 1},
    ],
)
def test_header_fatal_errors(kwargs: dict):
    raw = _raw_frame(**kwargs)
    with pytest.raises(FatalFramingError):
        decode_frame(raw)


def test_bad_crc_is_malformed():
    raw = _raw_frame(corrupt_crc=True)
    with pytest.raises(MalformedFrameError):
        decode_frame(raw)


def test_invalid_stream_id_rules():
    for ft in (FrameType.PING, FrameType.PONG, FrameType.GOAWAY):
        with pytest.raises(MalformedFrameError):
            decode_frame(_raw_frame(frame_type=int(ft), stream_id=5, payload=b""))
    for ft in (FrameType.DATA, FrameType.HEADERS, FrameType.RST_STREAM):
        with pytest.raises(MalformedFrameError):
            decode_frame(_raw_frame(frame_type=int(ft), stream_id=0, payload=b""))


def test_decompress_bounded_exact_and_bomb():
    data = b"A" * 512
    comp = zlib.compress(data)
    assert decompress_bounded(comp, 512) == data
    with pytest.raises(DecompressionError):
        decompress_bounded(comp, 511)

    # Classic 50 MB zero-byte zip bomb (compacts to ~50 KB).
    bomb = zlib.compress(b"\x00" * (50 * 1024 * 1024), level=9)
    assert len(bomb) < 128 * 1024
    t0 = time.monotonic()
    with pytest.raises(DecompressionError):
        decompress_bounded(bomb, 4096)
    assert time.monotonic() - t0 < 0.5


def test_decompress_bounded_in_frame_bomb():
    bomb = zlib.compress(b"Z" * (20 * 1024 * 1024), level=9)
    raw = _raw_frame(
        frame_type=int(FrameType.DATA),
        flags=int(FrameFlag.COMPRESSED),
        stream_id=1,
        payload=bomb,
    )
    dec = StreamDecoder(max_frame_size=256 * 1024, max_decompressed_size=2048)
    with pytest.raises(DecompressionError):
        dec.feed(raw)
    assert dec.fatal_error is not None


def test_decompress_bounded_empty_truncated_and_trailing():
    assert decompress_bounded(zlib.compress(b""), 0) == b""
    with pytest.raises(DecompressionError):
        decompress_bounded(b"", 100)
    good = zlib.compress(b"hello world")
    with pytest.raises(DecompressionError):
        decompress_bounded(good[:-3], 100)
    with pytest.raises(DecompressionError):
        decompress_bounded(good + b"\x00", 100)


def test_compressed_frame_roundtrip():
    payload = b"the quick brown fox " * 200
    f = Frame(FrameType.DATA, stream_id=3, payload=payload)
    wire = encode_frame(f, compress=True)
    assert len(wire) < len(payload)
    decoded = decode_frame(wire)
    assert decoded.payload == payload
    assert decoded.flags & FrameFlag.COMPRESSED


def test_tlv_caps_and_corruption():
    fields = [TLVField(i, b"x" * 10) for i in range(5)]
    enc = encode_tlvs(fields)
    assert decode_tlvs(enc) == fields
    with pytest.raises(MalformedFrameError):
        decode_tlvs(enc, max_fields=4)
    with pytest.raises(MalformedFrameError):
        decode_tlvs(enc, max_value_size=9)
    # Non-minimal tag varint
    with pytest.raises(VarintError):
        decode_tlvs(b"\x80\x00\x01a")
    # Truncated value
    with pytest.raises(MalformedFrameError):
        decode_tlvs(encode_uvarint(1) + encode_uvarint(50) + b"short")
    # Huge declared length (uint64 overflow check)
    with pytest.raises(MalformedFrameError):
        decode_tlvs(encode_uvarint(1) + encode_uvarint((1 << 64) - 1) + b"x")


# ---------------------------------------------------------------------------
# Streaming Decoder 1-byte / random split / recovery tests
# ---------------------------------------------------------------------------


def test_stream_decoder_one_byte_chunks():
    frames = [
        Frame(FrameType.HEADERS, stream_id=1, payload=encode_tlvs([TLVField(1, b"GET")])),
        Frame(FrameType.DATA, stream_id=1, payload=b"hello" * 30),
        Frame(FrameType.PING, stream_id=0, payload=b"12345678"),
        Frame(FrameType.DATA, stream_id=1, payload=b"", flags=FrameFlag.END_STREAM),
    ]
    wire = b"".join(encode_frame(f) for f in frames)
    dec = StreamDecoder()
    out: list[Frame] = []
    for i in range(len(wire)):
        out.extend(dec.feed(wire[i : i + 1]))
    assert out == frames
    assert dec.pending_bytes == 0


def test_stream_decoder_empty_chunks_and_random_splits():
    rng = random.Random(42)
    frames = [
        Frame(FrameType.DATA, stream_id=i + 1, payload=bytes(rng.getrandbits(8) for _ in range(rng.randint(0, 500))))
        for i in range(40)
    ]
    wire = b"".join(encode_frame(f) for f in frames)
    for trial in range(5):
        dec = StreamDecoder()
        out: list[Frame] = []
        pos = 0
        while pos < len(wire):
            step = rng.choice([0, 1, 1, 2, 3, 7, 15, 16, 17, 64, 512])
            out.extend(dec.feed(wire[pos : pos + step]))
            pos += step
        assert out == frames
        assert dec.pending_bytes == 0


def test_stream_decoder_fails_fast_on_oversized_header():
    # Only send 16 bytes claiming 100 MB payload!
    header = struct.pack("!2sBBBBHII", MAGIC, VERSION, int(FrameType.DATA), 0, 0, 0, 1, 100 * 1024 * 1024)
    dec = StreamDecoder(max_frame_size=4096)
    with pytest.raises(FatalFramingError):
        dec.feed(header)
    # Latched!
    with pytest.raises(FatalFramingError):
        dec.feed(encode_frame(Frame(FrameType.PING, stream_id=0, payload=b"ok")))
    # Reset recovers.
    dec.reset()
    out = dec.feed(encode_frame(Frame(FrameType.PING, stream_id=0, payload=b"ok")))
    assert len(out) == 1


def test_stream_decoder_recovers_from_bad_crc_in_tolerant_mode():
    good1 = Frame(FrameType.DATA, stream_id=1, payload=b"first")
    bad = _raw_frame(frame_type=int(FrameType.DATA), stream_id=2, payload=b"corrupt", corrupt_crc=True)
    good2 = Frame(FrameType.DATA, stream_id=3, payload=b"third")
    wire = encode_frame(good1) + bad + encode_frame(good2)

    dec = StreamDecoder()
    frames, errors = dec.feed_tolerant(wire)
    assert frames == [good1, good2]
    assert len(errors) == 1 and isinstance(errors[0], MalformedFrameError)


def test_stream_decoder_recovers_from_bad_crc_in_feed_mode():
    bad = _raw_frame(frame_type=int(FrameType.DATA), stream_id=2, payload=b"corrupt", corrupt_crc=True)
    good = Frame(FrameType.DATA, stream_id=3, payload=b"after")
    wire = bad + encode_frame(good)

    dec = StreamDecoder()
    with pytest.raises(MalformedFrameError):
        dec.feed(wire)
    # Remaining valid frame must still decode cleanly!
    frames = dec.feed(b"")
    assert frames == [good]


def test_stream_decoder_tolerant_stops_on_fatal():
    good = Frame(FrameType.DATA, stream_id=1, payload=b"before")
    fatal = _raw_frame(magic=b"NO", stream_id=1, payload=b"bad")
    after = Frame(FrameType.DATA, stream_id=2, payload=b"unreachable")
    dec = StreamDecoder()
    frames, errors = dec.feed_tolerant(encode_frame(good) + fatal + encode_frame(after))
    assert frames == [good]
    assert len(errors) == 1 and isinstance(errors[0], FatalFramingError)
    # Remains latched
    frames2, errors2 = dec.feed_tolerant(encode_frame(after))
    assert frames2 == [] and isinstance(errors2[0], FatalFramingError)


def test_stream_decoder_tolerant_one_byte_chunks_mixed_errors():
    good1 = Frame(FrameType.DATA, stream_id=1, payload=b"one")
    bad1 = _raw_frame(frame_type=int(FrameType.PING), stream_id=9, payload=b"")  # invalid stream id
    bad2 = _raw_frame(frame_type=int(FrameType.DATA), stream_id=5, payload=b"xyz", corrupt_crc=True)
    good2 = Frame(FrameType.DATA, stream_id=7, payload=b"two")
    wire = encode_frame(good1) + bad1 + bad2 + encode_frame(good2)
    dec = StreamDecoder()
    all_frames: list[Frame] = []
    all_errors: list[Exception] = []
    for i in range(len(wire)):
        fs, es = dec.feed_tolerant(wire[i : i + 1])
        all_frames.extend(fs)
        all_errors.extend(es)
    assert all_frames == [good1, good2]
    assert len(all_errors) == 2
    assert all(isinstance(e, MalformedFrameError) for e in all_errors)


def test_stream_decoder_large_one_byte_feed_performance():
    frames = [Frame(FrameType.DATA, stream_id=1, payload=b"x" * 200) for _ in range(100)]
    wire = b"".join(encode_frame(f) for f in frames)
    dec = StreamDecoder()
    t0 = time.monotonic()
    out: list[Frame] = []
    for i in range(len(wire)):
        out.extend(dec.feed(wire[i : i + 1]))
    assert len(out) == 100
    assert time.monotonic() - t0 < 2.0


# ---------------------------------------------------------------------------
# MultiplexedSession flow control, out-of-order streams, lifecycle tests
# ---------------------------------------------------------------------------


def test_session_interleaved_streams_random_chunks():
    rng = random.Random(101)
    sids = [1, 3, 5, 7, 11]
    expected: dict[int, bytearray] = {s: bytearray() for s in sids}
    wire_parts: list[bytes] = []
    for _ in range(80):
        sid = rng.choice(sids)
        chunk = bytes(rng.getrandbits(8) for _ in range(rng.randint(1, 100)))
        expected[sid].extend(chunk)
        wire_parts.append(encode_frame(Frame(FrameType.DATA, stream_id=sid, payload=chunk)))
    for sid in sids:
        wire_parts.append(
            encode_frame(Frame(FrameType.DATA, stream_id=sid, payload=b"", flags=FrameFlag.END_STREAM))
        )
    wire = b"".join(wire_parts)

    session = MultiplexedSession(initial_window=100000, max_concurrent_streams=16)
    pos = 0
    while pos < len(wire):
        step = rng.randint(1, 37)
        session.receive_bytes(wire[pos : pos + step])
        pos += step
    for sid in sids:
        data, eof = session.read_stream(sid)
        assert data == bytes(expected[sid])
        assert eof is True


def test_session_send_splits_large_payload():
    session = MultiplexedSession(initial_window=5000, max_frame_size=100)
    payload = b"m" * 350
    frames = session.send_data(1, payload, end_stream=True)
    assert len(frames) == 4
    assert [len(f.payload) for f in frames] == [100, 100, 100, 50]
    assert all(not (f.flags & FrameFlag.END_STREAM) for f in frames[:-1])
    assert frames[-1].flags & FrameFlag.END_STREAM
    assert b"".join(f.payload for f in frames) == payload
    assert session.conn_send_window == 5000 - 350


def test_session_send_backpressure_atomic():
    session = MultiplexedSession(initial_window=10)
    with pytest.raises(BackpressureError):
        session.send_data(1, b"x" * 11)
    assert session.conn_send_window == 10
    assert session.active_streams == 0
    frames = session.send_data(1, b"x" * 10)
    assert len(frames) == 1
    assert session.conn_send_window == 0
    with pytest.raises(BackpressureError):
        session.send_data(1, b"y")


def test_session_recv_backpressure_and_window_replenish():
    sender = MultiplexedSession(initial_window=1000)
    receiver = MultiplexedSession(initial_window=100)
    receiver.receive_bytes(encode_frame(Frame(FrameType.DATA, stream_id=1, payload=b"a" * 60)))
    assert receiver.conn_recv_window == 40
    with pytest.raises(BackpressureError):
        receiver.receive_bytes(encode_frame(Frame(FrameType.DATA, stream_id=1, payload=b"b" * 41)))
    assert receiver.conn_recv_window == 40
    data, eof = receiver.read_stream(1)
    assert data == b"a" * 60 and eof is False
    assert receiver.conn_recv_window == 100
    updates = receiver.drain_control_frames()
    assert len(updates) == 2
    assert all(f.frame_type == FrameType.WINDOW_UPDATE for f in updates)
    # Apply updates back to sender
    for u in updates:
        sender.receive_frame(u)
    # Now receiver can accept 100 more bytes
    receiver.receive_bytes(encode_frame(Frame(FrameType.DATA, stream_id=1, payload=b"c" * 100)))
    data2, _ = receiver.read_stream(1)
    assert data2 == b"c" * 100


def test_session_max_concurrent_streams_and_rst():
    session = MultiplexedSession(max_concurrent_streams=2)
    session.receive_frame(Frame(FrameType.DATA, stream_id=1, payload=b"a"))
    session.receive_frame(Frame(FrameType.DATA, stream_id=3, payload=b"b"))
    with pytest.raises(StreamStateError):
        session.receive_frame(Frame(FrameType.DATA, stream_id=5, payload=b"c"))
    session.receive_frame(Frame(FrameType.RST_STREAM, stream_id=1))
    assert session.stream_state(1) == StreamState.CLOSED
    assert session.active_streams == 1
    session.receive_frame(Frame(FrameType.DATA, stream_id=5, payload=b"c"))
    assert session.active_streams == 2


def test_session_data_after_end_stream_rejected():
    session = MultiplexedSession()
    session.receive_frame(
        Frame(FrameType.DATA, stream_id=1, payload=b"hi", flags=FrameFlag.END_STREAM)
    )
    with pytest.raises(StreamStateError):
        session.receive_frame(Frame(FrameType.DATA, stream_id=1, payload=b"more"))


def test_session_window_update_validation_and_overflow():
    session = MultiplexedSession(initial_window=100)
    with pytest.raises(MalformedFrameError):
        session.receive_frame(Frame(FrameType.WINDOW_UPDATE, stream_id=0, payload=b"\x00\x00"))
    with pytest.raises(MalformedFrameError):
        session.receive_frame(Frame(FrameType.WINDOW_UPDATE, stream_id=0, payload=struct.pack("!I", 0)))
    with pytest.raises(BackpressureError):
        session.receive_frame(
            Frame(FrameType.WINDOW_UPDATE, stream_id=0, payload=struct.pack("!I", 0x7FFFFFFF))
        )
    with pytest.raises(BackpressureError):
        session.grant_credit(0, 0)
    with pytest.raises(BackpressureError):
        session.grant_credit(0, 0x80000000)


def test_session_ping_pong_and_goaway():
    session = MultiplexedSession()
    session.receive_frame(Frame(FrameType.PING, stream_id=0, payload=b"abcdef01"))
    ctrl = session.drain_control_frames()
    assert len(ctrl) == 1
    assert ctrl[0].frame_type == FrameType.PONG
    assert ctrl[0].payload == b"abcdef01"
    assert ctrl[0].flags & FrameFlag.ACK
    # PONG does not generate another PONG
    session.receive_frame(ctrl[0])
    assert session.drain_control_frames() == []
    # GOAWAY records last stream id
    session.receive_frame(Frame(FrameType.GOAWAY, stream_id=0, payload=struct.pack("!I", 42)))
    assert session.goaway_received is True
    assert session.last_stream_id == 42


def test_session_conn_level_window_across_streams():
    session = MultiplexedSession(initial_window=100)
    session.receive_frame(Frame(FrameType.DATA, stream_id=1, payload=b"a" * 60))
    session.receive_frame(Frame(FrameType.DATA, stream_id=3, payload=b"b" * 40))
    assert session.conn_recv_window == 0
    with pytest.raises(BackpressureError):
        session.receive_frame(Frame(FrameType.DATA, stream_id=5, payload=b"c"))


def test_session_send_closed_stream_rejected():
    session = MultiplexedSession()
    session.send_data(1, b"done", end_stream=True)
    with pytest.raises(StreamStateError):
        session.send_data(1, b"again")


def test_session_read_partial_chunks_eof():
    session = MultiplexedSession()
    session.receive_frame(
        Frame(FrameType.DATA, stream_id=2, payload=b"abcdef", flags=FrameFlag.END_STREAM)
    )
    assert session.read_stream(2, 2) == (b"ab", False)
    assert session.read_stream(2, 3) == (b"cde", False)
    assert session.read_stream(2, 10) == (b"f", True)


# ---------------------------------------------------------------------------
# Fair Connection Pool starvation & concurrency tests
# ---------------------------------------------------------------------------


def test_pool_no_starvation_under_hot_tenant_flood():
    pool = ConnectionPool(max_connections=2, max_queue_size=500)
    c1 = pool.request("hot")
    c2 = pool.request("hot")
    assert c1 is not None and c2 is not None
    # Hot tenant floods 100 queued requests.
    for i in range(100):
        assert pool.request("hot", f"hot-{i}") is None
    # Serve 20 releases to let hot accumulate virtual time.
    active = [c1, c2]
    for _ in range(20):
        conn = active.pop(0)
        res = pool.release(conn)
        assert res is not None and res[0] == "hot"
        active.append(conn)
    # Now cold tenant submits 1 request — must NOT wait behind 80 hot requests!
    assert pool.request("cold", "cold-1") is None
    served_tenants = []
    for _ in range(5):
        conn = active.pop(0)
        res = pool.release(conn)
        assert res is not None
        served_tenants.append(res[0])
        active.append(conn)
    assert "cold" in served_tenants


def test_pool_round_robin_fairness_across_tenants():
    pool = ConnectionPool(max_connections=1, max_queue_size=500)
    conn = pool.request("setup")
    assert conn is not None
    for t in ("A", "B", "C"):
        for i in range(20):
            assert pool.request(t, f"{t}-{i}") is None
    counts = {"A": 0, "B": 0, "C": 0}
    last_idx = {"A": -1, "B": -1, "C": -1}
    for _ in range(30):
        res = pool.release(conn)
        assert res is not None
        t, rid = res
        idx = int(rid.split("-")[1])
        assert idx == last_idx[t] + 1  # strict FIFO per tenant
        last_idx[t] = idx
        counts[t] += 1
    assert counts == {"A": 10, "B": 10, "C": 10}


def test_pool_max_per_tenant_cap_and_skip():
    pool = ConnectionPool(max_connections=3, max_per_tenant=1)
    c1 = pool.request("hot", "h1")
    assert c1 is not None
    assert pool.request("hot", "h2") is None  # capped!
    # Idle connections remain available for other tenants!
    c2 = pool.request("cold1", "c1")
    c3 = pool.request("cold2", "c2")
    assert c2 is not None and c3 is not None
    assert pool.idle_count == 0
    # Releasing cold1 must NOT assign to capped "hot"
    assert pool.release(c2) is None
    assert pool.idle_count == 1
    # Releasing hot's conn unblocks h2!
    res = pool.release(c1)
    assert res == ("hot", "h2")


def test_pool_queue_full_raises():
    pool = ConnectionPool(max_connections=1, max_queue_size=2)
    c = pool.request("a")
    assert c is not None
    assert pool.request("a") is None
    assert pool.request("a") is None
    with pytest.raises(PoolExhaustedError):
        pool.request("a")


def test_pool_release_unknown_raises():
    pool = ConnectionPool(1)
    with pytest.raises(ValueError):
        pool.release("conn-999")


def test_pool_blocking_acquire_multithreaded():
    pool = ConnectionPool(max_connections=2, max_queue_size=100)
    errors: list[Exception] = []
    served: dict[str, int] = {"hot": 0, "cold": 0}
    mu = threading.Lock()

    def worker(tenant: str, iters: int) -> None:
        try:
            for _ in range(iters):
                conn = pool.acquire(tenant, timeout=3.0)
                time.sleep(0.002)
                with mu:
                    served[tenant] += 1
                pool.release(conn)
        except Exception as exc:
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=("hot", 20)) for _ in range(3)]
    threads.append(threading.Thread(target=worker, args=("cold", 5)))
    for th in threads:
        th.start()
    for th in threads:
        th.join(timeout=5.0)
    assert not errors, f"errors: {errors}"
    assert served["hot"] == 60
    assert served["cold"] == 5
    assert pool.active_count == 0
    assert pool.idle_count == 2
    assert pool.queued_count == 0


def test_pool_acquire_timeout_cleans_queue():
    pool = ConnectionPool(max_connections=1, max_queue_size=10)
    c = pool.request("holder")
    assert c is not None
    with pytest.raises(PoolExhaustedError):
        pool.acquire("waiter", timeout=0.05)
    assert pool.queued_count == 0
    assert pool.release(c) is None
    assert pool.idle_count == 1


def test_fuzz_random_corrupted_bytes_never_hang_or_crash():
    rng = random.Random(999)
    good = encode_frame(Frame(FrameType.DATA, stream_id=1, payload=b"hello"))
    for _ in range(50):
        buf = bytearray(good)
        for _ in range(rng.randint(1, 3)):
            idx = rng.randrange(len(buf))
            buf[idx] ^= rng.randint(1, 255)
        dec = StreamDecoder(max_frame_size=4096, max_decompressed_size=4096)
        try:
            dec.feed(bytes(buf))
        except (FatalFramingError, MalformedFrameError):
            pass


def test_fuzz_valid_frame_random_boundaries_end_to_end():
    rng = random.Random(777)
    s = MultiplexedSession(initial_window=1024 * 1024, max_concurrent_streams=64)
    expected: dict[int, bytes] = {}
    frames: list[Frame] = []
    for sid in range(1, 21):
        data = bytes(rng.getrandbits(8) for _ in range(rng.randint(1, 300)))
        expected[sid] = data
        compress = rng.choice([True, False])
        frames.append(Frame(FrameType.DATA, stream_id=sid, payload=data, flags=FrameFlag.END_STREAM))
        frames[-1] = Frame(
            FrameType.DATA,
            stream_id=sid,
            payload=data,
            flags=(FrameFlag.END_STREAM | (FrameFlag.COMPRESSED if compress else FrameFlag.NONE)),
        )
    wire = b"".join(encode_frame(f) for f in frames)
    pos = 0
    while pos < len(wire):
        step = rng.randint(1, 13)
        s.receive_bytes(wire[pos : pos + step])
        pos += step
    for sid, want in expected.items():
        got, eof = s.read_stream(sid)
        assert got == want and eof is True
