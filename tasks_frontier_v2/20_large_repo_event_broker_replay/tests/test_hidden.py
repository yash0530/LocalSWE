"""Comprehensive hidden verification suite for partitioned log-compacted broker."""

from __future__ import annotations

import random
from pathlib import Path

import pytest

from broker import (
    BrokerCluster,
    CorruptRecordError,
    SparseOffsetIndex,
    StaleGenerationError,
    TopicPartition,
    recover_segment,
)
from broker.crc import FRAME_HEADER_SIZE, pack_frame


# ---------------------------------------------------------------------------
# 1. CRC32 partial-tail & corruption recovery (8 tests)
# ---------------------------------------------------------------------------


def test_recovery_crc_flip_preserves_last_valid_record(tmp_path: Path) -> None:
    cluster = BrokerCluster(tmp_path / "b", max_segment_bytes=4096, index_interval_bytes=64)
    cluster.create_topic("t", num_partitions=1)
    prod = cluster.create_producer()
    for i in range(5):
        prod.send("t", f"k{i}".encode(), f"val{i}".encode(), partition=0, timestamp_ms=100 + i)

    seg = cluster.get_log("t", 0).active_segment
    valid_size = seg.log_path.stat().st_size
    # Append a frame with a flipped bit in its payload (bad CRC)
    bad_frame = bytearray(pack_frame(b"corrupt_payload_bytes"))
    bad_frame[-1] ^= 0xFF
    with seg.log_path.open("ab") as fh:
        fh.write(bad_frame)

    reopened = BrokerCluster(tmp_path / "b", max_segment_bytes=4096, index_interval_bytes=64)
    reopened.create_topic("t", num_partitions=1)
    rep = reopened.recover_all()[TopicPartition("t", 0)][0]
    assert rep.status == "repaired_crc"
    assert rep.valid_records == 5
    assert rep.truncated_to_bytes == valid_size
    assert seg.log_path.stat().st_size == valid_size

    recs = reopened.get_log("t", 0).read_all()
    assert [r.value for r in recs] == [b"val0", b"val1", b"val2", b"val3", b"val4"]


def test_recovery_partial_header_truncates_tail_and_allows_append(tmp_path: Path) -> None:
    cluster = BrokerCluster(tmp_path / "b", max_segment_bytes=4096, index_interval_bytes=64)
    cluster.create_topic("t", num_partitions=1)
    prod = cluster.create_producer()
    for i in range(4):
        prod.send("t", b"k", f"v{i}".encode(), partition=0, timestamp_ms=i)

    seg = cluster.get_log("t", 0).active_segment
    good_size = seg.log_path.stat().st_size
    with seg.log_path.open("ab") as fh:
        fh.write(b"BRK")  # partial 3-byte header

    reopened = BrokerCluster(tmp_path / "b", max_segment_bytes=4096, index_interval_bytes=64)
    reopened.create_topic("t", num_partitions=1)
    rep = reopened.recover_all()[TopicPartition("t", 0)][0]
    assert rep.status == "repaired_truncated"
    assert rep.valid_records == 4
    assert rep.truncated_to_bytes == good_size
    assert seg.log_path.stat().st_size == good_size

    prod2 = reopened.create_producer()
    ack = prod2.send("t", b"k", b"v4_after", partition=0, timestamp_ms=99)
    assert ack.offset == 4
    assert [r.value for r in reopened.get_log("t", 0).read_all()] == [
        b"v0", b"v1", b"v2", b"v3", b"v4_after"
    ]


def test_recovery_partial_payload_truncates_tail(tmp_path: Path) -> None:
    cluster = BrokerCluster(tmp_path / "b", max_segment_bytes=4096, index_interval_bytes=64)
    cluster.create_topic("t", num_partitions=1)
    prod = cluster.create_producer()
    for i in range(3):
        prod.send("t", b"k", f"msg{i}".encode(), partition=0, timestamp_ms=i)

    seg = cluster.get_log("t", 0).active_segment
    good_size = seg.log_path.stat().st_size
    frame = pack_frame(b"x" * 100)
    with seg.log_path.open("ab") as fh:
        fh.write(frame[: FRAME_HEADER_SIZE + 25])

    reopened = BrokerCluster(tmp_path / "b", max_segment_bytes=4096, index_interval_bytes=64)
    reopened.create_topic("t", num_partitions=1)
    rep = reopened.recover_all()[TopicPartition("t", 0)][0]
    assert rep.valid_records == 3
    assert rep.truncated_to_bytes == good_size
    assert seg.log_path.stat().st_size == good_size

    reopened.create_producer().send("t", b"k", b"after", partition=0, timestamp_ms=10)
    assert [r.offset for r in reopened.get_log("t", 0).read_all()] == [0, 1, 2, 3]


