"""Consumer group offset storage with generation metadata."""

from __future__ import annotations

from dataclasses import dataclass

from .records import TopicPartition


@dataclass(frozen=True)
class CommittedOffset:
    offset: int
    generation_id: int
    member_id: str
    metadata: str = ""


class OffsetStore:
    """Stores committed next-to-read offsets per ``(group_id, topic, partition)``."""

    def __init__(self) -> None:
        self._offsets: dict[tuple[str, TopicPartition], CommittedOffset] = {}

    def commit(
        self,
        group_id: str,
        tp: TopicPartition,
        offset: int,
        generation_id: int,
        member_id: str,
        metadata: str = "",
    ) -> CommittedOffset:
        if offset < 0:
            raise ValueError(f"offset must be non-negative, got {offset}")
        entry = CommittedOffset(
            offset=offset,
            generation_id=generation_id,
            member_id=member_id,
            metadata=metadata,
        )
        self._offsets[(group_id, tp)] = entry
        return entry

    def fetch(self, group_id: str, tp: TopicPartition) -> CommittedOffset | None:
        return self._offsets.get((group_id, tp))

    def fetch_offset(self, group_id: str, tp: TopicPartition, default: int = 0) -> int:
        entry = self._offsets.get((group_id, tp))
        return entry.offset if entry is not None else default

    def all_for_group(self, group_id: str) -> dict[TopicPartition, CommittedOffset]:
        return {tp: val for (gid, tp), val in self._offsets.items() if gid == group_id}
