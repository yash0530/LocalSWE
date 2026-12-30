#!/usr/bin/env bash
set -euo pipefail

cat > tls13/hkdf.py <<'EOF'
from __future__ import annotations

import hashlib
import hmac
import struct
from typing import Callable

HASH_FUNCTIONS: dict[str, Callable[..., "hashlib._Hash"]] = {
    "sha256": hashlib.sha256,
    "sha384": hashlib.sha384,
}


def get_hash_func(hash_name: str = "sha256") -> Callable[..., "hashlib._Hash"]:
    try:
        return HASH_FUNCTIONS[hash_name.lower()]
    except KeyError as exc:
        raise ValueError(f"Unsupported hash algorithm: {hash_name!r}") from exc


def hash_len(hash_name: str = "sha256") -> int:
    return get_hash_func(hash_name)().digest_size


def hkdf_extract(salt: bytes, ikm: bytes, hash_name: str = "sha256") -> bytes:
    h = get_hash_func(hash_name)
    if not salt:
        salt = b"\x00" * h().digest_size
    return hmac.new(salt, ikm, h).digest()


def hkdf_expand(prk: bytes, info: bytes, length: int, hash_name: str = "sha256") -> bytes:
    h = get_hash_func(hash_name)
    hlen = h().digest_size
    if length < 0 or length > 255 * hlen:
        raise ValueError(f"length must be in 0..{255 * hlen}, got {length}")
    t = b""
    okm = bytearray()
    counter = 1
    while len(okm) < length:
        t = hmac.new(prk, t + info + bytes([counter]), h).digest()
        okm.extend(t)
        counter += 1
    return bytes(okm[:length])


def hkdf_expand_label(
    secret: bytes,
    label: bytes | str,
    context: bytes,
    length: int,
    hash_name: str = "sha256",
) -> bytes:
    label_bytes = label.encode("ascii") if isinstance(label, str) else bytes(label)
    if len(label_bytes) > 249:
        raise ValueError("label too long for TLS 1.3 HkdfLabel (max 249 bytes)")
    if len(context) > 255:
        raise ValueError("context too long for TLS 1.3 HkdfLabel (max 255 bytes)")
    if length < 0 or length > 65535:
        raise ValueError("length must fit in uint16")
    full_label = b"tls13 " + label_bytes
    hkdf_label = (
        struct.pack("!HB", length, len(full_label))
        + full_label
        + struct.pack("!B", len(context))
        + context
    )
    return hkdf_expand(secret, hkdf_label, length, hash_name)


def derive_secret(
    secret: bytes,
    label: bytes | str,
    transcript_messages: bytes | None = None,
    *,
    transcript_hash: bytes | None = None,
    hash_name: str = "sha256",
) -> bytes:
    if transcript_messages is not None and transcript_hash is not None:
        raise ValueError("pass at most one of transcript_messages or transcript_hash")
    h = get_hash_func(hash_name)
    hlen = h().digest_size
    if transcript_hash is not None:
        if len(transcript_hash) != hlen:
            raise ValueError(f"transcript_hash must be {hlen} bytes, got {len(transcript_hash)}")
        digest = transcript_hash
    else:
        digest = h(transcript_messages or b"").digest()
    return hkdf_expand_label(secret, label, digest, hlen, hash_name)


def derive_traffic_keys(
    traffic_secret: bytes,
    key_len: int = 16,
    iv_len: int = 12,
    hash_name: str = "sha256",
) -> tuple[bytes, bytes]:
    key = hkdf_expand_label(traffic_secret, b"key", b"", key_len, hash_name)
    iv = hkdf_expand_label(traffic_secret, b"iv", b"", iv_len, hash_name)
    return key, iv


def compute_finished_key(base_key: bytes, hash_name: str = "sha256") -> bytes:
    return hkdf_expand_label(base_key, b"finished", b"", hash_len(hash_name), hash_name)


def compute_verify_data(finished_key: bytes, transcript_hash: bytes, hash_name: str = "sha256") -> bytes:
    return hmac.new(finished_key, transcript_hash, get_hash_func(hash_name)).digest()


def verify_finished(
    finished_key: bytes,
    transcript_hash: bytes,
    verify_data: bytes,
    hash_name: str = "sha256",
) -> bool:
    expected = compute_verify_data(finished_key, transcript_hash, hash_name)
    return hmac.compare_digest(expected, verify_data)


def next_traffic_secret(current_secret: bytes, hash_name: str = "sha256") -> bytes:
    return hkdf_expand_label(current_secret, b"traffic upd", b"", hash_len(hash_name), hash_name)
EOF

cat > tls13/key_schedule.py <<'EOF'
from __future__ import annotations

from .hkdf import derive_secret, get_hash_func, hash_len, hkdf_expand_label, hkdf_extract


class TranscriptHash:
    """Incremental TLS 1.3 handshake transcript hash."""

    def __init__(self, hash_name: str = "sha256") -> None:
        self.hash_name = hash_name.lower()
        self._hash_fn = get_hash_func(self.hash_name)
        self._hasher = self._hash_fn()

    def update(self, data: bytes) -> None:
        self._hasher.update(data)

    def digest(self) -> bytes:
        return self._hasher.digest()

    def clone(self) -> "TranscriptHash":
        cloned = TranscriptHash(self.hash_name)
        cloned._hasher = self._hasher.copy()
        return cloned

    def empty_digest(self) -> bytes:
        return self._hash_fn(b"").digest()


