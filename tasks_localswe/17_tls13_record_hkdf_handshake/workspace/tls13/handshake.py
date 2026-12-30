from __future__ import annotations

import hashlib
import hmac
import struct
import time
from dataclasses import dataclass, field
from enum import Enum, IntEnum
from typing import Callable

from .errors import (
    AlertDescription,
    DecodeError,
    DecryptError,
    DowngradeDetectedError,
    IllegalParameterError,
    ProtocolVersionError,
    ReplayDetectedError,
    TLSError,
    UnexpectedMessageError,
)
from .hkdf import (
    compute_finished_key,
    compute_verify_data,
    get_hash_func,
    verify_finished,
)
from .key_schedule import KeySchedule, TranscriptHash
from .record import AEADProtocol, ContentType, RecordLayer

TLS_13_VERSION = 0x0304
TLS_12_VERSION = 0x0303
DOWNGRADE_SENTINEL_TLS12 = bytes.fromhex("444f574e47524401")
DOWNGRADE_SENTINEL_TLS11 = bytes.fromhex("444f574e47524400")
HRR_RANDOM = bytes.fromhex("cf21ad74e59a6111be1d8c021e65b891c2a211167abb8c5e079e09e2c8a8339c")


class HandshakeType(IntEnum):
    CLIENT_HELLO = 1
    SERVER_HELLO = 2
    NEW_SESSION_TICKET = 4
    END_OF_EARLY_DATA = 5
    ENCRYPTED_EXTENSIONS = 8
    CERTIFICATE = 11
    CERTIFICATE_VERIFY = 15
    FINISHED = 20
    KEY_UPDATE = 24
    MESSAGE_HASH = 254


class AlertLevel(IntEnum):
    WARNING = 1
    FATAL = 2


class HandshakeState(Enum):
    START = "START"
    WAIT_SERVER_HELLO = "WAIT_SERVER_HELLO"
    WAIT_ENCRYPTED_EXTENSIONS = "WAIT_ENCRYPTED_EXTENSIONS"
    WAIT_CERTIFICATE = "WAIT_CERTIFICATE"
    WAIT_CERTIFICATE_VERIFY = "WAIT_CERTIFICATE_VERIFY"
    WAIT_FINISHED = "WAIT_FINISHED"
    WAIT_CLIENT_FINISHED = "WAIT_CLIENT_FINISHED"
    CONNECTED = "CONNECTED"
    CLOSED = "CLOSED"


def _frame_handshake(msg_type: HandshakeType, body: bytes) -> bytes:
    if len(body) >= (1 << 24):
        raise DecodeError("handshake message exceeds 24-bit length")
    return bytes([int(msg_type)]) + len(body).to_bytes(3, "big") + body


def parse_handshake_frame(data: bytes) -> tuple[HandshakeType, bytes]:
    if len(data) < 4:
        raise DecodeError("handshake frame shorter than 4 bytes")
    try:
        msg_type = HandshakeType(data[0])
    except ValueError as exc:
        raise UnexpectedMessageError(f"unknown handshake message type: {data[0]}") from exc
    body_len = int.from_bytes(data[1:4], "big")
    if len(data) != 4 + body_len:
        raise DecodeError("handshake frame length mismatch")
    return msg_type, data[4:]


def _cert_verify_input(transcript_hash: bytes, role: str = "server") -> bytes:
    ctx = b"TLS 1.3, server CertificateVerify" if role == "server" else b"TLS 1.3, client CertificateVerify"
    return (b"\x20" * 64) + ctx + b"\x00" + transcript_hash


def default_cert_sign(
    cert_key: bytes,
    transcript_hash: bytes,
    role: str = "server",
    hash_name: str = "sha256",
) -> bytes:
    return hmac.new(cert_key, _cert_verify_input(transcript_hash, role), get_hash_func(hash_name)).digest()


def default_cert_verify(
    cert_key: bytes,
    transcript_hash: bytes,
    signature: bytes,
    role: str = "server",
    hash_name: str = "sha256",
) -> bool:
    expected = default_cert_sign(cert_key, transcript_hash, role, hash_name)
    return hmac.compare_digest(expected, signature)


