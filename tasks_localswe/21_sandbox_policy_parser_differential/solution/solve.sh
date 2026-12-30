#!/usr/bin/env bash
set -euo pipefail

cat > secproxy/url_norm.py <<'PYEOF'
"""URL path normalization and redirect target validation."""
from __future__ import annotations

import posixpath
import unicodedata
from urllib.parse import unquote, urlsplit

from .errors import BadRequestError, ForbiddenError

_SENSITIVE_DELIMS = frozenset("/\\.;@\x00")


def _has_ctrl(s: str) -> bool:
    return any(ord(c) < 0x20 or ord(c) == 0x7F for c in s)


def _decode_strict(raw: str) -> str:
    cur = raw
    for pass_idx in range(3):
        # Detect invalid percent escapes
        i = 0
        while i < len(cur):
            if cur[i] == "%":
                if i + 2 >= len(cur):
                    raise BadRequestError("Truncated percent-encoding", code="INVALID_PATH")
                h = cur[i + 1 : i + 3]
                if not all(c in "0123456789abcdefABCDEF" for c in h):
                    raise BadRequestError("Invalid percent-encoding", code="INVALID_PATH")
                i += 3
            else:
                i += 1
        nxt = unquote(cur)
        if nxt == cur:
            return unicodedata.normalize("NFKC", cur)
        if pass_idx >= 1:
            # A second decoding pass changed the string: reject double-encoded delimiters
            nxt_nfkc = unicodedata.normalize("NFKC", nxt)
            if any(ch in _SENSITIVE_DELIMS for ch in nxt_nfkc) and nxt_nfkc != unicodedata.normalize("NFKC", cur):
                raise ForbiddenError("Double-encoded delimiter detected", code="DOUBLE_ENCODING")
        cur = nxt
    raise ForbiddenError("Excessive percent-encoding layers", code="DOUBLE_ENCODING")


def normalize_path(raw_path: str) -> str:
    """Normalize an HTTP request path to canonical POSIX form."""
    if not raw_path or not isinstance(raw_path, str):
        raise BadRequestError("Empty request path", code="INVALID_PATH")
    if _has_ctrl(raw_path):
        raise BadRequestError("Control character in path", code="INVALID_PATH")
    if not raw_path.startswith("/"):
        raise BadRequestError("Request path must start with '/'", code="INVALID_PATH")

    # Apply NFKC before decoding to catch fullwidth characters and percent sequences
    nfkc_raw = unicodedata.normalize("NFKC", raw_path)
    if "\\" in nfkc_raw or "\x00" in nfkc_raw:
        raise ForbiddenError("Disallowed backslash or null byte", code="INVALID_PATH")

    decoded = _decode_strict(nfkc_raw)
    if _has_ctrl(decoded) or "\\" in decoded or "\x00" in decoded:
        raise ForbiddenError("Disallowed character after normalization", code="INVALID_PATH")

    if not decoded.startswith("/"):
        raise BadRequestError("Normalized path must start with '/'", code="INVALID_PATH")

    for seg in decoded.split("/"):
        if seg == ".." or seg.startswith("..;") or seg.endswith(";.."):
            raise ForbiddenError("Path traversal detected", code="PATH_TRAVERSAL")
        if ";" in seg and seg.split(";", 1)[0] in (".", ".."):
            raise ForbiddenError("Path parameter traversal detected", code="PATH_TRAVERSAL")

    normalized = posixpath.normpath(decoded)
    if not normalized.startswith("/"):
        normalized = "/" + normalized
    if decoded.endswith("/") and not normalized.endswith("/"):
        normalized += "/"
    return normalized


