"""Basic Snapshot Isolation smoke tests for the MVCC key-value store."""
from __future__ import annotations

import pytest

from mvcc import Database, SerializationError


def test_single_txn_crud_and_scan() -> None:
    db = Database()
    with db.begin() as tx:
        assert tx.read("a") is None
        tx.write("b", 2)
        tx.write("a", 1)
        tx.write("c", 3)
        assert tx.read("a") == 1
        assert tx.scan("a", "c") == [("a", 1), ("b", 2)]
        tx.delete("b")
        assert tx.read("b") is None
        assert tx.scan() == [("a", 1), ("c", 3)]

    with db.begin(read_only=True) as r:
        assert r.read("a") == 1
        assert r.read("b") is None
        assert r.read("c") == 3
        assert r.scan("a", "z") == [("a", 1), ("c", 3)]


def test_snapshot_isolation_reads_stable_snapshot() -> None:
    db = Database()
    with db.begin() as init:
        init.write("x", 10)

    r = db.begin(read_only=True)
    w = db.begin()
    assert r.read("x") == 10
    w.write("x", 20)
    w.commit()

    # r still observes its snapshot taken before w committed
    assert r.read("x") == 10
    r.commit()

    with db.begin(read_only=True) as r2:
        assert r2.read("x") == 20


def test_first_committer_wins_write_write_conflict() -> None:
    db = Database()
    t1 = db.begin()
    t2 = db.begin()
    t1.write("k", "from_t1")
    t2.write("k", "from_t2")
    t1.commit()
    with pytest.raises(SerializationError):
        t2.commit()

    with db.begin(read_only=True) as r:
        assert r.read("k") == "from_t1"


def test_disjoint_concurrent_writes_commit() -> None:
    db = Database()
    t1 = db.begin()
    t2 = db.begin()
    t1.write("x", 1)
    t2.write("y", 2)
    t1.commit()
    t2.commit()

    with db.begin(read_only=True) as r:
        assert r.read("x") == 1
        assert r.read("y") == 2


def test_abort_discards_writes() -> None:
    db = Database()
    t = db.begin()
    t.write("secret", 42)
    assert t.read("secret") == 42
    t.abort()
    t.abort()  # idempotent

    with db.begin(read_only=True) as r:
        assert r.read("secret") is None
