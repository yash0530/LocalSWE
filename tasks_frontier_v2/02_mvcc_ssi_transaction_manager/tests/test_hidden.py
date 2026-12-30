"""Hidden SSI anomaly, concurrency, and DSG cycle-oracle fuzz tests."""
from __future__ import annotations

import random
from dataclasses import dataclass, field
from typing import Any

import pytest

from mvcc import Database, SerializationError
from mvcc.storage import key_in_range


def _try_commit(tx) -> bool:
    try:
        tx.commit()
        return True
    except SerializationError:
        return False


def test_write_skew_read_before_write() -> None:
    """Classic two-transaction write skew must abort one transaction."""
    db = Database()
    with db.begin() as init:
        init.write("x", 1)
        init.write("y", 1)

    t1 = db.begin()
    t2 = db.begin()
    assert t1.read("x") == 1 and t1.read("y") == 1
    assert t2.read("x") == 1 and t2.read("y") == 1
    t1.write("x", 0)
    t2.write("y", 0)

    c1 = _try_commit(t1)
    c2 = _try_commit(t2)
    assert (c1 and not c2) or (c2 and not c1), f"Write skew allowed: c1={c1}, c2={c2}"

    with db.begin(read_only=True) as r:
        assert (r.read("x") or 0) + (r.read("y") or 0) == 1


def test_write_skew_write_before_read() -> None:
    """Write skew where t2 reads x AFTER t1 already committed x=0."""
    db = Database()
    with db.begin() as init:
        init.write("x", 1)
        init.write("y", 1)

    t1 = db.begin()
    t2 = db.begin()
    assert t1.read("y") == 1
    t1.write("x", 0)
    t1.commit()

    # t2 started before t1 committed, so t2 reads stale x=1 after t1 commits
    assert t2.read("x") == 1
    t2.write("y", 0)
    with pytest.raises(SerializationError):
        t2.commit()

    with db.begin(read_only=True) as r:
        assert (r.read("x") or 0) + (r.read("y") or 0) == 1


def test_read_only_anomaly_g2_item_variant1() -> None:
    """3-transaction read-only anomaly (G2-item): T3 read-only commits before T1."""
    db = Database()
    with db.begin() as init:
        init.write("x", 0)
        init.write("y", 0)

    t1 = db.begin()
    t2 = db.begin()
    assert t1.read("x") == 0
    assert t1.read("y") == 0
    assert t2.read("x") == 0
    t2.write("x", 1)
    t2.commit()

    t3 = db.begin(read_only=True)
    x3 = t3.read("x")
    y3 = t3.read("y")
    assert x3 == 1 and y3 == 0
    c3 = _try_commit(t3)

    t1.write("y", 1)
    c1 = _try_commit(t1)
    assert not (c1 and c3), "G2-item read-only anomaly committed (variant 1)"


def test_read_only_anomaly_g2_item_variant2() -> None:
    """3-transaction read-only anomaly (G2-item): T1 commits while T3 is active."""
    db = Database()
    with db.begin() as init:
        init.write("x", 0)
        init.write("y", 0)

    t1 = db.begin()
    t2 = db.begin()
    assert t1.read("x") == 0
    t1.write("y", 1)
    assert t2.read("x") == 0
    t2.write("x", 1)
    t2.commit()

    t3 = db.begin(read_only=True)
    assert t3.read("x") == 1
    assert t3.read("y") == 0

    c1 = _try_commit(t1)
    c3 = _try_commit(t3)
    assert not (c1 and c3), "G2-item read-only anomaly committed (variant 2)"


def test_read_only_anomaly_g2_item_variant3() -> None:
    """3-transaction read-only anomaly (G2-item): T1 commits before T3 reads y."""
    db = Database()
    with db.begin() as init:
        init.write("x", 0)
        init.write("y", 0)

    t1 = db.begin()
    t2 = db.begin()
    assert t1.read("x") == 0
    t1.write("y", 1)
    assert t2.read("x") == 0
    t2.write("x", 1)
    t2.commit()

    t3 = db.begin(read_only=True)
    assert t3.read("x") == 1
    c1 = _try_commit(t1)

    try:
        assert t3.read("y") == 0
        c3 = _try_commit(t3)
    except SerializationError:
        c3 = False
    assert not (c1 and c3), "G2-item read-only anomaly committed (variant 3)"


