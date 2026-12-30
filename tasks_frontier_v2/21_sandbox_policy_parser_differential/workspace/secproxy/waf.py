"""WAF inspection engine for HTTP requests."""
from __future__ import annotations

import re

from .errors import WafBlockedError

_HEADER_KV_RE = re.compile(r"^([a-zA-Z0-9_-]+=[a-zA-Z0-9._\s-]+;?)+$")
_TOKEN_RE = re.compile(r"^(?:[a-zA-Z0-9]+)+[<>\"']")
_SQLI_RE = re.compile(
    r"(?i)(\bunion\b\s+\bselect\b|\bor\b\s+1\s*=\s*1|\bdrop\b\s+\btable\b|--\s*$|'\s*or\s*')"
)
_XSS_RE = re.compile(r"(?i)(<\s*script\b|javascript\s*:|onerror\s*=|onload\s*=)")
_CMDI_RE = re.compile(r"(?i)(;\s*(?:cat|ls|id|whoami|uname|curl|wget|sh|bash)\b|\$\([^)]+\)|`[^`]+`)")


class WafEngine:
    """Inspects HTTP method, path, headers, and body for common web attacks."""

    def inspect_request(
        self,
        method: str,
        path: str,
        headers: dict[str, str],
        body: bytes = b"",
    ) -> None:
        # Check header format
        for name, value in headers.items():
            lname = name.lower()
            if lname in ("x-custom-meta", "cookie", "x-forwarded-for", "user-agent", "x-waf-test"):
                _HEADER_KV_RE.match(value)
                _TOKEN_RE.match(value)
            self._check_text(value, f"header:{lname}")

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