class KeySchedule:
    """RFC 8446 §7.1 TLS 1.3 Key Schedule."""

    def __init__(self, hash_name: str = "sha256") -> None:
        self.hash_name = hash_name.lower()
        self._hash_fn = get_hash_func(self.hash_name)
        self._hlen = hash_len(self.hash_name)
        self.early_secret: bytes | None = None
        self.handshake_secret: bytes | None = None
        self.master_secret: bytes | None = None

    def _zeros(self) -> bytes:
        return b"\x00" * self._hlen

    def init_early(self, psk: bytes | None = None) -> bytes:
        if self.early_secret is not None:
            raise RuntimeError("early_secret already initialized")
        ikm = self._zeros() if psk is None else psk
        self.early_secret = hkdf_extract(self._zeros(), ikm, self.hash_name)
        return self.early_secret

    def derive_binder_key(self, external: bool = False) -> bytes:
        if self.early_secret is None:
            raise RuntimeError("early_secret not initialized")
        label = b"ext binder" if external else b"res binder"
        return derive_secret(self.early_secret, label, b"", hash_name=self.hash_name)

    def derive_client_early_traffic_secret(self, transcript_hash: bytes) -> bytes:
        if self.early_secret is None:
            raise RuntimeError("early_secret not initialized")
        return derive_secret(
            self.early_secret, b"c e traffic", transcript_hash=transcript_hash, hash_name=self.hash_name
        )

    def derive_early_exporter_master_secret(self, transcript_hash: bytes) -> bytes:
        if self.early_secret is None:
            raise RuntimeError("early_secret not initialized")
        return derive_secret(
            self.early_secret, b"e exp master", transcript_hash=transcript_hash, hash_name=self.hash_name
        )

    def advance_handshake(self, dhe_shared_secret: bytes | None = None) -> bytes:
        if self.early_secret is None:
            raise RuntimeError("early_secret not initialized")
        if self.handshake_secret is not None:
            raise RuntimeError("handshake_secret already initialized")
        derived = derive_secret(self.early_secret, b"derived", b"", hash_name=self.hash_name)
        ikm = self._zeros() if dhe_shared_secret is None else dhe_shared_secret
        self.handshake_secret = hkdf_extract(derived, ikm, self.hash_name)
        return self.handshake_secret

    def derive_handshake_traffic_secrets(self, transcript_hash: bytes) -> tuple[bytes, bytes]:
        if self.handshake_secret is None:
            raise RuntimeError("handshake_secret not initialized")
        c_hs = derive_secret(
            self.handshake_secret, b"c hs traffic", transcript_hash=transcript_hash, hash_name=self.hash_name
        )
        s_hs = derive_secret(
            self.handshake_secret, b"s hs traffic", transcript_hash=transcript_hash, hash_name=self.hash_name
        )
        return c_hs, s_hs

    def advance_master(self) -> bytes:
        if self.handshake_secret is None:
            raise RuntimeError("handshake_secret not initialized")
        if self.master_secret is not None:
            raise RuntimeError("master_secret already initialized")
        derived = derive_secret(self.handshake_secret, b"derived", b"", hash_name=self.hash_name)
        self.master_secret = hkdf_extract(derived, self._zeros(), self.hash_name)
        return self.master_secret

    def derive_application_traffic_secrets(self, transcript_hash: bytes) -> tuple[bytes, bytes]:
        if self.master_secret is None:
            raise RuntimeError("master_secret not initialized")
        c_ap = derive_secret(
            self.master_secret, b"c ap traffic", transcript_hash=transcript_hash, hash_name=self.hash_name
        )
        s_ap = derive_secret(
            self.master_secret, b"s ap traffic", transcript_hash=transcript_hash, hash_name=self.hash_name
        )
        return c_ap, s_ap

    def derive_exporter_master_secret(self, transcript_hash: bytes) -> bytes:
        if self.master_secret is None:
            raise RuntimeError("master_secret not initialized")
        return derive_secret(
            self.master_secret, b"exp master", transcript_hash=transcript_hash, hash_name=self.hash_name
        )

    def derive_resumption_master_secret(self, transcript_hash: bytes) -> bytes:
        if self.master_secret is None:
            raise RuntimeError("master_secret not initialized")
        return derive_secret(
            self.master_secret, b"res master", transcript_hash=transcript_hash, hash_name=self.hash_name
        )

    def derive_resumption_psk(self, resumption_master_secret: bytes, ticket_nonce: bytes) -> bytes:
        return hkdf_expand_label(
            resumption_master_secret, b"resumption", ticket_nonce, self._hlen, self.hash_name
        )

    def derive_exporter(
        self,
        exporter_master_secret: bytes,
        label: bytes | str,
        context: bytes,
        length: int,
    ) -> bytes:
        secret = derive_secret(exporter_master_secret, label, b"", hash_name=self.hash_name)
        ctx_hash = self._hash_fn(context).digest()
        return hkdf_expand_label(secret, b"exporter", ctx_hash, length, self.hash_name)
EOF

cat > tls13/record.py <<'EOF'
from __future__ import annotations

import hashlib
import hmac
import struct
from enum import IntEnum
from typing import Protocol

