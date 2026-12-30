"""Hidden safety and liveness test suite for Raft consensus."""
from __future__ import annotations

import random

from raft import (
    AppendEntriesArgs,
    AppendEntriesReply,
    Cluster,
    LogEntry,
    Message,
    RaftLog,
    RaftNode,
    RequestVoteArgs,
    RequestVoteReply,
    Role,
    Storage,
)
from raft.types import PersistentState


def _make_node(
    nid: str,
    peers: list[str],
    term: int = 0,
    voted_for: str | None = None,
    entries: list[LogEntry] | None = None,
) -> RaftNode:
    st = Storage(PersistentState(current_term=term, voted_for=voted_for, log=entries or []))
    return RaftNode(nid, peers, storage=st, rng=random.Random(nid))


def test_log_up_to_date_term_before_length() -> None:
    """Section 5.4.1: higher last log term wins even if log is shorter."""
    log = RaftLog(
        [
            LogEntry(term=1, index=1, command=("set", "a", 1)),
            LogEntry(term=1, index=2, command=("set", "a", 2)),
            LogEntry(term=1, index=3, command=("set", "a", 3)),
        ]
    )
    # Candidate has shorter log (index 1) but higher term (2 > 1) -> MORE up-to-date
    assert log.is_candidate_up_to_date(candidate_last_index=1, candidate_last_term=2)
    # Candidate has longer log (index 10) but lower term (0 < 1) -> LESS up-to-date
    assert not log.is_candidate_up_to_date(candidate_last_index=10, candidate_last_term=0)
    # Equal term -> length decides
    assert log.is_candidate_up_to_date(candidate_last_index=3, candidate_last_term=1)
    assert log.is_candidate_up_to_date(candidate_last_index=4, candidate_last_term=1)
    assert not log.is_candidate_up_to_date(candidate_last_index=2, candidate_last_term=1)


def test_request_vote_log_up_to_date_enforcement() -> None:
    """Section 5.4.1: RequestVote rejects longer stale-term logs and grants shorter newer-term logs."""
    node = _make_node(
        "n1",
        ["n1", "n2", "n3"],
        term=2,
        entries=[
            LogEntry(term=2, index=1, command=("set", "a", 1)),
            LogEntry(term=2, index=2, command=("set", "a", 2)),
        ],
    )
    # Longer log with stale term 1 must be rejected
    replies = node.handle_message(
        Message("n2", "n1", RequestVoteArgs(term=3, candidate_id="n2", last_log_index=5, last_log_term=1))
    )
    assert any(isinstance(m.payload, RequestVoteReply) and not m.payload.vote_granted for m in replies)
    # Shorter log with higher term 3 must be granted
    replies2 = node.handle_message(
        Message("n3", "n1", RequestVoteArgs(term=3, candidate_id="n3", last_log_index=1, last_log_term=3))
    )
    assert any(isinstance(m.payload, RequestVoteReply) and m.payload.vote_granted for m in replies2)


def test_figure8_no_direct_commit_of_previous_term_entry() -> None:
    """Section 5.4.2 / Figure 8: leader must NOT commit previous-term entries by counting replicas."""
    peers = ["n1", "n2", "n3", "n4", "n5"]
    # n1 was leader in term 2, appended entry (index=1, term=2) on n1 and n2 only.
    e_t2 = LogEntry(term=2, index=1, command=("set", "k", "old"))
    n1 = _make_node("n1", peers, term=4, voted_for="n1", entries=[e_t2])
    # Force n1 to be leader in term 4 with no term-4 entry yet.
    n1.role = Role.LEADER
    n1.leader_id = "n1"
    n1.next_index = {p: 2 for p in n1.peers}
    n1.match_index = {p: 0 for p in n1.peers}

    # n2 and n3 acknowledge index 1 (term 2) — now a majority (n1, n2, n3) has index 1!
    n1.handle_message(Message("n2", "n1", AppendEntriesReply(term=4, success=True, match_index=1)))
    n1.handle_message(Message("n3", "n1", AppendEntriesReply(term=4, success=True, match_index=1)))
    # MUST NOT commit index 1 because entry 1 is from term 2 < current_term 4!
    assert n1.commit_index == 0, f"Figure 8 violation: committed old-term entry directly (commit_index={n1.commit_index})"

    # Once a current-term (term 4) entry at index 2 is replicated to a majority, both 1 and 2 commit!
    e_t4 = n1.propose(("set", "k", "new"))
    assert e_t4 is not None and e_t4.index == 2 and e_t4.term == 4
    n1.handle_message(Message("n2", "n1", AppendEntriesReply(term=4, success=True, match_index=2)))
    n1.handle_message(Message("n3", "n1", AppendEntriesReply(term=4, success=True, match_index=2)))
    assert n1.commit_index == 2


