"""Hidden frontier test suite for 512-byte B+Tree + ARIES WAL crash recovery."""
from __future__ import annotations

import os
import random
import struct
import pytest

from storage import (
    BPlusTreeInvariantError,
    CrashInjectedError,
    Database,
    FaultInjector,
    PAGE_SIZE,
    TxnError,
    WalManager,
)
from storage.btree import InternalNode, LeafNode
from storage.pager import PAGE_INTERNAL, PAGE_LEAF, unpack_meta_page


def mk_key(i: int, width: int = 32) -> bytes:
    return f"k{i:06d}".encode().ljust(width, b"_")


def mk_val(tag: str | int, width: int = 32) -> bytes:
    return f"v{tag}".encode().ljust(width, b".")


def tree_height(db: Database) -> int:
    root, _, _, _ = unpack_meta_page(db._pager.read_page(0))
    if root == 0:
        return 0
    h = 1
    pid = root
    while True:
        raw = db._pager.read_page(pid)
        if raw[0] == PAGE_LEAF:
            return h
        node = InternalNode.unpack(raw)
        h += 1
        pid = node.children[0]


def verify_exact_state(db: Database, expected: dict[bytes, bytes]) -> None:
    db.verify_invariants()
    actual = db.range_scan()
    exp_sorted = sorted(expected.items())
    assert actual == exp_sorted
    for k, v in expected.items():
        assert db.get(k) == v


def verify_all_pages_512(db_path) -> None:
    size = os.path.getsize(db_path)
    assert size >= PAGE_SIZE
    assert size % PAGE_SIZE == 0


# ---------------------------------------------------------------------------
# 1. B+Tree multi-level splits, merges, redistribution, free-list reuse
# ---------------------------------------------------------------------------


def test_multilevel_splits_ascending_descending_interleaved(tmp_path):
    for mode in ("asc", "desc", "interleaved"):
        db = Database(tmp_path / f"split_{mode}.db")
        try:
            ref: dict[bytes, bytes] = {}
            keys = list(range(240))
            if mode == "desc":
                keys.reverse()
            elif mode == "interleaved":
                rng = random.Random(42)
                rng.shuffle(keys)
            for i in keys:
                k, v = mk_key(i, 32), mk_val(i, 32)
                db.put(k, v)
                ref[k] = v
            assert tree_height(db) >= 3
            verify_exact_state(db, ref)
            # Check sub-range scans across internal & leaf boundaries
            assert db.range_scan(mk_key(50, 32), mk_key(120, 32), inclusive_end=False) == sorted(
                [(mk_key(i, 32), mk_val(i, 32)) for i in range(50, 120)]
            )
            assert db.range_scan(mk_key(50, 32), mk_key(120, 32), inclusive_end=True) == sorted(
                [(mk_key(i, 32), mk_val(i, 32)) for i in range(50, 121)]
            )
            assert db.range_scan(mk_key(999, 32), None) == []
            assert db.range_scan(None, mk_key(0, 32), inclusive_end=False) == []
        finally:
            db.close()
        verify_all_pages_512(tmp_path / f"split_{mode}.db")


def test_update_growing_value_triggers_split(tmp_path):
    db = Database(tmp_path / "grow.db")
    try:
        ref = {}
        for i in range(25):
            k = mk_key(i, 16)
            v = mk_val(i, 4)
            db.put(k, v)
            ref[k] = v
        # Now grow values dramatically to force multiple splits on updates
        for i in range(25):
            k = mk_key(i, 16)
            v = mk_val(f"big{i}", 120)
            db.put(k, v)
            ref[k] = v
            db.verify_invariants()
        verify_exact_state(db, ref)
    finally:
        db.close()


def test_delete_merge_redistribute_and_root_collapse(tmp_path):
    db = Database(tmp_path / "del.db")
    try:
        ref = {}
        for i in range(260):
            k, v = mk_key(i, 32), mk_val(i, 32)
            db.put(k, v)
            ref[k] = v
        h_peak = tree_height(db)
        assert h_peak >= 3
        db.verify_invariants()

        # Delete every other key (heavy redistribution + merges)
        for i in range(0, 260, 2):
            k = mk_key(i, 32)
            assert db.delete(k) is True
            assert db.delete(k) is False
            del ref[k]
            if i % 20 == 0:
                db.verify_invariants()
        verify_exact_state(db, ref)

        # Delete almost all remaining keys -> root must collapse down to height 1, then 0
        for i in range(1, 260, 2):
            k = mk_key(i, 32)
            assert db.delete(k) is True
            del ref[k]
        assert tree_height(db) == 0
        assert db.range_scan() == []
        db.verify_invariants()
    finally:
        db.close()


