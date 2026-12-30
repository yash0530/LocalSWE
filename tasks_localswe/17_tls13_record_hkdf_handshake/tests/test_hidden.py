from __future__ import annotations

import hashlib
import hmac
import random
import struct

import pytest

from tls13.errors import (
    AlertDescription,
    BadRecordMacError,
    DecodeError,
    DecryptError,
    DowngradeDetectedError,
    IllegalParameterError,
    ProtocolVersionError,
    RecordOverflowError,
    ReplayDetectedError,
    TLSError,
    UnexpectedMessageError,
)
from tls13.handshake import (
    DOWNGRADE_SENTINEL_TLS11,
    DOWNGRADE_SENTINEL_TLS12,
    HRR_RANDOM,
    AlertLevel,
    AlertMessage,
    AntiReplayWindow,
    Certificate,
    CertificateVerify,
    ClientHandshake,
    ClientHello,
    EncryptedExtensions,
    Finished,
    HandshakeState,
    KeyUpdate,
    NewSessionTicket,
    ServerHandshake,
    ServerHello,
    default_cert_sign,
)
from tls13.hkdf import (
    compute_finished_key,
    compute_verify_data,
    derive_secret,
    derive_traffic_keys,
    hkdf_expand,
    hkdf_expand_label,
    hkdf_extract,
    next_traffic_secret,
    verify_finished,
)
from tls13.key_schedule import KeySchedule, TranscriptHash
from tls13.record import (
    MAX_CIPHERTEXT_LENGTH,
    MAX_INNER_PLAINTEXT_LENGTH,
    MAX_PLAINTEXT_LENGTH,
    MAX_SEQUENCE_NUMBER,
    TLS_LEGACY_RECORD_VERSION,
    ContentType,
    HmacCtrAEAD,
    RecordLayer,
    compute_nonce,
    decode_inner_plaintext,
    encode_inner_plaintext,
)


def _ref_hkdf_expand_label(secret: bytes, label: bytes, context: bytes, length: int, hash_fn=hashlib.sha256) -> bytes:
    full = b"tls13 " + label
    info = struct.pack("!HB", length, len(full)) + full + struct.pack("!B", len(context)) + context
    hlen = hash_fn().digest_size
    t = b""
    okm = b""
    i = 1
    while len(okm) < length:
        t = hmac.new(secret, t + info + bytes([i]), hash_fn).digest()
        okm += t
        i += 1
    return okm[:length]


def _do_handshake(
    dhe: bytes = b"\x42" * 32,
    cert_key: bytes = b"server-cert-key-001",
    hash_name: str = "sha256",
    clock=None,
    anti_replay: AntiReplayWindow | None = None,
    ticket_store=None,
    psk: bytes | None = None,
    psk_ticket: NewSessionTicket | None = None,
) -> tuple[ClientHandshake, ServerHandshake]:
    client = ClientHandshake(
        dhe_shared_secret=dhe,
        server_cert_key=cert_key,
        client_random=b"\x11" * 32,
        hash_name=hash_name,
        psk=psk,
        psk_ticket=psk_ticket,
        clock=clock,
    )
    server = ServerHandshake(
        dhe_shared_secret=dhe,
        cert_key=cert_key,
        certificate=b"test-leaf-cert",
        server_random=b"\x22" * 32,
        hash_name=hash_name,
        anti_replay=anti_replay,
        ticket_store=ticket_store,
        clock=clock,
    )
    ch_rec = client.start()
    sh_rec, s_flight = server.process_client_hello_record(ch_rec)
    client.process_server_hello_record(sh_rec)
    c_fin_rec = None
    for rec in s_flight:
        ev = client.process_record(rec)
        if ev.outbound_records:
            c_fin_rec = ev.outbound_records[0]
    assert c_fin_rec is not None
    server.process_record(c_fin_rec)
    return client, server


def _tamper_record_with_layer(layer: RecordLayer, ct: ContentType, payload: bytes) -> bytes:
    return layer.seal_record(ct, payload)


# ---------------------------------------------------------------------------
# HKDF & RFC 8448 §3 Key Schedule Vectors
# ---------------------------------------------------------------------------


def test_rfc8448_early_and_derived_vectors() -> None:
    early = hkdf_extract(b"\x00" * 32, b"\x00" * 32, "sha256")
    assert early.hex() == "33ad0a1c607ec03b09e6cd9893680ce210adf300aa1f2660e1b22e10f170f92a"
    derived = derive_secret(early, "derived", b"", hash_name="sha256")
    assert derived.hex() == "6f2615a108c702c5678f54fc9dbab69716c076189c48250cebeac3576c3611ba"


