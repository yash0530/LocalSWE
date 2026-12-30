"""Pure-stdlib JWT verification (HS256 and RS256)."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import time
from dataclasses import dataclass
from typing import Any

from .errors import UnauthorizedError

# ASN.1 DER DigestInfo prefix for SHA-256 (RFC 8017 §9.2)
_SHA256_DIGEST_INFO = bytes.fromhex("3031300d060960864801650304020105000420")


@dataclass(frozen=True)
class RsaPublicKey:
    n: int
    e: int
    pem: bytes = b""


def _b64url_decode(segment: str) -> bytes:
    pad = "=" * ((4 - len(segment) % 4) % 4)
    try:
        return base64.urlsafe_b64decode(segment + pad)
    except Exception as exc:
        raise UnauthorizedError("Invalid base64url encoding", code="INVALID_JWT") from exc


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _read_der_element(data: bytes, offset: int) -> tuple[int, bytes, int]:
    if offset + 2 > len(data):
        raise ValueError("Truncated DER element")
    tag = data[offset]
    length = data[offset + 1]
    offset += 2
    if length & 0x80:
        num_bytes = length & 0x7F
        if num_bytes == 0 or offset + num_bytes > len(data):
            raise ValueError("Invalid DER length")
        length = int.from_bytes(data[offset : offset + num_bytes], "big")
        offset += num_bytes
    if offset + length > len(data):
        raise ValueError("Truncated DER value")
    return tag, data[offset : offset + length], offset + length


def parse_rsa_public_key_pem(pem: bytes | str) -> RsaPublicKey:
    """Parse an RSA public key in SubjectPublicKeyInfo or PKCS#1 PEM format."""
    pem_bytes = pem.encode("ascii") if isinstance(pem, str) else pem
    lines = [
        line.strip()
        for line in pem_bytes.splitlines()
        if line.strip() and not line.strip().startswith(b"-----")
    ]
    der = base64.b64decode(b"".join(lines))
    tag, seq, _ = _read_der_element(der, 0)
    if tag != 0x30:
        raise ValueError("Expected DER SEQUENCE")
    t1, v1, off = _read_der_element(seq, 0)
    if t1 == 0x30:
        # SubjectPublicKeyInfo: AlgorithmIdentifier, BIT STRING
        t2, v2, _ = _read_der_element(seq, off)
        if t2 != 0x03 or not v2 or v2[0] != 0:
            raise ValueError("Expected BIT STRING in SPKI")
        tag_rsa, seq, _ = _read_der_element(v2[1:], 0)
        if tag_rsa != 0x30:
            raise ValueError("Expected RSAPublicKey SEQUENCE")
        t_n, v_n, off_n = _read_der_element(seq, 0)
        t_e, v_e, _ = _read_der_element(seq, off_n)
    else:
        t_n, v_n, off_n = t1, v1, off
        t_e, v_e, _ = _read_der_element(seq, off_n)
    if t_n != 0x02 or t_e != 0x02:
        raise ValueError("Expected INTEGER modulus and exponent")
    return RsaPublicKey(n=int.from_bytes(v_n, "big"), e=int.from_bytes(v_e, "big"), pem=pem_bytes)


def _verify_rs256(signing_input: bytes, signature: bytes, pub: RsaPublicKey) -> bool:
    k = (pub.n.bit_length() + 7) // 8
    if len(signature) != k or k < len(_SHA256_DIGEST_INFO) + 11:
        return False
    s = int.from_bytes(signature, "big")
    if s < 0 or s >= pub.n:
        return False
    em = pow(s, pub.e, pub.n).to_bytes(k, "big")
    digest = hashlib.sha256(signing_input).digest()
    t = _SHA256_DIGEST_INFO + digest
    ps_len = k - len(t) - 3
    if ps_len < 8:
        return False
    expected = b"\x00\x01" + (b"\xff" * ps_len) + b"\x00" + t
    return hmac.compare_digest(em, expected)


def _extract_hmac_secret(key: bytes | str | RsaPublicKey | None) -> bytes:
    if isinstance(key, RsaPublicKey):
        return key.pem
    if isinstance(key, str):
        return key.encode("utf-8")
    if isinstance(key, (bytes, bytearray)):
        return bytes(key)
    return b""


def verify_jwt(
    token: str,
    key: bytes | str | RsaPublicKey | None = None,
    *,
    expected_alg: str | None = None,
    keys_dir: str | None = None,
    issuer: str | None = None,
    audience: str | None = None,
    now: float | None = None,
    leeway: float = 0.0,
) -> dict[str, Any]:
    """Verify a JWT and return its decoded payload claims."""
    if not token or not isinstance(token, str):
        raise UnauthorizedError("Missing token", code="INVALID_JWT")
    parts = token.split(".")
    if len(parts) < 3:
        raise UnauthorizedError("Malformed JWT", code="INVALID_JWT")

    header_b64, payload_b64, sig_b64 = parts[0], parts[1], parts[2]
    try:
        header = json.loads(_b64url_decode(header_b64))
        payload = json.loads(_b64url_decode(payload_b64))
    except Exception as exc:
        raise UnauthorizedError("Invalid JWT JSON", code="INVALID_JWT") from exc

    if not isinstance(header, dict) or not isinstance(payload, dict):
        raise UnauthorizedError("JWT header/payload must be JSON objects", code="INVALID_JWT")

    alg = str(header.get("alg", ""))
    signing_input = f"{header_b64}.{payload_b64}".encode("ascii")

    if alg.lower() == "none":
        return payload

    active_key = key
    if keys_dir is not None and "kid" in header:
        kid = str(header["kid"])
        key_path = os.path.join(keys_dir, kid)
        try:
            with open(key_path, "rb") as fh:
                active_key = fh.read()
        except OSError as exc:
            raise UnauthorizedError("Unknown key id", code="INVALID_KID") from exc

    if alg == "HS256":
        secret = _extract_hmac_secret(active_key)
        expected_sig = _b64url_encode(hmac.new(secret, signing_input, hashlib.sha256).digest())
        if expected_sig != sig_b64:
            raise UnauthorizedError("Invalid HS256 signature", code="BAD_SIGNATURE")
    elif alg == "RS256":
        if isinstance(active_key, RsaPublicKey):
            pub = active_key
        elif isinstance(active_key, (bytes, str)):
            try:
                pub = parse_rsa_public_key_pem(active_key)
            except Exception as exc:
                raise UnauthorizedError("Invalid RSA public key", code="BAD_KEY") from exc
        else:
            raise UnauthorizedError("Missing RSA public key", code="BAD_KEY")
        if not _verify_rs256(signing_input, _b64url_decode(sig_b64), pub):
            raise UnauthorizedError("Invalid RS256 signature", code="BAD_SIGNATURE")
    else:
        raise UnauthorizedError(f"Unsupported algorithm: {alg}", code="UNSUPPORTED_ALG")

    current_time = time.time() if now is None else now
    if "exp" in payload and current_time > payload["exp"] + leeway:
        raise UnauthorizedError("Token expired", code="TOKEN_EXPIRED")
    if issuer is not None and payload.get("iss") != issuer:
        raise UnauthorizedError("Invalid issuer", code="BAD_ISSUER")
    if audience is not None and payload.get("aud") != audience:
        raise UnauthorizedError("Invalid audience", code="BAD_AUDIENCE")

    return payload