def _pack_bytes_u16(data: bytes) -> bytes:
    return struct.pack("!H", len(data)) + data


def _unpack_bytes_u16(buf: bytes, offset: int) -> tuple[bytes, int]:
    if offset + 2 > len(buf):
        raise DecodeError("truncated u16 length field")
    n = struct.unpack("!H", buf[offset : offset + 2])[0]
    end = offset + 2 + n
    if end > len(buf):
        raise DecodeError("truncated u16 payload")
    return buf[offset + 2 : end], end


def _pack_bytes_u8(data: bytes) -> bytes:
    return struct.pack("!B", len(data)) + data


def _unpack_bytes_u8(buf: bytes, offset: int) -> tuple[bytes, int]:
    if offset + 1 > len(buf):
        raise DecodeError("truncated u8 length field")
    n = buf[offset]
    end = offset + 1 + n
    if end > len(buf):
        raise DecodeError("truncated u8 payload")
    return buf[offset + 1 : end], end


@dataclass(frozen=True)
class ClientHello:
    random: bytes
    cipher_suites: tuple[int, ...] = (0x1301,)
    supported_versions: tuple[int, ...] = (TLS_13_VERSION,)
    key_share: bytes = b""
    session_id: bytes = b""
    psk_identity: bytes = b""
    obfuscated_ticket_age_ms: int = 0
    psk_binder: bytes = b""
    early_data: bool = False

    def encode_without_binder(self) -> bytes:
        body = bytearray()
        body.extend(struct.pack("!H", TLS_12_VERSION))
        body.extend(self.random)
        body.extend(_pack_bytes_u8(self.session_id))
        body.extend(struct.pack("!H", len(self.cipher_suites) * 2))
        for cs in self.cipher_suites:
            body.extend(struct.pack("!H", cs))
        body.extend(struct.pack("!H", len(self.supported_versions) * 2))
        for v in self.supported_versions:
            body.extend(struct.pack("!H", v))
        body.extend(_pack_bytes_u16(self.key_share))
        body.extend(struct.pack("!B", 1 if self.early_data else 0))
        body.extend(_pack_bytes_u16(self.psk_identity))
        body.extend(struct.pack("!I", self.obfuscated_ticket_age_ms & 0xFFFFFFFF))
        return _frame_handshake(HandshakeType.CLIENT_HELLO, bytes(body))

    def encode(self) -> bytes:
        prefix = self.encode_without_binder()
        _, body = parse_handshake_frame(prefix)
        return _frame_handshake(HandshakeType.CLIENT_HELLO, body + _pack_bytes_u8(self.psk_binder))

    @classmethod
    def decode(cls, data: bytes) -> "ClientHello":
        msg_type, body = parse_handshake_frame(data)
        if msg_type is not HandshakeType.CLIENT_HELLO:
            raise UnexpectedMessageError("expected ClientHello")
        off = 0
        if off + 2 + 32 > len(body):
            raise DecodeError("truncated ClientHello")
        off += 2
        rnd = body[off : off + 32]
        off += 32
        session_id, off = _unpack_bytes_u8(body, off)
        if off + 2 > len(body):
            raise DecodeError("truncated cipher suites")
        cs_len = struct.unpack("!H", body[off : off + 2])[0]
        off += 2
        if cs_len % 2 != 0 or off + cs_len > len(body):
            raise DecodeError("invalid cipher suites length")
        suites = tuple(struct.unpack("!H", body[off + i : off + i + 2])[0] for i in range(0, cs_len, 2))
        off += cs_len
        if off + 2 > len(body):
            raise DecodeError("truncated supported versions")
        sv_len = struct.unpack("!H", body[off : off + 2])[0]
        off += 2
        if sv_len % 2 != 0 or off + sv_len > len(body):
            raise DecodeError("invalid supported versions length")
        versions = tuple(struct.unpack("!H", body[off + i : off + i + 2])[0] for i in range(0, sv_len, 2))
        off += sv_len
        key_share, off = _unpack_bytes_u16(body, off)
        if off + 1 > len(body):
            raise DecodeError("truncated early_data flag")
        early_data = bool(body[off])
        off += 1
        psk_identity, off = _unpack_bytes_u16(body, off)
        if off + 4 > len(body):
            raise DecodeError("truncated ticket age")
        obf_age = struct.unpack("!I", body[off : off + 4])[0]
        off += 4
        psk_binder, off = _unpack_bytes_u8(body, off)
        if off != len(body):
            raise DecodeError("trailing bytes in ClientHello")
        return cls(
            random=rnd,
            cipher_suites=suites,
            supported_versions=versions,
            key_share=key_share,
            session_id=session_id,
            psk_identity=psk_identity,
            obfuscated_ticket_age_ms=obf_age,
            psk_binder=psk_binder,
            early_data=early_data,
        )