def test_rfc8446_full_key_schedule_sha256_reference() -> None:
    dhe = bytes.fromhex("8bd4054fb55b9d63fdfbacf9f04b9f0d35e6d63f537563efd46272900f89492d")
    ch_sh = b"clienthello-bytes||serverhello-bytes"
    ch_sfin = ch_sh + b"||ee||cert||cv||sfin"
    ch_cfin = ch_sfin + b"||cfin"

    ks = KeySchedule("sha256")
    early = ks.init_early(None)
    derived_1 = _ref_hkdf_expand_label(early, b"derived", hashlib.sha256(b"").digest(), 32)
    exp_hs = hmac.new(derived_1, dhe, hashlib.sha256).digest()
    assert ks.advance_handshake(dhe) == exp_hs

    h_ch_sh = hashlib.sha256(ch_sh).digest()
    c_hs, s_hs = ks.derive_handshake_traffic_secrets(h_ch_sh)
    assert c_hs == _ref_hkdf_expand_label(exp_hs, b"c hs traffic", h_ch_sh, 32)
    assert s_hs == _ref_hkdf_expand_label(exp_hs, b"s hs traffic", h_ch_sh, 32)

    derived_2 = _ref_hkdf_expand_label(exp_hs, b"derived", hashlib.sha256(b"").digest(), 32)
    exp_master = hmac.new(derived_2, b"\x00" * 32, hashlib.sha256).digest()
    assert ks.advance_master() == exp_master

    h_ch_sfin = hashlib.sha256(ch_sfin).digest()
    c_ap, s_ap = ks.derive_application_traffic_secrets(h_ch_sfin)
    assert c_ap == _ref_hkdf_expand_label(exp_master, b"c ap traffic", h_ch_sfin, 32)
    assert s_ap == _ref_hkdf_expand_label(exp_master, b"s ap traffic", h_ch_sfin, 32)

    exp_ems = ks.derive_exporter_master_secret(h_ch_sfin)
    assert exp_ems == _ref_hkdf_expand_label(exp_master, b"exp master", h_ch_sfin, 32)

    h_ch_cfin = hashlib.sha256(ch_cfin).digest()
    rms = ks.derive_resumption_master_secret(h_ch_cfin)
    assert rms == _ref_hkdf_expand_label(exp_master, b"res master", h_ch_cfin, 32)

    # Traffic key/iv & key update
    key, iv = derive_traffic_keys(s_hs, 16, 12, "sha256")
    assert key == _ref_hkdf_expand_label(s_hs, b"key", b"", 16)
    assert iv == _ref_hkdf_expand_label(s_hs, b"iv", b"", 12)
    upd = next_traffic_secret(s_ap, "sha256")
    assert upd == _ref_hkdf_expand_label(s_ap, b"traffic upd", b"", 32)
    assert upd != s_ap


def test_hkdf_sha384_key_schedule_and_exporter() -> None:
    ks = KeySchedule("sha384")
    psk = b"\xaa" * 48
    early = ks.init_early(psk)
    assert len(early) == 48
    binder = ks.derive_binder_key(external=True)
    assert binder == _ref_hkdf_expand_label(early, b"ext binder", hashlib.sha384(b"").digest(), 48, hashlib.sha384)
    res_binder = ks.derive_binder_key(external=False)
    assert res_binder != binder
    hs = ks.advance_handshake(b"\xbb" * 48)
    assert len(hs) == 48
    ms = ks.advance_master()
    assert len(ms) == 48
    h = hashlib.sha384(b"transcript").digest()
    ems = ks.derive_exporter_master_secret(h)
    ctx = b"my-exporter-context"
    out = ks.derive_exporter(ems, "EXPORTER-Test", ctx, 40)
    inter = _ref_hkdf_expand_label(ems, b"EXPORTER-Test", hashlib.sha384(b"").digest(), 48, hashlib.sha384)
    expected = _ref_hkdf_expand_label(inter, b"exporter", hashlib.sha384(ctx).digest(), 40, hashlib.sha384)
    assert out == expected


def test_hkdf_resumption_psk_depends_on_nonce() -> None:
    ks = KeySchedule("sha256")
    rms = b"\x55" * 32
    p0 = ks.derive_resumption_psk(rms, b"\x00\x00")
    p1 = ks.derive_resumption_psk(rms, b"\x00\x01")
    assert p0 != p1
    assert p1 == _ref_hkdf_expand_label(rms, b"resumption", b"\x00\x01", 32)


def test_hkdf_expand_label_bounds_and_prefix() -> None:
    secret = b"\x11" * 32
    assert hkdf_expand_label(secret, "key", b"", 16) != hkdf_expand_label(secret, "tls13 key", b"", 16)
    with pytest.raises(ValueError):
        hkdf_expand_label(secret, "a" * 250, b"", 16)
    with pytest.raises(ValueError):
        hkdf_expand_label(secret, "k", b"x" * 256, 16)
    with pytest.raises(ValueError):
        hkdf_expand(secret, b"info", 255 * 32 + 1, "sha256")
    with pytest.raises(ValueError):
        hkdf_expand(secret, b"info", -1, "sha256")
    with pytest.raises(ValueError):
        derive_secret(secret, "derived", b"abc", transcript_hash=b"\x00" * 32)
    with pytest.raises(ValueError):
        derive_secret(secret, "derived", transcript_hash=b"\x00" * 16)


def test_verify_finished_uses_constant_time(monkeypatch: pytest.MonkeyPatch) -> None:
    called = False
    real_compare = hmac.compare_digest

    def spy(a, b):
        nonlocal called
        called = True
        return real_compare(a, b)

    monkeypatch.setattr(hmac, "compare_digest", spy)
    fk = compute_finished_key(b"\x01" * 32)
    th = hashlib.sha256(b"msg").digest()
    vd = compute_verify_data(fk, th)
    assert verify_finished(fk, th, vd) is True
    assert called is True
    assert verify_finished(fk, th, vd[:-1] + bytes([vd[-1] ^ 1])) is False


