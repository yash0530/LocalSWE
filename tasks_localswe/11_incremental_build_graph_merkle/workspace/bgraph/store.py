from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from .errors import StoreCorruptionError


class ContentStore:
    """Content-addressed blob and metadata store."""

    def __init__(self, root: Path) -> None:
        self.root = Path(root)
        self.objects_dir = self.root / "objects"
        self.objects_dir.mkdir(parents=True, exist_ok=True)

    def blob_path(self, digest: str) -> Path:
        if len(digest) < 4:
            raise ValueError(f"Invalid digest: {digest!r}")
        return self.objects_dir / digest[:2] / digest

    def put(self, data: bytes) -> str:
        digest = hashlib.sha256(data).hexdigest()
        dest = self.blob_path(digest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        if dest.exists():
            return digest
        with open(dest, "wb") as fh:
            fh.write(data)
        return digest

    def get(self, digest: str) -> bytes:
        path = self.blob_path(digest)
        if not path.is_file():
            raise FileNotFoundError(f"CAS object not found: {digest}")
        return path.read_bytes()

    def exists(self, digest: str) -> bool:
        return self.blob_path(digest).is_file()

    def verify(self, digest: str) -> bool:
        try:
            data = self.get(digest)
        except (FileNotFoundError, StoreCorruptionError, OSError):
            return False
        return hashlib.sha256(data).hexdigest() == digest

    def delete(self, digest: str) -> None:
        path = self.blob_path(digest)
        if path.exists():
            path.unlink()

    def save_json(self, name: str, data: Any) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        dest = self.root / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(json.dumps(data, indent=2, sort_keys=True), encoding="utf-8")

    def load_json(self, name: str, default: Any = None) -> Any:
        path = self.root / name
        if not path.is_file():
            return default
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return default
