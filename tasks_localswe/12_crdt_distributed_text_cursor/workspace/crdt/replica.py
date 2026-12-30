from __future__ import annotations

from collections.abc import Iterable
from typing import Literal

from .clock import LamportClock, OpId, VectorClock
from .cursors import Anchor, Selection, anchor_from_index, resolve_anchor, resolve_selection
from .fugue import DeleteOp, FugueTree, InsertOp, Operation
from .undo import UndoManager


class Replica:
    def __init__(self, replica_id: str) -> None:
        self.replica_id = replica_id
        self.clock = LamportClock(replica_id)
        self.vclock = VectorClock()
        self.tree = FugueTree()
        self.undo_manager = UndoManager(self.clock)
        self._log: dict[OpId, Operation] = {}
        self._cursors: dict[str, Anchor] = {}
        self._selections: dict[str, Selection] = {}

    @property
    def text(self) -> str:
        return self.tree.text()

    def __len__(self) -> int:
        return len(self.tree)

    @property
    def pending_count(self) -> int:
        return self.tree.pending_count

    @property
    def can_undo(self) -> bool:
        return self.undo_manager.can_undo

    @property
    def can_redo(self) -> bool:
        return self.undo_manager.can_redo

    def insert(self, index: int, text: str) -> list[Operation]:
        if not text:
            return []
        cur_len = len(self.tree)
        if index < 0 or index > cur_len:
            raise IndexError(f"Insert index {index} out of range for length {cur_len}")
        ops: list[Operation] = []
        inserted_ids: list[OpId] = []
        pos = index
        for ch in text:
            parent, side = self.tree.choose_parent_and_side(pos)
            op_id = self.clock.tick()
            op = InsertOp(op_id=op_id, char=ch, parent=parent, side=side)
            self.apply(op)
            ops.append(op)
            inserted_ids.append(op_id)
            pos += 1
        self.undo_manager.record_insert(inserted_ids)
        return ops

    def delete(self, start: int, length: int = 1) -> list[Operation]:
        if length <= 0:
            return []
        vis = self.tree.visible_nodes()
        if start < 0 or start + length > len(vis):
            raise IndexError(f"Delete range [{start}, {start + length}) out of range for length {len(vis)}")
        targets = [vis[i].op_id for i in range(start, start + length)]
        ops: list[Operation] = []
        pairs: list[tuple[OpId, OpId]] = []
        for tid in targets:
            op_id = self.clock.tick()
            op = DeleteOp(op_id=op_id, target=tid)
            self.apply(op)
            ops.append(op)
            pairs.append((tid, op_id))
        self.undo_manager.record_delete(pairs)
        return ops

    def apply(self, op: Operation) -> bool:
        if op.op_id in self._log:
            return False
        self._log[op.op_id] = op
        self.clock.observe(op.op_id)
        self.vclock.update(op.op_id)
        return self.tree.apply(op)

    def apply_many(self, ops: Iterable[Operation]) -> int:
        count = 0
        for op in ops:
            if self.apply(op):
                count += 1
        return count

    def sync_state(self) -> list[Operation]:
        return list(self._log.values())

    def undo(self) -> list[Operation]:
        ops = self.undo_manager.build_undo_ops()
        for op in ops:
            self.apply(op)
        return ops

    def redo(self) -> list[Operation]:
        ops = self.undo_manager.build_redo_ops()
        for op in ops:
            self.apply(op)
        return ops

    def anchor_at(self, index: int, assoc: Literal["before", "after"] = "after") -> Anchor:
        return anchor_from_index(self.tree, index, assoc=assoc)

    def resolve_anchor(self, anchor: Anchor) -> int:
        return resolve_anchor(self.tree, anchor)

    def selection_at(
        self,
        start: int,
        end: int,
        anchor_assoc: Literal["before", "after"] = "after",
        head_assoc: Literal["before", "after"] = "after",
    ) -> Selection:
        return Selection(
            anchor=anchor_from_index(self.tree, start, assoc=anchor_assoc),
            head=anchor_from_index(self.tree, end, assoc=head_assoc),
        )

    def resolve_selection(self, selection: Selection) -> tuple[int, int]:
        return resolve_selection(self.tree, selection)

    def set_cursor(self, name: str, index: int, assoc: Literal["before", "after"] = "after") -> Anchor:
        anchor = self.anchor_at(index, assoc=assoc)
        self._cursors[name] = anchor
        return anchor

    def get_cursor(self, name: str) -> int:
        return self.resolve_anchor(self._cursors[name])

    def set_selection(
        self,
        name: str,
        start: int,
        end: int,
        anchor_assoc: Literal["before", "after"] = "after",
        head_assoc: Literal["before", "after"] = "after",
    ) -> Selection:
        sel = self.selection_at(start, end, anchor_assoc=anchor_assoc, head_assoc=head_assoc)
        self._selections[name] = sel
        return sel

    def get_selection(self, name: str) -> tuple[int, int]:
        return self.resolve_selection(self._selections[name])