@dataclass(frozen=True)
class ServerHello:
    random: bytes
    cipher_suite: int = 0x1301
    selected_version: int = TLS_13_VERSION
    key_share: bytes = b""
    session_id_echo: bytes = b""
    psk_selected: bool = False

    def encode(self) -> bytes:
        body = bytearray()
        body.extend(struct.pack("!H", TLS_12_VERSION))
        body.extend(self.random)
        body.extend(_pack_bytes_u8(self.session_id_echo))
        body.extend(struct.pack("!HH", self.cipher_suite, self.selected_version))
        body.extend(_pack_bytes_u16(self.key_share))
        body.extend(struct.pack("!B", 1 if self.psk_selected else 0))
        return _frame_handshake(HandshakeType.SERVER_HELLO, bytes(body))

    @classmethod
    def decode(cls, data: bytes) -> "ServerHello":
        msg_type, body = parse_handshake_frame(data)
        if msg_type is not HandshakeType.SERVER_HELLO:
            raise UnexpectedMessageError("expected ServerHello")
        off = 0
        if off + 2 + 32 > len(body):
            raise DecodeError("truncated ServerHello")
        off += 2
        rnd = body[off : off + 32]
        off += 32
        session_id_echo, off = _unpack_bytes_u8(body, off)
        if off + 4 > len(body):
            raise DecodeError("truncated ServerHello suite/version")
        cipher_suite, selected_version = struct.unpack("!HH", body[off : off + 4])
        off += 4
        key_share, off = _unpack_bytes_u16(body, off)
        if off + 1 > len(body):
            raise DecodeError("truncated ServerHello psk flag")
        psk_selected = bool(body[off])
        off += 1
        if off != len(body):
            raise DecodeError("trailing bytes in ServerHello")
        return cls(
            random=rnd,
            cipher_suite=cipher_suite,
            selected_version=selected_version,
            key_share=key_share,
            session_id_echo=session_id_echo,
            psk_selected=psk_selected,
        )


@dataclass(frozen=True)
class EncryptedExtensions:
    data: bytes = b""

    def encode(self) -> bytes:
        return _frame_handshake(HandshakeType.ENCRYPTED_EXTENSIONS, _pack_bytes_u16(self.data))

    @classmethod
    def decode(cls, data: bytes) -> "EncryptedExtensions":
        msg_type, body = parse_handshake_frame(data)
        if msg_type is not HandshakeType.ENCRYPTED_EXTENSIONS:
            raise UnexpectedMessageError("expected EncryptedExtensions")
        ext, off = _unpack_bytes_u16(body, 0)
        if off != len(body):
            raise DecodeError("trailing bytes in EncryptedExtensions")
        return cls(data=ext)


@dataclass(frozen=True)
class Certificate:
    certificate: bytes

    def encode(self) -> bytes:
        return _frame_handshake(HandshakeType.CERTIFICATE, _pack_bytes_u16(self.certificate))

    @classmethod
    def decode(cls, data: bytes) -> "Certificate":
        msg_type, body = parse_handshake_frame(data)
        if msg_type is not HandshakeType.CERTIFICATE:
            raise UnexpectedMessageError("expected Certificate")
        cert, off = _unpack_bytes_u16(body, 0)
        if off != len(body):
            raise DecodeError("trailing bytes in Certificate")
        return cls(certificate=cert)