def test_delete_reverse_order_and_middle_out(tmp_path):
    db = Database(tmp_path / "del_mid.db")
    try:
        ref = {}
        for i in range(220):
            k, v = mk_key(i, 32), mk_val(i, 32)
            db.put(k, v)
            ref[k] = v
        order = list(range(110, 220)) + list(range(109, -1, -1))
        for step, i in enumerate(order):
            k = mk_key(i, 32)
            assert db.delete(k) is True
            del ref[k]
            if step % 15 == 0:
                db.verify_invariants()
        verify_exact_state(db, ref)
        assert tree_height(db) == 0
    finally:
        db.close()


def test_freelist_page_reuse(tmp_path):
    db = Database(tmp_path / "reuse.db")
    try:
        for i in range(150):
            db.put(mk_key(i, 32), mk_val(i, 32))
        _, pc_after_first, _, _ = unpack_meta_page(db._pager.read_page(0))
        for i in range(150):
            db.delete(mk_key(i, 32))
        for cycle in range(3):
            for i in range(150):
                db.put(mk_key(i, 32), mk_val(f"{cycle}_{i}", 32))
            _, pc_now, _, _ = unpack_meta_page(db._pager.read_page(0))
            assert pc_now <= pc_after_first + 2, f"page_count leaked: {pc_now} vs {pc_after_first}"
            db.verify_invariants()
            for i in range(150):
                db.delete(mk_key(i, 32))
    finally:
        db.close()


def test_variable_length_keys_and_values(tmp_path):
    rng = random.Random(123)
    db = Database(tmp_path / "varlen.db")
    try:
        ref = {}
        for i in range(300):
            klen = rng.randint(1, 64)
            vlen = rng.randint(0, 128)
            k = f"{i:04d}".encode().ljust(klen, b"x")[:klen]
            v = os.urandom(vlen)
            db.put(k, v)
            ref[k] = v
            if i % 30 == 0:
                db.verify_invariants()
        verify_exact_state(db, ref)
        keys = list(ref.keys())
        rng.shuffle(keys)
        for step, k in enumerate(keys[:220]):
            assert db.delete(k) is True
            del ref[k]
            if step % 20 == 0:
                db.verify_invariants()
        verify_exact_state(db, ref)
    finally:
        db.close()


def test_key_value_validation(tmp_path):
    db = Database(tmp_path / "valid.db")
    try:
        with pytest.raises(TypeError):
            db.put("str_key", b"v")  # type: ignore[arg-type]
        with pytest.raises(TypeError):
            db.put(b"k", "str_val")  # type: ignore[arg-type]
        with pytest.raises(ValueError):
            db.put(b"k" * 65, b"v")
        with pytest.raises(ValueError):
            db.put(b"k", b"v" * 129)
    finally:
        db.close()


def test_single_active_writer_and_context_manager(tmp_path):
    db = Database(tmp_path / "ctx.db")
    try:
        db.put(b"a", b"1")
        t1 = db.begin()
        with pytest.raises(TxnError):
            db.begin()
        t1.commit()

        with pytest.raises(RuntimeError):
            with db.begin() as tx:
                tx.put(b"b", b"2")
                tx.put(b"a", b"999")
                db.flush_dirty()  # STEAL: dirty page hits disk before exception!
                raise RuntimeError("boom")
        assert db.get(b"a") == b"1"
        assert db.get(b"b") is None
        db.verify_invariants()
    finally:
        db.close()


# ---------------------------------------------------------------------------
# 2. WAL-before-flush, NO-FORCE, STEAL, checkpoint, abort durability
# ---------------------------------------------------------------------------