def test_recovery_bad_magic_preserves_preceding_records(tmp_path: Path) -> None:
    cluster = BrokerCluster(tmp_path / "b", max_segment_bytes=4096, index_interval_bytes=64)
    cluster.create_topic("t", num_partitions=1)
    prod = cluster.create_producer()
    for i in range(6):
        prod.send("t", b"k", f"r{i}".encode(), partition=0, timestamp_ms=i)

    seg = cluster.get_log("t", 0).active_segment
    good_size = seg.log_path.stat().st_size
    with seg.log_path.open("ab") as fh:
        fh.write(b"NOPE" + b"\x00" * 32)

    rep = recover_segment(seg)
    assert rep.status == "repaired_magic"
    assert rep.valid_records == 6
    assert rep.truncated_to_bytes == good_size
    assert [r.value for r in seg.read_all()] == [f"r{i}".encode() for i in range(6)]


def test_recovery_single_valid_record_followed_by_bad_crc(tmp_path: Path) -> None:
    cluster = BrokerCluster(tmp_path / "b", max_segment_bytes=4096, index_interval_bytes=64)
    cluster.create_topic("t", num_partitions=1)
    cluster.create_producer().send("t", b"only", b"one", partition=0, timestamp_ms=1)
    seg = cluster.get_log("t", 0).active_segment
    good_size = seg.log_path.stat().st_size

    bad = bytearray(pack_frame(b"garbage"))
    bad[-1] ^= 0x0F
    with seg.log_path.open("ab") as fh:
        fh.write(bad)

    rep = recover_segment(seg)
    assert rep.valid_records == 1
    assert rep.truncated_to_bytes == good_size
    assert [r.value for r in seg.read_all()] == [b"one"]


def test_recovery_corrupt_first_record_truncates_to_zero(tmp_path: Path) -> None:
    cluster = BrokerCluster(tmp_path / "b", max_segment_bytes=4096, index_interval_bytes=64)
    cluster.create_topic("t", num_partitions=1)
    seg = cluster.get_log("t", 0).active_segment
    seg.log_path.write_bytes(b"BRK1\x01\x02\x03\x04\x00\x00\x00\x04TEST")

    rep = recover_segment(seg)
    assert rep.valid_records == 0
    assert rep.truncated_to_bytes == 0
    assert seg.log_path.stat().st_size == 0


def test_recovery_corrupt_middle_drops_tail_keeps_prefix(tmp_path: Path) -> None:
    cluster = BrokerCluster(tmp_path / "b", max_segment_bytes=4096, index_interval_bytes=64)
    cluster.create_topic("t", num_partitions=1)
    prod = cluster.create_producer()
    prod.send("t", b"k", b"v0", partition=0, timestamp_ms=0)
    prod.send("t", b"k", b"v1", partition=0, timestamp_ms=1)
    seg = cluster.get_log("t", 0).active_segment
    cut_pos = seg.log_path.stat().st_size
    prod.send("t", b"k", b"v2", partition=0, timestamp_ms=2)
    prod.send("t", b"k", b"v3", partition=0, timestamp_ms=3)

    data = bytearray(seg.log_path.read_bytes())
    data[cut_pos + FRAME_HEADER_SIZE + 1] ^= 0xAA  # corrupt record 2 payload
    seg.log_path.write_bytes(bytes(data))

    rep = recover_segment(seg)
    assert rep.valid_records == 2
    assert rep.truncated_to_bytes == cut_pos
    assert [r.value for r in seg.read_all()] == [b"v0", b"v1"]


def test_recovery_rebuilds_sparse_index_accurately(tmp_path: Path) -> None:
    cluster = BrokerCluster(tmp_path / "b", max_segment_bytes=8192, index_interval_bytes=120)
    cluster.create_topic("t", num_partitions=1)
    prod = cluster.create_producer()
    for i in range(15):
        prod.send("t", f"k{i}".encode(), f"payload_{i:04d}".encode(), partition=0, timestamp_ms=i)

    seg = cluster.get_log("t", 0).active_segment
    seg.index_path.unlink(missing_ok=True)
    with seg.log_path.open("ab") as fh:
        fh.write(pack_frame(b"truncated_later")[:10])

    reopened = BrokerCluster(tmp_path / "b", max_segment_bytes=8192, index_interval_bytes=120)
    reopened.create_topic("t", num_partitions=1)
    reopened.recover_all()
    log = reopened.get_log("t", 0)
    for start in range(15):
        got = log.read_from(start, max_records=3)
        assert [r.offset for r in got] == list(range(start, min(15, start + 3)))


# ---------------------------------------------------------------------------
# 2. Log compaction & tombstone retention (7 tests)
# ---------------------------------------------------------------------------