def test_transcript_hash_clone_independent() -> None:
    t1 = TranscriptHash("sha256")
    t1.update(b"hello ")
    t2 = t1.clone()
    t1.update(b"world")
    t2.update(b"tls13")
    assert t1.digest() == hashlib.sha256(b"hello world").digest()
    assert t2.digest() == hashlib.sha256(b"hello tls13").digest()


def test_key_schedule_enforces_phase_order() -> None:
    ks = KeySchedule("sha256")
    with pytest.raises(RuntimeError):
        ks.advance_handshake(b"\x00" * 32)
    with pytest.raises(RuntimeError):
        ks.derive_binder_key()
    ks.init_early()
    with pytest.raises(RuntimeError):
        ks.init_early()
    with pytest.raises(RuntimeError):
        ks.derive_handshake_traffic_secrets(b"\x00" * 32)
    ks.advance_handshake(b"\x01" * 32)
    with pytest.raises(RuntimeError):
        ks.advance_handshake(b"\x01" * 32)
    with pytest.raises(RuntimeError):
        ks.derive_application_traffic_secrets(b"\x00" * 32)
    ks.advance_master()
    with pytest.raises(RuntimeError):
        ks.advance_master()


# ---------------------------------------------------------------------------
# Record Layer, Nonce, Padding & Boundary Fuzzing
# ---------------------------------------------------------------------------


def test_compute_nonce_rfc8446_left_padded() -> None:
    iv = bytes(range(12))
    assert compute_nonce(iv, 0) == iv
    n1 = compute_nonce(iv, 1)
    assert n1[:11] == iv[:11] and n1[11] == iv[11] ^ 1
    n_big = compute_nonce(iv, 0x0102030405060708)
    expected = iv[:4] + bytes(a ^ b for a, b in zip(iv[4:], bytes.fromhex("0102030405060708")))
    assert n_big == expected
    with pytest.raises(RecordOverflowError):
        compute_nonce(iv, -1)
    with pytest.raises(RecordOverflowError):
        compute_nonce(iv, MAX_SEQUENCE_NUMBER + 1)


def test_inner_plaintext_padding_validation() -> None:
    inner = encode_inner_plaintext(ContentType.APPLICATION_DATA, b"abc", pad_len=10)
    assert decode_inner_plaintext(inner) == (ContentType.APPLICATION_DATA, b"abc")

    # Zero-length application data is legal in TLS 1.3
    assert decode_inner_plaintext(encode_inner_plaintext(ContentType.APPLICATION_DATA, b"", pad_len=5)) == (
        ContentType.APPLICATION_DATA,
        b"",
    )

    # All-zero inner plaintext must be rejected
    with pytest.raises(UnexpectedMessageError):
        decode_inner_plaintext(b"\x00" * 16)
    with pytest.raises(UnexpectedMessageError):
        decode_inner_plaintext(b"")

    # Invalid / forbidden content types
    for bad_ct in (0, 20, 24, 99, 255):
        with pytest.raises(UnexpectedMessageError):
            decode_inner_plaintext(b"payload" + bytes([bad_ct]) + b"\x00\x00")
    with pytest.raises(UnexpectedMessageError):
        encode_inner_plaintext(ContentType.CHANGE_CIPHER_SPEC, b"\x01")
    with pytest.raises(UnexpectedMessageError):
        encode_inner_plaintext(ContentType.INVALID, b"x")

    # Zero-length handshake / alert fragments forbidden
    with pytest.raises(UnexpectedMessageError):
        encode_inner_plaintext(ContentType.HANDSHAKE, b"")
    with pytest.raises(UnexpectedMessageError):
        decode_inner_plaintext(bytes([ContentType.HANDSHAKE]) + b"\x00\x00")
    with pytest.raises(UnexpectedMessageError):
        decode_inner_plaintext(bytes([ContentType.ALERT]) + b"\x00")

    # Exact boundary sizes
    max_app = encode_inner_plaintext(ContentType.APPLICATION_DATA, b"x" * MAX_PLAINTEXT_LENGTH, pad_len=0)
    assert len(max_app) == MAX_INNER_PLAINTEXT_LENGTH
    assert decode_inner_plaintext(max_app) == (ContentType.APPLICATION_DATA, b"x" * MAX_PLAINTEXT_LENGTH)

    with pytest.raises(RecordOverflowError):
        encode_inner_plaintext(ContentType.APPLICATION_DATA, b"x" * MAX_PLAINTEXT_LENGTH, pad_len=1)
    with pytest.raises(RecordOverflowError):
        encode_inner_plaintext(ContentType.APPLICATION_DATA, b"x" * (MAX_PLAINTEXT_LENGTH + 1))
    with pytest.raises(RecordOverflowError):
        decode_inner_plaintext(b"x" * (MAX_INNER_PLAINTEXT_LENGTH) + bytes([ContentType.APPLICATION_DATA]))


def test_record_layer_aad_and_tamper_rejection() -> None:
    secret = hkdf_extract(b"", b"aad-test")
    tx = RecordLayer(secret)
    rx = RecordLayer(secret)
    rec = tx.seal_record(ContentType.APPLICATION_DATA, b"secret-message", pad_len=3)

    # Flip every single byte position in header, ciphertext, and tag
    for idx in range(len(rec)):
        mutated = bytearray(rec)
        mutated[idx] ^= 0x01
        with pytest.raises(TLSError):
            rx.open_record(bytes(mutated))
    # Truncation and trailing garbage
    for cut in (1, 5, 10, len(rec) - 1):
        with pytest.raises(TLSError):
            rx.open_record(rec[:cut])
    with pytest.raises(DecodeError):
        rx.open_record(rec + b"\x00")
    # Sequence counter was not corrupted by rejected records; valid record still opens
    assert rx.open_record(rec) == (ContentType.APPLICATION_DATA, b"secret-message")
    # Replay of same record must fail because seq advanced
    with pytest.raises(BadRecordMacError):
        rx.open_record(rec)


