from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum

from .dag import Blob, CommitDAG
from .diff import merge_lines


class ConflictKind(str, Enum):
    CONTENT = "CONTENT"
    BINARY = "BINARY"
    MODE = "MODE"
    MODIFY_DELETE = "MODIFY_DELETE"
    ADD_ADD = "ADD_ADD"
    RENAME_RENAME = "RENAME_RENAME"
    RENAME_DELETE = "RENAME_DELETE"
    RENAME_ADD = "RENAME_ADD"
    DIRECTORY_FILE = "DIRECTORY_FILE"


@dataclass(frozen=True)
class Conflict:
    path: str
    kind: ConflictKind
    message: str
    sides: dict[str, str] = field(default_factory=dict)


@dataclass
class MergeResult:
    tree: dict[str, Blob]
    conflicts: list[Conflict] = field(default_factory=list)
    renames_ours: dict[str, str] = field(default_factory=dict)
    renames_theirs: dict[str, str] = field(default_factory=dict)
    virtual_bases_used: int = 0
    lcas: list[str] = field(default_factory=list)

    @property
    def is_clean(self) -> bool:
        return len(self.conflicts) == 0


def merge_trees(
    base: dict[str, Blob],
    ours: dict[str, Blob],
    theirs: dict[str, Blob],
    *,
    rename_threshold: float = 0.5,
    ours_label: str = "ours",
    base_label: str = "base",
    theirs_label: str = "theirs",
) -> MergeResult:
    """Naive starter tree merge: no rename detection, no D/F, no mode/binary handling."""
    out: dict[str, Blob] = {}
    conflicts: list[Conflict] = []
    all_paths = sorted(set(base) | set(ours) | set(theirs))
    for path in all_paths:
        b = base.get(path)
        o = ours.get(path)
        t = theirs.get(path)
        if o == t:
            if o is not None:
                out[path] = o
        elif o == b:
            if t is not None:
                out[path] = t
        elif t == b:
            if o is not None:
                out[path] = o
        elif o is not None and t is not None:
            b_text = b.content.decode("utf-8") if b is not None else ""
            res = merge_lines(
                b_text,
                o.content.decode("utf-8"),
                t.content.decode("utf-8"),
                ours_label=ours_label,
                base_label=base_label,
                theirs_label=theirs_label,
            )
            out[path] = Blob(res.content.encode("utf-8"), o.mode)
            if res.has_conflict:
                kind = ConflictKind.CONTENT if b is not None else ConflictKind.ADD_ADD
                conflicts.append(Conflict(path, kind, f"conflict in {path}"))
        else:
            keeper = o if o is not None else t
            assert keeper is not None
            out[path] = keeper
            conflicts.append(Conflict(path, ConflictKind.MODIFY_DELETE, f"modify/delete in {path}"))
    return MergeResult(tree=out, conflicts=conflicts)


def merge_commits(
    dag: CommitDAG,
    ours_id: str,
    theirs_id: str,
    *,
    rename_threshold: float = 0.5,
    ours_label: str = "ours",
    base_label: str = "base",
    theirs_label: str = "theirs",
) -> MergeResult:
    """Naive starter commit merge: single LCA only, no recursive virtual base."""
    ours = dag.get(ours_id)
    theirs = dag.get(theirs_id)
    lcas = dag.lowest_common_ancestors(ours_id, theirs_id)
    base_tree = dag.get(lcas[0]).tree if lcas else {}
    res = merge_trees(
        base_tree,
        ours.tree,
        theirs.tree,
        rename_threshold=rename_threshold,
        ours_label=ours_label,
        base_label=base_label,
        theirs_label=theirs_label,
    )
    res.lcas = lcas
    return res