def test_compaction_retains_live_tombstone_within_retention(tmp_path: Path) -> None:
    cluster = BrokerCluster(tmp_path / "c", max_segment_bytes=4096, index_interval_bytes=128, delete_retention_ms=10_000)
    cluster.create_topic("users", num_partitions=1)
    prod = cluster.create_producer()
    prod.send("users", b"alice", b"alive", partition=0, timestamp_ms=1_000)
    prod.send("users", b"bob", b"alive", partition=0, timestamp_ms=1_500)
    prod.send("users", b"alice", None, partition=0, timestamp_ms=5_000)  # tombstone
    log = cluster.get_log("users", 0)
    log.roll_segment()

    stats = cluster.compactor.compact(log, now_ms=12_000)  # age=7000 < 10000
    assert stats.tombstones_retained == 1
    assert stats.tombstones_dropped == 0
    assert log.latest_state() == {b"bob": b"alive"}
    # Verify tombstone is physically retained in compacted segment
    recs = log.read_all()
    tombstones = [r for r in recs if r.key == b"alice" and r.is_tombstone]
    assert len(tombstones) == 1


def test_compaction_drops_expired_tombstone_when_no_older_live(tmp_path: Path) -> None:
    cluster = BrokerCluster(tmp_path / "c", max_segment_bytes=4096, index_interval_bytes=128, delete_retention_ms=10_000)
    cluster.create_topic("users", num_partitions=1)
    prod = cluster.create_producer()
    prod.send("users", b"alice", b"v1", partition=0, timestamp_ms=1_000)
    prod.send("users", b"alice", None, partition=0, timestamp_ms=2_000)
    prod.send("users", b"bob", b"v1", partition=0, timestamp_ms=2_500)
    log = cluster.get_log("users", 0)
    log.roll_segment()

    stats = cluster.compactor.compact(log, now_ms=20_000)  # age=18000 >= 10000
    assert stats.tombstones_dropped == 1
    assert stats.tombstones_retained == 0
    assert log.latest_state() == {b"bob": b"v1"}


def test_single_segment_compaction_does_not_resurrect_older_key(tmp_path: Path) -> None:
    cluster = BrokerCluster(tmp_path / "c", max_segment_bytes=4096, index_interval_bytes=128, delete_retention_ms=1_000)
    cluster.create_topic("items", num_partitions=1)
    prod = cluster.create_producer()
    # Segment 0: live key
    prod.send("items", b"sku1", b"in_stock", partition=0, timestamp_ms=100)
    prod.send("items", b"sku2", b"in_stock", partition=0, timestamp_ms=200)
    log = cluster.get_log("items", 0)
    log.roll_segment()

    # Segment 1: old tombstone (age >> delete_retention_ms!)
    prod.send("items", b"sku1", None, partition=0, timestamp_ms=300)
    log.roll_segment()

    # Compact ONLY segment 1 at now_ms=999_999 -> must NOT drop tombstone because seg 0 still has sku1!
    seg1 = log.segments[1]
    stats = cluster.compactor.compact_single_segment(log, seg1, now_ms=999_999)
    assert stats.tombstones_retained == 1
    assert stats.tombstones_dropped == 0
    assert log.latest_state() == {b"sku2": b"in_stock"}

    # Restart and confirm deleted key stays deleted!
    reopened = BrokerCluster(tmp_path / "c", max_segment_bytes=4096, index_interval_bytes=128, delete_retention_ms=1_000)
    reopened.create_topic("items", num_partitions=1)
    assert b"sku1" not in reopened.get_log("items", 0).latest_state()


def test_compaction_active_segment_live_vs_sealed_tombstone(tmp_path: Path) -> None:
    cluster = BrokerCluster(tmp_path / "c", max_segment_bytes=4096, index_interval_bytes=128, delete_retention_ms=5_000)
    cluster.create_topic("kv", num_partitions=1)
    prod = cluster.create_producer()
    prod.send("kv", b"k1", b"old", partition=0, timestamp_ms=100)
    log = cluster.get_log("kv", 0)
    log.roll_segment()
    prod.send("kv", b"k1", None, partition=0, timestamp_ms=200)
    log.roll_segment()
    prod.send("kv", b"k2", b"live", partition=0, timestamp_ms=300)

    cluster.compact_all(now_ms=1_000)
    assert log.latest_state() == {b"k2": b"live"}
    # Reopen from disk
    reopened = BrokerCluster(tmp_path / "c", max_segment_bytes=4096, index_interval_bytes=128, delete_retention_ms=5_000)
    reopened.create_topic("kv", num_partitions=1)
    assert reopened.get_log("kv", 0).latest_state() == {b"k2": b"live"}


