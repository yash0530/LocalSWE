"""Consumer group coordination, fenced offset commits, and polling."""

from __future__ import annotations

from dataclasses import dataclass, field

from .log import PartitionLog
from .offsets import OffsetStore
from .rebalance import CooperativeRebalancer, RebalancePlan
from .records import Record, StaleGenerationError, TopicPartition


@dataclass
class ConsumerMember:
    member_id: str
    generation_id: int = 0
    assigned_partitions: set[TopicPartition] = field(default_factory=set)
    local_positions: dict[TopicPartition, int] = field(default_factory=dict)


class ConsumerGroup:
    """Manages members, cooperative rebalances, polling, and fenced commits."""

    def __init__(
        self,
        group_id: str,
        logs: dict[TopicPartition, PartitionLog],
        offsets: OffsetStore,
        rebalancer: CooperativeRebalancer,
    ) -> None:
        self.group_id = group_id
        self._logs = logs
        self._offsets = offsets
        self._rebalancer = rebalancer
        self.members: dict[str, ConsumerMember] = {}

    @property
    def generation_id(self) -> int:
        return self._rebalancer.get_group(self.group_id).generation_id

    def join(self, member_id: str, topics: list[str] | None = None) -> RebalancePlan:
        """Add ``member_id`` and run a cooperative rebalance."""
        self.members.setdefault(member_id, ConsumerMember(member_id=member_id))
        return self._trigger_rebalance(topics)

    def leave(self, member_id: str, topics: list[str] | None = None) -> RebalancePlan:
        """Remove ``member_id`` and run a cooperative rebalance."""
        self.members.pop(member_id, None)
        return self._trigger_rebalance(topics)

    def _trigger_rebalance(self, topics: list[str] | None = None) -> RebalancePlan:
        if topics is None:
            parts = sorted(self._logs.keys())
        else:
            topic_set = set(topics)
            parts = sorted(tp for tp in self._logs if tp.topic in topic_set)
        plan = self._rebalancer.rebalance(self.group_id, list(self.members.keys()), parts)

        for mid, member in self.members.items():
            for tp in plan.revoked.get(mid, []):
                member.assigned_partitions.discard(tp)
                member.local_positions.pop(tp, None)
            for tp in plan.assigned.get(mid, []):
                member.assigned_partitions.add(tp)
                member.local_positions[tp] = self._offsets.fetch_offset(self.group_id, tp, default=0)
            member.generation_id = plan.generation_id
        return plan

    def poll(self, member_id: str, max_records: int = 100) -> dict[TopicPartition, list[Record]]:
        """Poll records from partitions currently owned by ``member_id``."""
        member = self.members[member_id]
        group = self._rebalancer.get_group(self.group_id)
        out: dict[TopicPartition, list[Record]] = {}
        remaining = max_records
        for tp in sorted(member.assigned_partitions):
            if remaining <= 0:
                break
            if group.assignments.get(tp) != member_id:
                continue
            pos = member.local_positions.get(
                tp, self._offsets.fetch_offset(self.group_id, tp, default=0)
            )
            recs = self._logs[tp].read_from(pos, max_records=remaining)
            if recs:
                out[tp] = recs
                member.local_positions[tp] = recs[-1].offset + 1
                remaining -= len(recs)
        return out

    def commit(
        self,
        member_id: str,
        tp: TopicPartition,
        offset: int,
        *,
        generation_id: int | None = None,
    ) -> None:
        """Commit ``offset`` (next offset to read) with generation & ownership fencing."""
        member = self.members.get(member_id)
        gen = generation_id if generation_id is not None else (member.generation_id if member else -1)
        self._rebalancer.validate_commit_fence(self.group_id, member_id, gen, tp)
        self._offsets.commit(self.group_id, tp, offset, gen, member_id)
        if member is not None and tp in member.assigned_partitions:
            member.local_positions[tp] = offset

    def committed_offset(self, tp: TopicPartition) -> int:
        return self._offsets.fetch_offset(self.group_id, tp, default=0)
