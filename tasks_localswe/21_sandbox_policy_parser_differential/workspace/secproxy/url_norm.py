"""URL path normalization and redirect target validation."""
from __future__ import annotations

import posixpath
import re
from urllib.parse import unquote

from .errors import BadRequestError, ForbiddenError

_HOST_RE = re.compile(r"^https?://([^/?#]+)")


def normalize_path(raw_path: str) -> str:
    """Normalize an HTTP request path to canonical POSIX form.

    Rejects traversal attempts and malformed paths with SecurityPolicyError.
    """
    if not raw_path or not raw_path.startswith("/"):
        raise BadRequestError("Request path must start with '/'", code="INVALID_PATH")

    decoded = unquote(raw_path)

    if "/../" in decoded or decoded.endswith("/..") or decoded == "..":
        raise ForbiddenError("Path traversal detected", code="PATH_TRAVERSAL")

    normalized = posixpath.normpath(decoded)
    if not normalized.startswith("/"):
        normalized = "/" + normalized
    if raw_path.endswith("/") and not normalized.endswith("/"):
        normalized += "/"
    return normalized


def validate_redirect(target: str, allowed_hosts: set[str]) -> str:
    """Validate a redirect target URL against an explicit host allowlist.

    Permits safe single-slash relative paths or absolute http/https URLs whose
    exact hostname is in allowed_hosts.
    """
    if not target:
        raise BadRequestError("Empty redirect target", code="INVALID_REDIRECT")

    if target.startswith("/"):
        return target

    match = _HOST_RE.match(target)
    if not match:
        raise ForbiddenError("Disallowed redirect scheme or format", code="OPEN_REDIRECT")

    authority = match.group(1)
    host = authority.split(":")[0].lower()
    if "@" in authority:
        host = authority.split("@")[0].split(":")[0].lower()

    allowed = {h.lower() for h in allowed_hosts}
    if host not in allowed:
        raise ForbiddenError(f"Redirect host not allowed: {host}", code="OPEN_REDIRECT")
    return target