def test_phantom_range_scan_insert_skew() -> None:
    """Two transactions scan an empty range and each inserts a distinct key into it."""
    db = Database()
    t1 = db.begin()
    t2 = db.begin()
    assert t1.scan("item:", "item;") == []
    assert t2.scan("item:", "item;") == []
    t1.write("item:a", 1)
    t2.write("item:b", 2)

    c1 = _try_commit(t1)
    c2 = _try_commit(t2)
    assert (c1 and not c2) or (c2 and not c1), f"Phantom insert skew allowed: c1={c1}, c2={c2}"

    with db.begin(read_only=True) as r:
        assert len(r.scan("item:", "item;")) == 1


def test_predicate_delete_insert_skew() -> None:
    """One txn scans range and deletes a key; concurrent txn scans range and inserts another."""
    db = Database()
    with db.begin() as init:
        init.write("doc:1", "v1")
        init.write("doc:2", "v2")

    t1 = db.begin()
    t2 = db.begin()
    assert len(t1.scan("doc:", "doc;")) == 2
    assert len(t2.scan("doc:", "doc;")) == 2
    t1.delete("doc:1")
    t2.write("doc:3", "v3")

    c1 = _try_commit(t1)
    c2 = _try_commit(t2)
    assert (c1 and not c2) or (c2 and not c1), f"Predicate delete/insert skew allowed: c1={c1}, c2={c2}"


def test_phantom_scan_after_insert_commits() -> None:
    """T1 scans range & writes summary; T2 started earlier, inserts into range, commits BEFORE T1 scans."""
    db = Database()
    t1 = db.begin()
    t2 = db.begin()
    assert t2.read("summary") is None
    t2.write("r:5", "val")
    t2.commit()

    # T1's snapshot precedes T2's commit so scan sees empty range
    try:
        assert t1.scan("r:", "r;") == []
        t1.write("summary", 0)
        c1 = _try_commit(t1)
    except SerializationError:
        c1 = False
    assert not c1, "Phantom scan after committed insert allowed"


def test_disjoint_concurrent_writes_and_ranges_succeed() -> None:
    """Non-conflicting concurrent writes and disjoint range scans must ALL commit."""
    db = Database()
    n = 30
    txns = [db.begin() for _ in range(n)]
    for i, tx in enumerate(txns):
        assert tx.read(f"k:{i:02d}") is None
    for i, tx in enumerate(txns):
        tx.write(f"k:{i:02d}", i)
    for tx in txns:
        tx.commit()

    # Disjoint range scans + writes inside each disjoint range
    rtxns = [db.begin() for _ in range(15)]
    for i, tx in enumerate(rtxns):
        prefix = f"p{i:02d}:"
        end = f"p{i:02d};"
        assert tx.scan(prefix, end) == []
    for i, tx in enumerate(rtxns):
        tx.write(f"p{i:02d}:item", i * 10)
    for tx in rtxns:
        tx.commit()

    assert db.stats()["serialization_aborts"] == 0


def test_innocent_read_only_workload_not_aborted() -> None:
    """Innocent read-only transactions interleaved with disjoint writers must all commit."""
    db = Database()
    with db.begin() as init:
        init.write("a", 0)
        init.write("b", 0)

    readers = [db.begin(read_only=True) for _ in range(20)]
    for r in readers:
        assert r.read("a") == 0

    w1 = db.begin()
    w1.write("a", 1)
    w1.commit()

    w2 = db.begin()
    w2.write("b", 2)
    w2.commit()

    for r in readers:
        assert r.read("b") == 0
        r.commit()

    # Additional read-only txns overlapping single-key writers reading only their own key
    w3 = db.begin()
    assert w3.read("a") == 1
    w3.write("a", 10)

    r_after = [db.begin(read_only=True) for _ in range(20)]
    for r in r_after:
        assert r.read("a") == 1
    w3.commit()
    for r in r_after:
        assert r.read("b") == 2
        r.commit()

    assert db.stats()["serialization_aborts"] == 0


