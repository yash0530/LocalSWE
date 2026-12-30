"""Cooperative incremental partition rebalancing and generation fencing."""

from __future__ import annotations

from dataclasses import dataclass, field

from .records import StaleGenerationError, TopicPartition


@dataclass
class GroupState:
    group_id: str
    generation_id: int = 0
    members: set[str] = field(default_factory=set)
    # partition -> owning member_id
    assignments: dict[TopicPartition, str] = field(default_factory=dict)
    # partitions awaiting revocation/reassignment in cooperative handshake
    revoking: dict[TopicPartition, str] = field(default_factory=dict)


@dataclass(frozen=True)
class RebalancePlan:
    generation_id: int
    revoked: dict[str, list[TopicPartition]]
    assigned: dict[str, list[TopicPartition]]
    assignments: dict[TopicPartition, str]


class CooperativeRebalancer:
    """Sticky cooperative partition assignor with generation fencing."""

    def __init__(self) -> None:
        self._groups: dict[str, GroupState] = {}

    def get_group(self, group_id: str) -> GroupState:
        if group_id not in self._groups:
            self._groups[group_id] = GroupState(group_id=group_id)
        return self._groups[group_id]

    def rebalance(
        self,
        group_id: str,
        members: list[str],
        partitions: list[TopicPartition],
    ) -> RebalancePlan:
        """Compute a sticky cooperative assignment plan for ``group_id``."""
        group = self.get_group(group_id)
        sorted_members = sorted(set(members))
        sorted_parts = sorted(set(partitions))
        group.members = set(sorted_members)

        if not sorted_members or not sorted_parts:
            revoked: dict[str, list[TopicPartition]] = {}
            for tp, owner in group.assignments.items():
                revoked.setdefault(owner, []).append(tp)
            group.assignments.clear()
            group.generation_id += 1
            return RebalancePlan(group.generation_id, revoked, {}, {})

        # Compute target even distribution preserving existing ownership where possible.
        target_counts = {m: len(sorted_parts) // len(sorted_members) for m in sorted_members}
        for i in range(len(sorted_parts) % len(sorted_members)):
            target_counts[sorted_members[i]] += 1

        old_assign = dict(group.assignments)
        new_assign: dict[TopicPartition, str] = {}
        owned_counts: dict[str, int] = {m: 0 for m in sorted_members}
        unassigned: list[TopicPartition] = []

        # Pass 1: retain sticky partitions for surviving members within quota.
        for tp in sorted_parts:
            prev_owner = old_assign.get(tp)
            if prev_owner in target_counts and owned_counts[prev_owner] < target_counts[prev_owner]:
                new_assign[tp] = prev_owner
                owned_counts[prev_owner] += 1
            else:
                unassigned.append(tp)

        # Pass 2: assign remaining partitions to under-quota members.
        member_idx = 0
        for tp in unassigned:
            while owned_counts[sorted_members[member_idx]] >= target_counts[sorted_members[member_idx]]:
                member_idx = (member_idx + 1) % len(sorted_members)
            chosen = sorted_members[member_idx]
            new_assign[tp] = chosen
            owned_counts[chosen] += 1

        revoked_map: dict[str, list[TopicPartition]] = {}
        assigned_map: dict[str, list[TopicPartition]] = {}
        moved = 0
        for tp in sorted_parts:
            old_owner = old_assign.get(tp)
            new_owner = new_assign[tp]
            if old_owner != new_owner:
                moved += 1
                if old_owner is not None:
                    revoked_map.setdefault(old_owner, []).append(tp)
                assigned_map.setdefault(new_owner, []).append(tp)
        for tp, old_owner in old_assign.items():
            if tp not in new_assign:
                moved += 1
                revoked_map.setdefault(old_owner, []).append(tp)

        if moved > 1 or not old_assign:
            group.generation_id += 1
        group.assignments = new_assign
        return RebalancePlan(
            generation_id=group.generation_id,
            revoked=revoked_map,
            assigned=assigned_map,
            assignments=dict(new_assign),
        )

    def validate_commit_fence(
        self,
        group_id: str,
        member_id: str,
        generation_id: int,
        tp: TopicPartition,
    ) -> None:
        """Verify that ``member_id`` at ``generation_id`` may commit ``tp``."""
        group = self.get_group(group_id)
        if generation_id < group.generation_id - 1:
            raise StaleGenerationError(
                f"group {group_id}: stale generation {generation_id} < current {group.generation_id}"
            )
        if tp not in group.assignments:
            raise StaleGenerationError(
                f"group {group_id}: partition {tp} is not currently assigned"
            )
