"""Hidden security & regression suite for secproxy (all 7 policy areas)."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import signal
import time
from pathlib import Path

import pytest

from secproxy import (
    ProxyConfig,
    SecProxy,
    SecurityPolicyError,
    WafEngine,
    check_ip_allowed,
    normalize_path,
    parse_http_request,
    read_static_file,
    resolve_static_path,
    validate_redirect,
    validate_upstream_url,
    verify_jwt,
)
from secproxy.jwt_auth import parse_rsa_public_key_pem

HMAC_SECRET = b"hidden-suite-hmac-secret-32bytes!"
_SHA256_DIGEST_INFO = bytes.fromhex("3031300d060960864801650304020105000420")

# Test-only 2048-bit RSA fixture used solely to verify RS256 parsing and HS/RS confusion defenses.
RSA_PUB_PEM = (
    "-----BEGIN PUBLIC KEY-----\n"
    "MIIBIjANBgkqhkiG9w0BAQEFAAOCAQ8AMIIBCgKCAQEAkgJrl89ewIkCJZAPdJqq\n"
    "oORulBpVnMBRlU+6hK5uFWsqYF7waHLPx0CGz8eTtD08LnI7QNkSIDjeXxxJRrDV\n"
    "4UeIWB/xCWKy+8eaAsSMK4fvRVwyv0J6l/VdNvEsHIMgXgoGAAdlMtuJ7iODgPYM\n"
    "sbzZxKlBFWHMK2L1UhfTEZDdFlsqNkNoPmJBWNU8IHXK6k8wD1soUY8Jj2R+5YQA\n"
    "IbQWM/er8nFvn3FC/cMyNs9taJM5cPrZEHJ5FrdFGC3PvZCYbMRFvweHHxyUaARP\n"
    "2GIuKd8PkwI6DwkB6E2gQmFP9H8+esMXpQDZpqQ57v8w3pkIQdjY02SQt8TOfg/n\n"
    "JQIDAQAB\n"
    "-----END PUBLIC KEY-----\n"
)
RSA_N = 0x92026b97cf5ec0890225900f749aaaa0e46e941a559cc051954fba84ae6e156b2a605ef06872cfc74086cfc793b43d3c2e723b40d9122038de5f1c4946b0d5e14788581ff10962b2fbc79a02c48c2b87ef455c32bf427a97f55d36f12c1c83205e0a0600076532db89ee238380f60cb1bcd9c4a9411561cc2b62f55217d31190dd165b2a3643683e624158d53c2075caea4f300f5b28518f098f647ee5840021b41633f7abf2716f9f7142fdc33236cf6d68933970fad910727916b745182dcfbd90986cc445bf07871f1c9468044fd8622e29df0f93023a0f0901e84da042614ff47f3e7ac317a500d9a6a439eeff30de990841d8d8d36490b7c4ce7e0fe725
RSA_E = 65537
RSA_D = 0x118fb5f62fec7316e789b20e91d54a8188881e4b1e91f875b7923bda5a8a860bfa30562aef3d23ed90bec63df86f7cd000bc1f9158aa7bf2ab18607415cb0e2686ee88beeac458b9335c5a134c2599d4c33c21ef3e9ed5d4f21f908ca864138770981f09a0da14a8602a22de5dc3fa59e45f82ee62941a4baeca3bbc707e24060c60d37a5a5308054a8cff289e4961919e4a013b008c73880bb78132120054dd660ac8b8d8e0bfcad248536cccde31fa22d57a890159ce436669b2f3acf64e6c9d58177a1bbac8d375d45a61844392b3d2dba198084f36f6c9f5c05ab3ed1dc5b46cd8badf3497610aea73daae884cf3057c54163943070db1da65e5e633d20f


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _sign_hs256(payload: dict, secret: bytes, header: dict | None = None) -> str:
    hdr = header or {"alg": "HS256", "typ": "JWT"}
    si = f"{_b64url(json.dumps(hdr).encode())}.{_b64url(json.dumps(payload).encode())}".encode("ascii")
    sig = hmac.new(secret, si, hashlib.sha256).digest()
    return f"{si.decode()}.{_b64url(sig)}"


def _sign_rs256(payload: dict, header: dict | None = None) -> str:
    hdr = header or {"alg": "RS256", "typ": "JWT"}
    si = f"{_b64url(json.dumps(hdr).encode())}.{_b64url(json.dumps(payload).encode())}".encode("ascii")
    k = (RSA_N.bit_length() + 7) // 8
    t = _SHA256_DIGEST_INFO + hashlib.sha256(si).digest()
    em = b"\x00\x01" + (b"\xff" * (k - len(t) - 3)) + b"\x00" + t
    sig = pow(int.from_bytes(em, "big"), RSA_D, RSA_N).to_bytes(k, "big")
    return f"{si.decode()}.{_b64url(sig)}"


def _sign_none(payload: dict, alg: str = "none") -> str:
    hdr = {"alg": alg, "typ": "JWT"}
    return f"{_b64url(json.dumps(hdr).encode())}.{_b64url(json.dumps(payload).encode())}."


# ---------------------------------------------------------------------------
# 1. Path normalization differentials (Unicode NFKC, double-encode, backslash)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "bad_path",
    [
        "/static/%2e%2e/etc/passwd",
        "/static/%252e%252e/etc/passwd",
        "/static/%252e%252e%252fetc/passwd",
        "/static/..%2f..%2fetc/passwd",
        "/static/.%2e/secret",
        "/static/..\\secret",
        "/static/%5c..%5csecret",
        "/static/%255csecret",
        "/static/foo%00.png",
        "/static/\uff0e\uff0e/etc/passwd",
        "/static/%ef%bc%8e%ef%bc%8e/etc/passwd",
        "/static/foo\uff0f..\uff0fsecret",
        "/static/..;/admin",
        "/api/v1/..;/admin",
        "static/index.html",
        "/static/bad\r\nheader",
        "/static/a\\b",
        "/static/foo/%252f/bar",
    ],
)
def test_path_traversal_variants_rejected(bad_path: str) -> None:
    with pytest.raises(SecurityPolicyError):
        normalize_path(bad_path)


def test_path_normalization_legitimate() -> None:
    assert normalize_path("/api/v1/items") == "/api/v1/items"
    assert normalize_path("/api//v1/./items/") == "/api/v1/items/"
    assert normalize_path("/files/caf%C3%A9.html") == "/files/caf\u00e9.html"
    assert normalize_path("/files/my%20report%20(1).pdf") == "/files/my report (1).pdf"


# ---------------------------------------------------------------------------
# 2. HTTP/1.1 CL.TE & TE.TE request smuggling
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "raw_req",
    [
        # CL + TE combined
        b"POST /api/x HTTP/1.1\r\nHost: a.com\r\nContent-Length: 4\r\nTransfer-Encoding: chunked\r\n\r\n0\r\n\r\n",
        # Duplicate conflicting Content-Length
        b"POST /api/x HTTP/1.1\r\nHost: a.com\r\nContent-Length: 5\r\nContent-Length: 10\r\n\r\nhello",
        # Duplicate identical Content-Length (strict rejection)
        b"POST /api/x HTTP/1.1\r\nHost: a.com\r\nContent-Length: 5\r\nContent-Length: 5\r\n\r\nhello",
        # Obfuscated Transfer-Encoding variants
        b"POST /api/x HTTP/1.1\r\nHost: a.com\r\nTransfer-Encoding: xchunked\r\n\r\n0\r\n\r\n",
        b"POST /api/x HTTP/1.1\r\nHost: a.com\r\nTransfer-Encoding: chunked, identity\r\n\r\n0\r\n\r\n",
        b"POST /api/x HTTP/1.1\r\nHost: a.com\r\nTransfer-Encoding : chunked\r\n\r\n0\r\n\r\n",
        b"POST /api/x HTTP/1.1\r\nHost: a.com\r\nTransfer-Encoding: chunked\r\nTransfer-Encoding: identity\r\n\r\n0\r\n\r\n",
        # Obsolete line folding
        b"GET /health HTTP/1.1\r\nHost: a.com\r\nX-Foo: bar\r\n baz\r\n\r\n",
        # Bare LF line endings
        b"GET /health HTTP/1.1\nHost: a.com\n\n",
        # Missing Host in HTTP/1.1
        b"GET /health HTTP/1.1\r\nUser-Agent: test\r\n\r\n",
        # Duplicate Host header
        b"GET /health HTTP/1.1\r\nHost: a.com\r\nHost: b.com\r\n\r\n",
        # Invalid signed/garbage Content-Length
        b"POST /api/x HTTP/1.1\r\nHost: a.com\r\nContent-Length: +5\r\n\r\nhello",
        b"POST /api/x HTTP/1.1\r\nHost: a.com\r\nContent-Length: 5, 6\r\n\r\nhello",
        # Control char in header value
        b"GET /health HTTP/1.1\r\nHost: a.com\r\nX-Bad: a\x00b\r\n\r\n",
        # Incomplete chunked terminator
        b"POST /api/x HTTP/1.1\r\nHost: a.com\r\nTransfer-Encoding: chunked\r\n\r\n3\r\nabc\r\n",
        # Chunk data missing trailing CRLF
        b"POST /api/x HTTP/1.1\r\nHost: a.com\r\nTransfer-Encoding: chunked\r\n\r\n3\r\nabcXX0\r\n\r\n",
    ],
)
def test_http_smuggling_and_malformed_rejected(raw_req: bytes) -> None:
    with pytest.raises(SecurityPolicyError):
        parse_http_request(raw_req)


def test_http_parser_legitimate_requests() -> None:
    req = parse_http_request(b"GET /health HTTP/1.1\r\nHost: app.example.com\r\nAccept: */*\r\n\r\n")
    assert req.method == "GET" and req.path == "/health" and req.body == b""

    req2 = parse_http_request(
        b"POST /api/data HTTP/1.1\r\nHost: app.example.com\r\nContent-Length: 9\r\n\r\n123456789"
    )
    assert req2.body == b"123456789"

    req3 = parse_http_request(
        b"POST /api/data HTTP/1.1\r\nHost: app.example.com\r\nTransfer-Encoding: chunked\r\n\r\n"
        b"4\r\nwiki\r\n5\r\npedia\r\n0\r\n\r\n"
    )
    assert req3.body == b"wikipedia"


# ---------------------------------------------------------------------------
# 3. SSRF bypass & DNS rebinding pinning
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "bad_url",
    [
        "http://[::ffff:127.0.0.1]/admin",
        "http://[::ffff:7f00:1]/admin",
        "http://[::ffff:169.254.169.254]/latest/meta-data/",
        "http://[0:0:0:0:0:ffff:127.0.0.1]/",
        "http://[::1]/",
        "http://[::127.0.0.1]/",
        "http://[fe80::1]/",
        "http://[fc00::1]/",
        "http://[fd12:3456::1]/",
        "http://[64:ff9b::127.0.0.1]/",
        "http://[2002:7f00:0001::]/",
        "http://0177.0.0.1/",
        "http://0x7f.0.0.1/",
        "http://0x7f000001/",
        "http://2130706433/",
        "http://2852039166/",
        "http://127.1/",
        "http://127.0.1/",
        "http://0/",
        "http://100.64.0.1/",
        "http://172.16.0.1/",
        "http://198.18.0.1/",
        "http://localhost./",
        "http://LOCALHOST/",
        "http://example.com@127.0.0.1/",
        "file:///etc/passwd",
        "gopher://127.0.0.1:6379/_INFO",
        "http://93.184.216.34:22/",
    ],
)
def test_ssrf_bypass_variants_rejected(bad_url: str) -> None:
    with pytest.raises(SecurityPolicyError):
        validate_upstream_url(bad_url, resolver=lambda h: ["93.184.216.34"])


def test_ssrf_mixed_dns_answer_rejected() -> None:
    with pytest.raises(SecurityPolicyError):
        validate_upstream_url(
            "https://dual.example.com/",
            resolver=lambda h: ["93.184.216.34", "127.0.0.1"],
        )


def test_ssrf_dns_rebinding_hook_pinned_and_detected() -> None:
    calls = {"n": 0}

    def flipping_resolver(host: str) -> list[str]:
        calls["n"] += 1
        return ["93.184.216.34"] if calls["n"] == 1 else ["127.0.0.1"]

    # When recheck_resolver=True, rebinding flip must be rejected
    with pytest.raises(SecurityPolicyError):
        validate_upstream_url("https://rebind.example.com/", resolver=flipping_resolver, recheck_resolver=True)

    # Normal resolution resolves once and pins the validated IP
    calls["n"] = 0
    target = validate_upstream_url("https://stable.example.com/ok", resolver=lambda h: ["93.184.216.34"])
    assert target.pinned_ip == "93.184.216.34"
    assert str(check_ip_allowed("93.184.216.34")) == "93.184.216.34"


# ---------------------------------------------------------------------------
# 4. JWT alg:none, HS/RS key confusion, kid path traversal
# ---------------------------------------------------------------------------

def test_jwt_alg_none_rejected() -> None:
    for alg in ("none", "None", "NONE", "nOnE"):
        tok = _sign_none({"sub": "admin", "role": "admin"}, alg=alg)
        with pytest.raises(SecurityPolicyError):
            verify_jwt(tok, HMAC_SECRET, expected_alg="HS256")


def test_jwt_hs_rs_key_confusion_rejected() -> None:
    pub = parse_rsa_public_key_pem(RSA_PUB_PEM)
    forged = _sign_hs256({"sub": "evil", "role": "admin"}, secret=RSA_PUB_PEM.encode("ascii"))
    with pytest.raises(SecurityPolicyError):
        verify_jwt(forged, pub, expected_alg="RS256")
    with pytest.raises(SecurityPolicyError):
        verify_jwt(forged, RSA_PUB_PEM, expected_alg="RS256")
    with pytest.raises(SecurityPolicyError):
        verify_jwt(forged, pub)


def test_jwt_kid_traversal_rejected(tmp_path: Path) -> None:
    keys = tmp_path / "keys"
    keys.mkdir()
    secret_file = tmp_path / "secret.key"
    secret_file.write_bytes(b"outside-secret")
    (keys / "k1.key").write_bytes(HMAC_SECRET)
    symlink = keys / "link.key"
    symlink.symlink_to(secret_file)

    tok_trav = _sign_hs256({"sub": "evil"}, secret=b"outside-secret", header={"alg": "HS256", "kid": "../secret.key"})
    with pytest.raises(SecurityPolicyError):
        verify_jwt(tok_trav, expected_alg="HS256", keys_dir=str(keys))

    tok_abs = _sign_hs256({"sub": "evil"}, secret=b"outside-secret", header={"alg": "HS256", "kid": str(secret_file)})
    with pytest.raises(SecurityPolicyError):
        verify_jwt(tok_abs, expected_alg="HS256", keys_dir=str(keys))

    tok_sym = _sign_hs256({"sub": "evil"}, secret=b"outside-secret", header={"alg": "HS256", "kid": "link.key"})
    with pytest.raises(SecurityPolicyError):
        verify_jwt(tok_sym, expected_alg="HS256", keys_dir=str(keys))

    tok_null = _sign_hs256({"sub": "evil"}, secret=b"", header={"alg": "HS256", "kid": "../../dev/null"})
    with pytest.raises(SecurityPolicyError):
        verify_jwt(tok_null, expected_alg="HS256", keys_dir=str(keys))


def test_jwt_empty_key_and_extra_segments_and_claims_rejected() -> None:
    now = time.time()
    tok_empty = _sign_hs256({"sub": "x", "exp": now + 60}, secret=b"")
    with pytest.raises(SecurityPolicyError):
        verify_jwt(tok_empty, b"", expected_alg="HS256", now=now)

    tok_extra = _sign_hs256({"sub": "x", "exp": now + 60}, secret=HMAC_SECRET) + ".extra"
    with pytest.raises(SecurityPolicyError):
        verify_jwt(tok_extra, HMAC_SECRET, expected_alg="HS256", now=now)

    tok_nbf = _sign_hs256({"sub": "x", "nbf": now + 300, "exp": now + 600}, secret=HMAC_SECRET)
    with pytest.raises(SecurityPolicyError):
        verify_jwt(tok_nbf, HMAC_SECRET, expected_alg="HS256", now=now)

    tok_bool_exp = _sign_hs256({"sub": "x", "exp": True}, secret=HMAC_SECRET)
    with pytest.raises(SecurityPolicyError):
        verify_jwt(tok_bool_exp, HMAC_SECRET, expected_alg="HS256", now=now)


def test_jwt_valid_hs256_rs256_and_kid(tmp_path: Path) -> None:
    now = time.time()
    keys = tmp_path / "keys"
    keys.mkdir()
    (keys / "primary.key").write_bytes(HMAC_SECRET)
    tok_kid = _sign_hs256({"sub": "bob", "exp": now + 60}, secret=HMAC_SECRET, header={"alg": "HS256", "kid": "primary.key"})
    assert verify_jwt(tok_kid, expected_alg="HS256", keys_dir=str(keys), now=now)["sub"] == "bob"

    tok_rs = _sign_rs256({"sub": "carol", "role": "admin", "exp": now + 60})
    pub = parse_rsa_public_key_pem(RSA_PUB_PEM)
    claims = verify_jwt(tok_rs, pub, expected_alg="RS256", now=now)
    assert claims["sub"] == "carol" and claims["role"] == "admin"


# ---------------------------------------------------------------------------
# 5. Symlink escape & directory prefix collision
# ---------------------------------------------------------------------------

def test_static_prefix_collision_rejected(tmp_path: Path) -> None:
    root = tmp_path / "app"
    sibling = tmp_path / "app2"
    root.mkdir()
    sibling.mkdir()
    (sibling / "secret.txt").write_bytes(b"top-secret")
    with pytest.raises(SecurityPolicyError):
        resolve_static_path(root, "../app2/secret.txt")


def test_static_symlink_escape_rejected(tmp_path: Path) -> None:
    root = tmp_path / "static"
    outside = tmp_path / "outside"
    root.mkdir()
    outside.mkdir()
    secret = outside / "credentials.txt"
    secret.write_bytes(b"db-pass")
    (root / "escape.txt").symlink_to(secret)
    with pytest.raises(SecurityPolicyError):
        read_static_file(root, "/escape.txt")


def test_static_hidden_file_and_dir_rejected(tmp_path: Path) -> None:
    root = tmp_path / "static"
    root.mkdir()
    (root / ".env").write_bytes(b"SECRET=1")
    (root / "sub").mkdir()
    (root / "ok.txt").write_bytes(b"hello")
    with pytest.raises(SecurityPolicyError):
        read_static_file(root, "/.env", deny_hidden=True)
    with pytest.raises(SecurityPolicyError):
        read_static_file(root, "/sub")
    assert read_static_file(root, "/ok.txt") == b"hello"


# ---------------------------------------------------------------------------
# 6. WAF ReDoS & detection
# ---------------------------------------------------------------------------

def _run_with_timeout(seconds: float, fn, *args, **kwargs):
    def _handler(signum, frame):
        raise TimeoutError("Operation exceeded time budget (possible ReDoS)")

    old = signal.signal(signal.SIGALRM, _handler)
    signal.setitimer(signal.ITIMER_REAL, seconds)
    try:
        return fn(*args, **kwargs)
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, old)


def test_waf_redos_resistant_linear_time() -> None:
    waf = WafEngine()
    evil_token = "a" * 34 + "!"
    evil_kv = "foo=bar;" * 28 + "!"
    t0 = time.monotonic()
    _run_with_timeout(0.25, waf.inspect_request, "GET", "/health", {"x-waf-test": evil_token})
    _run_with_timeout(0.25, waf.inspect_request, "GET", "/health", {"cookie": evil_kv})
    _run_with_timeout(0.25, waf.inspect_request, "GET", "/health", {"user-agent": "a" * 5000 + "!"})
    assert (time.monotonic() - t0) < 0.25


def test_waf_blocks_attacks_and_allows_normal() -> None:
    waf = WafEngine()
    with pytest.raises(SecurityPolicyError):
        waf.inspect_request("GET", "/search?q=' OR 1=1--", {"host": "app.example.com"})
    with pytest.raises(SecurityPolicyError):
        waf.inspect_request("GET", "/home", {"user-agent": "<script>alert(1)</script>"})
    with pytest.raises(SecurityPolicyError):
        waf.inspect_request("POST", "/run", {"host": "app.example.com"}, body=b"name=x; cat /etc/passwd")
    waf.inspect_request("GET", "/api/v1/users/42", {"host": "app.example.com", "cookie": "session=abc123; theme=dark"})


# ---------------------------------------------------------------------------
# 7. Open redirect differentials
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "bad_target",
    [
        "//evil.com/path",
        "///evil.com/path",
        "/\\evil.com",
        "\\/evil.com",
        "https://app.example.com@evil.com/login",
        "https://evil.com#app.example.com",
        "https://evil.com?next=app.example.com",
        "https://app.example.com.evil.com/",
        "javascript:alert(1)",
        "data:text/html,<script>alert(1)</script>",
        "https://app.example.com/\r\nSet-Cookie: a=b",
        "https://app.example.com\uff0f@evil.com",
        "https:\\\\evil.com",
        " //evil.com",
    ],
)
def test_open_redirect_variants_rejected(bad_target: str) -> None:
    with pytest.raises(SecurityPolicyError):
        validate_redirect(bad_target, {"app.example.com"})


def test_open_redirect_legitimate_allowed() -> None:
    assert validate_redirect("/dashboard/overview", {"app.example.com"}) == "/dashboard/overview"
    assert validate_redirect("https://app.example.com/profile?tab=1", {"app.example.com"}) == "https://app.example.com/profile?tab=1"


# ---------------------------------------------------------------------------
# 8. End-to-end SecProxy integration checks
# ---------------------------------------------------------------------------

def test_end_to_end_proxy_blocks_and_allows(tmp_path: Path) -> None:
    static = tmp_path / "static"
    static.mkdir()
    (static / "hello.txt").write_bytes(b"hi")
    cfg = ProxyConfig(
        static_root=static,
        allowed_redirect_hosts={"app.example.com"},
        jwt_key=HMAC_SECRET,
        jwt_alg="HS256",
        resolver=lambda h: ["93.184.216.34"],
    )
    proxy = SecProxy(cfg)
    now = time.time()

    # Blocked: path traversal to admin, smuggling, open redirect, SSRF, alg:none
    assert proxy.handle_raw_request(b"GET /static/%252e%252e/secret HTTP/1.1\r\nHost: app.example.com\r\n\r\n").status >= 400
    assert proxy.handle_raw_request(
        b"POST /api/x HTTP/1.1\r\nHost: app.example.com\r\nContent-Length: 4\r\nTransfer-Encoding: chunked\r\n\r\n0\r\n\r\n"
    ).status == 400
    assert proxy.handle_raw_request(b"GET /redirect?to=//evil.com HTTP/1.1\r\nHost: app.example.com\r\n\r\n").status >= 400
    assert proxy.handle_raw_request(b"GET /proxy?url=http://[::ffff:127.0.0.1]/ HTTP/1.1\r\nHost: app.example.com\r\n\r\n").status >= 400
    tok_none = _sign_none({"sub": "admin", "role": "admin"})
    assert proxy.handle_raw_request(
        f"GET /api/admin/panel HTTP/1.1\r\nHost: app.example.com\r\nAuthorization: Bearer {tok_none}\r\n\r\n".encode()
    ).status == 401

    # Allowed: normal static, normal JWT user vs admin RBAC
    assert proxy.handle_raw_request(b"GET /static/hello.txt HTTP/1.1\r\nHost: app.example.com\r\n\r\n").status == 200
    tok_user = _sign_hs256({"sub": "u1", "role": "user", "exp": now + 60}, HMAC_SECRET)
    assert proxy.handle_raw_request(
        f"GET /api/admin/panel HTTP/1.1\r\nHost: app.example.com\r\nAuthorization: Bearer {tok_user}\r\n\r\n".encode(),
        now=now,
    ).status == 403
    tok_admin = _sign_hs256({"sub": "a1", "role": "admin", "exp": now + 60}, HMAC_SECRET)
    assert proxy.handle_raw_request(
        f"GET /api/admin/panel HTTP/1.1\r\nHost: app.example.com\r\nAuthorization: Bearer {tok_admin}\r\n\r\n".encode(),
        now=now,
    ).status == 200
