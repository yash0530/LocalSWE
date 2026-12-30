#!/usr/bin/env bash
set -euo pipefail

cat <<'EOF' > crdt/clock.py
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class OpId:
    replica_id: str
    counter: int

    def _sort_key(self) -> tuple[int, str]:
        return (self.counter, self.replica_id)

    def __lt__(self, other: object) -> bool:
        if not isinstance(other, OpId):
            return NotImplemented
        return self._sort_key() < other._sort_key()

    def __le__(self, other: object) -> bool:
        if not isinstance(other, OpId):
            return NotImplemented
        return self._sort_key() <= other._sort_key()

    def __gt__(self, other: object) -> bool:
        if not isinstance(other, OpId):
            return NotImplemented
        return self._sort_key() > other._sort_key()

    def __ge__(self, other: object) -> bool:
        if not isinstance(other, OpId):
            return NotImplemented
        return self._sort_key() >= other._sort_key()


class LamportClock:
    def __init__(self, replica_id: str, counter: int = 0) -> None:
        self.replica_id = replica_id
        self.counter = counter

    def tick(self) -> OpId:
        self.counter += 1
        return OpId(self.replica_id, self.counter)

    def observe(self, op_id: OpId) -> int:
        if op_id.counter > self.counter:
            self.counter = op_id.counter
        return self.counter


@dataclass
class VectorClock:
    entries: dict[str, int] = field(default_factory=dict)

    def update(self, op_id: OpId) -> None:
        cur = self.entries.get(op_id.replica_id, 0)
        if op_id.counter > cur:
            self.entries[op_id.replica_id] = op_id.counter

    def get(self, replica_id: str) -> int:
        return self.entries.get(replica_id, 0)

    def merge(self, other: VectorClock) -> None:
        for rid, cnt in other.entries.items():
            if cnt > self.entries.get(rid, 0):
                self.entries[rid] = cnt
EOF

cat <<'EOF' > crdt/fugue.py
from __future__ import annotations

import bisect
from collections import defaultdict, deque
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
    delete_ops: set[OpId] = field(default_factory=set)
    cancelled_deletes: set[OpId] = field(default_factory=set)

    @property
    def is_visible(self) -> bool:
        return self.op_id != ROOT_ID and not (self.delete_ops - self.cancelled_deletes)


class FugueTree:
    """Fugue sequence CRDT guaranteeing maximal non-interleaving and SEC."""

    def __init__(self) -> None:
        self.nodes: dict[OpId, FugueNode] = {
            ROOT_ID: FugueNode(op_id=ROOT_ID, char="", parent=None, side="R")
        }
        self._seen_ops: set[OpId] = set()
        self._pending_inserts: dict[OpId, list[InsertOp]] = defaultdict(list)
        self._pending_deletes: dict[OpId, set[OpId]] = defaultdict(set)
        self._pending_cancels: dict[OpId, set[OpId]] = defaultdict(set)

    @property
    def pending_count(self) -> int:
        return (
            sum(len(v) for v in self._pending_inserts.values())
            + sum(len(v) for v in self._pending_deletes.values())
            + sum(len(v) for v in self._pending_cancels.values())
        )

    def has_node(self, op_id: OpId) -> bool:
        return op_id in self.nodes

    def iter_nodes(self) -> list[FugueNode]:
        """Iterative in-order traversal including tombstones (excluding ROOT_ID)."""
        result: list[FugueNode] = []
        stack: list[tuple[OpId, bool]] = [(ROOT_ID, False)]
        nodes = self.nodes
        while stack:
            nid, expanded = stack.pop()
            node = nodes[nid]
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
        left_node = self.nodes[left_id]
        if not left_node.right_children:
            return left_id, "R"
        # Immediate successor in full tree order (leftmost descendant of first right child)
        cur_id = left_node.right_children[0]
        while self.nodes[cur_id].left_children:
            cur_id = self.nodes[cur_id].left_children[0]
        return cur_id, "L"

    def _insert_child_sorted(self, children: list[OpId], op_id: OpId) -> None:
        idx = bisect.bisect_left(children, op_id)
        if idx < len(children) and children[idx] == op_id:
            return
        children.insert(idx, op_id)

    def _attach_node(self, op: InsertOp) -> None:
        if op.op_id in self.nodes:
            return
        parent = self.nodes[op.parent]
        node = FugueNode(op_id=op.op_id, char=op.char, parent=op.parent, side=op.side)
        # Apply any buffered deletes/revives targeting this node
        if op.op_id in self._pending_deletes:
            node.delete_ops.update(self._pending_deletes.pop(op.op_id))
        if op.op_id in self._pending_cancels:
            node.cancelled_deletes.update(self._pending_cancels.pop(op.op_id))
        self.nodes[op.op_id] = node
        if op.side == "L":
            self._insert_child_sorted(parent.left_children, op.op_id)
        else:
            self._insert_child_sorted(parent.right_children, op.op_id)

    def _drain_pending(self, root_id: OpId) -> None:
        queue: deque[OpId] = deque([root_id])
        while queue:
            pid = queue.popleft()
            waiting = self._pending_inserts.pop(pid, None)
            if not waiting:
                continue
            for child_op in waiting:
                if child_op.op_id not in self.nodes:
                    self._attach_node(child_op)
                    queue.append(child_op.op_id)

    def apply(self, op: Operation) -> bool:
        if op.op_id in self._seen_ops:
            return False
        self._seen_ops.add(op.op_id)

        if isinstance(op, InsertOp):
            if op.op_id in self.nodes:
                return False
            if op.parent not in self.nodes:
                self._pending_inserts[op.parent].append(op)
                return True
            self._attach_node(op)
            self._drain_pending(op.op_id)
            return True

        if isinstance(op, DeleteOp):
            if op.target == ROOT_ID:
                return True
            if op.target in self.nodes:
                self.nodes[op.target].delete_ops.add(op.op_id)
            else:
                self._pending_deletes[op.target].add(op.op_id)
            return True

        if isinstance(op, ReviveOp):
            if op.target == ROOT_ID:
                return True
            if op.target in self.nodes:
                self.nodes[op.target].cancelled_deletes.update(op.cancels)
            else:
                self._pending_cancels[op.target].update(op.cancels)
            return True

        raise TypeError(f"Unsupported operation type: {type(op)!r}")