def test_compaction_preserves_original_offsets_and_consumer_position(tmp_path: Path) -> None:
    cluster = BrokerCluster(tmp_path / "c", max_segment_bytes=4096, index_interval_bytes=64, delete_retention_ms=10_000)
    cluster.create_topic("kv", num_partitions=1)
    prod = cluster.create_producer()
    prod.send("kv", b"a", b"v0", partition=0, timestamp_ms=10)
    prod.send("kv", b"b", b"v1", partition=0, timestamp_ms=20)
    prod.send("kv", b"a", b"v2", partition=0, timestamp_ms=30)
    prod.send("kv", b"c", None, partition=0, timestamp_ms=40)
    log = cluster.get_log("kv", 0)
    log.roll_segment()
    prod.send("kv", b"d", b"v4", partition=0, timestamp_ms=50)

    cluster.compactor.compact(log, now_ms=100)
    recs = log.read_from(2)
    assert [(r.offset, r.key, r.value) for r in recs] == [
        (2, b"a", b"v2"),
        (3, b"c", None),
        (4, b"d", b"v4"),
    ]


def test_compaction_delete_then_reinsert_then_delete(tmp_path: Path) -> None:
    cluster = BrokerCluster(tmp_path / "c", max_segment_bytes=4096, index_interval_bytes=128, delete_retention_ms=5_000)
    cluster.create_topic("kv", num_partitions=1)
    prod = cluster.create_producer()
    prod.send("kv", b"x", b"v1", partition=0, timestamp_ms=10)
    prod.send("kv", b"x", None, partition=0, timestamp_ms=20)
    log = cluster.get_log("kv", 0)
    log.roll_segment()
    prod.send("kv", b"x", b"v2", partition=0, timestamp_ms=30)
    prod.send("kv", b"x", None, partition=0, timestamp_ms=40)
    log.roll_segment()

    cluster.compactor.compact(log, now_ms=1_000)
    assert log.latest_state() == {}
    tombstones = [r for r in log.read_all() if r.is_tombstone]
    assert len(tombstones) == 1
    assert tombstones[0].offset == 3


def test_single_segment_compaction_drops_expired_when_no_older_segment_has_key(tmp_path: Path) -> None:
    cluster = BrokerCluster(tmp_path / "c", max_segment_bytes=4096, index_interval_bytes=128, delete_retention_ms=1_000)
    cluster.create_topic("items", num_partitions=1)
    prod = cluster.create_producer()
    prod.send("items", b"other", b"v1", partition=0, timestamp_ms=100)
    log = cluster.get_log("items", 0)
    log.roll_segment()
    prod.send("items", b"gone", b"temp", partition=0, timestamp_ms=200)
    prod.send("items", b"gone", None, partition=0, timestamp_ms=300)
    log.roll_segment()

    stats = cluster.compactor.compact_single_segment(log, log.segments[1], now_ms=10_000)
    assert stats.tombstones_dropped == 1
    assert log.latest_state() == {b"other": b"v1"}


# ---------------------------------------------------------------------------
# 3. Consumer-group cooperative rebalance & fencing (7 tests)
# ---------------------------------------------------------------------------


def test_rebalance_single_partition_move_bumps_generation(tmp_path: Path) -> None:
    cluster = BrokerCluster(tmp_path / "r")
    cluster.create_topic("orders", num_partitions=2)
    cg = cluster.create_consumer_group("grp")
    p1 = cg.join("m1", topics=["orders"])
    gen1 = p1.generation_id
    p2 = cg.join("m2", topics=["orders"])
    # Moving 1 partition out of 2 MUST bump generation_id!
    assert p2.generation_id > gen1
    assert len(p2.assignments) == 2


def test_stale_generation_minus_one_commit_rejected(tmp_path: Path) -> None:
    cluster = BrokerCluster(tmp_path / "r")
    cluster.create_topic("orders", num_partitions=2)
    cg = cluster.create_consumer_group("grp")
    p1 = cg.join("m1", topics=["orders"])
    gen1 = p1.generation_id
    tp0 = TopicPartition("orders", 0)
    cg.commit("m1", tp0, 3)

    p2 = cg.join("m2", topics=["orders"])
    assert p2.generation_id == gen1 + 1
    # Stale commit at gen1 (current - 1) MUST be rejected!
    with pytest.raises(StaleGenerationError):
        cg.commit("m1", tp0, 1, generation_id=gen1)
    assert cg.committed_offset(tp0) == 3


def test_revoked_member_cannot_commit_with_current_generation(tmp_path: Path) -> None:
    cluster = BrokerCluster(tmp_path / "r")
    cluster.create_topic("orders", num_partitions=2)
    cg = cluster.create_consumer_group("grp")
    cg.join("m1", topics=["orders"])
    plan = cg.join("m2", topics=["orders"])
    moved_tp = next(iter(plan.revoked["m1"]))
    new_owner = plan.assignments[moved_tp]
    assert new_owner == "m2"

    # Even if revoked member guesses the current generation_id, ownership check must reject!
    with pytest.raises(StaleGenerationError):
        cg.commit("m1", moved_tp, 99, generation_id=plan.generation_id)

    cg.commit("m2", moved_tp, 5, generation_id=plan.generation_id)
    assert cg.committed_offset(moved_tp) == 5