def test_aborted_transaction_does_not_poison_future_commits() -> None:
    """Aborted transactions must not cause spurious aborts of later non-conflicting commits."""
    db = Database()
    with db.begin() as init:
        init.write("x", 0)
        init.write("y", 0)

    # Create a read-write edge involving t_abort, then abort it
    t_abort = db.begin()
    assert t_abort.read("x") == 0
    t_abort.write("y", 99)
    t_abort.abort()

    t1 = db.begin()
    t2 = db.begin()
    assert t1.read("x") == 0
    t1.write("y", 1)
    assert t2.read("y") == 0
    t2.write("z", 2)
    t1.commit()
    t2.commit()
    assert db.stats()["serialization_aborts"] == 0


@dataclass
class _TxRecord:
    txn_id: int
    read_ts: int
    commit_ts: int | None = None
    point_reads: set[str] = field(default_factory=set)
    ranges: list[tuple[str | None, str | None]] = field(default_factory=list)
    writes: dict[str, Any] = field(default_factory=dict)  # key -> value or _TOMB
    write_order: set[str] = field(default_factory=set)


_TOMB = object()


def _has_cycle(adj: dict[int, set[int]]) -> bool:
    color: dict[int, int] = {}  # 0=unvisited, 1=visiting, 2=done
    for node in list(adj):
        if color.get(node, 0) != 0:
            continue
        stack: list[tuple[int, bool]] = [(node, False)]
        while stack:
            u, expanded = stack.pop()
            if expanded:
                color[u] = 2
                continue
            if color.get(u, 0) == 1:
                return True
            if color.get(u, 0) == 2:
                continue
            color[u] = 1
            stack.append((u, True))
            for v in adj.get(u, ()):
                cv = color.get(v, 0)
                if cv == 1:
                    return True
                if cv == 0:
                    stack.append((v, False))
    return False


def _check_dsg_acyclic(committed: list[_TxRecord], versions_by_key: dict[str, list[tuple[int, int]]]) -> None:
    """Build exact DSG over ww, wr, rw edges (including range predicates and deletes) and assert DAG."""
    adj: dict[int, set[int]] = {r.txn_id: set() for r in committed}
    all_keys = set(versions_by_key.keys())

    # Ensure virtual init txn 0 has no incoming edges
    def add_edge(u: int, v: int) -> None:
        if u == 0 or v == 0 or u == v:
            return
        adj.setdefault(u, set()).add(v)

    # ww edges from commit-ordered version chains
    for _key, chain in versions_by_key.items():
        # chain entries are (commit_ts, txn_id)
        for i in range(len(chain) - 1):
            add_edge(chain[i][1], chain[i + 1][1])

    # wr and rw edges for every committed txn's point reads and range scans
    for tx in committed:
        read_keys = set(tx.point_reads)
        if tx.ranges:
            for k in all_keys:
                for start, end in tx.ranges:
                    if key_in_range(k, start, end):
                        read_keys.add(k)
                        break

        for k in read_keys:
            chain = versions_by_key.get(k)
            if not chain:
                continue
            # Find the version visible at tx.read_ts
            obs_idx = -1
            for i, (cts, _wtid) in enumerate(chain):
                if cts <= tx.read_ts:
                    obs_idx = i
                else:
                    break
            if obs_idx >= 0:
                add_edge(chain[obs_idx][1], tx.txn_id)  # wr edge
            for j in range(obs_idx + 1, len(chain)):
                add_edge(tx.txn_id, chain[j][1])  # rw edge

    assert not _has_cycle(adj), "DSG contains a serializability cycle!"


