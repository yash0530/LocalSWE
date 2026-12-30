from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class EditOp:
    tag: str  # "equal" | "delete" | "insert" | "replace"
    a_start: int
    a_end: int
    b_start: int
    b_end: int


@dataclass(frozen=True)
class TextMergeResult:
    content: str
    has_conflict: bool
    conflict_count: int


def myers_diff(a: list[str], b: list[str]) -> list[EditOp]:
    """Starter stub: replaces the whole sequence when unequal."""
    if a == b:
        if not a:
            return []
        return [EditOp("equal", 0, len(a), 0, len(b))]
    return [EditOp("replace", 0, len(a), 0, len(b))]


def _ensure_nl(s: str) -> str:
    if s and not s.endswith("\n"):
        return s + "\n"
    return s


def merge_lines(
    base: str,
    ours: str,
    theirs: str,
    *,
    ours_label: str = "ours",
    base_label: str = "base",
    theirs_label: str = "theirs",
) -> TextMergeResult:
    """Naive starter 3-way text merge (no hunk-level diff3)."""
    if ours == theirs:
        return TextMergeResult(ours, False, 0)
    if ours == base:
        return TextMergeResult(theirs, False, 0)
    if theirs == base:
        return TextMergeResult(ours, False, 0)

    merged = (
        f"<<<<<<< {ours_label}\n"
        f"{_ensure_nl(ours)}"
        f"||||||| {base_label}\n"
        f"{_ensure_nl(base)}"
        f"=======\n"
        f"{_ensure_nl(theirs)}"
        f">>>>>>> {theirs_label}\n"
    )
    return TextMergeResult(merged, True, 1)