def test_rebalance_new_owner_resumes_from_committed_offset(tmp_path: Path) -> None:
    cluster = BrokerCluster(tmp_path / "r")
    cluster.create_topic("events", num_partitions=2)
    prod = cluster.create_producer()
    for p in range(2):
        for i in range(6):
            prod.send("events", b"k", f"p{p}_{i}".encode(), partition=p, timestamp_ms=i)

    cg = cluster.create_consumer_group("grp")
    cg.join("m1", topics=["events"])
    tp0 = TopicPartition("events", 0)
    tp1 = TopicPartition("events", 1)
    cg.commit("m1", tp0, 4)
    cg.commit("m1", tp1, 2)

    plan = cg.join("m2", topics=["events"])
    owner_tp1 = plan.assignments[tp1]
    batch = cg.poll(owner_tp1, max_records=10)
    assert [r.offset for r in batch[tp1]] == [2, 3, 4, 5]


def test_departed_member_cannot_commit_stale_offset(tmp_path: Path) -> None:
    cluster = BrokerCluster(tmp_path / "r")
    cluster.create_topic("events", num_partitions=1)
    cg = cluster.create_consumer_group("grp")
    p1 = cg.join("m1", topics=["events"])
    tp = TopicPartition("events", 0)
    cg.commit("m1", tp, 7)

    p2 = cg.join("m2", topics=["events"])
    p3 = cg.leave("m1", topics=["events"])
    assert p3.generation_id > p2.generation_id
    with pytest.raises(StaleGenerationError):
        cg.commit("m1", tp, 2, generation_id=p1.generation_id)
    with pytest.raises(StaleGenerationError):
        cg.commit("m1", tp, 2, generation_id=p3.generation_id)
    assert cg.committed_offset(tp) == 7


def test_cooperative_rebalance_sticky_retains_unaffected_partitions(tmp_path: Path) -> None:
    cluster = BrokerCluster(tmp_path / "r")
    cluster.create_topic("events", num_partitions=4)
    cg = cluster.create_consumer_group("grp")
    cg.join("m1", topics=["events"])
    plan = cg.join("m2", topics=["events"])
    assert len(plan.revoked["m1"]) == 2
    assert len(plan.assigned["m2"]) == 2
    assert set(plan.assignments.values()) == {"m1", "m2"}


def test_rebalance_unassigned_partition_commit_rejected(tmp_path: Path) -> None:
    cluster = BrokerCluster(tmp_path / "r")
    cluster.create_topic("events", num_partitions=1)
    cg = cluster.create_consumer_group("grp")
    cg.join("m1", topics=["events"])
    with pytest.raises(StaleGenerationError):
        cg.commit("m1", TopicPartition("other", 0), 1)


# ---------------------------------------------------------------------------
# 4. Transactional outbox ordering & idempotent retry / DLQ (7 tests)
# ---------------------------------------------------------------------------


def test_outbox_retry_blocks_higher_seq_same_key_only(tmp_path: Path) -> None:
    cluster = BrokerCluster(tmp_path / "o")
    cluster.create_topic("tx", num_partitions=1)
    prod = cluster.create_producer()
    outbox = cluster.create_outbox(prod, max_retries=3, retry_backoff_ms=100)

    outbox.enqueue(entry_id="a1", topic="tx", partition_key=b"acctA", payload=b"A1", seq_num=1)
    outbox.enqueue(entry_id="a2", topic="tx", partition_key=b"acctA", payload=b"A2", seq_num=2)
    outbox.enqueue(entry_id="b1", topic="tx", partition_key=b"acctB", payload=b"B1", seq_num=1)

    fail_a1 = {"on": True}

    def hook(entry):
        if entry.entry_id == "a1" and fail_a1["on"]:
            fail_a1["on"] = False
            raise RuntimeError("transient outage")

    res1 = outbox.drain_due(now_ms=0, before_publish_hook=hook)
    assert "a1" in res1["retried"]
    assert "a2" not in res1["published"]  # head-of-line blocked!
    assert "b1" in res1["published"]      # other key not blocked!

    # Drain before backoff expires -> a2 must STILL not overtake a1
    res2 = outbox.drain_due(now_ms=50)
    assert res2["published"] == []

    # Drain once backoff expires -> a1 publishes BEFORE a2
    res3 = outbox.drain_due(now_ms=100)
    assert res3["published"] == ["a1", "a2"]

    acct_a_vals = [r.value for r in cluster.get_log("tx", 0).read_all() if r.key == b"acctA"]
    assert acct_a_vals == [b"A1", b"A2"]