def test_wal_before_flush_protocol(tmp_path):
    db = Database(tmp_path / "walproto.db")
    try:
        flushed_lsns = []
        orig_cb = db._pager.wal_flush_cb
        def spy_cb(lsn: int) -> None:
            flushed_lsns.append(lsn)
            assert orig_cb is not None
            orig_cb(lsn)
        db._pager.wal_flush_cb = spy_cb
        for i in range(40):
            db.put(mk_key(i, 32), mk_val(i, 32))
        db.flush_dirty()
        assert len(flushed_lsns) > 0
        # Verify WAL was flushed up to every dirty page's page_lsn
        assert max(flushed_lsns) >= max(
            struct.unpack_from("<Q", db._pager.read_page_direct(pid), 4)[0]
            for pid in range(unpack_meta_page(db._pager.read_page_direct(0))[1])
        )
    finally:
        db.close()


def test_no_force_committed_unflushed_crash(tmp_path):
    db_path = tmp_path / "noforce.db"
    db = Database(db_path, buffer_capacity=256)
    ref = {}
    for i in range(120):
        k, v = mk_key(i, 32), mk_val(i, 32)
        db.put(k, v)
        ref[k] = v
    # Delete some committed keys without flushing data pages
    for i in range(0, 40, 2):
        k = mk_key(i, 32)
        db.delete(k)
        del ref[k]
    # Simulate power loss: buffer pool discarded, only WAL durable!
    db.simulate_crash()

    db2 = Database(db_path, auto_recover=True)
    try:
        verify_exact_state(db2, ref)
    finally:
        db2.close()


def test_steal_uncommitted_flushed_dirty_pages_crash(tmp_path):
    db_path = tmp_path / "steal.db"
    db = Database(db_path)
    ref = {}
    for i in range(60):
        k, v = mk_key(i, 32), mk_val(i, 32)
        db.put(k, v)
        ref[k] = v
    db.checkpoint()

    tx = db.begin()
    for i in range(60, 140):
        tx.put(mk_key(i, 32), mk_val(i, 32))
    for i in range(0, 30):
        tx.delete(mk_key(i, 32))
    tx.put(mk_key(45, 32), mk_val("OVERWRITTEN", 32))
    # Force dirty uncommitted pages (including splits/deletes!) onto disk!
    db.flush_dirty()
    db.simulate_crash()

    db2 = Database(db_path, auto_recover=True)
    try:
        verify_exact_state(db2, ref)
    finally:
        db2.close()


def test_explicit_abort_after_dirty_flush_survives_crash(tmp_path):
    db_path = tmp_path / "abort_crash.db"
    db = Database(db_path)
    ref = {}
    for i in range(50):
        k, v = mk_key(i, 32), mk_val(i, 32)
        db.put(k, v)
        ref[k] = v
    db.checkpoint()

    tx = db.begin()
    for i in range(50, 90):
        tx.put(mk_key(i, 32), mk_val(i, 32))
    tx.delete(mk_key(10, 32))
    db.flush_dirty()
    tx.abort()
    verify_exact_state(db, ref)
    db.simulate_crash()

    db2 = Database(db_path, auto_recover=True)
    try:
        verify_exact_state(db2, ref)
    finally:
        db2.close()


def test_corrupted_wal_crc_byte_flip(tmp_path):
    db_path = tmp_path / "crc.db"
    db = Database(db_path)
    ref = {}
    for i in range(25):
        k, v = mk_key(i, 32), mk_val(i, 32)
        db.put(k, v)
        ref[k] = v
    db.checkpoint()
    wal_size_before = os.path.getsize(f"{db_path}.wal")

    # Append an uncommitted record and flip a byte in its payload
    tx = db.begin()
    tx.put(mk_key(999, 32), mk_val(999, 32))
    db._wal.flush()
    db.simulate_crash()

    wal_path = f"{db_path}.wal"
    data = bytearray(open(wal_path, "rb").read())
    assert len(data) > wal_size_before + 10
    data[-6] ^= 0xFF  # corrupt payload byte inside trailing uncommitted record
    open(wal_path, "wb").write(data)

    db2 = Database(db_path, auto_recover=True)
    try:
        assert db2.last_recovery_stats is not None
        assert db2.last_recovery_stats.truncated_wal_bytes > 0
        verify_exact_state(db2, ref)
        # Ensure future writes succeed cleanly after truncation!
        db2.put(mk_key(500, 32), mk_val(500, 32))
        ref[mk_key(500, 32)] = mk_val(500, 32)
        db2.close()
        db3 = Database(db_path, auto_recover=True)
        try:
            verify_exact_state(db3, ref)
        finally:
            db3.close()
    finally:
        if not db2._pager._closed:
            db2.close()


