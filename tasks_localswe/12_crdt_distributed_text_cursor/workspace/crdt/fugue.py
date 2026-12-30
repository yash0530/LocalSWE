from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal, Union

from .clock import OpId

ROOT_ID = OpId("", 0)


@dataclass(frozen=True)
class InsertOp:
    op_id: OpId
    char: str
    parent: OpId
    side: Literal["L", "R"]


@dataclass(frozen=True)
class DeleteOp:
    op_id: OpId
    target: OpId


@dataclass(frozen=True)
class ReviveOp:
    op_id: OpId
    target: OpId
    cancels: frozenset[OpId]


Operation = Union[InsertOp, DeleteOp, ReviveOp]


@dataclass
class FugueNode:
    op_id: OpId
    char: str
    parent: OpId | None
    side: Literal["L", "R"]
    left_children: list[OpId] = field(default_factory=list)
    right_children: list[OpId] = field(default_factory=list)
    deleted: bool = False

    @property
    def is_visible(self) -> bool:
        return self.op_id != ROOT_ID and not self.deleted


class FugueTree:
    """Sequence CRDT tree."""

    def __init__(self) -> None:
        self.nodes: dict[OpId, FugueNode] = {
            ROOT_ID: FugueNode(op_id=ROOT_ID, char="", parent=None, side="R")
        }
        self._seen_ops: set[OpId] = set()
        self._pending_inserts: dict[OpId, InsertOp] = {}

    @property
    def pending_count(self) -> int:
        return len(self._pending_inserts)

    def has_node(self, op_id: OpId) -> bool:
        return op_id in self.nodes

    def iter_nodes(self) -> list[FugueNode]:
        """Iterative in-order traversal including tombstones (excluding ROOT_ID)."""
        result: list[FugueNode] = []
        stack: list[tuple[OpId, bool]] = [(ROOT_ID, False)]
        while stack:
            nid, expanded = stack.pop()
            node = self.nodes[nid]
            if expanded:
                if nid != ROOT_ID:
                    result.append(node)
                continue
            for cid in reversed(node.right_children):
                stack.append((cid, False))
            stack.append((nid, True))
            for cid in reversed(node.left_children):
                stack.append((cid, False))
        return result

    def visible_nodes(self) -> list[FugueNode]:
        return [n for n in self.iter_nodes() if n.is_visible]

    def text(self) -> str:
        return "".join(n.char for n in self.iter_nodes() if n.is_visible)

    def __len__(self) -> int:
        return sum(1 for n in self.iter_nodes() if n.is_visible)

    def node_at(self, index: int) -> FugueNode:
        vis = self.visible_nodes()
        if index < 0 or index >= len(vis):
            raise IndexError(f"Index {index} out of range for document length {len(vis)}")
        return vis[index]

    def choose_parent_and_side(self, index: int) -> tuple[OpId, Literal["L", "R"]]:
        vis = self.visible_nodes()
        if index < 0 or index > len(vis):
            raise IndexError(f"Insert index {index} out of range for length {len(vis)}")
        left_id = ROOT_ID if index == 0 else vis[index - 1].op_id
        # Always append as right child of left_origin
        return left_id, "R"

    def _insert_child_sorted(self, children: list[OpId], op_id: OpId) -> None:
        if op_id in children:
            return
        children.append(op_id)
        children.sort()

    def _integrate_insert(self, op: InsertOp) -> bool:
        if op.op_id in self.nodes:
            return False
        if op.parent not in self.nodes:
            self._pending_inserts[op.op_id] = op
            return False
        parent = self.nodes[op.parent]
        node = FugueNode(op_id=op.op_id, char=op.char, parent=op.parent, side=op.side)
        self.nodes[op.op_id] = node
        if op.side == "L":
            self._insert_child_sorted(parent.left_children, op.op_id)
        else:
            self._insert_child_sorted(parent.right_children, op.op_id)
        self._seen_ops.add(op.op_id)
        return True

    def _drain_pending_once(self) -> None:
        ready = [op for op in self._pending_inserts.values() if op.parent in self.nodes]
        for op in ready:
            self._pending_inserts.pop(op.op_id, None)
            self._integrate_insert(op)

    def apply(self, op: Operation) -> bool:
        if op.op_id in self._seen_ops:
            return False
        if isinstance(op, InsertOp):
            inserted = self._integrate_insert(op)
            if inserted:
                self._drain_pending_once()
                return True
            return False
        if isinstance(op, DeleteOp):
            if op.target in self.nodes and op.target != ROOT_ID:
                self.nodes[op.target].deleted = True
                self._seen_ops.add(op.op_id)
                return True
            return False
        if isinstance(op, ReviveOp):
            if op.target in self.nodes and op.target != ROOT_ID:
                self.nodes[op.target].deleted = False
                self._seen_ops.add(op.op_id)
                return True
            return False
        raise TypeError(f"Unsupported operation type: {type(op)!r}")