def validate_redirect(target: str, allowed_hosts: set[str]) -> str:
    """Validate a redirect target URL against an explicit host allowlist."""
    if not target or not isinstance(target, str):
        raise BadRequestError("Empty redirect target", code="INVALID_REDIRECT")
    if any(ord(c) <= 0x20 or ord(c) == 0x7F for c in target):
        raise ForbiddenError("Whitespace or control character in redirect", code="OPEN_REDIRECT")

    nfkc = unicodedata.normalize("NFKC", target)
    if nfkc != target:
        # Reject Unicode compatibility tricks that introduce extra delimiters
        if any(nfkc.count(c) != target.count(c) for c in "/\\:@?#"):
            raise ForbiddenError("Unicode delimiter normalization in redirect", code="OPEN_REDIRECT")
    if "\\" in nfkc:
        raise ForbiddenError("Backslash in redirect target", code="OPEN_REDIRECT")

    if nfkc.startswith("/"):
        if len(nfkc) > 1 and nfkc[1] in ("/", "\\"):
            raise ForbiddenError("Protocol-relative redirect blocked", code="OPEN_REDIRECT")
        return target

    parsed = urlsplit(nfkc)
    scheme = parsed.scheme.lower()
    if scheme not in ("http", "https"):
        raise ForbiddenError("Disallowed redirect scheme", code="OPEN_REDIRECT")
    if parsed.username is not None or parsed.password is not None or "@" in parsed.netloc:
        raise ForbiddenError("Userinfo in redirect URL is forbidden", code="OPEN_REDIRECT")

    host = (parsed.hostname or "").lower()
    if not host:
        raise ForbiddenError("Missing redirect host", code="OPEN_REDIRECT")

    allowed = {h.lower() for h in allowed_hosts}
    if host not in allowed:
        raise ForbiddenError(f"Redirect host not allowed: {host}", code="OPEN_REDIRECT")
    return target
PYEOF

cat > secproxy/http_parser.py <<'PYEOF'
"""Strict RFC 9112 HTTP/1.1 raw request parser."""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from .errors import BadRequestError, PayloadTooLargeError

_TOKEN_RE = re.compile(r"^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$")
_DIGITS_RE = re.compile(r"^[0-9]+$")
_HEX_RE = re.compile(r"^[0-9a-fA-F]+$")


@dataclass
class HttpRequest:
    method: str
    target: str
    path: str
    query: str
    version: str
    headers: dict[str, str] = field(default_factory=dict)
    raw_headers: list[tuple[str, str]] = field(default_factory=list)
    body: bytes = b""
    remaining: bytes = b""


def _has_forbidden_ctrl(value: str) -> bool:
    return any((ord(c) < 0x20 and c != "\t") or ord(c) == 0x7F for c in value)


def _decode_chunked(data: bytes, max_body_bytes: int) -> tuple[bytes, bytes]:
    pos = 0
    out = bytearray()
    while True:
        end = data.find(b"\r\n", pos)
        if end == -1:
            raise BadRequestError("Incomplete chunk size line", code="BAD_CHUNK")
        raw_line = data[pos:end].decode("latin-1")
        if _has_forbidden_ctrl(raw_line):
            raise BadRequestError("Control char in chunk line", code="BAD_CHUNK")
        size_token = raw_line.split(";", 1)[0].strip(" \t")
        if not _HEX_RE.match(size_token):
            raise BadRequestError("Invalid chunk size", code="BAD_CHUNK")
        size = int(size_token, 16)
        pos = end + 2
        if size == 0:
            # Expect terminating CRLF (no trailers with smuggling)
            if data[pos : pos + 2] != b"\r\n":
                raise BadRequestError("Missing final CRLF in chunked body", code="BAD_CHUNK")
            return bytes(out), data[pos + 2 :]
        if len(out) + size > max_body_bytes:
            raise PayloadTooLargeError("Chunked body exceeds limit")
        if pos + size + 2 > len(data):
            raise BadRequestError("Truncated chunk data", code="BAD_CHUNK")
        out.extend(data[pos : pos + size])
        if data[pos + size : pos + size + 2] != b"\r\n":
            raise BadRequestError("Chunk data missing CRLF terminator", code="BAD_CHUNK")
        pos += size + 2