# ---------------------------------------------------------------------------
# 3. 25+ Crash injection offsets (mid-split, torn WAL tails, recovery crashes)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("fail_at", [1, 2, 3, 4, 5, 6, 8, 10, 12, 15, 18, 22, 26, 30, 35])
@pytest.mark.parametrize("steal_flush", [False, True])
def test_crash_mid_multisplit_txn_sweep(tmp_path, fail_at: int, steal_flush: bool):
    # 15 * 2 = 30 distinct crash scenarios!
    db_path = tmp_path / f"sweep_{fail_at}_{int(steal_flush)}.db"
    db = Database(db_path)
    ref = {}
    for i in range(40):
        k, v = mk_key(i, 32), mk_val(i, 32)
        db.put(k, v)
        ref[k] = v
    db.checkpoint()
    db.close()

    fi = FaultInjector(fail_at=fail_at, target_ops={"wal_append"})
    db_crash = Database(db_path, fault_injector=fi, auto_recover=True)
    crashed = False
    try:
        tx = db_crash.begin()
        for i in range(40, 100):
            tx.put(mk_key(i, 32), mk_val(i, 32))
            if steal_flush and i % 5 == 0:
                db_crash.flush_dirty()
        for i in range(0, 15):
            tx.delete(mk_key(i, 32))
        tx.commit()
    except CrashInjectedError:
        crashed = True
    finally:
        db_crash.simulate_crash()

    assert crashed, f"Expected crash at fail_at={fail_at}"
    db_rec = Database(db_path, auto_recover=True)
    try:
        verify_exact_state(db_rec, ref)
    finally:
        db_rec.close()


@pytest.mark.parametrize("tear_bytes", [1, 3, 4, 10, 20, 29, 32, 40, 64, 128])
def test_torn_wal_tail_sweep(tmp_path, tear_bytes: int):
    # 10 distinct torn WAL tail byte cuts!
    db_path = tmp_path / f"torn_{tear_bytes}.db"
    db = Database(db_path)
    ref = {}
    for i in range(30):
        k, v = mk_key(i, 32), mk_val(i, 32)
        db.put(k, v)
        ref[k] = v
    db.checkpoint()
    db.close()

    fi = FaultInjector(fail_at=2, tear_bytes=tear_bytes, target_ops={"wal_append"})
    db_crash = Database(db_path, fault_injector=fi, auto_recover=True)
    crashed = False
    try:
        tx = db_crash.begin()
        tx.put(mk_key(200, 32), mk_val(200, 32))
        tx.put(mk_key(201, 32), mk_val(201, 32))
        tx.commit()
    except CrashInjectedError:
        crashed = True
    finally:
        db_crash.simulate_crash()

    assert crashed

    db_rec = Database(db_path, auto_recover=True)
    try:
        assert db_rec.last_recovery_stats is not None
        assert db_rec.last_recovery_stats.truncated_wal_bytes > 0
        assert db_rec._wal.scan().truncated_bytes == 0
        verify_exact_state(db_rec, ref)
        # Write more committed records after torn tail truncation
        db_rec.put(mk_key(300, 32), mk_val(300, 32))
        ref[mk_key(300, 32)] = mk_val(300, 32)
        db_rec.simulate_crash()
    finally:
        if not db_rec._pager._closed:
            db_rec.close()

    db_final = Database(db_path, auto_recover=True)
    try:
        verify_exact_state(db_final, ref)
    finally:
        db_final.close()