def test_outbox_after_publish_failure_does_not_double_publish(tmp_path: Path) -> None:
    cluster = BrokerCluster(tmp_path / "o")
    cluster.create_topic("tx", num_partitions=1)
    prod = cluster.create_producer()
    outbox = cluster.create_outbox(prod, max_retries=3, retry_backoff_ms=10)
    outbox.enqueue(entry_id="e1", topic="tx", partition_key=b"k1", payload=b"once", seq_num=1)

    crash = {"once": True}

    def after_hook(entry):
        if crash["once"]:
            crash["once"] = False
            raise RuntimeError("db commit failed after broker ack")

    r1 = outbox.drain_due(now_ms=0, after_publish_hook=after_hook)
    assert r1["retried"] == ["e1"]
    r2 = outbox.drain_due(now_ms=10)
    assert r2["published"] == ["e1"]

    recs = cluster.get_log("tx", 0).read_all()
    assert len(recs) == 1
    assert recs[0].value == b"once"


def test_outbox_two_keys_same_seq_num_do_not_collide(tmp_path: Path) -> None:
    cluster = BrokerCluster(tmp_path / "o")
    cluster.create_topic("tx", num_partitions=1)
    prod = cluster.create_producer()
    outbox = cluster.create_outbox(prod)
    outbox.enqueue(entry_id="e_k1_1", topic="tx", partition_key=b"k1", payload=b"v1", seq_num=1)
    outbox.enqueue(entry_id="e_k2_1", topic="tx", partition_key=b"k2", payload=b"v2", seq_num=1)
    res = outbox.drain_due(now_ms=0)
    assert set(res["published"]) == {"e_k1_1", "e_k2_1"}
    recs = cluster.get_log("tx", 0).read_all()
    assert {r.key: r.value for r in recs} == {b"k1": b"v1", b"k2": b"v2"}


def test_outbox_dlq_routes_after_max_retries_and_unblocks_key(tmp_path: Path) -> None:
    cluster = BrokerCluster(tmp_path / "o")
    cluster.create_topic("tx", num_partitions=1)
    prod = cluster.create_producer()
    outbox = cluster.create_outbox(prod, max_retries=2, retry_backoff_ms=10)
    outbox.enqueue(entry_id="bad1", topic="tx", partition_key=b"k1", payload=b"poison", seq_num=1)
    outbox.enqueue(entry_id="ok2", topic="tx", partition_key=b"k1", payload=b"good", seq_num=2)

    def poison_hook(entry):
        if entry.entry_id == "bad1":
            raise ValueError("poison message")

    r1 = outbox.drain_due(now_ms=0, before_publish_hook=poison_hook)
    assert r1["retried"] == ["bad1"]
    assert r1["published"] == []

    r2 = outbox.drain_due(now_ms=10, before_publish_hook=poison_hook)
    assert r2["dead_lettered"] == ["bad1"]
    assert r2["published"] == ["ok2"]

    assert len(cluster.dlq) == 1
    dlq_rec = cluster.dlq.get("bad1")
    assert dlq_rec is not None
    assert dlq_rec.seq_num == 1
    assert dlq_rec.payload == b"poison"
    assert [r.value for r in cluster.get_log("tx", 0).read_all()] == [b"good"]


def test_outbox_enqueued_out_of_order_drains_in_seq_order(tmp_path: Path) -> None:
    cluster = BrokerCluster(tmp_path / "o")
    cluster.create_topic("tx", num_partitions=1)
    prod = cluster.create_producer()
    outbox = cluster.create_outbox(prod)
    outbox.enqueue(entry_id="z3", topic="tx", partition_key=b"acct", payload=b"s3", seq_num=3)
    outbox.enqueue(entry_id="a1", topic="tx", partition_key=b"acct", payload=b"s1", seq_num=1)
    outbox.enqueue(entry_id="m2", topic="tx", partition_key=b"acct", payload=b"s2", seq_num=2)

    outbox.drain_due(now_ms=0)
    assert [r.value for r in cluster.get_log("tx", 0).read_all()] == [b"s1", b"s2", b"s3"]


def test_outbox_multiple_after_publish_retries_single_record(tmp_path: Path) -> None:
    cluster = BrokerCluster(tmp_path / "o")
    cluster.create_topic("tx", num_partitions=1)
    prod = cluster.create_producer()
    outbox = cluster.create_outbox(prod, max_retries=4, retry_backoff_ms=5)
    outbox.enqueue(entry_id="flaky", topic="tx", partition_key=b"k", payload=b"payload", seq_num=1)
    fails = {"left": 2}

    def after_hook(entry):
        if fails["left"] > 0:
            fails["left"] -= 1
            raise RuntimeError("lost ack")

    outbox.drain_due(now_ms=0, after_publish_hook=after_hook)
    outbox.drain_due(now_ms=5, after_publish_hook=after_hook)
    outbox.drain_due(now_ms=10, after_publish_hook=after_hook)
    assert outbox.get("flaky").status == "published"
    assert len(cluster.get_log("tx", 0).read_all()) == 1