def _fuzz_seed(seed: int) -> int:
    rng = random.Random(seed)
    db = Database()
    keys = [f"k{i}" for i in range(6)]

    # Ground truth version history: key -> list of (commit_ts, txn_id, val_or_tomb)
    history: dict[str, list[tuple[int, int, Any]]] = {}
    versions_by_key: dict[str, list[tuple[int, int]]] = {}
    committed: list[_TxRecord] = []

    def expected_visible(key: str, read_ts: int) -> Any:
        chain = history.get(key)
        if not chain:
            return None
        for cts, _tid, val in reversed(chain):
            if cts <= read_ts:
                return None if val is _TOMB else val
        return None

    active: list[tuple[Any, _TxRecord]] = []
    # Seed initial state
    init = db.begin()
    init_rec = _TxRecord(txn_id=init.txn_id, read_ts=init.read_ts)
    for k in keys[:3]:
        init.write(k, 0)
        init_rec.writes[k] = 0
    cts0 = init.commit()
    init_rec.commit_ts = cts0
    committed.append(init_rec)
    for k, v in init_rec.writes.items():
        history.setdefault(k, []).append((cts0, init_rec.txn_id, v))
        versions_by_key.setdefault(k, []).append((cts0, init_rec.txn_id))

    steps = 70
    for _ in range(steps):
        action = rng.random()
        if (not active) or (len(active) < 4 and action < 0.28):
            ro = rng.random() < 0.25
            tx = db.begin(read_only=ro)
            rec = _TxRecord(txn_id=tx.txn_id, read_ts=tx.read_ts)
            active.append((tx, rec))
            continue

        idx = rng.randrange(len(active))
        tx, rec = active[idx]

        op = rng.random()
        if op < 0.30:
            # Point read
            k = rng.choice(keys)
            try:
                got = tx.read(k)
            except SerializationError:
                active.pop(idx)
                continue
            if k in rec.writes:
                exp = None if rec.writes[k] is _TOMB else rec.writes[k]
            else:
                rec.point_reads.add(k)
                exp = expected_visible(k, rec.read_ts)
            assert got == exp, f"Seed {seed}: snapshot mismatch on {k}: got {got!r}, expected {exp!r}"
        elif op < 0.45:
            # Range scan
            i1, i2 = sorted((rng.randint(0, len(keys)), rng.randint(0, len(keys))))
            start = keys[i1] if i1 < len(keys) and rng.random() < 0.8 else None
            end = keys[i2] if i2 < len(keys) and rng.random() < 0.8 else None
            if start is not None and end is not None and start >= end:
                end = None
            try:
                got_scan = tx.scan(start, end)
            except SerializationError:
                active.pop(idx)
                continue
            rec.ranges.append((start, end))
            exp_map: dict[str, Any] = {}
            for k in keys:
                if not key_in_range(k, start, end):
                    continue
                if k in rec.writes:
                    if rec.writes[k] is not _TOMB:
                        exp_map[k] = rec.writes[k]
                else:
                    v = expected_visible(k, rec.read_ts)
                    if v is not None:
                        exp_map[k] = v
            assert got_scan == sorted(exp_map.items()), (
                f"Seed {seed}: scan mismatch [{start}, {end}): got {got_scan!r}, expected {sorted(exp_map.items())!r}"
            )
        elif op < 0.65 and not tx.read_only:
            k = rng.choice(keys)
            val = rng.randint(1, 100)
            tx.write(k, val)
            rec.writes[k] = val
        elif op < 0.75 and not tx.read_only:
            k = rng.choice(keys)
            tx.delete(k)
            rec.writes[k] = _TOMB
        elif op < 0.92:
            # Attempt commit
            active.pop(idx)
            try:
                cts = tx.commit()
            except SerializationError:
                continue
            rec.commit_ts = cts
            committed.append(rec)
            for k, v in rec.writes.items():
                history.setdefault(k, []).append((cts, rec.txn_id, v))
                versions_by_key.setdefault(k, []).append((cts, rec.txn_id))
        else:
            active.pop(idx)
            tx.abort()

    # Commit remaining active transactions
    for tx, rec in active:
        try:
            cts = tx.commit()
        except SerializationError:
            continue
        rec.commit_ts = cts
        committed.append(rec)
        for k, v in rec.writes.items():
            history.setdefault(k, []).append((cts, rec.txn_id, v))
            versions_by_key.setdefault(k, []).append((cts, rec.txn_id))

    _check_dsg_acyclic(committed, versions_by_key)
    return len(committed)


def test_200_seed_randomized_dsg_serializability() -> None:
    """200-seed randomized interleaved fuzzing validated by exact DSG cycle oracle."""
    total_committed = 0
    for seed in range(200):
        total_committed += _fuzz_seed(seed)
    assert total_committed > 500, f"Too few commits across 200 seeds: {total_committed}"