def test_append_entries_no_truncate_matching_prefix() -> None:
    """Delayed/reordered matching AppendEntries must not truncate a follower's suffix."""
    entries = [
        LogEntry(term=1, index=1, command=("set", "a", 1)),
        LogEntry(term=1, index=2, command=("set", "b", 2)),
        LogEntry(term=2, index=3, command=("set", "c", 3)),
        LogEntry(term=2, index=4, command=("set", "d", 4)),
    ]
    node = _make_node("n1", ["n1", "n2", "n3"], term=2, entries=entries)

    # Delayed/reordered AppendEntries covering only indices 1..2 with matching terms
    replies = node.handle_message(
        Message(
            "n2",
            "n1",
            AppendEntriesArgs(
                term=2,
                leader_id="n2",
                prev_log_index=0,
                prev_log_term=0,
                entries=(entries[0], entries[1]),
                leader_commit=1,
            ),
        )
    )
    assert any(isinstance(m.payload, AppendEntriesReply) and m.payload.success for m in replies)
    # Must NOT have truncated indices 3 and 4
    assert node.log.last_index == 4
    assert node.log.entry_at(3) == entries[2]
    assert node.log.entry_at(4) == entries[3]
    assert node.commit_index == 1


def test_append_entries_commit_index_clamped_to_last_new_entry() -> None:
    """Figure 2 rule 5: conflicting entry truncates suffix and commitIndex clamps to last new entry."""
    entries = [
        LogEntry(term=1, index=1, command=("set", "a", 1)),
        LogEntry(term=1, index=2, command=("set", "b", 2)),
        LogEntry(term=2, index=3, command=("set", "c", 3)),
        LogEntry(term=2, index=4, command=("set", "d", 4)),
    ]
    node = _make_node("n1", ["n1", "n2", "n3"], term=2, entries=entries)

    # Conflicting AppendEntries at index 3 (prev=2, term=1) with leader_commit=10
    conflict_entry = LogEntry(term=3, index=3, command=("set", "c", 99))
    replies2 = node.handle_message(
        Message(
            "n2",
            "n1",
            AppendEntriesArgs(
                term=3,
                leader_id="n2",
                prev_log_index=2,
                prev_log_term=1,
                entries=(conflict_entry,),
                leader_commit=10,
            ),
        )
    )
    assert any(isinstance(m.payload, AppendEntriesReply) and m.payload.success for m in replies2)
    assert node.log.last_index == 3
    assert node.log.entry_at(3) == conflict_entry
    assert node.commit_index == 3

    # Heartbeat with stale prev_log_index=2 and leader_commit=10 on a follower with conflicting suffix
    node2 = _make_node(
        "n1",
        ["n1", "n2", "n3"],
        term=3,
        entries=[
            LogEntry(term=1, index=1, command=("set", "a", 1)),
            LogEntry(term=1, index=2, command=("set", "b", 2)),
            LogEntry(term=2, index=3, command=("set", "bad", 999)),
        ],
    )
    node2.handle_message(
        Message(
            "n2",
            "n1",
            AppendEntriesArgs(
                term=3,
                leader_id="n2",
                prev_log_index=2,
                prev_log_term=1,
                entries=(),
                leader_commit=10,
            ),
        )
    )
    # Figure 2 rule 5: commitIndex = min(leaderCommit, index of last new entry = prev_log_index + 0 = 2)
    assert node2.commit_index == 2, f"Overshot commit_index past last new entry: {node2.commit_index}"


def test_vote_persistence_prevents_double_vote_after_restart() -> None:
    """Granting a vote must persist voted_for before replying so crash/restart cannot double-vote."""
    node = _make_node("n1", ["n1", "n2", "n3"], term=1)
    r1 = node.handle_message(
        Message("n2", "n1", RequestVoteArgs(term=1, candidate_id="n2", last_log_index=0, last_log_term=0))
    )
    assert any(isinstance(m.payload, RequestVoteReply) and m.payload.vote_granted for m in r1)
    assert node.storage.load().voted_for == "n2"
    assert node.storage.load().current_term == 1

    node.crash()
    node.restart()
    assert node.voted_for == "n2"
    assert node.current_term == 1

    r2 = node.handle_message(
        Message("n3", "n1", RequestVoteArgs(term=1, candidate_id="n3", last_log_index=0, last_log_term=0))
    )
    assert any(isinstance(m.payload, RequestVoteReply) and not m.payload.vote_granted for m in r2)


