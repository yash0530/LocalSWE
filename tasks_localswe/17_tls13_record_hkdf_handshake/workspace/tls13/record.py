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
    if seq < 0 or seq > MAX_SEQUENCE_NUMBER:
        raise RecordOverflowError("sequence number out of range")
    seq_bytes = struct.pack("!Q", seq).ljust(len(iv), b"\x00")
    return bytes(a ^ b for a, b in zip(iv, seq_bytes))


def encode_inner_plaintext(content_type: ContentType, payload: bytes, pad_len: int = 0) -> bytes:
    if pad_len < 0:
        raise ValueError("pad_len must be non-negative")
    return payload + bytes([int(content_type)]) + (b"\x00" * pad_len)


def decode_inner_plaintext(inner: bytes) -> tuple[ContentType, bytes]:
    stripped = inner.rstrip(b"\x00")
    if not stripped:
        return ContentType.INVALID, b""
    ct = ContentType(stripped[-1])
    return ct, stripped[:-1]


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

    def seal_record(self, content_type: ContentType, payload: bytes, pad_len: int = 0) -> bytes:
        inner = encode_inner_plaintext(content_type, payload, pad_len)
        ct_len = len(inner) + self.aead.tag_len
        header = bytes([ContentType.APPLICATION_DATA]) + TLS_LEGACY_RECORD_VERSION + struct.pack("!H", ct_len)
        nonce = compute_nonce(self.iv, self.seq)
        ct = self.aead.seal(self.key, nonce, b"", inner)
        self.seq += 1
        return header + ct

    def open_record(self, record_bytes: bytes) -> tuple[ContentType, bytes]:
        if len(record_bytes) < RECORD_HEADER_SIZE:
            raise DecodeError("record shorter than header")
        outer_type, legacy_ver, rec_len = record_bytes[0], record_bytes[1:3], struct.unpack("!H", record_bytes[3:5])[0]
        if outer_type != ContentType.APPLICATION_DATA:
            raise UnexpectedMessageError(f"unexpected outer content type: {outer_type}")
        if legacy_ver != TLS_LEGACY_RECORD_VERSION:
            raise ProtocolVersionError(f"unexpected legacy record version: {legacy_ver.hex()}")
        if rec_len > MAX_CIPHERTEXT_LENGTH:
            raise RecordOverflowError("record exceeds maximum ciphertext length")
        ct = record_bytes[RECORD_HEADER_SIZE : RECORD_HEADER_SIZE + rec_len]
        nonce = compute_nonce(self.iv, self.seq)
        inner = self.aead.open(self.key, nonce, b"", ct)
        self.seq += 1
        return decode_inner_plaintext(inner)

    @staticmethod
    def seal_plaintext_record(
        content_type: ContentType,
        payload: bytes,
        legacy_version: bytes = TLS_LEGACY_RECORD_VERSION,
    ) -> bytes:
        if len(payload) > MAX_PLAINTEXT_LENGTH:
            raise RecordOverflowError("plaintext record exceeds maximum length")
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
        ver = record_bytes[1:3]
        rec_len = struct.unpack("!H", record_bytes[3:5])[0]
        if ver not in allowed_legacy_versions:
            raise ProtocolVersionError(f"unsupported legacy record version: {ver.hex()}")
        if rec_len > MAX_PLAINTEXT_LENGTH:
            raise RecordOverflowError("plaintext record exceeds maximum length")
        if len(record_bytes) != RECORD_HEADER_SIZE + rec_len:
            raise DecodeError("record length mismatch")
        return ContentType(ct_byte), record_bytes[RECORD_HEADER_SIZE:]
