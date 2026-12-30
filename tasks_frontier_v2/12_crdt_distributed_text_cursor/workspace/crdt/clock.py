from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class OpId:
    replica_id: str
    counter: int

    def _sort_key(self) -> tuple[str, str]:
        return (self.replica_id, str(self.counter))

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