@dataclass(frozen=True)
class CertificateVerify:
    signature: bytes

    def encode(self) -> bytes:
        return _frame_handshake(HandshakeType.CERTIFICATE_VERIFY, _pack_bytes_u16(self.signature))

    @classmethod
    def decode(cls, data: bytes) -> "CertificateVerify":
        msg_type, body = parse_handshake_frame(data)
        if msg_type is not HandshakeType.CERTIFICATE_VERIFY:
            raise UnexpectedMessageError("expected CertificateVerify")
        sig, off = _unpack_bytes_u16(body, 0)
        if off != len(body):
            raise DecodeError("trailing bytes in CertificateVerify")
        return cls(signature=sig)


@dataclass(frozen=True)
class Finished:
    verify_data: bytes

    def encode(self) -> bytes:
        return _frame_handshake(HandshakeType.FINISHED, self.verify_data)

    @classmethod
    def decode(cls, data: bytes) -> "Finished":
        msg_type, body = parse_handshake_frame(data)
        if msg_type is not HandshakeType.FINISHED:
            raise UnexpectedMessageError("expected Finished")
        return cls(verify_data=body)


@dataclass(frozen=True)
class KeyUpdate:
    update_requested: bool = False

    def encode(self) -> bytes:
        return _frame_handshake(HandshakeType.KEY_UPDATE, bytes([1 if self.update_requested else 0]))

    @classmethod
    def decode(cls, data: bytes) -> "KeyUpdate":
        msg_type, body = parse_handshake_frame(data)
        if msg_type is not HandshakeType.KEY_UPDATE:
            raise UnexpectedMessageError("expected KeyUpdate")
        if len(body) != 1:
            raise DecodeError("KeyUpdate body must be exactly 1 byte")
        if body[0] not in (0, 1):
            raise IllegalParameterError(f"invalid KeyUpdate request value: {body[0]}")
        return cls(update_requested=bool(body[0]))


@dataclass(frozen=True)
class NewSessionTicket:
    ticket_id: bytes
    lifetime_sec: int
    ticket_age_add_ms: int
    ticket_nonce: bytes
    issued_at_ms: int = 0

    def encode(self) -> bytes:
        body = bytearray()
        body.extend(struct.pack("!IIQ", self.lifetime_sec, self.ticket_age_add_ms & 0xFFFFFFFF, self.issued_at_ms))
        body.extend(_pack_bytes_u8(self.ticket_nonce))
        body.extend(_pack_bytes_u16(self.ticket_id))
        return _frame_handshake(HandshakeType.NEW_SESSION_TICKET, bytes(body))

    @classmethod
    def decode(cls, data: bytes) -> "NewSessionTicket":
        msg_type, body = parse_handshake_frame(data)
        if msg_type is not HandshakeType.NEW_SESSION_TICKET:
            raise UnexpectedMessageError("expected NewSessionTicket")
        if len(body) < 16:
            raise DecodeError("truncated NewSessionTicket")
        lifetime_sec, age_add, issued_at = struct.unpack("!IIQ", body[:16])
        nonce, off = _unpack_bytes_u8(body, 16)
        ticket_id, off = _unpack_bytes_u16(body, off)
        if off != len(body):
            raise DecodeError("trailing bytes in NewSessionTicket")
        return cls(
            ticket_id=ticket_id,
            lifetime_sec=lifetime_sec,
            ticket_age_add_ms=age_add,
            ticket_nonce=nonce,
            issued_at_ms=issued_at,
        )


@dataclass(frozen=True)
class AlertMessage:
    level: AlertLevel
    description: AlertDescription

    def encode(self) -> bytes:
        return bytes([int(self.level), int(self.description)])

    @classmethod
    def decode(cls, data: bytes) -> "AlertMessage":
        if len(data) != 2:
            raise DecodeError("alert message must be exactly 2 bytes")
        try:
            level = AlertLevel(data[0])
            desc = AlertDescription(data[1])
        except ValueError as exc:
            raise DecodeError("invalid alert level or description") from exc
        return cls(level=level, description=desc)


@dataclass
class HandshakeEvent:
    app_data: bytes = b""
    outbound_records: list[bytes] = field(default_factory=list)
    key_updated: bool = False
    new_session_ticket: NewSessionTicket | None = None
    resumption_psk: bytes | None = None
    alert: AlertMessage | None = None


