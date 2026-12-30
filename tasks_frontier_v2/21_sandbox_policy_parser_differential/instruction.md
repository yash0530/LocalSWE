# Harden `secproxy` Policy & Parser Engine

You are taking over `secproxy`, a pure-stdlib Python (>=3.11) HTTP reverse proxy, WAF, JWT verifier, static-file server, and redirect/SSRF policy engine located in `secproxy/`.

A recent internal security review identified **parser differentials and policy bypasses** across the entire request pipeline. Functional smoke tests currently pass for legitimate traffic, and **all legitimate traffic must continue to pass** after your fixes (blocking everything is unacceptable).

## Architecture

- `secproxy/errors.py` — policy/parser exception hierarchy (`SecurityPolicyError` and HTTP-coded subclasses)
- `secproxy/url_norm.py` — `normalize_path(raw_path)` and `validate_redirect(target, allowed_hosts)`
- `secproxy/http_parser.py` — `parse_http_request(raw, max_body_bytes=...)` returning `HttpRequest`
- `secproxy/ssrf.py` — `validate_upstream_url(url, resolver=..., allowed_ports=..., recheck_resolver=False)` returning `ValidatedTarget` (with `pinned_ip`), and `check_ip_allowed(ip_str)` returning `IPv4Address | IPv6Address`
- `secproxy/jwt_auth.py` — `verify_jwt(token, key=None, *, expected_alg=None, keys_dir=None, issuer=None, audience=None, now=None, leeway=0.0)` supporting HS256 and RS256 with optional `keys_dir` lookup, and `parse_rsa_public_key_pem(pem)`
- `secproxy/fileserver.py` — `resolve_static_path(root_dir, url_path, deny_hidden=True)` and `read_static_file(root_dir, url_path, deny_hidden=True)` (raises `FileNotFoundError` if missing, `SecurityPolicyError` if disallowed)
- `secproxy/waf.py` — `WafEngine.inspect_request(method, path, headers, body=b"")`
- `secproxy/proxy.py` — `SecProxy` integrating all layers (`handle_raw_request(...)`)

## Required Security Guarantees

1. **Path normalization (`url_norm.py`)**: Canonicalize request paths without parser differentials. Reject path traversal across encoding, multi-encoding, Unicode compatibility normalization, separator confusion, null/control bytes, and path-parameter segments while preserving valid paths (including valid UTF-8 percent-encoded filenames, collapsing `//` and `/./`, and preserving a trailing slash).
2. **HTTP/1.1 framing & request parsing (`http_parser.py`)**: Strictly enforce RFC 9112 framing. Reject ambiguous or conflicting `Content-Length` / `Transfer-Encoding` combinations (including any duplicate `Content-Length` headers, even with identical values), obfuscated headers/values, header-name whitespace, line-folding, bare LF line endings, missing/duplicate `Host` headers, control characters, and malformed/oversized chunked framing. Keep standard `GET`/`HEAD` requests and valid `POST` requests with a single `Content-Length` or clean `Transfer-Encoding: chunked` body working.
3. **SSRF & DNS pinning (`ssrf.py`)**: Only allow `http`/`https` to allowed ports and publicly routable IP addresses. Block loopback, private, link-local, metadata, unspecified, multicast, reserved, CGNAT, and benchmark ranges regardless of IP representation (alternate IPv4 forms, IPv6-embedded IPv4 representations, zone IDs, casing/trailing dots, or userinfo confusion). Resolve hostnames once by default, validate every returned address, and pin the validated IP on the returned `ValidatedTarget`. When `recheck_resolver=True`, re-invoke the resolver and reject if the resolved address set changes (DNS rebinding).
4. **JWT verification (`jwt_auth.py`)**: Enforce strict 3-segment base64url JWT parsing, reject disallowed algorithms (including unsigned tokens), prevent algorithm/key-type confusion by pinning the expected algorithm against the configured key type, safely restrict `kid` lookups inside `keys_dir` without traversal or symlink escape, disallow empty keys, use constant-time verification for HMAC, verify RSA PKCS#1 v1.5 SHA-256 signatures properly, and validate standard numeric claims (`exp`, `nbf`, `iss`, `aud`).
5. **Static file serving (`fileserver.py`)**: Enforce strict filesystem containment inside `root_dir` using canonical real paths (preventing both sibling-prefix collisions and symlink escapes), deny hidden files/directories when `deny_hidden=True`, and refuse to serve directories or non-regular files.
6. **WAF performance & detection (`waf.py`)**: Detect SQLi, XSS, and command-injection patterns case-insensitively across path, headers, and body in **linear time** without catastrophic regex backtracking, completing well within 50 ms even on long adversarial header inputs.
7. **Redirect validation (`url_norm.py`)**: Ensure `validate_redirect` only accepts safe relative single-slash paths or absolute `http`/`https` URLs whose exact host is in `allowed_hosts`, blocking protocol-relative, backslash, userinfo, control/CRLF, scheme, Unicode delimiter, and substring/suffix host bypasses.

## Constraints

- Keep all public function/class signatures and return types backwards compatible.
- Pure Python >=3.11 standard library only (no third-party packages).
- Do not modify `tests/test_smoke.py`.

## Verification

Run the smoke test suite:

```bash
pytest tests/test_smoke.py
```

Your implementation will also be evaluated against an extensive hidden suite covering bypass attempts across all seven areas **and** legitimate-traffic regression tests.
