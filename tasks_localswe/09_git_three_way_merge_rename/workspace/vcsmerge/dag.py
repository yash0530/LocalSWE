from __future__ import annotations

from dataclasses import dataclass

MODE_REGULAR = "100644"
MODE_EXECUTABLE = "100755"
MODE_SYMLINK = "120000"


@dataclass(frozen=True)
class Blob:
    content: bytes
    mode: str = MODE_REGULAR

    @property
    def is_binary(self) -> bool:
        return b"\x00" in self.content


@dataclass(frozen=True)
class Commit:
    id: str
    parents: tuple[str, ...]
    tree: dict[str, Blob]
    message: str = ""


class CommitDAG:
    """In-memory commit DAG."""

    def __init__(self) -> None:
        self._commits: dict[str, Commit] = {}

    def add_commit(self, commit: Commit) -> Commit:
        if commit.id in self._commits:
            raise ValueError(f"Duplicate commit id: {commit.id}")
        for pid in commit.parents:
            if pid not in self._commits:
                raise ValueError(f"Missing parent commit: {pid}")
        self._commits[commit.id] = commit
        return commit

    def get(self, commit_id: str) -> Commit:
        return self._commits[commit_id]

    def ancestors(self, commit_id: str, *, include_self: bool = True) -> set[str]:
        if commit_id not in self._commits:
            raise KeyError(commit_id)
        seen: set[str] = set()
        stack = [commit_id]
        while stack:
            cid = stack.pop()
            if cid in seen:
                continue
            seen.add(cid)
            stack.extend(self._commits[cid].parents)
        if not include_self:
            seen.discard(commit_id)
        return seen

    def is_ancestor(self, a: str, b: str) -> bool:
        return a in self.ancestors(b, include_self=True)

    def lowest_common_ancestors(self, a: str, b: str) -> list[str]:
        # Naive starter implementation: returns only a single arbitrary common ancestor.
        common = self.ancestors(a) & self.ancestors(b)
        if not common:
            return []
        return [sorted(common)[0]]