def test_record_layer_header_and_overflow_checks() -> None:
    secret = hkdf_extract(b"", b"hdr-test")
    tx = RecordLayer(secret)
    rx = RecordLayer(secret)
    rec = tx.seal_record(ContentType.APPLICATION_DATA, b"ok")

    # Wrong outer type
    with pytest.raises(UnexpectedMessageError):
        rx.open_record(bytes([ContentType.HANDSHAKE]) + rec[1:])
    # Wrong legacy version
    with pytest.raises(ProtocolVersionError):
        rx.open_record(rec[:1] + b"\x03\x01" + rec[3:])
    # Declared length > MAX_CIPHERTEXT_LENGTH
    oversize_hdr = bytes([ContentType.APPLICATION_DATA]) + TLS_LEGACY_RECORD_VERSION + struct.pack("!H", MAX_CIPHERTEXT_LENGTH + 1)
    with pytest.raises(RecordOverflowError):
        rx.open_record(oversize_hdr + b"\x00" * (MAX_CIPHERTEXT_LENGTH + 1))
    # Ciphertext shorter than tag length
    tiny_hdr = bytes([ContentType.APPLICATION_DATA]) + TLS_LEGACY_RECORD_VERSION + struct.pack("!H", 10)
    with pytest.raises(BadRecordMacError):
        rx.open_record(tiny_hdr + b"\x00" * 10)
    # Sequence exhaustion
    tx.seq = MAX_SEQUENCE_NUMBER + 1
    with pytest.raises(RecordOverflowError):
        tx.seal_record(ContentType.APPLICATION_DATA, b"x")


def test_record_layer_max_payload_and_fuzz() -> None:
    secret = hkdf_extract(b"", b"fuzz-test")
    tx = RecordLayer(secret)
    rx = RecordLayer(secret)
    big = b"\x5a" * MAX_PLAINTEXT_LENGTH
    rec = tx.seal_record(ContentType.APPLICATION_DATA, big)
    assert len(rec) - 5 <= MAX_CIPHERTEXT_LENGTH
    assert rx.open_record(rec) == (ContentType.APPLICATION_DATA, big)

    rng = random.Random(1337)
    for _ in range(40):
        plen = rng.randint(1, 256)
        pad = rng.randint(0, 64)
        payload = rng.randbytes(plen)
        ct = rng.choice([ContentType.APPLICATION_DATA, ContentType.HANDSHAKE, ContentType.ALERT])
        r = tx.seal_record(ct, payload, pad_len=pad)
        if rng.random() < 0.5:
            pos = rng.randrange(len(r))
            bad = bytearray(r)
            bad[pos] ^= rng.randint(1, 255)
            with pytest.raises(TLSError):
                rx.open_record(bytes(bad))
        assert rx.open_record(r) == (ct, payload)


def test_record_layer_rotate_key_resets_seq() -> None:
    secret = hkdf_extract(b"", b"rot-test")
    tx = RecordLayer(secret)
    rx = RecordLayer(secret)
    for i in range(4):
        assert rx.open_record(tx.seal_record(ContentType.APPLICATION_DATA, f"m{i}".encode())) == (
            ContentType.APPLICATION_DATA,
            f"m{i}".encode(),
        )
    assert tx.seq == 4 and rx.seq == 4
    old_secret = tx.traffic_secret
    old_rec = tx.seal_record(ContentType.APPLICATION_DATA, b"under-old-key")
    tx.rotate_key()
    assert tx.seq == 0 and tx.key_generation == 1 and tx.traffic_secret != old_secret
    rx.rotate_key()
    assert rx.seq == 0 and rx.key_generation == 1
    with pytest.raises(BadRecordMacError):
        rx.open_record(old_rec)
    new_rec = tx.seal_record(ContentType.APPLICATION_DATA, b"under-new-key")
    assert rx.open_record(new_rec) == (ContentType.APPLICATION_DATA, b"under-new-key")


def test_record_layer_pluggable_aead() -> None:
    class TagWrapAEAD:
        key_len = 16
        iv_len = 12
        tag_len = 8

        def seal(self, key: bytes, nonce: bytes, aad: bytes, plaintext: bytes) -> bytes:
            tag = hmac.new(key, nonce + aad + plaintext, hashlib.sha256).digest()[:8]
            return plaintext[::-1] + tag

        def open(self, key: bytes, nonce: bytes, aad: bytes, ciphertext: bytes) -> bytes:
            pt = ciphertext[:-8][::-1]
            tag = hmac.new(key, nonce + aad + pt, hashlib.sha256).digest()[:8]
            if not hmac.compare_digest(tag, ciphertext[-8:]):
                raise BadRecordMacError("custom mismatch")
            return pt

    secret = hkdf_extract(b"", b"plug")
    tx = RecordLayer(secret, aead=TagWrapAEAD())
    rx = RecordLayer(secret, aead=TagWrapAEAD())
    assert rx.open_record(tx.seal_record(ContentType.APPLICATION_DATA, b"custom")) == (
        ContentType.APPLICATION_DATA,
        b"custom",
    )