class AntiReplayWindow:
    """Anti-replay window for TLS 1.3 0-RTT PSK tickets."""

    def __init__(
        self,
        max_age_ms: int = 10_000,
        max_entries: int = 4096,
        clock_skew_ms: int = 1_000,
        clock: Callable[[], int] | None = None,
    ) -> None:
        self.max_age_ms = max_age_ms
        self.max_entries = max_entries
        self.clock_skew_ms = clock_skew_ms
        self._clock = clock or (lambda: int(time.time() * 1000))
        self._seen: dict[bytes, int] = {}

    def check_and_record(
        self,
        ticket_id: bytes,
        issued_at_ms: int,
        obfuscated_ticket_age_ms: int,
        ticket_age_add_ms: int,
    ) -> bool:
        digest = hashlib.sha256(ticket_id).digest()
        if digest in self._seen:
            return False
        self._seen[digest] = self._clock() + self.max_age_ms
        return True


class ClientHandshake:
    def __init__(
        self,
        dhe_shared_secret: bytes,
        server_cert_key: bytes | None = None,
        *,
        client_random: bytes | None = None,
        hash_name: str = "sha256",
        aead: AEADProtocol | None = None,
        cert_verify_fn: Callable[[bytes, bytes, bytes], bool] | None = None,
        psk: bytes | None = None,
        psk_ticket: NewSessionTicket | None = None,
        clock: Callable[[], int] | None = None,
    ) -> None:
        self.dhe_shared_secret = dhe_shared_secret
        self.server_cert_key = server_cert_key
        self.client_random = client_random if client_random is not None else b"\x01" * 32
        self.hash_name = hash_name.lower()
        self.aead = aead
        self.cert_verify_fn = cert_verify_fn
        self.psk = psk
        self.psk_ticket = psk_ticket
        self._clock = clock or (lambda: int(time.time() * 1000))

        self.state = HandshakeState.START
        self.transcript = TranscriptHash(self.hash_name)
        self.key_schedule = KeySchedule(self.hash_name)
        self.read_layer: RecordLayer | None = None
        self.write_layer: RecordLayer | None = None
        self._s_hs_secret: bytes | None = None
        self._c_hs_secret: bytes | None = None
        self.exporter_master_secret: bytes | None = None
        self.resumption_master_secret: bytes | None = None
        self.received_tickets: list[tuple[NewSessionTicket, bytes]] = []
        self._server_cert: bytes = b""
        self.closed = False

    def _fail(self, exc: TLSError) -> None:
        self.closed = True
        self.state = HandshakeState.CLOSED
        raise exc

    def start(self) -> bytes:
        if self.state is not HandshakeState.START:
            self._fail(UnexpectedMessageError("ClientHello already sent"))
        self.key_schedule.init_early(self.psk)
        ch = ClientHello(random=self.client_random, key_share=b"client-share")
        ch_bytes = ch.encode()
        self.transcript.update(ch_bytes)
        self.state = HandshakeState.WAIT_SERVER_HELLO
        return RecordLayer.seal_plaintext_record(ContentType.HANDSHAKE, ch_bytes, legacy_version=b"\x03\x01")

    def process_server_hello_record(self, raw_record: bytes) -> None:
        if self.state is not HandshakeState.WAIT_SERVER_HELLO:
            self._fail(UnexpectedMessageError("unexpected ServerHello"))
        ct, payload = RecordLayer.open_plaintext_record(raw_record)
        if ct is not ContentType.HANDSHAKE:
            self._fail(UnexpectedMessageError("expected handshake record for ServerHello"))
        sh = ServerHello.decode(payload)
        self.transcript.update(payload)
        self.key_schedule.advance_handshake(self.dhe_shared_secret)
        c_hs, s_hs = self.key_schedule.derive_handshake_traffic_secrets(self.transcript.digest())
        self._c_hs_secret = c_hs
        self._s_hs_secret = s_hs
        self.write_layer = RecordLayer(c_hs, self.hash_name, self.aead)
        self.read_layer = RecordLayer(s_hs, self.hash_name, self.aead)
        self.state = HandshakeState.WAIT_ENCRYPTED_EXTENSIONS

    def process_record(self, raw_record: bytes) -> HandshakeEvent:
        if self.read_layer is None:
            self._fail(UnexpectedMessageError("record layer not initialized"))
        ct, payload = self.read_layer.open_record(raw_record)
        if ct is ContentType.APPLICATION_DATA:
            return HandshakeEvent(app_data=payload)
        if ct is ContentType.ALERT:
            alert = AlertMessage.decode(payload)
            return HandshakeEvent(alert=alert)
        msg_type, _ = parse_handshake_frame(payload)
        if msg_type is HandshakeType.ENCRYPTED_EXTENSIONS:
            self.transcript.update(payload)
            self.state = HandshakeState.WAIT_CERTIFICATE
            return HandshakeEvent()
        if msg_type is HandshakeType.CERTIFICATE:
            self._server_cert = Certificate.decode(payload).certificate
            self.transcript.update(payload)
            self.state = HandshakeState.WAIT_CERTIFICATE_VERIFY
            return HandshakeEvent()
        if msg_type is HandshakeType.CERTIFICATE_VERIFY:
            cv = CertificateVerify.decode(payload)
            th = self.transcript.digest()
            ok = True
            if self.cert_verify_fn is not None:
                ok = self.cert_verify_fn(self._server_cert, th, cv.signature)
            elif self.server_cert_key is not None:
                ok = default_cert_verify(self.server_cert_key, th, cv.signature, "server", self.hash_name)
            if not ok:
                self._fail(DecryptError("CertificateVerify failed"))
            self.transcript.update(payload)
            self.state = HandshakeState.WAIT_FINISHED
            return HandshakeEvent()
        if msg_type is HandshakeType.FINISHED:
            fin = Finished.decode(payload)
            th = self.transcript.digest()
            s_fk = compute_finished_key(self._s_hs_secret, self.hash_name)  # type: ignore[arg-type]
            if not verify_finished(s_fk, th, fin.verify_data, self.hash_name):
                self._fail(DecryptError("server Finished verification failed"))
            self.key_schedule.advance_master()
            c_ap, s_ap = self.key_schedule.derive_application_traffic_secrets(self.transcript.digest())
            self.transcript.update(payload)
            c_fk = compute_finished_key(self._c_hs_secret, self.hash_name)  # type: ignore[arg-type]
            c_fin = Finished(compute_verify_data(c_fk, self.transcript.digest(), self.hash_name)).encode()
            assert self.write_layer is not None
            c_fin_rec = self.write_layer.seal_record(ContentType.HANDSHAKE, c_fin)
            self.transcript.update(c_fin)
            self.resumption_master_secret = self.key_schedule.derive_resumption_master_secret(self.transcript.digest())
            self.exporter_master_secret = self.key_schedule.derive_exporter_master_secret(self.transcript.digest())
            self.write_layer = RecordLayer(c_ap, self.hash_name, self.aead)
            self.read_layer = RecordLayer(s_ap, self.hash_name, self.aead)
            self.state = HandshakeState.CONNECTED
            return HandshakeEvent(outbound_records=[c_fin_rec])
        if msg_type is HandshakeType.KEY_UPDATE:
            ku = KeyUpdate.decode(payload)
            self.read_layer.rotate_key()
            outbound: list[bytes] = []
            if ku.update_requested:
                assert self.write_layer is not None
                self.write_layer.rotate_key()
                outbound.append(self.write_layer.seal_record(ContentType.HANDSHAKE, KeyUpdate(False).encode()))
            return HandshakeEvent(outbound_records=outbound, key_updated=True)
        if msg_type is HandshakeType.NEW_SESSION_TICKET:
            nst = NewSessionTicket.decode(payload)
            assert self.resumption_master_secret is not None
            psk = self.key_schedule.derive_resumption_psk(self.resumption_master_secret, nst.ticket_nonce)
            self.received_tickets.append((nst, psk))
            return HandshakeEvent(new_session_ticket=nst, resumption_psk=psk)
        self._fail(UnexpectedMessageError(f"unexpected message: {msg_type}"))
        raise AssertionError("unreachable")

    def send_app_data(self, data: bytes, pad_len: int = 0) -> bytes:
        assert self.write_layer is not None
        return self.write_layer.seal_record(ContentType.APPLICATION_DATA, data, pad_len=pad_len)

    def send_key_update(self, update_requested: bool = False) -> bytes:
        assert self.write_layer is not None
        self.write_layer.rotate_key()
        return self.write_layer.seal_record(ContentType.HANDSHAKE, KeyUpdate(update_requested).encode())

    def send_alert(self, level: AlertLevel, description: AlertDescription) -> bytes:
        assert self.write_layer is not None
        return self.write_layer.seal_record(ContentType.ALERT, AlertMessage(level, description).encode())