from .errors import (
    BadRecordMacError,
    DecodeError,
    ProtocolVersionError,
    RecordOverflowError,
    UnexpectedMessageError,
)
from .hkdf import derive_traffic_keys, next_traffic_secret


class ContentType(IntEnum):
    INVALID = 0
    CHANGE_CIPHER_SPEC = 20
    ALERT = 21
    HANDSHAKE = 22
    APPLICATION_DATA = 23


VALID_INNER_CONTENT_TYPES = frozenset(
    {ContentType.ALERT, ContentType.HANDSHAKE, ContentType.APPLICATION_DATA}
)

TLS_LEGACY_RECORD_VERSION = b"\x03\x03"
MAX_PLAINTEXT_LENGTH = 16384
MAX_INNER_PLAINTEXT_LENGTH = MAX_PLAINTEXT_LENGTH + 1
MAX_CIPHERTEXT_LENGTH = MAX_PLAINTEXT_LENGTH + 256
RECORD_HEADER_SIZE = 5
MAX_SEQUENCE_NUMBER = (1 << 64) - 1


class AEADProtocol(Protocol):
    key_len: int
    iv_len: int
    tag_len: int

    def seal(self, key: bytes, nonce: bytes, aad: bytes, plaintext: bytes) -> bytes: ...
    def open(self, key: bytes, nonce: bytes, aad: bytes, ciphertext: bytes) -> bytes: ...


class HmacCtrAEAD:
    """Pure-Python EtM HMAC-SHA256-CTR authenticated cipher adapter."""

    key_len = 32
    iv_len = 12
    tag_len = 32

    def _subkeys(self, key: bytes, nonce: bytes) -> tuple[bytes, bytes]:
        enc_key = hmac.new(key, b"enc" + nonce, hashlib.sha256).digest()
        mac_key = hmac.new(key, b"mac" + nonce, hashlib.sha256).digest()
        return enc_key, mac_key

    def _xor_keystream(self, enc_key: bytes, data: bytes) -> bytes:
        out = bytearray(len(data))
        counter = 0
        offset = 0
        while offset < len(data):
            block = hmac.new(enc_key, struct.pack("!Q", counter), hashlib.sha256).digest()
            take = min(len(block), len(data) - offset)
            for i in range(take):
                out[offset + i] = data[offset + i] ^ block[i]
            offset += take
            counter += 1
        return bytes(out)

    def _tag(self, mac_key: bytes, aad: bytes, ct: bytes) -> bytes:
        msg = struct.pack("!Q", len(aad)) + aad + struct.pack("!Q", len(ct)) + ct
        return hmac.new(mac_key, msg, hashlib.sha256).digest()

    def seal(self, key: bytes, nonce: bytes, aad: bytes, plaintext: bytes) -> bytes:
        enc_key, mac_key = self._subkeys(key, nonce)
        ct = self._xor_keystream(enc_key, plaintext)
        tag = self._tag(mac_key, aad, ct)
        return ct + tag

    def open(self, key: bytes, nonce: bytes, aad: bytes, ciphertext: bytes) -> bytes:
        if len(ciphertext) < self.tag_len:
            raise BadRecordMacError("ciphertext shorter than authentication tag")
        ct = ciphertext[: -self.tag_len]
        tag = ciphertext[-self.tag_len :]
        enc_key, mac_key = self._subkeys(key, nonce)
        expected = self._tag(mac_key, aad, ct)
        if not hmac.compare_digest(expected, tag):
            raise BadRecordMacError("authentication tag mismatch")
        return self._xor_keystream(enc_key, ct)


def compute_nonce(iv: bytes, seq: int) -> bytes:
    if len(iv) < 8:
        raise ValueError("iv must be at least 8 bytes")
    if seq < 0 or seq > MAX_SEQUENCE_NUMBER:
        raise RecordOverflowError("sequence number out of range")
    seq_bytes = seq.to_bytes(len(iv), "big")
    return bytes(a ^ b for a, b in zip(iv, seq_bytes))


def encode_inner_plaintext(content_type: ContentType, payload: bytes, pad_len: int = 0) -> bytes:
    if not isinstance(content_type, ContentType) or content_type not in VALID_INNER_CONTENT_TYPES:
        raise UnexpectedMessageError(f"invalid inner content type: {content_type!r}")
    if pad_len < 0:
        raise ValueError("pad_len must be non-negative")
    if len(payload) > MAX_PLAINTEXT_LENGTH:
        raise RecordOverflowError("plaintext exceeds maximum length")
    if content_type in (ContentType.HANDSHAKE, ContentType.ALERT) and len(payload) == 0:
        raise UnexpectedMessageError("zero-length handshake or alert fragment is forbidden")
    if len(payload) + 1 + pad_len > MAX_INNER_PLAINTEXT_LENGTH:
        raise RecordOverflowError("TLSInnerPlaintext exceeds maximum length")
    return payload + bytes([int(content_type)]) + (b"\x00" * pad_len)


