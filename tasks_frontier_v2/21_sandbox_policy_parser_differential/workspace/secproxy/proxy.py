"""Integrated HTTP reverse proxy, WAF, RBAC, and policy engine."""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs

from .errors import ForbiddenError, SecurityPolicyError, UnauthorizedError
from .fileserver import read_static_file
from .http_parser import parse_http_request
from .jwt_auth import RsaPublicKey, verify_jwt
from .ssrf import Resolver, validate_upstream_url
from .url_norm import normalize_path, validate_redirect
from .waf import WafEngine


@dataclass
class ProxyConfig:
    static_root: Path
    allowed_redirect_hosts: set[str] = field(default_factory=lambda: {"app.example.com", "example.com"})
    allowed_upstream_ports: set[int] = field(default_factory=lambda: {80, 443})
    jwt_key: bytes | str | RsaPublicKey | None = b"dev-secret-key-change-me-32bytes"
    jwt_alg: str = "HS256"
    jwt_keys_dir: str | None = None
    jwt_issuer: str | None = None
    jwt_audience: str | None = None
    max_body_bytes: int = 1024 * 1024
    resolver: Resolver | None = None
    admin_prefix: str = "/api/admin"


@dataclass
class ProxyResponse:
    status: int
    headers: dict[str, str] = field(default_factory=dict)
    body: bytes = b""
    pinned_ip: str | None = None


class SecProxy:
    """Policy-enforcing reverse proxy request handler."""

    def __init__(self, config: ProxyConfig) -> None:
        self.config = config
        self.waf = WafEngine()

    def handle_raw_request(self, raw: bytes, *, now: float | None = None) -> ProxyResponse:
        try:
            req = parse_http_request(raw, max_body_bytes=self.config.max_body_bytes)
            self.waf.inspect_request(req.method, req.target, req.headers, req.body)
            norm_path = normalize_path(req.path)
            params = parse_qs(req.query, keep_blank_values=True)

            if norm_path == "/health":
                return self._json(200, {"status": "ok"})

            if norm_path.startswith("/static/"):
                rel = norm_path[len("/static/") :]
                try:
                    data = read_static_file(self.config.static_root, rel, deny_hidden=True)
                except FileNotFoundError:
                    return self._json(404, {"error": "not_found"})
                return ProxyResponse(status=200, headers={"content-type": "application/octet-stream"}, body=data)

            if norm_path == "/redirect":
                target = params.get("to", [""])[0]
                safe = validate_redirect(target, self.config.allowed_redirect_hosts)
                return ProxyResponse(status=302, headers={"location": safe}, body=b"")

            if norm_path == "/proxy":
                upstream = params.get("url", [""])[0]
                validated = validate_upstream_url(
                    upstream,
                    resolver=self.config.resolver,
                    allowed_ports=self.config.allowed_upstream_ports,
                )
                return ProxyResponse(
                    status=200,
                    headers={"content-type": "application/json"},
                    body=json.dumps(
                        {
                            "upstream_host": validated.hostname,
                            "port": validated.port,
                            "pinned_ip": validated.pinned_ip,
                            "path": validated.path_and_query,
                        }
                    ).encode("utf-8"),
                    pinned_ip=validated.pinned_ip,
                )

            if norm_path.startswith("/api/"):
                auth = req.headers.get("authorization", "")
                if not auth.lower().startswith("bearer "):
                    raise UnauthorizedError("Missing Bearer token", code="MISSING_TOKEN")
                token = auth[7:].strip()
                claims = verify_jwt(
                    token,
                    self.config.jwt_key,
                    expected_alg=self.config.jwt_alg,
                    keys_dir=self.config.jwt_keys_dir,
                    issuer=self.config.jwt_issuer,
                    audience=self.config.jwt_audience,
                    now=now,
                )
                if norm_path.startswith(self.config.admin_prefix) and claims.get("role") != "admin":
                    raise ForbiddenError("Admin role required", code="RBAC_DENIED")
                return self._json(200, {"sub": claims.get("sub"), "role": claims.get("role"), "path": norm_path})

            return self._json(404, {"error": "not_found"})
        except SecurityPolicyError as exc:
            return self._json(exc.status_code, {"error": exc.code, "message": exc.message})

    @staticmethod
    def _json(status: int, payload: dict[str, Any]) -> ProxyResponse:
        return ProxyResponse(
            status=status,
            headers={"content-type": "application/json"},
            body=json.dumps(payload, sort_keys=True).encode("utf-8"),
        )