# ---------------------------------------------------------------------------
# Full Handshake, Secrets Agreement, Downgrade, MITM & State Machine
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("hash_name", ["sha256", "sha384"])
def test_handshake_exact_secret_agreement(hash_name: str) -> None:
    c, s = _do_handshake(dhe=b"\x77" * 32, cert_key=b"k" * 32, hash_name=hash_name)
    assert c.state is HandshakeState.CONNECTED
    assert s.state is HandshakeState.CONNECTED
    assert c.exporter_master_secret == s.exporter_master_secret
    assert c.resumption_master_secret == s.resumption_master_secret
    assert c.write_layer is not None and s.read_layer is not None
    assert c.write_layer.traffic_secret == s.read_layer.traffic_secret
    assert s.write_layer is not None and c.read_layer is not None
    assert s.write_layer.traffic_secret == c.read_layer.traffic_secret


@pytest.mark.parametrize(
    "sentinel",
    [DOWNGRADE_SENTINEL_TLS12, DOWNGRADE_SENTINEL_TLS11],
)
def test_downgrade_sentinel_rejected(sentinel: bytes) -> None:
    client = ClientHandshake(dhe_shared_secret=b"\x42" * 32, server_cert_key=b"ck")
    client.start()
    sh = ServerHello(random=b"\xaa" * 24 + sentinel, selected_version=0x0303, key_share=b"srv")
    sh_rec = RecordLayer.seal_plaintext_record(ContentType.HANDSHAKE, sh.encode())
    with pytest.raises(DowngradeDetectedError):
        client.process_server_hello_record(sh_rec)
    assert client.closed is True and client.state is HandshakeState.CLOSED


def test_downgrade_sentinel_even_with_13_version_rejected() -> None:
    client = ClientHandshake(dhe_shared_secret=b"\x42" * 32, server_cert_key=b"ck")
    client.start()
    sh = ServerHello(random=b"\x00" * 24 + DOWNGRADE_SENTINEL_TLS12, selected_version=0x0304, key_share=b"srv")
    sh_rec = RecordLayer.seal_plaintext_record(ContentType.HANDSHAKE, sh.encode())
    with pytest.raises(DowngradeDetectedError):
        client.process_server_hello_record(sh_rec)
    assert client.state is HandshakeState.CLOSED


def test_server_hello_wrong_version_and_hrr_rejected() -> None:
    c1 = ClientHandshake(dhe_shared_secret=b"\x42" * 32)
    c1.start()
    sh1 = RecordLayer.seal_plaintext_record(ContentType.HANDSHAKE, ServerHello(b"\x33" * 32, selected_version=0x0303).encode())
    with pytest.raises(ProtocolVersionError):
        c1.process_server_hello_record(sh1)
    assert c1.state is HandshakeState.CLOSED

    c2 = ClientHandshake(dhe_shared_secret=b"\x42" * 32)
    c2.start()
    sh2 = RecordLayer.seal_plaintext_record(ContentType.HANDSHAKE, ServerHello(HRR_RANDOM, selected_version=0x0304).encode())
    with pytest.raises(UnexpectedMessageError):
        c2.process_server_hello_record(sh2)
    assert c2.state is HandshakeState.CLOSED


def test_mitm_tampered_certificate_verify_rejected() -> None:
    client = ClientHandshake(dhe_shared_secret=b"\x42" * 32, server_cert_key=b"real-key")
    server = ServerHandshake(dhe_shared_secret=b"\x42" * 32, cert_key=b"wrong-key", certificate=b"cert")
    ch_rec = client.start()
    sh_rec, s_flight = server.process_client_hello_record(ch_rec)
    client.process_server_hello_record(sh_rec)
    client.process_record(s_flight[0])  # EE
    client.process_record(s_flight[1])  # Cert
    with pytest.raises(DecryptError):
        client.process_record(s_flight[2])  # Bad CV
    assert client.closed is True and client.state is HandshakeState.CLOSED


def test_mitm_tampered_encrypted_extensions_breaks_cv() -> None:
    client = ClientHandshake(dhe_shared_secret=b"\x42" * 32, server_cert_key=b"real-key")
    server = ServerHandshake(dhe_shared_secret=b"\x42" * 32, cert_key=b"real-key", certificate=b"cert")
    ch_rec = client.start()
    sh_rec, s_flight = server.process_client_hello_record(ch_rec)
    client.process_server_hello_record(sh_rec)
    mitm_tx = RecordLayer(client.read_layer.traffic_secret)  # type: ignore[union-attr]
    forged_ee = mitm_tx.seal_record(ContentType.HANDSHAKE, EncryptedExtensions(b"evil").encode())
    client.process_record(forged_ee)
    # Re-seal original cert under mitm_tx so seq matches; CV must still fail!
    client.process_record(s_flight[1])
    with pytest.raises(DecryptError):
        client.process_record(s_flight[2])
    assert client.state is HandshakeState.CLOSED