EOF

cat <<'EOF' > crdt/cursors.py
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
    if anchor.op_id not in tree.nodes:
        raise KeyError(f"Unknown anchor op_id: {anchor.op_id}")

    visible_before = 0
    for node in tree.iter_nodes():
        if node.op_id == anchor.op_id:
            if anchor.assoc == "before":
                return visible_before
            if anchor.assoc == "after":
                return visible_before + (1 if node.is_visible else 0)
            raise ValueError(f"Invalid assoc: {anchor.assoc!r}")
        if node.is_visible:
            visible_before += 1
    raise KeyError(f"Anchor node missing from tree traversal: {anchor.op_id}")


def resolve_selection(tree: FugueTree, selection: Selection) -> tuple[int, int]:
    return (resolve_anchor(tree, selection.anchor), resolve_anchor(tree, selection.head))
EOF

cat <<'EOF' > crdt/undo.py
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

from .clock import LamportClock, OpId
from .fugue import DeleteOp, Operation, ReviveOp


@dataclass
class UndoEntry:
    kind: Literal["insert", "delete"]
    targets: list[OpId]
    delete_ids: dict[OpId, OpId] = field(default_factory=dict)


class UndoManager:
    """Tracks local-only edit groups for conflict-safe causal undo/redo."""

    def __init__(self, clock: LamportClock) -> None:
        self.clock = clock
        self.undo_stack: list[UndoEntry] = []
        self.redo_stack: list[UndoEntry] = []

    @property
    def can_undo(self) -> bool:
        return bool(self.undo_stack)

    @property
    def can_redo(self) -> bool:
        return bool(self.redo_stack)

    def record_insert(self, inserted_ids: list[OpId]) -> None:
        if not inserted_ids:
            return
        self.undo_stack.append(UndoEntry(kind="insert", targets=list(inserted_ids)))
        self.redo_stack.clear()

    def record_delete(self, deleted_pairs: list[tuple[OpId, OpId]]) -> None:
        if not deleted_pairs:
            return
        targets = [t for t, _ in deleted_pairs]
        del_map = {t: d for t, d in deleted_pairs}
        self.undo_stack.append(UndoEntry(kind="delete", targets=targets, delete_ids=del_map))
        self.redo_stack.clear()

    def build_undo_ops(self) -> list[Operation]:
        if not self.undo_stack:
            return []
        entry = self.undo_stack.pop()
        ops: list[Operation] = []
        if entry.kind == "insert":
            entry.delete_ids = {}
            for tid in entry.targets:
                did = self.clock.tick()
                entry.delete_ids[tid] = did
                ops.append(DeleteOp(op_id=did, target=tid))
        else:
            for tid in entry.targets:
                did = entry.delete_ids.get(tid)
                cancels = frozenset({did}) if did is not None else frozenset()
                rid = self.clock.tick()
                ops.append(ReviveOp(op_id=rid, target=tid, cancels=cancels))
        self.redo_stack.append(entry)
        return ops

    def build_redo_ops(self) -> list[Operation]:
        if not self.redo_stack:
            return []
        entry = self.redo_stack.pop()
        ops: list[Operation] = []
        if entry.kind == "insert":
            for tid in entry.targets:
                did = entry.delete_ids.get(tid)
                cancels = frozenset({did}) if did is not None else frozenset()
                rid = self.clock.tick()
                ops.append(ReviveOp(op_id=rid, target=tid, cancels=cancels))
        else:
            entry.delete_ids = {}
            for tid in entry.targets:
                did = self.clock.tick()
                entry.delete_ids[tid] = did
                ops.append(DeleteOp(op_id=did, target=tid))
        self.undo_stack.append(entry)
        return ops
EOF
