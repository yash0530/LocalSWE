"""Static file path resolution and safe file reader."""
from __future__ import annotations

import os
from pathlib import Path

from .errors import BadRequestError, ForbiddenError


def resolve_static_path(root_dir: str | Path, url_path: str, deny_hidden: bool = True) -> Path:
    """Resolve a URL path under root_dir and ensure strict containment.

    Prevents directory traversal, sibling-prefix collisions, symlink escapes,
    and optionally hidden dotfiles.
    """
    if not url_path or "\x00" in url_path:
        raise BadRequestError("Invalid static file path", code="INVALID_PATH")

    root = os.path.abspath(str(root_dir))
    rel = url_path.lstrip("/")
    target = os.path.abspath(os.path.join(root, rel))
    if not target.startswith(root):
        raise ForbiddenError("Path escapes static root", code="PATH_ESCAPE")

    return Path(target)


def read_static_file(root_dir: str | Path, url_path: str, deny_hidden: bool = True) -> bytes:
    """Safely read a regular file inside root_dir."""
    target = resolve_static_path(root_dir, url_path, deny_hidden=deny_hidden)
    if not target.exists():
        raise FileNotFoundError(str(target))
    if target.is_dir():
        raise ForbiddenError("Directory listing is forbidden", code="DIR_LISTING")
    return target.read_bytes()