def test_mitm_tampered_server_finished_rejected() -> None:
    client = ClientHandshake(dhe_shared_secret=b"\x42" * 32, server_cert_key=b"k")
    server = ServerHandshake(dhe_shared_secret=b"\x42" * 32, cert_key=b"k", certificate=b"cert")
    ch_rec = client.start()
    sh_rec, s_flight = server.process_client_hello_record(ch_rec)
    client.process_server_hello_record(sh_rec)
    client.process_record(s_flight[0])
    client.process_record(s_flight[1])
    client.process_record(s_flight[2])
    # Re-seal bad Finished using server handshake secret
    bad_tx = RecordLayer(client._s_hs_secret)  # type: ignore[arg-type]
    bad_tx.seq = 3
    bad_fin = bad_tx.seal_record(ContentType.HANDSHAKE, Finished(b"\xff" * 32).encode())
    with pytest.raises(DecryptError):
        client.process_record(bad_fin)
    assert client.state is HandshakeState.CLOSED


def test_mitm_tampered_client_finished_rejected() -> None:
    client = ClientHandshake(dhe_shared_secret=b"\x42" * 32, server_cert_key=b"k")
    server = ServerHandshake(dhe_shared_secret=b"\x42" * 32, cert_key=b"k", certificate=b"cert")
    ch_rec = client.start()
    sh_rec, s_flight = server.process_client_hello_record(ch_rec)
    client.process_server_hello_record(sh_rec)
    for rec in s_flight:
        client.process_record(rec)
    bad_tx = RecordLayer(server._c_hs_secret)  # type: ignore[arg-type]
    bad_fin = bad_tx.seal_record(ContentType.HANDSHAKE, Finished(b"\x00" * 32).encode())
    with pytest.raises(DecryptError):
        server.process_record(bad_fin)
    assert server.state is HandshakeState.CLOSED


def test_state_machine_out_of_order_server_flight() -> None:
    client = ClientHandshake(dhe_shared_secret=b"\x42" * 32, server_cert_key=b"k")
    server = ServerHandshake(dhe_shared_secret=b"\x42" * 32, cert_key=b"k", certificate=b"cert")
    ch_rec = client.start()
    sh_rec, s_flight = server.process_client_hello_record(ch_rec)
    client.process_server_hello_record(sh_rec)
    # Feed Certificate where EncryptedExtensions is expected
    forged_tx = RecordLayer(client._s_hs_secret)  # type: ignore[arg-type]
    premature_cert = forged_tx.seal_record(ContentType.HANDSHAKE, Certificate(b"cert").encode())
    with pytest.raises(UnexpectedMessageError):
        client.process_record(premature_cert)
    assert client.state is HandshakeState.CLOSED

    # Feed Finished right after EE
    c2 = ClientHandshake(dhe_shared_secret=b"\x42" * 32, server_cert_key=b"k")
    s2 = ServerHandshake(dhe_shared_secret=b"\x42" * 32, cert_key=b"k", certificate=b"cert")
    ch2 = c2.start()
    sh2, sf2 = s2.process_client_hello_record(ch2)
    c2.process_server_hello_record(sh2)
    c2.process_record(sf2[0])
    tx2 = RecordLayer(c2._s_hs_secret)  # type: ignore[arg-type]
    tx2.seq = 1
    premature_fin = tx2.seal_record(ContentType.HANDSHAKE, Finished(b"\x01" * 32).encode())
    with pytest.raises(UnexpectedMessageError):
        c2.process_record(premature_fin)
    assert c2.state is HandshakeState.CLOSED


def test_state_machine_rejects_duplicate_and_premature_messages() -> None:
    c, s = _do_handshake()
    # Duplicate ClientHello on server
    with pytest.raises(UnexpectedMessageError):
        s.process_client_hello_record(
            RecordLayer.seal_plaintext_record(ContentType.HANDSHAKE, ClientHello(b"\x11" * 32).encode())
        )
    assert s.state is HandshakeState.CLOSED

    # ClientHello inside encrypted record after CONNECTED
    c2, s2 = _do_handshake()
    assert c2.write_layer is not None
    ch_enc = c2.write_layer.seal_record(ContentType.HANDSHAKE, ClientHello(b"\x11" * 32).encode())
    with pytest.raises(UnexpectedMessageError):
        s2.process_record(ch_enc)
    assert s2.state is HandshakeState.CLOSED

    # Premature KeyUpdate & AppData before CONNECTED
    c3 = ClientHandshake(dhe_shared_secret=b"\x42" * 32, server_cert_key=b"k")
    s3 = ServerHandshake(dhe_shared_secret=b"\x42" * 32, cert_key=b"k", certificate=b"cert")
    ch3 = c3.start()
    sh3, _ = s3.process_client_hello_record(ch3)
    c3.process_server_hello_record(sh3)
    with pytest.raises(UnexpectedMessageError):
        c3.send_app_data(b"too-early")
    assert c3.state is HandshakeState.CLOSED

    c4 = ClientHandshake(dhe_shared_secret=b"\x42" * 32, server_cert_key=b"k")
    s4 = ServerHandshake(dhe_shared_secret=b"\x42" * 32, cert_key=b"k", certificate=b"cert")
    ch4 = c4.start()
    sh4, _ = s4.process_client_hello_record(ch4)
    c4.process_server_hello_record(sh4)
    assert c4.write_layer is not None
    app_early = c4.write_layer.seal_record(ContentType.APPLICATION_DATA, b"early-app")
    with pytest.raises(UnexpectedMessageError):
        s4.process_record(app_early)
    assert s4.state is HandshakeState.CLOSED


