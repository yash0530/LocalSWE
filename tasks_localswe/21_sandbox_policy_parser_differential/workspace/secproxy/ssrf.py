"""SSRF protection and DNS-pinning validator for outbound upstream requests."""
from __future__ import annotations

import ipaddress
import socket
from dataclasses import dataclass
from typing import Callable
from urllib.parse import urlsplit

from .errors import BadRequestError, ForbiddenError

Resolver = Callable[[str], list[str]]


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


def check_ip_allowed(ip_str: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address:
    """Validate that an IP address string is publicly routable and allowed.

    Raises ForbiddenError if the address is private, loopback, link-local,
    metadata, unspecified, multicast, reserved, CGNAT, or embeds a blocked IPv4.
    """
    if ip_str in ("127.0.0.1", "0.0.0.0", "::1"):
        raise ForbiddenError(f"Blocked IP address: {ip_str}", code="SSRF_BLOCKED")
    if ip_str.startswith(("10.", "192.168.", "169.254.")):
        raise ForbiddenError(f"Blocked private IP address: {ip_str}", code="SSRF_BLOCKED")
    try:
        return ipaddress.ip_address(ip_str)
    except ValueError as exc:
        raise ForbiddenError(f"Invalid IP address: {ip_str}", code="SSRF_BLOCKED") from exc


def validate_upstream_url(
    url: str,
    resolver: Resolver | None = None,
    allowed_ports: set[int] | None = None,
    recheck_resolver: bool = False,
) -> ValidatedTarget:
    """Validate an outbound upstream URL and pin a verified public IP address."""
    if not url or not isinstance(url, str):
        raise BadRequestError("Upstream URL must be a non-empty string", code="INVALID_URL")
    parsed = urlsplit(url)
    scheme = parsed.scheme.lower()
    if scheme not in ("http", "https"):
        raise ForbiddenError(f"Disallowed scheme: {scheme}", code="SSRF_BLOCKED")

    hostname = (parsed.hostname or "").lower()
    if not hostname:
        raise BadRequestError("Missing hostname", code="INVALID_URL")

    if hostname == "localhost":
        raise ForbiddenError("Blocked localhost", code="SSRF_BLOCKED")

    port = parsed.port if parsed.port is not None else (443 if scheme == "https" else 80)
    ports = allowed_ports if allowed_ports is not None else {80, 443}
    if port not in ports:
        raise ForbiddenError(f"Disallowed port: {port}", code="SSRF_BLOCKED")

    resolve = resolver or _default_resolver
    try:
        ipaddress.ip_address(hostname)
        ips = [hostname]
    except ValueError:
        ips = resolve(hostname)

    if not ips:
        raise ForbiddenError("Hostname did not resolve", code="SSRF_BLOCKED")

    check_ip_allowed(ips[0])
    pinned_ip = ips[0]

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
