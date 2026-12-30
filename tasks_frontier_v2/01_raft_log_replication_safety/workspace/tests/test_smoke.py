"""Happy-path smoke tests for the Raft consensus cluster."""
from __future__ import annotations

from raft import Cluster, RaftLog, Role


def test_single_leader_election() -> None:
    cluster = Cluster(["n1", "n2", "n3"], seed=42)
    leader = cluster.wait_for_leader(max_ticks=150)
    assert leader is not None
    assert leader.role == Role.LEADER
    assert len(cluster.active_leaders()) == 1


def test_log_replication_and_commit_3_nodes() -> None:
    cluster = Cluster(["n1", "n2", "n3"], seed=7)
    leader = cluster.wait_for_leader(max_ticks=150)
    assert leader is not None

    commands = [
        ("set", "a", 1),
        ("set", "b", 2),
        ("cas", "a", 1, 10),
        ("del", "b"),
    ]
    for cmd in commands:
        entry = cluster.propose(cmd)
        assert entry is not None
        cluster.run_ticks(10)

    cluster.run_ticks(30)
    expected = {"a": 10}
    for node in cluster.nodes.values():
        assert node.state_machine.snapshot() == expected
        assert node.commit_index == node.last_applied


def test_log_replication_5_nodes() -> None:
    cluster = Cluster(["n1", "n2", "n3", "n4", "n5"], seed=11)
    leader = cluster.wait_for_leader(max_ticks=150)
    assert leader is not None

    for i in range(5):
        assert cluster.propose(("set", f"k{i}", i * 10)) is not None
        cluster.run_ticks(8)

    cluster.run_ticks(30)
    expected = {f"k{i}": i * 10 for i in range(5)}
    for node in cluster.nodes.values():
        assert node.state_machine.snapshot() == expected


def test_healthy_leader_failover() -> None:
    cluster = Cluster(["n1", "n2", "n3", "n4", "n5"], seed=23)
    leader = cluster.wait_for_leader(max_ticks=150)
    assert leader is not None
    old_id = leader.node_id

    assert cluster.propose(("set", "x", 1)) is not None
    cluster.run_ticks(20)

    cluster.crash(old_id)
    new_leader = cluster.wait_for_leader(max_ticks=150)
    assert new_leader is not None
    assert new_leader.node_id != old_id

    assert cluster.propose(("set", "y", 2)) is not None
    cluster.run_ticks(30)

    for nid, node in cluster.nodes.items():
        if nid == old_id:
            continue
        assert node.state_machine.snapshot() == {"x": 1, "y": 2}


def test_raft_log_basic_operations() -> None:
    log = RaftLog()
    assert log.last_index == 0
    assert log.last_term == 0
    assert log.matches(0, 0)

    e1 = log.append(1, ("set", "k", 1))
    e2 = log.append(1, ("set", "k", 2))
    assert e1.index == 1 and e2.index == 2
    assert log.last_index == 2
    assert log.term_at(1) == 1
    assert log.matches(1, 1)
    assert not log.matches(1, 2)
    assert log.slice_from(2) == (e2,)
    log.truncate_from(2)
    assert log.last_index == 1