def test_outbox_dlq_replay(tmp_path: Path) -> None:
    cluster = BrokerCluster(tmp_path / "o")
    cluster.create_topic("tx", num_partitions=1)
    prod = cluster.create_producer()
    outbox = cluster.create_outbox(prod, max_retries=1, retry_backoff_ms=5)
    outbox.enqueue(entry_id="d1", topic="tx", partition_key=b"k", payload=b"v1", seq_num=10)
    outbox.drain_due(now_ms=0, before_publish_hook=lambda e: (_ for _ in ()).throw(RuntimeError("err")))
    assert len(cluster.dlq) == 1
    replayed = cluster.dlq.replay_all(cluster.create_producer(), timestamp_ms=50)
    assert replayed == ["d1"]
    assert len(cluster.dlq) == 0
    recs = cluster.get_log("tx", 0).read_all()
    assert [r.value for r in recs] == [b"v1"]


# ---------------------------------------------------------------------------
# 5. Sparse offset index binary-search boundary tests (7 tests)
# ---------------------------------------------------------------------------


def test_sparse_index_lookup_between_entries() -> None:
    idx = SparseOffsetIndex(base_offset=100)
    idx.append(100, 0)
    idx.append(104, 400)
    idx.append(108, 800)
    idx.append(112, 1200)

    assert idx.lookup(100).position == 0
    assert idx.lookup(101).position == 0
    assert idx.lookup(103).position == 0
    assert idx.lookup(104).position == 400
    assert idx.lookup(105).position == 400
    assert idx.lookup(107).position == 400
    assert idx.lookup(108).position == 800
    assert idx.lookup(111).position == 800
    assert idx.lookup(112).position == 1200
    assert idx.lookup(999).position == 1200


def test_sparse_index_lookup_before_first_returns_none() -> None:
    idx = SparseOffsetIndex(base_offset=50)
    idx.append(52, 200)
    idx.append(56, 600)
    assert idx.lookup(50) is None
    assert idx.lookup(51) is None
    assert idx.lookup(52).position == 200
    assert idx.lookup(55).position == 200


def test_sparse_index_empty_returns_none() -> None:
    idx = SparseOffsetIndex(base_offset=0)
    assert idx.lookup(0) is None


def test_sparse_index_single_entry() -> None:
    idx = SparseOffsetIndex(base_offset=10)
    idx.append(10, 0)
    assert idx.lookup(9) is None
    assert idx.lookup(10).position == 0
    assert idx.lookup(15).position == 0


def test_sparse_segment_read_every_offset_exactly(tmp_path: Path) -> None:
    cluster = BrokerCluster(tmp_path / "idx", max_segment_bytes=512, index_interval_bytes=200)
    cluster.create_topic("stream", num_partitions=1)
    prod = cluster.create_producer()
    n = 40
    for i in range(n):
        prod.send("stream", f"k{i}".encode(), f"msg_{i:04d}_padding_text".encode(), partition=0, timestamp_ms=i)

    log = cluster.get_log("stream", 0)
    assert len(log.segments) >= 3
    for offset in range(n):
        got = log.read_from(offset, max_records=5)
        expected_offsets = list(range(offset, min(n, offset + 5)))
        assert [r.offset for r in got] == expected_offsets


def test_sparse_index_segment_boundary_exact_offsets(tmp_path: Path) -> None:
    cluster = BrokerCluster(tmp_path / "idx", max_segment_bytes=350, index_interval_bytes=160)
    cluster.create_topic("stream", num_partitions=1)
    prod = cluster.create_producer()
    for i in range(30):
        prod.send("stream", b"k", f"val_{i:03d}_abcdef".encode(), partition=0, timestamp_ms=i)

    log = cluster.get_log("stream", 0)
    for seg in log.segments:
        for probe in (seg.base_offset, seg.base_offset + 1, seg.next_offset - 1):
            if seg.base_offset <= probe < seg.next_offset:
                got = log.read_from(probe, max_records=1)
                assert len(got) == 1
                assert got[0].offset == probe


def test_sparse_index_persist_and_reload_between_entries(tmp_path: Path) -> None:
    p = tmp_path / "0000.idx"
    idx = SparseOffsetIndex(base_offset=20, path=p)
    for off, pos in [(20, 0), (25, 500), (31, 1100), (39, 1900)]:
        idx.append(off, pos)
    idx.save()

    reloaded = SparseOffsetIndex(base_offset=20, path=p)
    reloaded.load()
    assert reloaded.lookup(24).relative_offset == 0
    assert reloaded.lookup(27).relative_offset == 5
    assert reloaded.lookup(38).relative_offset == 11
    assert reloaded.lookup(45).relative_offset == 19


