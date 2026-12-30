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
    """Tracks local edit operations for undo/redo."""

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
                rid = self.clock.tick()
                ops.append(ReviveOp(op_id=rid, target=tid, cancels=frozenset()))
        self.redo_stack.append(entry)
        return ops

    def build_redo_ops(self) -> list[Operation]:
        if not self.redo_stack:
            return []
        entry = self.redo_stack.pop()
        ops: list[Operation] = []
        if entry.kind == "insert":
            for tid in entry.targets:
                rid = self.clock.tick()
                ops.append(ReviveOp(op_id=rid, target=tid, cancels=frozenset()))
        else:
            entry.delete_ids = {}
            for tid in entry.targets:
                did = self.clock.tick()
                entry.delete_ids[tid] = did
                ops.append(DeleteOp(op_id=did, target=tid))
        self.undo_stack.append(entry)
        return ops
