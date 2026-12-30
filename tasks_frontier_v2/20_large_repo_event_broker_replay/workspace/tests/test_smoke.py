"""Smoke tests covering basic produce/consume, clean restart, and happy-path outbox."""

from pathlib import Path

from broker import BrokerCluster, TopicPartition


def test_basic_produce_consume_and_restart(tmp_path: Path) -> None:
    cluster = BrokerCluster(tmp_path / "broker", max_segment_bytes=4096, index_interval_bytes=0)
    cluster.create_topic("orders", num_partitions=2)
    prod = cluster.create_producer()
    for i in range(6):
        prod.send("orders", f"k{i}".encode(), f"v{i}".encode(), timestamp_ms=100 + i)

    reopened = BrokerCluster(tmp_path / "broker", max_segment_bytes=4096, index_interval_bytes=0)
    reopened.create_topic("orders", num_partitions=2)
    reports = reopened.recover_all()
    assert all(r.status == "clean" for reps in reports.values() for r in reps)

    total = sum(len(log.read_all()) for log in reopened.logs.values())
    assert total == 6


def test_single_segment_compaction_overwrites(tmp_path: Path) -> None:
    cluster = BrokerCluster(tmp_path / "compact", max_segment_bytes=128, index_interval_bytes=0)
    cluster.create_topic("users", num_partitions=1)
    prod = cluster.create_producer()
    prod.send("users", b"alice", b"v1", partition=0, timestamp_ms=10)
    prod.send("users", b"bob", b"v1", partition=0, timestamp_ms=20)
    prod.send("users", b"alice", b"v2", partition=0, timestamp_ms=30)
    log = cluster.get_log("users", 0)
    log.roll_segment()
    prod.send("users", b"charlie", b"v1", partition=0, timestamp_ms=40)

    cluster.compact_all(now_ms=100)
    assert log.latest_state() == {b"alice": b"v2", b"bob": b"v1", b"charlie": b"v1"}


def test_consumer_group_basic_poll_and_commit(tmp_path: Path) -> None:
    cluster = BrokerCluster(tmp_path / "cg", max_segment_bytes=4096, index_interval_bytes=0)
    cluster.create_topic("events", num_partitions=1)
    prod = cluster.create_producer()
    for i in range(4):
        prod.send("events", b"k", f"e{i}".encode(), partition=0, timestamp_ms=i)

    cg = cluster.create_consumer_group("g1")
    cg.join("c1", topics=["events"])
    tp = TopicPartition("events", 0)
    batch = cg.poll("c1", max_records=2)
    assert [r.value for r in batch[tp]] == [b"e0", b"e1"]
    cg.commit("c1", tp, 2)
    assert cg.committed_offset(tp) == 2

    batch2 = cg.poll("c1", max_records=10)
    assert [r.value for r in batch2[tp]] == [b"e2", b"e3"]


def test_happy_path_outbox_drain(tmp_path: Path) -> None:
    cluster = BrokerCluster(tmp_path / "outbox", max_segment_bytes=4096, index_interval_bytes=0)
    cluster.create_topic("payments", num_partitions=1)
    prod = cluster.create_producer()
    outbox = cluster.create_outbox(prod)
    outbox.enqueue(entry_id="e1", topic="payments", partition_key=b"acct1", payload=b"p1", seq_num=1)
    outbox.enqueue(entry_id="e2", topic="payments", partition_key=b"acct1", payload=b"p2", seq_num=2)

    res = outbox.drain_due(now_ms=10)
    assert res == {"published": ["e1", "e2"], "retried": [], "dead_lettered": []}
    recs = cluster.get_log("payments", 0).read_all()
    assert [r.value for r in recs] == [b"p1", b"p2"]