def test_key_update_unilateral_and_bilateral_multiple_rounds() -> None:
    c, s = _do_handshake()
    # Round 1: client sends KeyUpdate(update_requested=False)
    ku1 = c.send_key_update(update_requested=False)
    ev1 = s.process_record(ku1)
    assert ev1.key_updated is True and ev1.outbound_records == []
    assert s.process_record(c.send_app_data(b"after-ku1")).app_data == b"after-ku1"

    # Round 2: server sends KeyUpdate(update_requested=True)
    ku2 = s.send_key_update(update_requested=True)
    ev2 = c.process_record(ku2)
    assert ev2.key_updated is True and len(ev2.outbound_records) == 1
    ev_resp = s.process_record(ev2.outbound_records[0])
    assert ev_resp.key_updated is True and ev_resp.outbound_records == []

    # Both directions work seamlessly across 5 more bilateral updates
    for i in range(5):
        ku = c.send_key_update(update_requested=True)
        ev = s.process_record(ku)
        assert len(ev.outbound_records) == 1
        c.process_record(ev.outbound_records[0])
        msg_c = f"c-{i}".encode()
        msg_s = f"s-{i}".encode()
        assert s.process_record(c.send_app_data(msg_c)).app_data == msg_c
        assert c.process_record(s.send_app_data(msg_s)).app_data == msg_s


def test_key_update_before_connected_and_malformed_rejected() -> None:
    c, s = _do_handshake()
    assert c.write_layer is not None
    # Malformed KeyUpdate with invalid byte value 2
    bad_ku = c.write_layer.seal_record(ContentType.HANDSHAKE, bytes([24, 0, 0, 1, 2]))
    with pytest.raises(IllegalParameterError):
        s.process_record(bad_ku)
    assert s.state is HandshakeState.CLOSED

    with pytest.raises(DecodeError):
        KeyUpdate.decode(bytes([24, 0, 0, 2, 0, 1]))

    # KeyUpdate during handshake must fail
    c2 = ClientHandshake(dhe_shared_secret=b"\x42" * 32, server_cert_key=b"k")
    s2 = ServerHandshake(dhe_shared_secret=b"\x42" * 32, cert_key=b"k", certificate=b"cert")
    ch2 = c2.start()
    sh2, _ = s2.process_client_hello_record(ch2)
    c2.process_server_hello_record(sh2)
    assert c2.write_layer is not None
    premature_ku = c2.write_layer.seal_record(ContentType.HANDSHAKE, KeyUpdate(False).encode())
    with pytest.raises(UnexpectedMessageError):
        s2.process_record(premature_ku)
    assert s2.state is HandshakeState.CLOSED


def test_alerts_close_connection() -> None:
    c, s = _do_handshake()
    cn = c.send_alert(AlertLevel.WARNING, AlertDescription.CLOSE_NOTIFY)
    assert c.closed is True and c.state is HandshakeState.CLOSED
    ev = s.process_record(cn)
    assert ev.alert is not None and ev.alert.description is AlertDescription.CLOSE_NOTIFY
    assert s.closed is True and s.state is HandshakeState.CLOSED
    with pytest.raises(UnexpectedMessageError):
        s.send_app_data(b"after-close")

    c2, s2 = _do_handshake()
    fatal = s2.send_alert(AlertLevel.FATAL, AlertDescription.UNEXPECTED_MESSAGE)
    assert s2.closed is True
    with pytest.raises(TLSError) as exc:
        c2.process_record(fatal)
    assert exc.value.alert is AlertDescription.UNEXPECTED_MESSAGE
    assert c2.closed is True


def test_alert_decode_validation() -> None:
    with pytest.raises(DecodeError):
        AlertMessage.decode(b"\x01")
    with pytest.raises(DecodeError):
        AlertMessage.decode(b"\x01\x00\x00")
    with pytest.raises(DecodeError):
        AlertMessage.decode(b"\x09\x00")


# ---------------------------------------------------------------------------
# 0-RTT Ticket Issuance, Resumption & Anti-Replay Window
# ---------------------------------------------------------------------------


def test_session_ticket_resumption_and_replay_rejection() -> None:
    now = [1_000_000]
    clock = lambda: now[0]
    store: dict[bytes, tuple[bytes, int, int]] = {}
    window = AntiReplayWindow(max_age_ms=10_000, max_entries=64, clock_skew_ms=500, clock=clock)

    c1, s1 = _do_handshake(clock=clock, anti_replay=window, ticket_store=store)
    nst_rec, s_psk = s1.issue_session_ticket(b"ticket-1", b"\x00\x01", lifetime_sec=3600, ticket_age_add_ms=12345)
    ev = c1.process_record(nst_rec)
    assert ev.new_session_ticket is not None
    assert ev.resumption_psk == s_psk
    ticket = ev.new_session_ticket

    # Valid resumption 500ms later
    now[0] += 500
    c2 = ClientHandshake(
        dhe_shared_secret=b"\x99" * 32,
        server_cert_key=b"server-cert-key-001",
        psk=s_psk,
        psk_ticket=ticket,
        clock=clock,
    )
    s2 = ServerHandshake(
        dhe_shared_secret=b"\x99" * 32,
        cert_key=b"server-cert-key-001",
        certificate=b"test-leaf-cert",
        anti_replay=window,
        ticket_store=store,
        clock=clock,
    )
    ch2_rec = c2.start()
    sh2_rec, sf2 = s2.process_client_hello_record(ch2_rec)
    _, sh2_body = RecordLayer.open_plaintext_record(sh2_rec)
    assert ServerHello.decode(sh2_body).psk_selected is True
    c2.process_server_hello_record(sh2_rec)
    c_fin = None
    for r in sf2:
        out = c2.process_record(r)
        if out.outbound_records:
            c_fin = out.outbound_records[0]
    assert c_fin is not None
    s2.process_record(c_fin)
    assert c2.state is HandshakeState.CONNECTED and s2.state is HandshakeState.CONNECTED

    # Replay exact same ClientHello -> ReplayDetectedError!
    s3 = ServerHandshake(
        dhe_shared_secret=b"\x99" * 32,
        cert_key=b"server-cert-key-001",
        certificate=b"test-leaf-cert",
        anti_replay=window,
        ticket_store=store,
        clock=clock,
    )
    with pytest.raises(ReplayDetectedError):
        s3.process_client_hello_record(ch2_rec)
    assert s3.state is HandshakeState.CLOSED