def decode_inner_plaintext(inner: bytes) -> tuple[ContentType, bytes]:
    if not inner:
        raise UnexpectedMessageError("empty TLSInnerPlaintext")
    if len(inner) > MAX_INNER_PLAINTEXT_LENGTH:
        raise RecordOverflowError("TLSInnerPlaintext exceeds maximum length")
    idx = len(inner) - 1
    while idx >= 0 and inner[idx] == 0:
        idx -= 1
    if idx < 0:
        raise UnexpectedMessageError("TLSInnerPlaintext contains only zero padding")
    ct_byte = inner[idx]
    try:
        ct = ContentType(ct_byte)
    except ValueError as exc:
        raise UnexpectedMessageError(f"unknown inner content type: {ct_byte}") from exc
    if ct not in VALID_INNER_CONTENT_TYPES:
        raise UnexpectedMessageError(f"forbidden inner content type: {ct.name}")
    payload = inner[:idx]
    if len(payload) > MAX_PLAINTEXT_LENGTH:
        raise RecordOverflowError("unpadded plaintext exceeds maximum length")
    if ct in (ContentType.HANDSHAKE, ContentType.ALERT) and len(payload) == 0:
        raise UnexpectedMessageError("zero-length handshake or alert fragment is forbidden")
    return ct, payload


class RecordLayer:
    """RFC 8446 §5 TLS 1.3 record protection layer."""

    def __init__(
        self,
        traffic_secret: bytes,
        hash_name: str = "sha256",
        aead: AEADProtocol | None = None,
    ) -> None:
        self.hash_name = hash_name.lower()
        self.aead: AEADProtocol = HmacCtrAEAD() if aead is None else aead
        self.traffic_secret = traffic_secret
        self.key, self.iv = derive_traffic_keys(
            traffic_secret,
            key_len=self.aead.key_len,
            iv_len=self.aead.iv_len,
            hash_name=self.hash_name,
        )
        self.seq = 0
        self.key_generation = 0

    def rotate_key(self) -> None:
        self.traffic_secret = next_traffic_secret(self.traffic_secret, self.hash_name)
        self.key, self.iv = derive_traffic_keys(
            self.traffic_secret,
            key_len=self.aead.key_len,
            iv_len=self.aead.iv_len,
            hash_name=self.hash_name,
        )
        self.seq = 0
        self.key_generation += 1

    def seal_record(self, content_type: ContentType, payload: bytes, pad_len: int = 0) -> bytes:
        if self.seq > MAX_SEQUENCE_NUMBER:
            raise RecordOverflowError("sequence number exhausted; KeyUpdate required")
        inner = encode_inner_plaintext(content_type, payload, pad_len)
        ct_len = len(inner) + self.aead.tag_len
        if ct_len > MAX_CIPHERTEXT_LENGTH:
            raise RecordOverflowError("TLSCiphertext exceeds maximum length")
        header = bytes([ContentType.APPLICATION_DATA]) + TLS_LEGACY_RECORD_VERSION + struct.pack("!H", ct_len)
        nonce = compute_nonce(self.iv, self.seq)
        ct = self.aead.seal(self.key, nonce, header, inner)
        if len(ct) != ct_len:
            raise RecordOverflowError("AEAD returned unexpected ciphertext length")
        self.seq += 1
        return header + ct

    def open_record(self, record_bytes: bytes) -> tuple[ContentType, bytes]:
        if len(record_bytes) < RECORD_HEADER_SIZE:
            raise DecodeError("record shorter than header")
        header = record_bytes[:RECORD_HEADER_SIZE]
        outer_type = header[0]
        legacy_ver = header[1:3]
        rec_len = struct.unpack("!H", header[3:5])[0]
        if outer_type != ContentType.APPLICATION_DATA:
            raise UnexpectedMessageError(f"unexpected outer content type: {outer_type}")
        if legacy_ver != TLS_LEGACY_RECORD_VERSION:
            raise ProtocolVersionError(f"unexpected legacy record version: {legacy_ver.hex()}")
        if rec_len > MAX_CIPHERTEXT_LENGTH:
            raise RecordOverflowError("record exceeds maximum ciphertext length")
        if len(record_bytes) != RECORD_HEADER_SIZE + rec_len:
            raise DecodeError("record length does not match header")
        if rec_len < self.aead.tag_len:
            raise BadRecordMacError("record shorter than authentication tag")
        if self.seq > MAX_SEQUENCE_NUMBER:
            raise RecordOverflowError("sequence number exhausted; KeyUpdate required")
        ct = record_bytes[RECORD_HEADER_SIZE:]
        nonce = compute_nonce(self.iv, self.seq)
        inner = self.aead.open(self.key, nonce, header, ct)
        result = decode_inner_plaintext(inner)
        self.seq += 1
        return result

    @staticmethod
    def seal_plaintext_record(
        content_type: ContentType,
        payload: bytes,
        legacy_version: bytes = TLS_LEGACY_RECORD_VERSION,
    ) -> bytes:
        if len(payload) > MAX_PLAINTEXT_LENGTH:
            raise RecordOverflowError("plaintext record exceeds maximum length")
        if content_type in (ContentType.HANDSHAKE, ContentType.ALERT) and len(payload) == 0:
            raise UnexpectedMessageError("zero-length handshake or alert fragment is forbidden")
        return bytes([int(content_type)]) + legacy_version + struct.pack("!H", len(payload)) + payload

    @staticmethod
    def open_plaintext_record(
        record_bytes: bytes,
        *,
        allowed_legacy_versions: tuple[bytes, ...] = (TLS_LEGACY_RECORD_VERSION, b"\x03\x01"),
    ) -> tuple[ContentType, bytes]:
        if len(record_bytes) < RECORD_HEADER_SIZE:
            raise DecodeError("record shorter than header")
        ct_byte = record_bytes[0]
        try:
            ct = ContentType(ct_byte)
        except ValueError as exc:
            raise UnexpectedMessageError(f"unknown record content type: {ct_byte}") from exc
        ver = record_bytes[1:3]
        rec_len = struct.unpack("!H", record_bytes[3:5])[0]
        if ver not in allowed_legacy_versions:
            raise ProtocolVersionError(f"unsupported legacy record version: {ver.hex()}")
        if rec_len > MAX_PLAINTEXT_LENGTH:
            raise RecordOverflowError("plaintext record exceeds maximum length")
        if len(record_bytes) != RECORD_HEADER_SIZE + rec_len:
            raise DecodeError("record length mismatch")
        payload = record_bytes[RECORD_HEADER_SIZE:]
        if ct in (ContentType.HANDSHAKE, ContentType.ALERT) and len(payload) == 0:
            raise UnexpectedMessageError("zero-length handshake or alert fragment is forbidden")
        return ct, payload