class ServerHandshake:
    def __init__(
        self,
        dhe_shared_secret: bytes,
        cert_key: bytes,
        certificate: bytes,
        *,
        server_random: bytes | None = None,
        hash_name: str = "sha256",
        aead: AEADProtocol | None = None,
        encrypted_extensions: bytes = b"",
        cert_sign_fn: Callable[[bytes], bytes] | None = None,
        anti_replay: AntiReplayWindow | None = None,
        ticket_store: dict[bytes, tuple[bytes, int, int]] | None = None,
        clock: Callable[[], int] | None = None,
    ) -> None:
        self.dhe_shared_secret = dhe_shared_secret
        self.cert_key = cert_key
        self.certificate = certificate
        self.server_random = server_random if server_random is not None else b"\x02" * 32
        self.hash_name = hash_name.lower()
        self.aead = aead
        self.encrypted_extensions = encrypted_extensions
        self.cert_sign_fn = cert_sign_fn
        self.anti_replay = anti_replay or AntiReplayWindow(clock=clock)
        self.ticket_store = ticket_store if ticket_store is not None else {}
        self._clock = clock or (lambda: int(time.time() * 1000))

        self.state = HandshakeState.START
        self.transcript = TranscriptHash(self.hash_name)
        self.key_schedule = KeySchedule(self.hash_name)
        self.read_layer: RecordLayer | None = None
        self.write_layer: RecordLayer | None = None
        self._c_hs_secret: bytes | None = None
        self._s_hs_secret: bytes | None = None
        self._c_ap_secret: bytes | None = None
        self._s_ap_secret: bytes | None = None
        self.exporter_master_secret: bytes | None = None
        self.resumption_master_secret: bytes | None = None
        self.closed = False

    def _fail(self, exc: TLSError) -> None:
        self.closed = True
        self.state = HandshakeState.CLOSED
        raise exc

    def process_client_hello_record(self, raw_record: bytes) -> tuple[bytes, list[bytes]]:
        if self.state is not HandshakeState.START:
            self._fail(UnexpectedMessageError("duplicate ClientHello"))
        ct, payload = RecordLayer.open_plaintext_record(raw_record)
        if ct is not ContentType.HANDSHAKE:
            self._fail(UnexpectedMessageError("expected handshake record for ClientHello"))
        ch = ClientHello.decode(payload)
        self.key_schedule.init_early(None)
        self.transcript.update(payload)
        sh = ServerHello(random=self.server_random, key_share=b"server-share", session_id_echo=ch.session_id)
        sh_bytes = sh.encode()
        self.transcript.update(sh_bytes)
        sh_rec = RecordLayer.seal_plaintext_record(ContentType.HANDSHAKE, sh_bytes)

        self.key_schedule.advance_handshake(self.dhe_shared_secret)
        c_hs, s_hs = self.key_schedule.derive_handshake_traffic_secrets(self.transcript.digest())
        self._c_hs_secret = c_hs
        self._s_hs_secret = s_hs
        self.write_layer = RecordLayer(s_hs, self.hash_name, self.aead)
        self.read_layer = RecordLayer(c_hs, self.hash_name, self.aead)

        ee = EncryptedExtensions(self.encrypted_extensions).encode()
        self.transcript.update(ee)
        cert = Certificate(self.certificate).encode()
        self.transcript.update(cert)
        th_cv = self.transcript.digest()
        sig = (
            self.cert_sign_fn(th_cv)
            if self.cert_sign_fn is not None
            else default_cert_sign(self.cert_key, th_cv, "server", self.hash_name)
        )
        cv = CertificateVerify(sig).encode()
        self.transcript.update(cv)

        s_fk = compute_finished_key(s_hs, self.hash_name)
        s_fin = Finished(compute_verify_data(s_fk, self.transcript.digest(), self.hash_name)).encode()
        self.transcript.update(s_fin)

        s_flight = [
            self.write_layer.seal_record(ContentType.HANDSHAKE, ee),
            self.write_layer.seal_record(ContentType.HANDSHAKE, cert),
            self.write_layer.seal_record(ContentType.HANDSHAKE, cv),
            self.write_layer.seal_record(ContentType.HANDSHAKE, s_fin),
        ]

        self.key_schedule.advance_master()
        c_ap, s_ap = self.key_schedule.derive_application_traffic_secrets(self.transcript.digest())
        self._c_ap_secret = c_ap
        self._s_ap_secret = s_ap
        self.exporter_master_secret = self.key_schedule.derive_exporter_master_secret(self.transcript.digest())
        self.write_layer = RecordLayer(s_ap, self.hash_name, self.aead)
        self.state = HandshakeState.WAIT_CLIENT_FINISHED
        return sh_rec, s_flight

    def process_record(self, raw_record: bytes) -> HandshakeEvent:
        assert self.read_layer is not None
        ct, payload = self.read_layer.open_record(raw_record)
        if ct is ContentType.APPLICATION_DATA:
            return HandshakeEvent(app_data=payload)
        if ct is ContentType.ALERT:
            alert = AlertMessage.decode(payload)
            return HandshakeEvent(alert=alert)
        msg_type, _ = parse_handshake_frame(payload)
        if msg_type is HandshakeType.FINISHED:
            fin = Finished.decode(payload)
            th = self.transcript.digest()
            c_fk = compute_finished_key(self._c_hs_secret, self.hash_name)  # type: ignore[arg-type]
            if not verify_finished(c_fk, th, fin.verify_data, self.hash_name):
                self._fail(DecryptError("client Finished verification failed"))
            self.transcript.update(payload)
            self.resumption_master_secret = self.key_schedule.derive_resumption_master_secret(self.transcript.digest())
            assert self._c_ap_secret is not None
            self.read_layer = RecordLayer(self._c_ap_secret, self.hash_name, self.aead)
            self.state = HandshakeState.CONNECTED
            return HandshakeEvent()
        if msg_type is HandshakeType.KEY_UPDATE:
            ku = KeyUpdate.decode(payload)
            self.read_layer.rotate_key()
            outbound: list[bytes] = []
            if ku.update_requested:
                assert self.write_layer is not None
                self.write_layer.rotate_key()
                outbound.append(self.write_layer.seal_record(ContentType.HANDSHAKE, KeyUpdate(False).encode()))
            return HandshakeEvent(outbound_records=outbound, key_updated=True)
        self._fail(UnexpectedMessageError(f"unexpected message: {msg_type}"))
        raise AssertionError("unreachable")

    def send_app_data(self, data: bytes, pad_len: int = 0) -> bytes:
        assert self.write_layer is not None
        return self.write_layer.seal_record(ContentType.APPLICATION_DATA, data, pad_len=pad_len)

    def send_key_update(self, update_requested: bool = False) -> bytes:
        assert self.write_layer is not None
        self.write_layer.rotate_key()
        return self.write_layer.seal_record(ContentType.HANDSHAKE, KeyUpdate(update_requested).encode())

    def send_alert(self, level: AlertLevel, description: AlertDescription) -> bytes:
        assert self.write_layer is not None
        return self.write_layer.seal_record(ContentType.ALERT, AlertMessage(level, description).encode())

    def issue_session_ticket(
        self,
        ticket_id: bytes,
        ticket_nonce: bytes,
        lifetime_sec: int = 3600,
        ticket_age_add_ms: int = 0,
    ) -> tuple[bytes, bytes]:
        assert self.resumption_master_secret is not None and self.write_layer is not None
        psk = self.key_schedule.derive_resumption_psk(self.resumption_master_secret, ticket_nonce)
        issued_at = self._clock()
        self.ticket_store[ticket_id] = (psk, issued_at, ticket_age_add_ms)
        nst = NewSessionTicket(ticket_id, lifetime_sec, ticket_age_add_ms, ticket_nonce, issued_at)
        rec = self.write_layer.seal_record(ContentType.HANDSHAKE, nst.encode())
        return rec, psk
