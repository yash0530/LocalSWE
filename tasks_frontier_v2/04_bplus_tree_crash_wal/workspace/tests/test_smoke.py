"""Basic smoke tests for the B+Tree + WAL storage engine."""
from storage import Database


def test_basic_crud(tmp_path):
    db_path = tmp_path / "smoke.db"
    db = Database(db_path)
    try:
        assert db.get(b"a") is None
        db.put(b"b", b"2")
        db.put(b"a", b"1")
        db.put(b"c", b"3")
        assert db.get(b"a") == b"1"
        assert db.get(b"b") == b"2"
        assert db.get(b"c") == b"3"
        assert db.range_scan(b"a", b"c", inclusive_end=True) == [
            (b"a", b"1"),
            (b"b", b"2"),
            (b"c", b"3"),
        ]
        db.put(b"b", b"22")
        assert db.get(b"b") == b"22"
        assert db.delete(b"a") is True
        assert db.delete(b"a") is False
        assert db.get(b"a") is None
        db.verify_invariants()
    finally:
        db.close()


def test_reopen_persistence(tmp_path):
    db_path = tmp_path / "persist.db"
    db = Database(db_path)
    db.put(b"k1", b"v1")
    db.put(b"k2", b"v2")
    db.close()

    db2 = Database(db_path)
    try:
        assert db2.get(b"k1") == b"v1"
        assert db2.get(b"k2") == b"v2"
    finally:
        db2.close()


def test_simple_transaction_commit_and_abort(tmp_path):
    db_path = tmp_path / "txn.db"
    db = Database(db_path)
    try:
        t1 = db.begin()
        t1.put(b"x", b"10")
        t1.commit()
        assert db.get(b"x") == b"10"

        t2 = db.begin()
        t2.put(b"y", b"20")
        t2.abort()
        assert db.get(b"x") == b"10"
        assert db.get(b"y") is None
    finally:
        db.close()
