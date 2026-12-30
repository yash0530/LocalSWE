from tls13.handshake import ClientHandshake, HandshakeState, ServerHandshake
from tls13.hkdf import derive_secret, hkdf_expand_label, hkdf_extract
from tls13.record import ContentType, RecordLayer


def test_hkdf_rfc8448_early_secret() -> None:
    early = hkdf_extract(b"\x00" * 32, b"\x00" * 32, "sha256")
    assert early.hex() == "33ad0a1c607ec03b09e6cd9893680ce210adf300aa1f2660e1b22e10f170f92a"
    derived = derive_secret(early, "derived", b"", hash_name="sha256")
    assert derived.hex() == "6f2615a108c702c5678f54fc9dbab69716c076189c48250cebeac3576c3611ba"
    key = hkdf_expand_label(derived, "key", b"", 32, "sha256")
    assert len(key) == 32


def test_record_roundtrip() -> None:
    secret = hkdf_extract(b"", b"seed-material")
    tx = RecordLayer(secret)
    rx = RecordLayer(secret)
    wire = tx.seal_record(ContentType.APPLICATION_DATA, b"hello tls 1.3", pad_len=7)
    ct, payload = rx.open_record(wire)
    assert ct is ContentType.APPLICATION_DATA
    assert payload == b"hello tls 1.3"


def test_happy_path_handshake() -> None:
    dhe = b"\x42" * 32
    cert_key = b"server-signing-key-material"
    client = ClientHandshake(
        dhe_shared_secret=dhe,
        server_cert_key=cert_key,
        client_random=b"\x11" * 32,
    )
    server = ServerHandshake(
        dhe_shared_secret=dhe,
        cert_key=cert_key,
        certificate=b"example-cert",
        server_random=b"\x22" * 32,
    )

    ch_rec = client.start()
    sh_rec, s_flight = server.process_client_hello_record(ch_rec)
    client.process_server_hello_record(sh_rec)
    for rec in s_flight:
        out = client.process_record(rec)
        if out is not None and out.outbound_records:
            c_fin_rec = out.outbound_records[0]
            server.process_record(c_fin_rec)

    assert client.state is HandshakeState.CONNECTED
    assert server.state is HandshakeState.CONNECTED

    c_app = client.send_app_data(b"ping")
    ev = server.process_record(c_app)
    assert ev.app_data == b"ping"

    s_app = server.send_app_data(b"pong")
    ev2 = client.process_record(s_app)
    assert ev2.app_data == b"pong"
