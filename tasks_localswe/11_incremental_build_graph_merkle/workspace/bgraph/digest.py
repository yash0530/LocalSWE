from __future__ import annotations

import hashlib
import os
import stat
from collections.abc import Mapping
from pathlib import Path

from .errors import MissingInputError


def hash_bytes(data: bytes, tag: bytes = b"B") -> str:
    h = hashlib.sha256()
    h.update(tag)
    h.update(b"\x00")
    h.update(data)
    return h.hexdigest()


def digest_mapping(items: Mapping[str, str], tag: bytes = b"M") -> str:
    h = hashlib.sha256()
    h.update(tag)
    h.update(b"\x00")
    for key in sorted(items):
        k = key.encode("utf-8")
        v = items[key].encode("utf-8")
        h.update(f"{len(k)}:".encode("ascii"))
        h.update(k)
        h.update(f"{len(v)}:".encode("ascii"))
        h.update(v)
    return h.hexdigest()


def _hash_single_file(path: Path, display_name: str) -> str:
    st = os.stat(path)
    h = hashlib.sha256()
    h.update(display_name.encode("utf-8"))
    h.update(str(st.st_mtime_ns).encode("ascii"))
    with open(path, "rb") as fh:
        while chunk := fh.read(65536):
            h.update(chunk)
    return h.hexdigest()


def digest_path(root: Path, rel_path: str) -> str:
    """Compute a digest for a file, symlink, or directory under ``root``."""
    base = Path(root).resolve()
    target = base / rel_path
    if not os.path.lexists(target):
        raise MissingInputError(f"Missing input path: {rel_path}")

    if target.is_dir() and not target.is_symlink():
        h = hashlib.sha256()
        for dirpath, dirnames, filenames in os.walk(target):
            dirnames.sort()
            filenames.sort()
            for fname in filenames:
                fpath = Path(dirpath) / fname
                h.update(_hash_single_file(fpath, fname).encode("ascii"))
        return h.hexdigest()

    if target.is_symlink():
        link_target = os.readlink(target)
        return hashlib.sha256(link_target.encode("utf-8")).hexdigest()

    return _hash_single_file(target, target.name)