def test_higher_term_request_vote_reply_steps_down_and_persists() -> None:
    """Higher-term RequestVoteReply must step down candidate, reset voted_for, and persist."""
    cand = _make_node("n1", ["n1", "n2", "n3"], term=2, voted_for="n1")
    cand.role = Role.CANDIDATE
    cand.handle_message(Message("n2", "n1", RequestVoteReply(term=5, vote_granted=False)))
    assert cand.role == Role.FOLLOWER
    assert cand.current_term == 5
    assert cand.voted_for is None
    assert cand.storage.load().current_term == 5
    assert cand.storage.load().voted_for is None


def test_higher_term_append_entries_reply_steps_down_and_persists() -> None:
    """Higher-term AppendEntriesReply must step down leader, reset voted_for, and persist."""
    ldr = _make_node("n1", ["n1", "n2", "n3"], term=3, voted_for="n1")
    ldr.role = Role.LEADER
    ldr.leader_id = "n1"
    ldr.handle_message(Message("n2", "n1", AppendEntriesReply(term=7, success=False, match_index=0)))
    assert ldr.role == Role.FOLLOWER
    assert ldr.current_term == 7
    assert ldr.voted_for is None
    assert ldr.storage.load().current_term == 7
    assert ldr.storage.load().voted_for is None


class SafetyMonitor:
    """Monitors all 5 Raft safety invariants continuously across a cluster execution."""

    def __init__(self, cluster: Cluster) -> None:
        self.cluster = cluster
        self.leaders_by_term: dict[int, set[str]] = {}
        self.committed_by_index: dict[int, LogEntry] = {}
        self.applied_by_index: dict[int, LogEntry] = {}
        # Track leader logs per (term, node_id) to check Leader Append-Only
        self.leader_log_snapshot: dict[tuple[int, str], list[LogEntry]] = {}

    def check(self) -> None:
        nodes = list(self.cluster.nodes.values())
        # 1. Election Safety & Leader Append-Only
        for n in nodes:
            if n.crashed:
                continue
            if n.role == Role.LEADER:
                term = n.current_term
                leaders = self.leaders_by_term.setdefault(term, set())
                leaders.add(n.node_id)
                assert len(leaders) == 1, (
                    f"Election Safety violated in term {term}: leaders={leaders}"
                )

                # Leader Append-Only
                entries = n.log.entries_list()
                key = (term, n.node_id)
                prev = self.leader_log_snapshot.get(key)
                if prev is not None:
                    assert len(entries) >= len(prev), (
                        f"Leader Append-Only violated: {n.node_id} term {term} shrank {len(prev)} -> {len(entries)}"
                    )
                    assert entries[: len(prev)] == prev, (
                        f"Leader Append-Only violated: {n.node_id} term {term} mutated prefix"
                    )
                self.leader_log_snapshot[key] = entries

                # Leader Completeness: every committed entry from any earlier term must be in this leader's log
                for c_idx, c_entry in self.committed_by_index.items():
                    if c_entry.term < term:
                        mine = n.log.entry_at(c_idx)
                        assert mine == c_entry, (
                            f"Leader Completeness violated: leader {n.node_id} term {term} "
                            f"missing committed entry {c_entry!r}, has {mine!r}"
                        )

            # Record committed & applied entries
            for idx in range(1, n.commit_index + 1):
                entry = n.log.entry_at(idx)
                assert entry is not None, f"Node {n.node_id} commit_index {n.commit_index} past log {n.log.last_index}"
                prev_c = self.committed_by_index.get(idx)
                if prev_c is None:
                    self.committed_by_index[idx] = entry
                else:
                    assert prev_c == entry, (
                        f"Committed entry conflict at index {idx}: {prev_c!r} vs {entry!r} on {n.node_id}"
                    )

            for idx, entry in n.state_machine.applied.items():
                prev_a = self.applied_by_index.get(idx)
                if prev_a is None:
                    self.applied_by_index[idx] = entry
                else:
                    assert prev_a == entry, (
                        f"State Machine Safety violated at index {idx}: {prev_a!r} vs {entry!r} on {n.node_id}"
                    )

        # 2. Log Matching across all pairs of non-crashed nodes
        live = [n for n in nodes if not n.crashed]
        for i in range(len(live)):
            for j in range(i + 1, len(live)):
                a, b = live[i], live[j]
                limit = min(a.log.last_index, b.log.last_index)
                for idx in range(limit, 0, -1):
                    ea, eb = a.log.entry_at(idx), b.log.entry_at(idx)
                    if ea is not None and eb is not None and ea.term == eb.term:
                        assert a.log.entries_list()[:idx] == b.log.entries_list()[:idx], (
                            f"Log Matching violated between {a.node_id} and {b.node_id} at index {idx}"
                        )
                        break


