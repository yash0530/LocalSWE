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
    if length < 0:
        raise ValueError("length must be non-negative")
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
    hkdf_label = struct.pack("!HB", length, len(label_bytes)) + label_bytes + struct.pack("!B", len(context)) + context
    return hkdf_expand(secret, hkdf_label, length, hash_name)


def derive_secret(
    secret: bytes,
    label: bytes | str,
    transcript_messages: bytes | None = None,
    *,
    transcript_hash: bytes | None = None,
    hash_name: str = "sha256",
) -> bytes:
    h = get_hash_func(hash_name)
    if transcript_hash is not None:
        digest = transcript_hash
    else:
        digest = h(transcript_messages or b"").digest()
    return hkdf_expand_label(secret, label, digest, h().digest_size, hash_name)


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
    return expected == verify_data


def next_traffic_secret(current_secret: bytes, hash_name: str = "sha256") -> bytes:
    raise NotImplementedError("next_traffic_secret is not yet implemented")
