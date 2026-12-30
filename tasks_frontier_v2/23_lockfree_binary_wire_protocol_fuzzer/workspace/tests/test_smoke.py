from wireproto import (
    ConnectionPool,
    Frame,
    FrameFlag,
    FrameType,
    MultiplexedSession,
    StreamDecoder,
    TLVField,
    crc32c,
    decode_frame,
    decode_svarint,
    decode_tlvs,
    decode_uvarint,
    encode_frame,
    encode_svarint,
    encode_tlvs,
    encode_uvarint,
)


def test_varint_roundtrip():
    for v in (0, 1, 127, 128, 300, 16384, (1 << 32) - 1, (1 << 64) - 1):
        enc = encode_uvarint(v)
        dec, off = decode_uvarint(enc)
        assert dec == v
        assert off == len(enc)
    for sv in (0, -1, 1, -123456, 123456, -(1 << 63), (1 << 63) - 1):
        enc = encode_svarint(sv)
        dec, off = decode_svarint(enc)
        assert dec == sv
        assert off == len(enc)


def test_crc32c_standard_vector():
    assert crc32c(b"123456789") == 0xE3069283


def test_frame_and_tlv_roundtrip():
    payload = encode_tlvs([TLVField(1, b"hello"), TLVField(2, b"world")])
    frame = Frame(FrameType.DATA, stream_id=7, payload=payload, flags=FrameFlag.END_STREAM)
    raw = encode_frame(frame)
    decoded = decode_frame(raw)
    assert decoded == frame
    assert decode_tlvs(decoded.payload) == [TLVField(1, b"hello"), TLVField(2, b"world")]


def test_decoder_whole_frame():
    decoder = StreamDecoder()
    raw = encode_frame(Frame(FrameType.PING, stream_id=0, payload=b"ping1234"))
    frames = decoder.feed(raw)
    assert len(frames) == 1
    assert frames[0].payload == b"ping1234"


def test_session_basic_send_receive():
    s1 = MultiplexedSession()
    s2 = MultiplexedSession()
    frames = s1.send_data(1, b"abc", end_stream=True)
    wire = b"".join(encode_frame(f) for f in frames)
    s2.receive_bytes(wire)
    data, eof = s2.read_stream(1)
    assert data == b"abc"
    assert eof is True


def test_pool_basic():
    pool = ConnectionPool(2)
    c1 = pool.request("t1")
    c2 = pool.request("t2")
    assert c1 is not None and c2 is not None
    assert pool.active_count == 2
    assert pool.release(c1) is None
    assert pool.idle_count == 1