EOF

cat > tls13/handshake.py <<'EOF'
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
        if len(self.random) != 32:
            raise IllegalParameterError("ClientHello.random must be 32 bytes")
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
        if body[off] not in (0, 1):
            raise IllegalParameterError("invalid early_data flag")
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
        if len(self.random) != 32:
            raise IllegalParameterError("ServerHello.random must be 32 bytes")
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
        if body[off] not in (0, 1):
            raise IllegalParameterError("invalid ServerHello psk flag")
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

    def _evict_expired(self, now_ms: int) -> None:
        expired = [k for k, exp in self._seen.items() if exp <= now_ms]
        for k in expired:
            del self._seen[k]

    def check_and_record(
        self,
        ticket_id: bytes,
        issued_at_ms: int,
        obfuscated_ticket_age_ms: int,
        ticket_age_add_ms: int,
    ) -> bool:
        if not ticket_id:
            return False
        now_ms = self._clock()
        self._evict_expired(now_ms)
        server_age = now_ms - issued_at_ms
        if server_age < -self.clock_skew_ms or server_age > self.max_age_ms:
            return False
        unmasked_age = (obfuscated_ticket_age_ms - ticket_age_add_ms) & 0xFFFFFFFF
        if abs(unmasked_age - max(0, server_age)) > self.clock_skew_ms:
            return False
        digest = hashlib.sha256(ticket_id).digest()
        if digest in self._seen:
            return False
        if len(self._seen) >= self.max_entries:
            return False
        self._seen[digest] = issued_at_ms + self.max_age_ms + self.clock_skew_ms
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

    def _handle_alert(self, payload: bytes) -> HandshakeEvent:
        alert = AlertMessage.decode(payload)
        if alert.description is AlertDescription.CLOSE_NOTIFY:
            self.closed = True
            self.state = HandshakeState.CLOSED
            return HandshakeEvent(alert=alert)
        self._fail(TLSError(f"received alert: {alert.level.name}/{alert.description.name}", alert=alert.description))
        raise AssertionError("unreachable")

    def start(self) -> bytes:
        if self.closed or self.state is not HandshakeState.START:
            self._fail(UnexpectedMessageError("ClientHello already sent or connection closed"))
        self.key_schedule.init_early(self.psk)
        if self.psk is not None and self.psk_ticket is not None:
            age_ms = max(0, self._clock() - self.psk_ticket.issued_at_ms)
            obf_age = (age_ms + self.psk_ticket.ticket_age_add_ms) & 0xFFFFFFFF
            ch_tmp = ClientHello(
                random=self.client_random,
                key_share=b"client-share",
                psk_identity=self.psk_ticket.ticket_id,
                obfuscated_ticket_age_ms=obf_age,
                early_data=True,
            )
            prefix = ch_tmp.encode_without_binder()
            prefix_hash = get_hash_func(self.hash_name)(prefix).digest()
            binder_key = self.key_schedule.derive_binder_key(external=False)
            fin_key = compute_finished_key(binder_key, self.hash_name)
            binder = compute_verify_data(fin_key, prefix_hash, self.hash_name)
            ch = ClientHello(
                random=self.client_random,
                key_share=b"client-share",
                psk_identity=self.psk_ticket.ticket_id,
                obfuscated_ticket_age_ms=obf_age,
                psk_binder=binder,
                early_data=True,
            )
        else:
            ch = ClientHello(random=self.client_random, key_share=b"client-share")
        ch_bytes = ch.encode()
        self.transcript.update(ch_bytes)
        self.state = HandshakeState.WAIT_SERVER_HELLO
        return RecordLayer.seal_plaintext_record(ContentType.HANDSHAKE, ch_bytes, legacy_version=b"\x03\x01")

    def process_server_hello_record(self, raw_record: bytes) -> None:
        if self.closed or self.state is not HandshakeState.WAIT_SERVER_HELLO:
            self._fail(UnexpectedMessageError("unexpected ServerHello"))
        try:
            ct, payload = RecordLayer.open_plaintext_record(raw_record)
            if ct is ContentType.ALERT:
                self._handle_alert(payload)
                return
            if ct is not ContentType.HANDSHAKE:
                raise UnexpectedMessageError("expected handshake record for ServerHello")
            sh = ServerHello.decode(payload)
        except TLSError as exc:
            self._fail(exc)
            return
        if sh.random[-8:] == DOWNGRADE_SENTINEL_TLS12:
            self._fail(DowngradeDetectedError("RFC 8446 §4.1.3 TLS 1.2 downgrade sentinel detected"))
        if sh.random[-8:] == DOWNGRADE_SENTINEL_TLS11:
            self._fail(DowngradeDetectedError("RFC 8446 §4.1.3 TLS <=1.1 downgrade sentinel detected"))
        if sh.random == HRR_RANDOM:
            self._fail(UnexpectedMessageError("unsolicited HelloRetryRequest"))
        if sh.selected_version != TLS_13_VERSION:
            self._fail(ProtocolVersionError(f"unsupported negotiated TLS version: {sh.selected_version:#x}"))
        self.transcript.update(payload)
        self.key_schedule.advance_handshake(self.dhe_shared_secret)
        c_hs, s_hs = self.key_schedule.derive_handshake_traffic_secrets(self.transcript.digest())
        self._c_hs_secret = c_hs
        self._s_hs_secret = s_hs
        self.write_layer = RecordLayer(c_hs, self.hash_name, self.aead)
        self.read_layer = RecordLayer(s_hs, self.hash_name, self.aead)
        self.state = HandshakeState.WAIT_ENCRYPTED_EXTENSIONS

    def process_record(self, raw_record: bytes) -> HandshakeEvent:
        if self.closed or self.read_layer is None:
            self._fail(UnexpectedMessageError("connection closed or record layer not initialized"))
        assert self.read_layer is not None
        try:
            ct, payload = self.read_layer.open_record(raw_record)
            if ct is ContentType.ALERT:
                return self._handle_alert(payload)
            if ct is ContentType.APPLICATION_DATA:
                if self.state is not HandshakeState.CONNECTED:
                    raise UnexpectedMessageError("application data received before handshake completed")
                return HandshakeEvent(app_data=payload)
            if ct is not ContentType.HANDSHAKE:
                raise UnexpectedMessageError(f"unexpected inner content type: {ct}")
            msg_type, _ = parse_handshake_frame(payload)

            if self.state is HandshakeState.WAIT_ENCRYPTED_EXTENSIONS:
                if msg_type is not HandshakeType.ENCRYPTED_EXTENSIONS:
                    raise UnexpectedMessageError(f"expected EncryptedExtensions, got {msg_type.name}")
                EncryptedExtensions.decode(payload)
                self.transcript.update(payload)
                self.state = HandshakeState.WAIT_CERTIFICATE
                return HandshakeEvent()

            if self.state is HandshakeState.WAIT_CERTIFICATE:
                if msg_type is not HandshakeType.CERTIFICATE:
                    raise UnexpectedMessageError(f"expected Certificate, got {msg_type.name}")
                self._server_cert = Certificate.decode(payload).certificate
                self.transcript.update(payload)
                self.state = HandshakeState.WAIT_CERTIFICATE_VERIFY
                return HandshakeEvent()

            if self.state is HandshakeState.WAIT_CERTIFICATE_VERIFY:
                if msg_type is not HandshakeType.CERTIFICATE_VERIFY:
                    raise UnexpectedMessageError(f"expected CertificateVerify, got {msg_type.name}")
                cv = CertificateVerify.decode(payload)
                th = self.transcript.digest()
                ok = True
                if self.cert_verify_fn is not None:
                    ok = self.cert_verify_fn(self._server_cert, th, cv.signature)
                elif self.server_cert_key is not None:
                    ok = default_cert_verify(self.server_cert_key, th, cv.signature, "server", self.hash_name)
                if not ok:
                    raise DecryptError("CertificateVerify failed")
                self.transcript.update(payload)
                self.state = HandshakeState.WAIT_FINISHED
                return HandshakeEvent()

            if self.state is HandshakeState.WAIT_FINISHED:
                if msg_type is not HandshakeType.FINISHED:
                    raise UnexpectedMessageError(f"expected Finished, got {msg_type.name}")
                fin = Finished.decode(payload)
                th = self.transcript.digest()
                assert self._s_hs_secret is not None and self._c_hs_secret is not None
                s_fk = compute_finished_key(self._s_hs_secret, self.hash_name)
                if not verify_finished(s_fk, th, fin.verify_data, self.hash_name):
                    raise DecryptError("server Finished verification failed")
                # RFC 8446 §7.1: update transcript with server Finished BEFORE deriving app secrets
                self.transcript.update(payload)
                s_fin_th = self.transcript.digest()
                self.key_schedule.advance_master()
                c_ap, s_ap = self.key_schedule.derive_application_traffic_secrets(s_fin_th)
                self.exporter_master_secret = self.key_schedule.derive_exporter_master_secret(s_fin_th)
                c_fk = compute_finished_key(self._c_hs_secret, self.hash_name)
                c_fin = Finished(compute_verify_data(c_fk, s_fin_th, self.hash_name)).encode()
                assert self.write_layer is not None
                c_fin_rec = self.write_layer.seal_record(ContentType.HANDSHAKE, c_fin)
                self.transcript.update(c_fin)
                self.resumption_master_secret = self.key_schedule.derive_resumption_master_secret(
                    self.transcript.digest()
                )
                self.write_layer = RecordLayer(c_ap, self.hash_name, self.aead)
                self.read_layer = RecordLayer(s_ap, self.hash_name, self.aead)
                self.state = HandshakeState.CONNECTED
                return HandshakeEvent(outbound_records=[c_fin_rec])

            if self.state is HandshakeState.CONNECTED:
                if msg_type is HandshakeType.KEY_UPDATE:
                    ku = KeyUpdate.decode(payload)
                    self.read_layer.rotate_key()
                    outbound: list[bytes] = []
                    if ku.update_requested:
                        assert self.write_layer is not None
                        # RFC 8446 §4.6.3: encrypt KeyUpdate response under current key, THEN rotate
                        outbound.append(
                            self.write_layer.seal_record(ContentType.HANDSHAKE, KeyUpdate(False).encode())
                        )
                        self.write_layer.rotate_key()
                    return HandshakeEvent(outbound_records=outbound, key_updated=True)
                if msg_type is HandshakeType.NEW_SESSION_TICKET:
                    nst = NewSessionTicket.decode(payload)
                    assert self.resumption_master_secret is not None
                    psk = self.key_schedule.derive_resumption_psk(
                        self.resumption_master_secret, nst.ticket_nonce
                    )
                    self.received_tickets.append((nst, psk))
                    return HandshakeEvent(new_session_ticket=nst, resumption_psk=psk)
                raise UnexpectedMessageError(f"unexpected handshake message in CONNECTED: {msg_type.name}")

            raise UnexpectedMessageError(f"invalid client state: {self.state}")
        except TLSError as exc:
            self._fail(exc)
            raise AssertionError("unreachable")

    def send_app_data(self, data: bytes, pad_len: int = 0) -> bytes:
        if self.closed or self.state is not HandshakeState.CONNECTED or self.write_layer is None:
            self._fail(UnexpectedMessageError("cannot send application data before CONNECTED"))
        assert self.write_layer is not None
        return self.write_layer.seal_record(ContentType.APPLICATION_DATA, data, pad_len=pad_len)

    def send_key_update(self, update_requested: bool = False) -> bytes:
        if self.closed or self.state is not HandshakeState.CONNECTED or self.write_layer is None:
            self._fail(UnexpectedMessageError("cannot send KeyUpdate before CONNECTED"))
        assert self.write_layer is not None
        rec = self.write_layer.seal_record(ContentType.HANDSHAKE, KeyUpdate(update_requested).encode())
        self.write_layer.rotate_key()
        return rec

    def send_alert(self, level: AlertLevel, description: AlertDescription) -> bytes:
        if self.closed or self.write_layer is None:
            self._fail(UnexpectedMessageError("cannot send alert on closed/uninitialized connection"))
        assert self.write_layer is not None
        rec = self.write_layer.seal_record(ContentType.ALERT, AlertMessage(level, description).encode())
        if level is AlertLevel.FATAL or description is AlertDescription.CLOSE_NOTIFY:
            self.closed = True
            self.state = HandshakeState.CLOSED
        return rec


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

    def _handle_alert(self, payload: bytes) -> HandshakeEvent:
        alert = AlertMessage.decode(payload)
        if alert.description is AlertDescription.CLOSE_NOTIFY:
            self.closed = True
            self.state = HandshakeState.CLOSED
            return HandshakeEvent(alert=alert)
        self._fail(TLSError(f"received alert: {alert.level.name}/{alert.description.name}", alert=alert.description))
        raise AssertionError("unreachable")

    def process_client_hello_record(self, raw_record: bytes) -> tuple[bytes, list[bytes]]:
        if self.closed or self.state is not HandshakeState.START:
            self._fail(UnexpectedMessageError("duplicate ClientHello or connection closed"))
        try:
            ct, payload = RecordLayer.open_plaintext_record(raw_record)
            if ct is ContentType.ALERT:
                self._handle_alert(payload)
                raise UnexpectedMessageError("alert received instead of ClientHello")
            if ct is not ContentType.HANDSHAKE:
                raise UnexpectedMessageError("expected handshake record for ClientHello")
            ch = ClientHello.decode(payload)
            if TLS_13_VERSION not in ch.supported_versions:
                raise ProtocolVersionError("client does not offer TLS 1.3")
            psk: bytes | None = None
            psk_selected = False
            if ch.psk_identity:
                entry = self.ticket_store.get(ch.psk_identity)
                if entry is None:
                    raise IllegalParameterError("unknown PSK ticket identity")
                psk, issued_at_ms, age_add_ms = entry
                if not self.anti_replay.check_and_record(
                    ch.psk_identity, issued_at_ms, ch.obfuscated_ticket_age_ms, age_add_ms
                ):
                    raise ReplayDetectedError("0-RTT ticket replay or invalid ticket age")
                self.key_schedule.init_early(psk)
                prefix = ch.encode_without_binder()
                prefix_hash = get_hash_func(self.hash_name)(prefix).digest()
                binder_key = self.key_schedule.derive_binder_key(external=False)
                fin_key = compute_finished_key(binder_key, self.hash_name)
                if not verify_finished(fin_key, prefix_hash, ch.psk_binder, self.hash_name):
                    raise DecryptError("PSK binder verification failed")
                psk_selected = True
            else:
                self.key_schedule.init_early(None)
        except TLSError as exc:
            self._fail(exc)
            raise AssertionError("unreachable")

        self.transcript.update(payload)
        sh = ServerHello(
            random=self.server_random,
            key_share=b"server-share",
            session_id_echo=ch.session_id,
            psk_selected=psk_selected,
        )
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
        if self.closed or self.read_layer is None:
            self._fail(UnexpectedMessageError("connection closed or record layer not initialized"))
        assert self.read_layer is not None
        try:
            ct, payload = self.read_layer.open_record(raw_record)
            if ct is ContentType.ALERT:
                return self._handle_alert(payload)
            if ct is ContentType.APPLICATION_DATA:
                if self.state is not HandshakeState.CONNECTED:
                    raise UnexpectedMessageError("application data received before client Finished")
                return HandshakeEvent(app_data=payload)
            if ct is not ContentType.HANDSHAKE:
                raise UnexpectedMessageError(f"unexpected inner content type: {ct}")
            msg_type, _ = parse_handshake_frame(payload)

            if self.state is HandshakeState.WAIT_CLIENT_FINISHED:
                if msg_type is not HandshakeType.FINISHED:
                    raise UnexpectedMessageError(f"expected client Finished, got {msg_type.name}")
                fin = Finished.decode(payload)
                th = self.transcript.digest()
                assert self._c_hs_secret is not None and self._c_ap_secret is not None
                c_fk = compute_finished_key(self._c_hs_secret, self.hash_name)
                if not verify_finished(c_fk, th, fin.verify_data, self.hash_name):
                    raise DecryptError("client Finished verification failed")
                self.transcript.update(payload)
                self.resumption_master_secret = self.key_schedule.derive_resumption_master_secret(
                    self.transcript.digest()
                )
                self.read_layer = RecordLayer(self._c_ap_secret, self.hash_name, self.aead)
                self.state = HandshakeState.CONNECTED
                return HandshakeEvent()

            if self.state is HandshakeState.CONNECTED:
                if msg_type is HandshakeType.KEY_UPDATE:
                    ku = KeyUpdate.decode(payload)
                    self.read_layer.rotate_key()
                    outbound: list[bytes] = []
                    if ku.update_requested:
                        assert self.write_layer is not None
                        outbound.append(
                            self.write_layer.seal_record(ContentType.HANDSHAKE, KeyUpdate(False).encode())
                        )
                        self.write_layer.rotate_key()
                    return HandshakeEvent(outbound_records=outbound, key_updated=True)
                raise UnexpectedMessageError(f"unexpected handshake message in CONNECTED: {msg_type.name}")

            raise UnexpectedMessageError(f"invalid server state: {self.state}")
        except TLSError as exc:
            self._fail(exc)
            raise AssertionError("unreachable")

    def send_app_data(self, data: bytes, pad_len: int = 0) -> bytes:
        if self.closed or self.state is not HandshakeState.CONNECTED or self.write_layer is None:
            self._fail(UnexpectedMessageError("cannot send application data before CONNECTED"))
        assert self.write_layer is not None
        return self.write_layer.seal_record(ContentType.APPLICATION_DATA, data, pad_len=pad_len)

    def send_key_update(self, update_requested: bool = False) -> bytes:
        if self.closed or self.state is not HandshakeState.CONNECTED or self.write_layer is None:
            self._fail(UnexpectedMessageError("cannot send KeyUpdate before CONNECTED"))
        assert self.write_layer is not None
        rec = self.write_layer.seal_record(ContentType.HANDSHAKE, KeyUpdate(update_requested).encode())
        self.write_layer.rotate_key()
        return rec

    def send_alert(self, level: AlertLevel, description: AlertDescription) -> bytes:
        if self.closed or self.write_layer is None:
            self._fail(UnexpectedMessageError("cannot send alert on closed/uninitialized connection"))
        assert self.write_layer is not None
        rec = self.write_layer.seal_record(ContentType.ALERT, AlertMessage(level, description).encode())
        if level is AlertLevel.FATAL or description is AlertDescription.CLOSE_NOTIFY:
            self.closed = True
            self.state = HandshakeState.CLOSED
        return rec

    def issue_session_ticket(
        self,
        ticket_id: bytes,
        ticket_nonce: bytes,
        lifetime_sec: int = 3600,
        ticket_age_add_ms: int = 0,
    ) -> tuple[bytes, bytes]:
        if (
            self.closed
            or self.state is not HandshakeState.CONNECTED
            or self.resumption_master_secret is None
            or self.write_layer is None
        ):
            self._fail(UnexpectedMessageError("cannot issue session ticket before CONNECTED"))
        assert self.resumption_master_secret is not None and self.write_layer is not None
        psk = self.key_schedule.derive_resumption_psk(self.resumption_master_secret, ticket_nonce)
        issued_at = self._clock()
        self.ticket_store[ticket_id] = (psk, issued_at, ticket_age_add_ms)
        nst = NewSessionTicket(ticket_id, lifetime_sec, ticket_age_add_ms, ticket_nonce, issued_at)
        rec = self.write_layer.seal_record(ContentType.HANDSHAKE, nst.encode())
        return rec, psk
EOF
