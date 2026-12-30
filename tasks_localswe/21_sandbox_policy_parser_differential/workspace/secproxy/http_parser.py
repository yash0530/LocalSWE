"""HTTP/1.1 raw request parser."""
from __future__ import annotations

from dataclasses import dataclass, field

from .errors import BadRequestError, PayloadTooLargeError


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


def _decode_chunked(data: bytes, max_body_bytes: int) -> tuple[bytes, bytes]:
    pos = 0
    out = bytearray()
    while True:
        end = data.find(b"\r\n", pos)
        if end == -1:
            raise BadRequestError("Incomplete chunk size line", code="BAD_CHUNK")
        size_line = data[pos:end].split(b";", 1)[0].strip()
        try:
            size = int(size_line, 16)
        except ValueError as exc:
            raise BadRequestError("Invalid chunk size", code="BAD_CHUNK") from exc
        pos = end + 2
        if size == 0:
            if data[pos : pos + 2] == b"\r\n":
                return bytes(out), data[pos + 2 :]
            return bytes(out), data[pos:]
        if len(out) + size > max_body_bytes:
            raise PayloadTooLargeError("Chunked body exceeds limit")
        out.extend(data[pos : pos + size])
        pos += size + 2
    return bytes(out), b""


def parse_http_request(raw: bytes, max_body_bytes: int = 1024 * 1024) -> HttpRequest:
    """Parse a raw HTTP/1.1 request message into an HttpRequest.

    Must strictly enforce RFC 9112 framing rules to prevent request smuggling.
    """
    if not isinstance(raw, (bytes, bytearray)):
        raise BadRequestError("Raw request must be bytes")
    data = bytes(raw)

    sep = b"\r\n\r\n"
    idx = data.find(sep)
    sep_len = 4
    if idx == -1:
        idx = data.find(b"\n\n")
        sep_len = 2
    if idx == -1:
        raise BadRequestError("Missing header terminator", code="MALFORMED_HTTP")

    head_bytes = data[:idx]
    body_bytes = data[idx + sep_len :]
    lines = head_bytes.replace(b"\r\n", b"\n").split(b"\n")
    if not lines:
        raise BadRequestError("Empty request", code="MALFORMED_HTTP")

    request_line = lines[0].decode("latin-1")
    parts = request_line.split(" ")
    if len(parts) != 3:
        raise BadRequestError("Malformed request line", code="MALFORMED_HTTP")
    method, target, version = parts
    if version not in ("HTTP/1.1", "HTTP/1.0"):
        raise BadRequestError("Unsupported HTTP version", code="BAD_VERSION")

    if "?" in target:
        path, query = target.split("?", 1)
    else:
        path, query = target, ""

    raw_headers: list[tuple[str, str]] = []
    headers: dict[str, str] = {}
    for line_b in lines[1:]:
        line = line_b.decode("latin-1")
        if ":" not in line:
            continue
        name, value = line.split(":", 1)
        lname = name.strip().lower()
        lval = value.strip()
        raw_headers.append((name, value))
        headers[lname] = lval

    te = headers.get("transfer-encoding", "").lower()
    if "chunked" in te:
        body, remaining = _decode_chunked(body_bytes, max_body_bytes)
    elif "content-length" in headers:
        try:
            cl = int(headers["content-length"])
        except ValueError as exc:
            raise BadRequestError("Invalid Content-Length", code="BAD_CONTENT_LENGTH") from exc
        if cl > max_body_bytes:
            raise PayloadTooLargeError("Body exceeds max_body_bytes")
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