@pytest.mark.parametrize("rec_fail_op", ["recovery_wal_append", "recovery_page_write"])
@pytest.mark.parametrize("fail_at", [1, 2, 3, 5])
def test_repeated_crash_during_recovery_idempotent(tmp_path, rec_fail_op: str, fail_at: int):
    # Crash recovery multiple times in a row, then verify exact final state!
    db_path = tmp_path / f"recrec_{rec_fail_op}_{fail_at}.db"
    db = Database(db_path)
    ref = {}
    for i in range(50):
        k, v = mk_key(i, 32), mk_val(i, 32)
        db.put(k, v)
        ref[k] = v
    db.checkpoint()

    # Uncommitted heavy loser txn with STEAL flush
    tx = db.begin()
    for i in range(50, 95):
        tx.put(mk_key(i, 32), mk_val(i, 32))
    for i in range(0, 20):
        tx.delete(mk_key(i, 32))
    tx.put(mk_key(30, 32), mk_val("DIRTY", 32))
    db.flush_dirty()
    db.simulate_crash()

    # Repeatedly crash during recovery!
    for attempt in range(3):
        fi = FaultInjector(fail_at=fail_at, target_ops={rec_fail_op})
        db_r = Database(db_path, fault_injector=fi, auto_recover=False)
        try:
            db_r.recover()
        except CrashInjectedError:
            pass
        finally:
            db_r.simulate_crash()

    # Final uninterrupted recovery must yield EXACT pre-txn state!
    db_final = Database(db_path, auto_recover=True)
    try:
        verify_exact_state(db_final, ref)
        # Running recover() again must be a clean no-op
        stats2 = db_final.recover()
        assert stats2.undo_count == 0
        assert stats2.redo_count == 0
        verify_exact_state(db_final, ref)
    finally:
        db_final.close()


# ---------------------------------------------------------------------------
# 4. Randomized operations + crashes vs reference dictionary oracle
# ---------------------------------------------------------------------------


def test_randomized_ops_with_aborts_crashes_and_dict_oracle(tmp_path):
    rng = random.Random(2026)
    db_path = tmp_path / "rand_oracle.db"
    ref: dict[bytes, bytes] = {}
    db = Database(db_path, buffer_capacity=16)

    try:
        for epoch in range(25):
            kind = rng.choice(["commit", "commit", "commit", "abort", "crash_uncommitted", "crash_committed"])
            if kind == "commit":
                with db.begin() as tx:
                    for _ in range(rng.randint(1, 10)):
                        op = rng.choice(["put", "put", "delete", "get"])
                        i = rng.randint(0, 120)
                        k = mk_key(i, 32)
                        if op == "put":
                            v = mk_val(f"{epoch}_{i}_{rng.randint(0, 999)}", 32)
                            tx.put(k, v)
                            ref[k] = v
                        elif op == "delete":
                            assert tx.delete(k) == (k in ref)
                            ref.pop(k, None)
                        else:
                            assert tx.get(k) == ref.get(k)
                if rng.random() < 0.3:
                    db.checkpoint()
            elif kind == "abort":
                tx = db.begin()
                for _ in range(rng.randint(1, 8)):
                    i = rng.randint(0, 120)
                    k = mk_key(i, 32)
                    if rng.random() < 0.6:
                        tx.put(k, mk_val("ABORTED", 32))
                    else:
                        tx.delete(k)
                if rng.random() < 0.5:
                    db.flush_dirty()
                tx.abort()
            elif kind == "crash_uncommitted":
                tx = db.begin()
                for _ in range(rng.randint(1, 8)):
                    i = rng.randint(0, 120)
                    k = mk_key(i, 32)
                    if rng.random() < 0.6:
                        tx.put(k, mk_val("CRASHED", 32))
                    else:
                        tx.delete(k)
                if rng.random() < 0.5:
                    db.flush_dirty()
                db.simulate_crash()
                db = Database(db_path, buffer_capacity=16, auto_recover=True)
            elif kind == "crash_committed":
                tx = db.begin()
                for _ in range(rng.randint(1, 8)):
                    i = rng.randint(0, 120)
                    k = mk_key(i, 32)
                    if rng.random() < 0.6:
                        v = mk_val(f"c{epoch}_{i}", 32)
                        tx.put(k, v)
                        ref[k] = v
                    else:
                        tx.delete(k)
                        ref.pop(k, None)
                tx.commit()
                db.simulate_crash()
                db = Database(db_path, buffer_capacity=16, auto_recover=True)

            verify_exact_state(db, ref)
    finally:
        if not db._pager._closed:
            db.close()
    verify_all_pages_512(db_path)