def parse_http_request(raw: bytes, max_body_bytes: int = 1024 * 1024) -> HttpRequest:
    """Parse a raw HTTP/1.1 request message strictly per RFC 9112."""
    if not isinstance(raw, (bytes, bytearray)):
        raise BadRequestError("Raw request must be bytes")
    data = bytes(raw)

    idx = data.find(b"\r\n\r\n")
    if idx == -1:
        raise BadRequestError("Missing strict CRLF header terminator", code="MALFORMED_HTTP")

    head_bytes = data[:idx]
    body_bytes = data[idx + 4 :]

    # Reject any bare CR or bare LF inside head_bytes
    lines = head_bytes.split(b"\r\n")
    for lb in lines:
        if b"\n" in lb or b"\r" in lb:
            raise BadRequestError("Bare CR/LF detected in HTTP headers", code="MALFORMED_HTTP")

    if not lines:
        raise BadRequestError("Empty request", code="MALFORMED_HTTP")

    request_line = lines[0].decode("latin-1")
    if _has_forbidden_ctrl(request_line):
        raise BadRequestError("Control char in request line", code="MALFORMED_HTTP")
    parts = request_line.split(" ")
    if len(parts) != 3:
        raise BadRequestError("Malformed request line", code="MALFORMED_HTTP")
    method, target, version = parts
    if not _TOKEN_RE.match(method):
        raise BadRequestError("Invalid HTTP method", code="MALFORMED_HTTP")
    if version not in ("HTTP/1.1", "HTTP/1.0"):
        raise BadRequestError("Unsupported HTTP version", code="BAD_VERSION")
    if not target or any(ord(c) <= 0x20 or ord(c) == 0x7F for c in target):
        raise BadRequestError("Invalid request target", code="MALFORMED_HTTP")

    if "?" in target:
        path, query = target.split("?", 1)
    else:
        path, query = target, ""

    raw_headers: list[tuple[str, str]] = []
    headers: dict[str, str] = {}
    cl_values: list[str] = []
    te_values: list[str] = []
    host_count = 0

    for line_b in lines[1:]:
        line = line_b.decode("latin-1")
        if not line:
            raise BadRequestError("Empty header line", code="MALFORMED_HTTP")
        if line[0] in (" ", "\t"):
            raise BadRequestError("Obsolete header line folding rejected", code="OBS_FOLD")
        if ":" not in line:
            raise BadRequestError("Malformed header line", code="MALFORMED_HTTP")
        name, value = line.split(":", 1)
        if not _TOKEN_RE.match(name):
            raise BadRequestError("Invalid header name (whitespace/chars)", code="BAD_HEADER_NAME")
        if _has_forbidden_ctrl(value):
            raise BadRequestError("Control char in header value", code="BAD_HEADER_VALUE")

        lname = name.lower()
        val = value.strip(" \t")
        raw_headers.append((name, val))
        if lname == "host":
            host_count += 1
            if host_count > 1:
                raise BadRequestError("Duplicate Host header", code="DUPLICATE_HOST")
        elif lname == "content-length":
            cl_values.append(val)
        elif lname == "transfer-encoding":
            te_values.append(val)
        headers[lname] = val

    if version == "HTTP/1.1" and host_count != 1:
        raise BadRequestError("HTTP/1.1 requires exactly one Host header", code="MISSING_HOST")

    if cl_values and te_values:
        raise BadRequestError("Both Content-Length and Transfer-Encoding present", code="SMUGGLING_CL_TE")
    if len(cl_values) > 1:
        raise BadRequestError("Multiple Content-Length headers rejected", code="DUPLICATE_CL")
    if len(te_values) > 1:
        raise BadRequestError("Multiple Transfer-Encoding headers rejected", code="MULTIPLE_TE")

    if te_values:
        te_val = te_values[0].lower()
        if te_val != "chunked":
            raise BadRequestError(f"Unsupported or obfuscated Transfer-Encoding: {te_val}", code="BAD_TE")
        body, remaining = _decode_chunked(body_bytes, max_body_bytes)
    elif cl_values:
        cl_str = cl_values[0]
        if not _DIGITS_RE.match(cl_str):
            raise BadRequestError("Invalid Content-Length", code="BAD_CONTENT_LENGTH")
        cl = int(cl_str)
        if cl > max_body_bytes:
            raise PayloadTooLargeError("Body exceeds max_body_bytes")
        if len(body_bytes) < cl:
            raise BadRequestError("Truncated request body", code="TRUNCATED_BODY")
        body = body_bytes[:cl]
        remaining = body_bytes[cl:]
    else:
        body = b""
        remaining = body_bytes

    return HttpRequest(
        method=method,
        target=target,
        path=path,
        query=query,
        version=version,
        headers=headers,
        raw_headers=raw_headers,
        body=body,
        remaining=remaining,
    )