def test_anti_replay_window_age_skew_eviction_and_cap() -> None:
    now = [50_000]
    w = AntiReplayWindow(max_age_ms=5_000, max_entries=2, clock_skew_ms=200, clock=lambda: now[0])

    # Forged age (skew too large) must be rejected AND must not consume cache slot
    assert w.check_and_record(b"bad-skew", issued_at_ms=49_500, obfuscated_ticket_age_ms=100 + 2_000, ticket_age_add_ms=100) is False
    # Expired ticket must be rejected
    assert w.check_and_record(b"expired", issued_at_ms=44_000, obfuscated_ticket_age_ms=6_000 + 50, ticket_age_add_ms=50) is False
    # Future ticket beyond skew rejected
    assert w.check_and_record(b"future", issued_at_ms=51_000, obfuscated_ticket_age_ms=0, ticket_age_add_ms=0) is False
    # Two valid tickets fill max_entries=2 (including wraparound uint32 ticket_age_add)
    add1 = 0xFFFFFF00
    obf1 = (500 + add1) & 0xFFFFFFFF
    assert w.check_and_record(b"t1", issued_at_ms=49_500, obfuscated_ticket_age_ms=obf1, ticket_age_add_ms=add1) is True
    assert w.check_and_record(b"t1", issued_at_ms=49_500, obfuscated_ticket_age_ms=obf1, ticket_age_add_ms=add1) is False
    assert w.check_and_record(b"t2", issued_at_ms=49_800, obfuscated_ticket_age_ms=200, ticket_age_add_ms=0) is True
    # Cache full -> fails closed
    assert w.check_and_record(b"t3", issued_at_ms=49_900, obfuscated_ticket_age_ms=100, ticket_age_add_ms=0) is False
    # Advance past expiry -> entries evicted, new ticket accepted
    now[0] = 60_000
    assert w.check_and_record(b"t3", issued_at_ms=59_900, obfuscated_ticket_age_ms=100, ticket_age_add_ms=0) is True


def test_0rtt_bad_psk_binder_rejected() -> None:
    now = [2_000_000]
    clock = lambda: now[0]
    store: dict[bytes, tuple[bytes, int, int]] = {}
    window = AntiReplayWindow(clock=clock)
    c1, s1 = _do_handshake(clock=clock, anti_replay=window, ticket_store=store)
    nst_rec, s_psk = s1.issue_session_ticket(b"t-binder", b"\x01", ticket_age_add_ms=77)
    ev = c1.process_record(nst_rec)
    ticket = ev.new_session_ticket
    assert ticket is not None

    ch = ClientHello(
        random=b"\x33" * 32,
        key_share=b"cs",
        psk_identity=ticket.ticket_id,
        obfuscated_ticket_age_ms=77,
        psk_binder=b"\xaa" * 32,
        early_data=True,
    )
    s2 = ServerHandshake(
        dhe_shared_secret=b"\x42" * 32,
        cert_key=b"ck",
        certificate=b"c",
        anti_replay=window,
        ticket_store=store,
        clock=clock,
    )
    with pytest.raises(DecryptError):
        s2.process_client_hello_record(RecordLayer.seal_plaintext_record(ContentType.HANDSHAKE, ch.encode()))
    assert s2.state is HandshakeState.CLOSED


def test_handshake_message_truncation_and_trailing_bytes() -> None:
    ch = ClientHello(random=b"\x01" * 32, key_share=b"abc").encode()
    with pytest.raises(DecodeError):
        ClientHello.decode(ch[:-1])
    with pytest.raises(DecodeError):
        ClientHello.decode(ch + b"\x00")
    sh = ServerHello(random=b"\x02" * 32, key_share=b"xyz").encode()
    with pytest.raises(DecodeError):
        ServerHello.decode(sh[:-2])
    with pytest.raises(DecodeError):
        ServerHello.decode(sh + b"\x01")
    nst = NewSessionTicket(b"tid", 60, 5, b"\x01", 1000).encode()
    with pytest.raises(DecodeError):
        NewSessionTicket.decode(nst[:-1])
    with pytest.raises(DecodeError):
        NewSessionTicket.decode(nst + b"\x00")
    assert default_cert_sign(b"k", b"\x00" * 32, "server") != default_cert_sign(b"k", b"\x00" * 32, "client")