def _run_fault_seed(seed: int, n_nodes: int) -> None:
    rng = random.Random(seed)
    ids = [f"n{i}" for i in range(1, n_nodes + 1)]
    cluster = Cluster(
        ids,
        seed=seed,
        election_timeout_range=(6, 12),
        heartbeat_interval=2,
    )
    cluster.network.drop_rate = rng.choice([0.0, 0.1, 0.15, 0.2])
    cluster.network.duplicate_rate = rng.choice([0.0, 0.1, 0.15])
    cluster.network.max_delay = rng.choice([0, 2, 4, 6])

    monitor = SafetyMonitor(cluster)
    cmd_counter = 0

    def on_deliver(_node: RaftNode, _msg: Message) -> None:
        monitor.check()

    # Track commands that were applied on any node (guaranteed committed)
    for t in range(160):
        # Periodic fault injection
        if t % 18 == 0:
            action = rng.random()
            if action < 0.35:
                # Random partition into 2 (or 3 for 5-node) groups
                shuffled = list(ids)
                rng.shuffle(shuffled)
                split = rng.randint(1, n_nodes - 1)
                cluster.network.partition([set(shuffled[:split]), set(shuffled[split:])])
            elif action < 0.55:
                # Asymmetric link block
                a, b = rng.sample(ids, 2)
                cluster.network.block(a, b, symmetric=False)
            elif action < 0.70:
                cluster.network.heal()
            elif action < 0.85:
                # Crash a random live node (or leader)
                live_ids = [nid for nid in ids if not cluster.nodes[nid].crashed]
                if len(live_ids) > 1:
                    victim = rng.choice(live_ids)
                    cluster.crash(victim)
            else:
                # Restart a crashed node
                dead_ids = [nid for nid in ids if cluster.nodes[nid].crashed]
                if dead_ids:
                    cluster.restart(rng.choice(dead_ids))

        # Occasionally propose client commands on any active leader
        if t % 7 == 0:
            for ldr in cluster.active_leaders():
                if rng.random() < 0.65:
                    cmd_counter += 1
                    key = f"k{rng.randint(1, 4)}"
                    ldr.propose(("set", key, cmd_counter))
                    cluster.network.send_all(ldr.drain_outbox())

        cluster.step(on_deliver=on_deliver)
        monitor.check()

    # Heal all faults, restart all nodes, and flush stale state/in-flight messages
    cluster.network.clear_faults()
    for nid in ids:
        if cluster.nodes[nid].crashed:
            cluster.restart(nid)

    # Allow stale minority leaders to step down and a legitimate leader to stabilize
    cluster.run_ticks(30, on_deliver=on_deliver)
    leader = cluster.wait_for_leader(max_ticks=150, on_deliver=on_deliver)
    assert leader is not None, f"Seed {seed}: no leader elected after heal"

    # Propose a fresh command in the stable term (retry like a client if leader changes)
    final_val = cmd_counter + 1000
    applied = False
    for _ in range(5):
        ldr = cluster.wait_for_leader(max_ticks=100, on_deliver=on_deliver)
        assert ldr is not None, f"Seed {seed}: no leader elected after heal"
        if cluster.propose(("set", "__healed__", final_val)) is not None:
            cluster.run_ticks(80, on_deliver=on_deliver)
            monitor.check()
            cur = cluster.leader()
            if cur is not None and cur.state_machine.snapshot().get("__healed__") == final_val:
                applied = True
                break
    assert applied, f"Seed {seed}: healed command not applied"
    cluster.run_ticks(40, on_deliver=on_deliver)
    monitor.check()

    # Verify single leader and identical converged state machines across all nodes
    leaders = cluster.active_leaders()
    assert len(leaders) == 1, f"Seed {seed}: expected 1 leader after heal, got {len(leaders)}"
    leader = leaders[0]
    assert leader.state_machine.snapshot().get("__healed__") == final_val, (
        f"Seed {seed}: healed command not applied"
    )
    expected_snapshot = leader.state_machine.snapshot()
    for n in cluster.nodes.values():
        assert n.commit_index == leader.commit_index, (
            f"Seed {seed}: node {n.node_id} commit_index {n.commit_index} != leader {leader.commit_index}"
        )
        assert n.last_applied == n.commit_index, (
            f"Seed {seed}: node {n.node_id} last_applied {n.last_applied} != commit_index {n.commit_index}"
        )
        assert n.state_machine.snapshot() == expected_snapshot, (
            f"Seed {seed}: node {n.node_id} state diverged from leader"
        )


def test_fault_injection_3_node_100_seeds() -> None:
    """100-seed 3-node partition/crash/restart/reorder/duplicate simulator."""
    for seed in range(0, 200, 2):
        _run_fault_seed(seed, 3)


def test_fault_injection_5_node_100_seeds() -> None:
    """100-seed 5-node partition/crash/restart/reorder/duplicate simulator."""
    for seed in range(1, 200, 2):
        _run_fault_seed(seed, 5)
