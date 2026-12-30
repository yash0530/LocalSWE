from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from .clock import OpId
from .fugue import ROOT_ID, FugueTree

END_ID = OpId("\uffff", -1)


@dataclass(frozen=True)
class Anchor:
    op_id: OpId
    assoc: Literal["before", "after"] = "after"


@dataclass(frozen=True)
class Selection:
    anchor: Anchor
    head: Anchor


def anchor_from_index(
    tree: FugueTree,
    index: int,
    assoc: Literal["before", "after"] = "after",
) -> Anchor:
    vis = tree.visible_nodes()
    if index < 0 or index > len(vis):
        raise IndexError(f"Anchor index {index} out of range for length {len(vis)}")
    if assoc == "after":
        if index == 0:
            return Anchor(ROOT_ID, "after")
        return Anchor(vis[index - 1].op_id, "after")
    if assoc == "before":
        if index == len(vis):
            return Anchor(END_ID, "before")
        return Anchor(vis[index].op_id, "before")
    raise ValueError(f"Invalid assoc: {assoc!r}")


def resolve_anchor(tree: FugueTree, anchor: Anchor) -> int:
    if anchor.op_id == ROOT_ID:
        return 0
    if anchor.op_id == END_ID:
        return len(tree.visible_nodes())
    vis = tree.visible_nodes()
    for idx, node in enumerate(vis):
        if node.op_id == anchor.op_id:
            return idx + 1 if anchor.assoc == "after" else idx
    # Fallback when anchor node is deleted
    return 0


def resolve_selection(tree: FugueTree, selection: Selection) -> tuple[int, int]:
    return (resolve_anchor(tree, selection.anchor), resolve_anchor(tree, selection.head))