# ---------------------------------------------------------------------------
# 6. Combined crash + compaction + rebalance + outbox stress tests (3 tests)
# ---------------------------------------------------------------------------


def test_e2e_crash_recover_compact_and_seek(tmp_path: Path) -> None:
    data_dir = tmp_path / "e2e"
    cluster = BrokerCluster(data_dir, max_segment_bytes=400, index_interval_bytes=140, delete_retention_ms=10_000)
    cluster.create_topic("state", num_partitions=1)
    prod = cluster.create_producer()
    expected: dict[bytes, bytes] = {}
    for i in range(25):
        k = f"k{i % 6}".encode()
        if i % 5 == 0 and k in expected:
            prod.send("state", k, None, partition=0, timestamp_ms=100 * i)
            expected.pop(k)
        else:
            v = f"val_{i:03d}".encode()
            prod.send("state", k, v, partition=0, timestamp_ms=100 * i)
            expected[k] = v

    # Corrupt active segment tail with partial frame
    seg = cluster.get_log("state", 0).active_segment
    with seg.log_path.open("ab") as fh:
        fh.write(pack_frame(b"incomplete_crash")[:7])

    reopened = BrokerCluster(data_dir, max_segment_bytes=400, index_interval_bytes=140, delete_retention_ms=10_000)
    reopened.create_topic("state", num_partitions=1)
    reopened.recover_all()
    reopened.compact_all(now_ms=5_000)
    assert reopened.get_log("state", 0).latest_state() == expected

    # Verify every surviving offset is reachable via sparse index
    all_recs = reopened.get_log("state", 0).read_all()
    for i, rec in enumerate(all_recs):
        got = reopened.get_log("state", 0).read_from(rec.offset, max_records=1)
        assert got[0].offset == rec.offset


def test_e2e_outbox_with_rebalance_and_restart(tmp_path: Path) -> None:
    data_dir = tmp_path / "e2e2"
    cluster = BrokerCluster(data_dir, max_segment_bytes=512, index_interval_bytes=150)
    cluster.create_topic("events", num_partitions=2)
    prod = cluster.create_producer()
    outbox = cluster.create_outbox(prod, max_retries=3, retry_backoff_ms=10)
    outbox.enqueue(entry_id="e1", topic="events", partition_key=b"acct1", payload=b"1", seq_num=1)
    outbox.enqueue(entry_id="e2", topic="events", partition_key=b"acct1", payload=b"2", seq_num=2)
    once = {"fail": True}

    def after_hook(entry):
        if entry.entry_id == "e1" and once["fail"]:
            once["fail"] = False
            raise RuntimeError("ack timeout")

    outbox.drain_due(now_ms=0, after_publish_hook=after_hook)
    outbox.drain_due(now_ms=10)

    cg = cluster.create_consumer_group("cgrp")
    cg.join("c1", topics=["events"])
    all_vals = []
    for _ in range(5):
        b = cg.poll("c1", max_records=1)
        if not b:
            break
        for tp, recs in b.items():
            all_vals.extend(r.value for r in recs)
            cg.commit("c1", tp, recs[-1].offset + 1)
    assert all_vals == [b"1", b"2"]


def test_randomized_sparse_index_and_compaction_fuzz(tmp_path: Path) -> None:
    rng = random.Random(2026)
    cluster = BrokerCluster(tmp_path / "fuzz", max_segment_bytes=450, index_interval_bytes=130, delete_retention_ms=50_000)
    cluster.create_topic("fuzz", num_partitions=1)
    prod = cluster.create_producer()
    expected: dict[bytes, bytes] = {}
    keys = [f"key_{i}".encode() for i in range(10)]
    for t in range(80):
        k = rng.choice(keys)
        if rng.random() < 0.25:
            prod.send("fuzz", k, None, partition=0, timestamp_ms=t * 100)
            expected.pop(k, None)
        else:
            v = f"v_{t}_{rng.randint(0, 999)}".encode()
            prod.send("fuzz", k, v, partition=0, timestamp_ms=t * 100)
            expected[k] = v

    log = cluster.get_log("fuzz", 0)
    # Spot check sparse reads before compaction
    for off in rng.sample(range(80), 25):
        got = log.read_from(off, max_records=3)
        assert [r.offset for r in got] == list(range(off, min(80, off + 3)))

    cluster.compactor.compact(log, now_ms=10_000)
    assert log.latest_state() == expected
    all_recs = log.read_all()
    for rec in all_recs:
        assert log.read_from(rec.offset, max_records=1)[0].offset == rec.offset
