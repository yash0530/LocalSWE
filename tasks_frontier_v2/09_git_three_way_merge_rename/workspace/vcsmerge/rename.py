from __future__ import annotations

from .dag import Blob


def similarity_score(a: bytes, b: bytes) -> float:
    """Starter stub: exact match only."""
    return 1.0 if a == b else 0.0


def detect_renames(
    base_tree: dict[str, Blob],
    target_tree: dict[str, Blob],
    threshold: float = 0.5,
) -> dict[str, str]:
    """Starter stub: does not detect renames."""
    return {}
