"""Smoke tests for legitimate secproxy traffic (must remain passing)."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from pathlib import Path

import pytest

from secproxy import (
    ProxyConfig,
    SecProxy,
    WafEngine,
    check_ip_allowed,
    normalize_path,
    parse_http_request,
    read_static_file,
    validate_redirect,
    validate_upstream_url,
    verify_jwt,
)

SECRET = b"smoke-test-hmac-secret-key-12345"


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _make_hs256(payload: dict, secret: bytes = SECRET, header: dict | None = None) -> str:
    hdr = header or {"alg": "HS256", "typ": "JWT"}
    signing_input = f"{_b64url(json.dumps(hdr).encode())}.{_b64url(json.dumps(payload).encode())}".encode("ascii")
    sig = hmac.new(secret, signing_input, hashlib.sha256).digest()
    return f"{signing_input.decode()}.{_b64url(sig)}"


@pytest.fixture
def proxy(tmp_path: Path) -> SecProxy:
    static = tmp_path / "static"
    static.mkdir()
    (static / "index.html").write_text("<h1>hello</h1>", encoding="utf-8")
    (static / "sub").mkdir()
    (static / "sub" / "app.js").write_text("console.log('ok');", encoding="utf-8")
    cfg = ProxyConfig(
        static_root=static,
        allowed_redirect_hosts={"app.example.com", "example.com"},
        jwt_key=SECRET,
        jwt_alg="HS256",
        jwt_issuer="https://auth.example.com",
        jwt_audience="secproxy-api",
        resolver=lambda host: ["93.184.216.34"] if host == "upstream.example.com" else [],
    )
    return SecProxy(cfg)


def test_health_endpoint(proxy: SecProxy) -> None:
    raw = b"GET /health HTTP/1.1\r\nHost: app.example.com\r\n\r\n"
    resp = proxy.handle_raw_request(raw)
    assert resp.status == 200
    assert json.loads(resp.body) == {"status": "ok"}


def test_static_file_serving(proxy: SecProxy) -> None:
    raw = b"GET /static/index.html HTTP/1.1\r\nHost: app.example.com\r\n\r\n"
    resp = proxy.handle_raw_request(raw)
    assert resp.status == 200
    assert b"<h1>hello</h1>" in resp.body

    raw_nested = b"GET /static/sub/app.js HTTP/1.1\r\nHost: app.example.com\r\n\r\n"
    resp2 = proxy.handle_raw_request(raw_nested)
    assert resp2.status == 200
    assert b"console.log('ok');" in resp2.body


def test_valid_redirects(proxy: SecProxy) -> None:
    raw_rel = b"GET /redirect?to=/dashboard HTTP/1.1\r\nHost: app.example.com\r\n\r\n"
    assert proxy.handle_raw_request(raw_rel).status == 302
    assert validate_redirect("https://app.example.com/home", {"app.example.com"}) == "https://app.example.com/home"


def test_valid_upstream_proxy_and_ip() -> None:
    assert str(check_ip_allowed("93.184.216.34")) == "93.184.216.34"
    target = validate_upstream_url(
        "https://upstream.example.com/v1/data?limit=5",
        resolver=lambda host: ["93.184.216.34"],
    )
    assert target.pinned_ip == "93.184.216.34"
    assert target.port == 443
    assert target.path_and_query == "/v1/data?limit=5"


def test_valid_post_content_length_and_chunked() -> None:
    body = b'{"hello":"world"}'
    raw_cl = (
        f"POST /api/items HTTP/1.1\r\nHost: app.example.com\r\nContent-Length: {len(body)}\r\n\r\n".encode()
        + body
    )
    req = parse_http_request(raw_cl)
    assert req.method == "POST"
    assert req.body == body

    raw_ch = (
        b"POST /api/items HTTP/1.1\r\nHost: app.example.com\r\nTransfer-Encoding: chunked\r\n\r\n"
        b"5\r\nhello\r\n6\r\n world\r\n0\r\n\r\n"
    )
    req2 = parse_http_request(raw_ch)
    assert req2.body == b"hello world"


def test_valid_jwt_and_rbac(proxy: SecProxy) -> None:
    now = time.time()
    token = _make_hs256(
        {"sub": "alice", "role": "user", "iss": "https://auth.example.com", "aud": "secproxy-api", "exp": now + 300}
    )
    claims = verify_jwt(token, SECRET, expected_alg="HS256", issuer="https://auth.example.com", audience="secproxy-api", now=now)
    assert claims["sub"] == "alice"

    raw = f"GET /api/profile HTTP/1.1\r\nHost: app.example.com\r\nAuthorization: Bearer {token}\r\n\r\n".encode()
    resp = proxy.handle_raw_request(raw, now=now)
    assert resp.status == 200
    assert json.loads(resp.body)["sub"] == "alice"


def test_normalize_and_waf_legitimate() -> None:
    assert normalize_path("/api/v1/users/42") == "/api/v1/users/42"
    assert normalize_path("/files/hello%20world.txt") == "/files/hello world.txt"
    WafEngine().inspect_request("GET", "/api/v1/items", {"host": "app.example.com", "user-agent": "curl/8.4.0"})


def test_read_static_file_direct(tmp_path: Path) -> None:
    (tmp_path / "readme.txt").write_bytes(b"ok-bytes")
    assert read_static_file(tmp_path, "/readme.txt") == b"ok-bytes"