PYEOF

cat > secproxy/ssrf.py <<'PYEOF'
"""SSRF protection and DNS-pinning validator for outbound upstream requests."""
from __future__ import annotations

import ipaddress
import re
import socket
from dataclasses import dataclass
from typing import Callable
from urllib.parse import urlsplit

from .errors import BadRequestError, ForbiddenError

Resolver = Callable[[str], list[str]]

_BLOCKED_NETS = (
    ipaddress.ip_network("0.0.0.0/8"),
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("100.64.0.0/10"),
    ipaddress.ip_network("127.0.0.0/8"),
    ipaddress.ip_network("169.254.0.0/16"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.0.0.0/24"),
    ipaddress.ip_network("192.0.2.0/24"),
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("198.18.0.0/15"),
    ipaddress.ip_network("198.51.100.0/24"),
    ipaddress.ip_network("203.0.113.0/24"),
    ipaddress.ip_network("224.0.0.0/4"),
    ipaddress.ip_network("240.0.0.0/4"),
    ipaddress.ip_network("::/128"),
    ipaddress.ip_network("::1/128"),
    ipaddress.ip_network("64:ff9b::/96"),
    ipaddress.ip_network("64:ff9b:1::/48"),
    ipaddress.ip_network("100::/64"),
    ipaddress.ip_network("2001::/32"),
    ipaddress.ip_network("2001:db8::/32"),
    ipaddress.ip_network("2002::/16"),
    ipaddress.ip_network("fc00::/7"),
    ipaddress.ip_network("fe80::/10"),
    ipaddress.ip_network("ff00::/8"),
)

_ALT_IPV4_PART_RE = re.compile(r"^(?:0x[0-9a-fA-F]+|0[0-7]*|[1-9][0-9]*)$")


@dataclass(frozen=True)
class ValidatedTarget:
    scheme: str
    hostname: str
    port: int
    pinned_ip: str
    path_and_query: str


def _default_resolver(hostname: str) -> list[str]:
    infos = socket.getaddrinfo(hostname, None, type=socket.SOCK_STREAM)
    ips: list[str] = []
    for info in infos:
        ip = info[4][0]
        if ip not in ips:
            ips.append(ip)
    return ips


def _parse_alternate_ipv4(host: str) -> ipaddress.IPv4Address | None:
    parts = host.split(".")
    if not (1 <= len(parts) <= 4):
        return None
    if not all(_ALT_IPV4_PART_RE.match(p) for p in parts):
        return None
    vals: list[int] = []
    for p in parts:
        try:
            if p.lower().startswith("0x"):
                vals.append(int(p, 16))
            elif len(p) > 1 and p.startswith("0"):
                vals.append(int(p, 8))
            else:
                vals.append(int(p, 10))
        except ValueError:
            return None
    if len(parts) == 1:
        val = vals[0]
        if 0 <= val <= 0xFFFFFFFF:
            return ipaddress.IPv4Address(val)
        return None
    if any(v < 0 or v > 255 for v in vals[:-1]):
        return None
    rem_bits = 8 * (5 - len(parts))
    if vals[-1] < 0 or vals[-1] >= (1 << rem_bits):
        return None
    num = 0
    for v in vals[:-1]:
        num = (num << 8) | v
    num = (num << rem_bits) | vals[-1]
    return ipaddress.IPv4Address(num)


def check_ip_allowed(ip_str: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address:
    """Validate that an IP address string is publicly routable and allowed."""
    if not ip_str or "%" in ip_str:
        raise ForbiddenError(f"Blocked or zoned IP address: {ip_str}", code="SSRF_BLOCKED")
    try:
        addr = ipaddress.ip_address(ip_str)
    except ValueError as exc:
        alt = _parse_alternate_ipv4(ip_str)
        if alt is None:
            raise ForbiddenError(f"Invalid IP address: {ip_str}", code="SSRF_BLOCKED") from exc
        addr = alt

    candidates = [addr]
    if isinstance(addr, ipaddress.IPv6Address):
        if addr.ipv4_mapped is not None:
            candidates.append(addr.ipv4_mapped)
        if addr.sixtofour is not None:
            candidates.append(addr.sixtofour)
        if addr.teredo is not None:
            candidates.extend(addr.teredo)
        # Deprecated IPv4-compatible IPv6 ::a.b.c.d (top 96 bits zero)
        if (int(addr) >> 32) == 0 and int(addr) != 0 and int(addr) != 1:
            candidates.append(ipaddress.IPv4Address(int(addr) & 0xFFFFFFFF))

    for cand in candidates:
        if not cand.is_global or cand.is_private or cand.is_loopback or cand.is_link_local or cand.is_multicast or cand.is_reserved or cand.is_unspecified:
            raise ForbiddenError(f"Blocked non-public IP address: {ip_str}", code="SSRF_BLOCKED")
        for net in _BLOCKED_NETS:
            if cand.version == net.version and cand in net:
                raise ForbiddenError(f"Blocked IP range: {ip_str}", code="SSRF_BLOCKED")
    return addr


def validate_upstream_url(
    url: str,
    resolver: Resolver | None = None,
    allowed_ports: set[int] | None = None,
    recheck_resolver: bool = False,
) -> ValidatedTarget:
    """Validate an outbound upstream URL and pin a verified public IP address."""
    if not url or not isinstance(url, str):
        raise BadRequestError("Upstream URL must be a non-empty string", code="INVALID_URL")
    if any(ord(c) <= 0x20 or ord(c) == 0x7F for c in url) or "\\" in url:
        raise ForbiddenError("Invalid characters in upstream URL", code="SSRF_BLOCKED")

    parsed = urlsplit(url)
    scheme = parsed.scheme.lower()
    if scheme not in ("http", "https"):
        raise ForbiddenError(f"Disallowed scheme: {scheme}", code="SSRF_BLOCKED")
    if parsed.username is not None or parsed.password is not None or "@" in parsed.netloc:
        raise ForbiddenError("Userinfo in upstream URL is forbidden", code="SSRF_BLOCKED")

    raw_host = (parsed.hostname or "").lower()
    if not raw_host:
        raise BadRequestError("Missing hostname", code="INVALID_URL")
    hostname = raw_host.rstrip(".")
    if not hostname or hostname == "localhost" or hostname.endswith(".localhost"):
        raise ForbiddenError("Blocked localhost", code="SSRF_BLOCKED")
    if "%" in hostname:
        raise ForbiddenError("Zone identifier in host is forbidden", code="SSRF_BLOCKED")

    port = parsed.port if parsed.port is not None else (443 if scheme == "https" else 80)
    ports = allowed_ports if allowed_ports is not None else {80, 443}
    if port not in ports:
        raise ForbiddenError(f"Disallowed port: {port}", code="SSRF_BLOCKED")

    # Reject alternate IPv4 encodings directly
    alt_v4 = _parse_alternate_ipv4(hostname)
    if alt_v4 is not None:
        check_ip_allowed(str(alt_v4))
        pinned_ip = str(alt_v4)
    else:
        try:
            literal = ipaddress.ip_address(hostname)
            check_ip_allowed(str(literal))
            pinned_ip = str(literal)
        except ValueError:
            resolve = resolver or _default_resolver
            ips = resolve(hostname)
            if not ips:
                raise ForbiddenError("Hostname did not resolve", code="SSRF_BLOCKED")
            validated_ips = [str(check_ip_allowed(ip)) for ip in ips]
            if recheck_resolver:
                re_ips = resolve(hostname)
                if not re_ips:
                    raise ForbiddenError("DNS recheck failed", code="SSRF_REBIND")
                re_validated = [str(check_ip_allowed(ip)) for ip in re_ips]
                if set(re_validated) != set(validated_ips):
                    raise ForbiddenError("DNS rebinding detected", code="SSRF_REBIND")
            pinned_ip = validated_ips[0]

    path = parsed.path or "/"
    if parsed.query:
        path = f"{path}?{parsed.query}"

    return ValidatedTarget(
        scheme=scheme,
        hostname=hostname,
        port=port,
        pinned_ip=pinned_ip,
        path_and_query=path,
    )
PYEOF

cat > secproxy/jwt_auth.py <<'PYEOF'
"""Hardened pure-stdlib JWT verification (HS256 and RS256)."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import time
from dataclasses import dataclass
from typing import Any

from .errors import UnauthorizedError

_SHA256_DIGEST_INFO = bytes.fromhex("3031300d060960864801650304020105000420")
_SAFE_KID_RE = re.compile(r"^[A-Za-z0-9._-]{1,128}$")
_B64URL_RE = re.compile(r"^[A-Za-z0-9_-]+$")
_ALLOWED_ALGS = frozenset({"HS256", "RS256"})


@dataclass(frozen=True)
class RsaPublicKey:
    n: int
    e: int
    pem: bytes = b""


def _b64url_decode(segment: str, allow_empty: bool = False) -> bytes:
    if not segment:
        if allow_empty:
            return b""
        raise UnauthorizedError("Empty JWT segment", code="INVALID_JWT")
    if not _B64URL_RE.match(segment) or len(segment) % 4 == 1:
        raise UnauthorizedError("Invalid base64url segment", code="INVALID_JWT")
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


def _load_kid_key(keys_dir: str, kid: Any) -> bytes:
    if not isinstance(kid, str) or not _SAFE_KID_RE.match(kid) or ".." in kid or "/" in kid or "\\" in kid:
        raise UnauthorizedError("Invalid key id", code="INVALID_KID")
    root = os.path.realpath(keys_dir)
    candidate = os.path.join(root, kid)
    if os.path.islink(candidate):
        raise UnauthorizedError("Symlink key files are forbidden", code="INVALID_KID")
    real_candidate = os.path.realpath(candidate)
    if os.path.commonpath([root, real_candidate]) != root:
        raise UnauthorizedError("Key id escapes keys_dir", code="INVALID_KID")
    if not os.path.isfile(real_candidate):
        raise UnauthorizedError("Unknown key id", code="INVALID_KID")
    with open(real_candidate, "rb") as fh:
        data = fh.read()
    if not data:
        raise UnauthorizedError("Empty key file rejected", code="BAD_KEY")
    return data


def _is_number(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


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
    """Verify a JWT strictly with pinned algorithm and safe key resolution."""
    if not token or not isinstance(token, str):
        raise UnauthorizedError("Missing token", code="INVALID_JWT")
    parts = token.split(".")
    if len(parts) != 3:
        raise UnauthorizedError("JWT must have exactly 3 segments", code="INVALID_JWT")

    header_b64, payload_b64, sig_b64 = parts
    try:
        header = json.loads(_b64url_decode(header_b64))
        payload = json.loads(_b64url_decode(payload_b64))
    except UnauthorizedError:
        raise
    except Exception as exc:
        raise UnauthorizedError("Invalid JWT JSON", code="INVALID_JWT") from exc

    if not isinstance(header, dict) or not isinstance(payload, dict):
        raise UnauthorizedError("JWT header/payload must be JSON objects", code="INVALID_JWT")

    alg = header.get("alg")
    if not isinstance(alg, str) or alg not in _ALLOWED_ALGS:
        raise UnauthorizedError(f"Unsupported or disallowed algorithm: {alg}", code="UNSUPPORTED_ALG")

    if expected_alg is not None:
        if expected_alg not in _ALLOWED_ALGS or alg != expected_alg:
            raise UnauthorizedError("Algorithm mismatch", code="ALG_MISMATCH")
    elif isinstance(key, RsaPublicKey) and alg != "RS256":
        raise UnauthorizedError("Key/algorithm mismatch", code="ALG_MISMATCH")

    active_key = key
    if keys_dir is not None and "kid" in header:
        active_key = _load_kid_key(keys_dir, header["kid"])

    if active_key is None:
        raise UnauthorizedError("Missing verification key", code="BAD_KEY")

    signing_input = f"{header_b64}.{payload_b64}".encode("ascii")
    signature = _b64url_decode(sig_b64)

    if alg == "HS256":
        if isinstance(active_key, RsaPublicKey):
            raise UnauthorizedError("Cannot use RSA public key for HS256", code="ALG_MISMATCH")
        secret = active_key.encode("utf-8") if isinstance(active_key, str) else bytes(active_key)
        if not secret:
            raise UnauthorizedError("Empty HMAC secret rejected", code="BAD_KEY")
        if b"-----BEGIN" in secret and b"PUBLIC KEY-----" in secret:
            raise UnauthorizedError("PEM public key cannot be used as HMAC secret", code="ALG_MISMATCH")
        expected_sig = _b64url_encode(hmac.new(secret, signing_input, hashlib.sha256).digest())
        if not hmac.compare_digest(expected_sig, sig_b64):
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
            raise UnauthorizedError("Invalid RSA public key type", code="BAD_KEY")
        if not _verify_rs256(signing_input, signature, pub):
            raise UnauthorizedError("Invalid RS256 signature", code="BAD_SIGNATURE")

    current_time = time.time() if now is None else now
    if "exp" in payload:
        if not _is_number(payload["exp"]):
            raise UnauthorizedError("Invalid exp claim", code="BAD_CLAIM")
        if current_time > payload["exp"] + leeway:
            raise UnauthorizedError("Token expired", code="TOKEN_EXPIRED")
    if "nbf" in payload:
        if not _is_number(payload["nbf"]):
            raise UnauthorizedError("Invalid nbf claim", code="BAD_CLAIM")
        if current_time < payload["nbf"] - leeway:
            raise UnauthorizedError("Token not yet valid", code="TOKEN_NOT_YET_VALID")
    if "iat" in payload and not _is_number(payload["iat"]):
        raise UnauthorizedError("Invalid iat claim", code="BAD_CLAIM")
    if issuer is not None and payload.get("iss") != issuer:
        raise UnauthorizedError("Invalid issuer", code="BAD_ISSUER")
    if audience is not None:
        aud = payload.get("aud")
        if isinstance(aud, list):
            if audience not in aud:
                raise UnauthorizedError("Invalid audience", code="BAD_AUDIENCE")
        elif aud != audience:
            raise UnauthorizedError("Invalid audience", code="BAD_AUDIENCE")

    return payload
PYEOF

cat > secproxy/fileserver.py <<'PYEOF'
"""Hardened static file path resolution and safe file reader."""
from __future__ import annotations

import os
import stat
from pathlib import Path

from .errors import BadRequestError, ForbiddenError


def resolve_static_path(root_dir: str | Path, url_path: str, deny_hidden: bool = True) -> Path:
    """Resolve a URL path under root_dir using canonical realpath containment."""
    if not url_path or not isinstance(url_path, str) or "\x00" in url_path or "\\" in url_path:
        raise BadRequestError("Invalid static file path", code="INVALID_PATH")

    root_real = os.path.realpath(str(root_dir))
    rel = url_path.lstrip("/")
    if not rel:
        raise ForbiddenError("Directory access is forbidden", code="DIR_LISTING")

    parts = [p for p in rel.split("/") if p and p != "."]
    if any(p == ".." for p in parts):
        raise ForbiddenError("Path traversal blocked", code="PATH_ESCAPE")
    if deny_hidden and any(p.startswith(".") for p in parts):
        raise ForbiddenError("Hidden files are forbidden", code="HIDDEN_FILE")

    joined = os.path.join(root_real, *parts)
    if os.path.islink(joined):
        target_real = os.path.realpath(joined)
        if os.path.commonpath([root_real, target_real]) != root_real:
            raise ForbiddenError("Symlink escapes static root", code="SYMLINK_ESCAPE")
    else:
        target_real = os.path.realpath(joined)

    if os.path.commonpath([root_real, target_real]) != root_real or target_real == root_real:
        raise ForbiddenError("Path escapes static root", code="PATH_ESCAPE")

    if deny_hidden:
        rel_real = os.path.relpath(target_real, root_real)
        if any(p.startswith(".") for p in Path(rel_real).parts):
            raise ForbiddenError("Hidden files are forbidden", code="HIDDEN_FILE")

    return Path(target_real)


def read_static_file(root_dir: str | Path, url_path: str, deny_hidden: bool = True) -> bytes:
    """Safely read a regular file strictly contained inside root_dir."""
    target = resolve_static_path(root_dir, url_path, deny_hidden=deny_hidden)
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(str(target), flags)
    except FileNotFoundError:
        raise
    except OSError as exc:
        raise ForbiddenError("Cannot open static file safely", code="FILE_OPEN_DENIED") from exc
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise ForbiddenError("Only regular files may be served", code="NOT_REGULAR_FILE")
        with os.fdopen(fd, "rb", closefd=False) as fh:
            return fh.read()
    finally:
        os.close(fd)
PYEOF

cat > secproxy/waf.py <<'PYEOF'
"""Linear-time WAF inspection engine without catastrophic regex backtracking."""
from __future__ import annotations

import re

from .errors import WafBlockedError

# Strictly linear-time regexes (no nested quantifiers)
_SQLI_RE = re.compile(
    r"(?i)(?:\bunion\b\s+\bselect\b|\bor\b\s+1\s*=\s*1|\bdrop\b\s+\btable\b|--\s*$|'\s*or\s*')"
)
_XSS_RE = re.compile(r"(?i)(?:<\s*script\b|javascript\s*:|onerror\s*=|onload\s*=)")
_CMDI_RE = re.compile(r"(?i)(?:;\s*(?:cat|ls|id|whoami|uname|curl|wget|sh|bash)\b|\$\([^)]*\)|`[^`]*`)")


class WafEngine:
    """Inspects HTTP method, path, headers, and body in linear time."""

    def inspect_request(
        self,
        method: str,
        path: str,
        headers: dict[str, str],
        body: bytes = b"",
    ) -> None:
        for name, value in headers.items():
            self._check_text(value, f"header:{name.lower()}")
        self._check_text(path, "path")
        if body:
            self._check_text(body.decode("latin-1"), "body")

    def _check_text(self, text: str, location: str) -> None:
        if _SQLI_RE.search(text):
            raise WafBlockedError(f"SQL injection detected in {location}", rule="WAF_SQLI")
        if _XSS_RE.search(text):
            raise WafBlockedError(f"XSS payload detected in {location}", rule="WAF_XSS")
        if _CMDI_RE.search(text):
            raise WafBlockedError(f"Command injection detected in {location}", rule="WAF_CMDI")
PYEOF
