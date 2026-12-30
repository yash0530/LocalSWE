from __future__ import annotations

import random

from crdt import (
    ROOT_ID,
    DeleteOp,
    FugueTree,
    InsertOp,
    OpId,
    Replica,
    ReviveOp,
)


# ---------------------------------------------------------------------------
# 1. OpId Total Ordering
# ---------------------------------------------------------------------------


def test_opid_numeric_ordering() -> None:
    ids = [OpId("A", c) for c in (1, 2, 9, 10, 11, 20)]
    assert sorted(reversed(ids)) == ids
    assert OpId("A", 2) < OpId("A", 10)
    assert OpId("A", 5) < OpId("B", 5)
    assert len({OpId("A", 10), OpId("B", 10), OpId("A", 2)}) == 3


# ---------------------------------------------------------------------------
# 2. Maximal Non-Interleaving (Forward, Backward, Middle, Tombstones)
# ---------------------------------------------------------------------------


def _type_forward(r: Replica, pos: int, s: str) -> list:
    ops = []
    for i, ch in enumerate(s):
        ops.extend(r.insert(pos + i, ch))
    return ops


def _type_backward(r: Replica, pos: int, s: str) -> list:
    ops = []
    for ch in reversed(s):
        ops.extend(r.insert(pos, ch))
    return ops


def test_non_interleaving_empty_and_middle_forward() -> None:
    # Empty document
    a, b = Replica("A"), Replica("B")
    ops_a = _type_forward(a, 0, "hello")
    ops_b = _type_forward(b, 0, "world")
    a.apply_many(ops_b)
    b.apply_many(ops_a)
    assert a.text == b.text
    assert a.text in ("helloworld", "worldhello")

    # Middle of non-empty document
    c, d = Replica("C"), Replica("D")
    init = c.insert(0, "[]")
    d.apply_many(init)
    ops_c = _type_forward(c, 1, "ALPHA")
    ops_d = _type_forward(d, 1, "OMEGA")
    c.apply_many(ops_d)
    d.apply_many(ops_c)
    assert c.text == d.text
    assert c.text in ("[ALPHAOMEGA]", "[OMEGAALPHA]")


def test_non_interleaving_backward_and_mixed_directions() -> None:
    # Both typing backwards at middle position
    a, b = Replica("A"), Replica("B")
    init = a.insert(0, "<>")
    b.apply_many(init)
    ops_a = _type_backward(a, 1, "first")
    ops_b = _type_backward(b, 1, "second")
    a.apply_many(ops_b)
    b.apply_many(ops_a)
    assert a.text == b.text
    assert a.text in ("<firstsecond>", "<secondfirst>")

    # One forward, one backward at the exact same gap
    c, d = Replica("C"), Replica("D")
    init2 = c.insert(0, "()")
    d.apply_many(init2)
    ops_c = _type_forward(c, 1, "LEFT")
    ops_d = _type_backward(d, 1, "RIGHT")
    c.apply_many(ops_d)
    d.apply_many(ops_c)
    assert c.text == d.text
    assert c.text in ("(LEFTRIGHT)", "(RIGHTLEFT)")


def test_non_interleaving_adjacent_to_tombstone() -> None:
    a, b = Replica("A"), Replica("B")
    init = a.insert(0, "AXB")
    b.apply_many(init)
    del_x = a.delete(1, 1)  # delete 'X' -> tombstone between A and B
    b.apply_many(del_x)
    assert a.text == "AB" and b.text == "AB"

    ops_a = _type_forward(a, 1, "111")
    ops_b = _type_forward(b, 1, "222")
    a.apply_many(ops_b)
    b.apply_many(ops_a)
    assert a.text == b.text
    assert a.text in ("A111222B", "A222111B")


# ---------------------------------------------------------------------------
# 3. Causal Out-of-Order Buffering & Idempotence
# ---------------------------------------------------------------------------


def test_out_of_order_deep_chain_and_revive_before_delete_before_insert() -> None:
    tree = FugueTree()
    n1 = InsertOp(OpId("A", 1), "a", ROOT_ID, "R")
    n2 = InsertOp(OpId("A", 2), "b", n1.op_id, "R")
    n3 = InsertOp(OpId("A", 3), "c", n2.op_id, "R")
    n4 = InsertOp(OpId("A", 4), "d", n3.op_id, "R")
    d2 = DeleteOp(OpId("A", 5), n2.op_id)
    r2 = ReviveOp(OpId("A", 6), n2.op_id, frozenset({d2.op_id}))
    d3 = DeleteOp(OpId("A", 7), n3.op_id)
    # Deliver completely backwards: revive, delete, then inserts in reverse order!
    for op in (r2, d3, d2, n4, n3, n2, n1):
        tree.apply(op)
    assert tree.pending_count == 0
    assert tree.text() == "abd"

    # Re-applying duplicates in random order changes nothing
    rng = random.Random(42)
    ops = [n1, n2, n3, n4, d2, r2, d3]
    for _ in range(5):
        rng.shuffle(ops)
        for op in ops:
            tree.apply(op)
    assert tree.text() == "abd"


# ---------------------------------------------------------------------------
# 4. Sticky Cursors & Selections (Affinity, Deleted-Anchor Fallback, Revive)
# ---------------------------------------------------------------------------


def test_sticky_cursors_affinity_and_deleted_anchor_fallback() -> None:
    a = Replica("A")
    a.insert(0, "abcde")

    # Anchor after 'c' (index 3) and before 'c' (index 2)
    a.set_cursor("after_c", 3, assoc="after")
    a.set_cursor("before_c", 2, assoc="before")
    assert a.get_cursor("after_c") == 3
    assert a.get_cursor("before_c") == 2

    # Insert right after 'c' -> after_c stays at 3 (before new text), before_c stays at 2
    a.insert(3, "XX")
    assert a.text == "abcXXde"
    assert a.get_cursor("after_c") == 3
    assert a.get_cursor("before_c") == 2

    # Insert right before 'c' -> both shift right by 2 to stay glued to 'c'
    a.insert(2, "YY")
    assert a.text == "abYYcXXde"
    assert a.get_cursor("after_c") == 5
    assert a.get_cursor("before_c") == 4

    # Delete 'c' (at index 4)
    a.delete(4, 1)
    assert a.text == "abYYXXde"
    # after_c falls back left (immediately after 'Y'), before_c falls back right (immediately before 'X')
    assert a.get_cursor("after_c") == 4
    assert a.get_cursor("before_c") == 4

    # Delete 'abYY' (left side) -> after_c lands at 0; before_c lands before 'X' (0)
    a.delete(0, 4)
    assert a.text == "XXde"
    assert a.get_cursor("after_c") == 0
    assert a.get_cursor("before_c") == 0

    # Undo deleting 'abYY' then undo deleting 'c' -> anchors snap right back to 'c'!
    a.undo()
    assert a.text == "abYYXXde"
    a.undo()
    assert a.text == "abYYcXXde"
    assert a.get_cursor("after_c") == 5
    assert a.get_cursor("before_c") == 4


def test_selection_preserves_direction_and_all_right_deleted_fallback() -> None:
    a = Replica("A")
    a.insert(0, "hello!")
    # Reversed selection from index 6 (after '!') back to index 1 (before 'e')
    a.set_selection("rev", 6, 1, anchor_assoc="after", head_assoc="before")
    assert a.get_selection("rev") == (6, 1)

    # Delete trailing "!" (the anchor char) -> after('!') falls back left to index 5 (after 'o')
    a.delete(5, 1)
    assert a.text == "hello"
    assert a.get_selection("rev") == (5, 1)

    # Delete "ello" (all remaining right chars) -> after('!') falls back left to 1, before('e') falls back right to len("h") == 1
    a.delete(1, 4)
    assert a.text == "h"
    assert a.get_selection("rev") == (1, 1)


# ---------------------------------------------------------------------------
# 5. Local-Only Undo / Redo Semantics
# ---------------------------------------------------------------------------


def test_local_undo_never_reverts_concurrent_remote_edits() -> None:
    a, b = Replica("A"), Replica("B")

    # A inserts "hello", sync to B
    ops = a.insert(0, "hello")
    b.apply_many(ops)

    # B inserts " world" — must NOT enter A's undo stack
    b_ops = b.insert(5, " world")
    a.apply_many(b_ops)
    assert a.text == "hello world"

    # A undoes its own "hello" -> " world" remains untouched!
    u_ops = a.undo()
    b.apply_many(u_ops)
    assert a.text == " world"
    assert b.text == " world"
    assert not a.can_undo

    # Redo restores "hello" before " world"
    r_ops = a.redo()
    b.apply_many(r_ops)
    assert a.text == "hello world"
    assert b.text == "hello world"


def test_undo_delete_and_redo_insert_respect_concurrent_remote_delete() -> None:
    # Case 1: Both A and B concurrently delete 'x'; A undoes its delete -> 'x' MUST stay deleted!
    a, b = Replica("A"), Replica("B")
    init = a.insert(0, "x")
    b.apply_many(init)

    del_a = a.delete(0, 1)
    del_b = b.delete(0, 1)
    a.apply_many(del_b)
    b.apply_many(del_a)
    assert a.text == "" and b.text == ""

    undo_a = a.undo()
    b.apply_many(undo_a)
    assert a.text == ""
    assert b.text == ""

    # Once B also undoes its delete, 'x' reappears on both!
    undo_b = b.undo()
    a.apply_many(undo_b)
    assert a.text == "x"
    assert b.text == "x"

    # Case 2: A inserts 'z', B deletes 'z', A undoes insert, then A redoes insert -> 'z' MUST stay deleted!
    c, d = Replica("C"), Replica("D")
    ins_c = c.insert(0, "z")
    d.apply_many(ins_c)
    del_d = d.delete(0, 1)
    undo_c = c.undo()
    c.apply_many(del_d)
    d.apply_many(undo_c)
    assert c.text == "" and d.text == ""

    redo_c = c.redo()
    d.apply_many(redo_c)
    assert c.text == ""
    assert d.text == ""


def test_multicycle_delete_undo_redo_and_redo_clear() -> None:
    a, b = Replica("A"), Replica("B")
    b.apply_many(a.insert(0, "abcd"))
    b.apply_many(a.delete(1, 2))  # "ad"
    assert a.text == b.text == "ad"

    for _ in range(3):
        b.apply_many(a.undo())
        assert a.text == b.text == "abcd"
        b.apply_many(a.redo())
        assert a.text == b.text == "ad"

    b.apply_many(a.undo())
    assert a.text == b.text == "abcd"
    # New local edit must clear redo stack
    b.apply_many(a.insert(4, "!"))
    assert not a.can_redo
    assert a.text == b.text == "abcd!"


# ---------------------------------------------------------------------------
# 6. Scalability (Deep Linear Sequence Without RecursionError)
# ---------------------------------------------------------------------------


def test_deep_linear_inserts_no_recursion_error() -> None:
    a = Replica("A")
    # Insert 2,000 characters sequentially as individual ops (depth 2000)
    for i in range(2000):
        a.insert(i, chr(ord("a") + (i % 26)))
    assert len(a) == 2000
    assert a.text[:5] == "abcde"
    assert a.text[-1] == chr(ord("a") + (1999 % 26))


# ---------------------------------------------------------------------------
# 7. 100-Seed 5-Replica Chaotic Network Fuzzing
# ---------------------------------------------------------------------------


def test_100_seed_5_replica_chaos_convergence() -> None:
    alphabet = "abcdeXYZ"
    for seed in range(100):
        rng = random.Random(seed)
        names = [f"R{i}" for i in range(5)]
        replicas = {n: Replica(n) for n in names}

        # Wire queues: target -> list of in-flight ops
        queues: dict[str, list] = {n: [] for n in names}
        # Track partition groups (subset disconnected temporarily)
        partitioned: set[str] = set()
        # Track logical anchors created on each replica
        saved_anchors: dict[str, list] = {n: [] for n in names}

        steps = 45
        for step in range(steps):
            if step == 15:
                # Partition 2 replicas away
                partitioned = set(rng.sample(names, 2))
            elif step == 30:
                # Heal partition via full anti-entropy exchange later
                partitioned = set()

            actor_name = rng.choice(names)
            actor = replicas[actor_name]
            action = rng.choices(
                ["insert", "delete", "undo", "redo", "cursor", "deliver"],
                weights=[32, 18, 12, 8, 10, 20],
            )[0]

            emitted = []
            if action == "insert":
                pos = rng.randint(0, len(actor))
                chunk = "".join(rng.choice(alphabet) for _ in range(rng.randint(1, 3)))
                emitted = actor.insert(pos, chunk)
            elif action == "delete" and len(actor) > 0:
                start = rng.randint(0, len(actor) - 1)
                length = rng.randint(1, min(2, len(actor) - start))
                emitted = actor.delete(start, length)
            elif action == "undo" and actor.can_undo:
                emitted = actor.undo()
            elif action == "redo" and actor.can_redo:
                emitted = actor.redo()
            elif action == "cursor":
                idx = rng.randint(0, len(actor))
                assoc = rng.choice(["before", "after"])
                anc = actor.anchor_at(idx, assoc=assoc)
                saved_anchors[actor_name].append(anc)
                resolved = actor.resolve_anchor(anc)
                assert 0 <= resolved <= len(actor)
            elif action == "deliver":
                q = queues[actor_name]
                if q:
                    # Deliver a random subset in shuffled order with possible duplicates
                    batch_n = rng.randint(1, min(5, len(q)))
                    for _ in range(batch_n):
                        idx = rng.randrange(len(q))
                        op = q.pop(idx)
                        if rng.random() < 0.25:
                            # Duplicate delivery
                            actor.apply(op)
                        actor.apply(op)

            # Enqueue emitted ops to peers (with drops/duplicates across partition)
            for op in emitted:
                for peer in names:
                    if peer == actor_name:
                        continue
                    same_side = (actor_name in partitioned) == (peer in partitioned)
                    if not same_side and rng.random() < 0.7:
                        continue  # dropped across partition
                    if rng.random() < 0.15:
                        continue  # transient packet drop
                    queues[peer].append(op)
                    if rng.random() < 0.2:
                        queues[peer].append(op)  # duplicate on wire

        # Drain remaining queues in random order
        for name in names:
            q = queues[name]
            rng.shuffle(q)
            replicas[name].apply_many(q)
            q.clear()

        # Partition heal via anti-entropy gossip (two shuffled passes ensure full convergence)
        all_ops = []
        for r in replicas.values():
            all_ops.extend(r.sync_state())
        for name in names:
            shuffled = list(all_ops)
            rng.shuffle(shuffled)
            replicas[name].apply_many(shuffled)

        # Assert Strong Eventual Consistency across all 5 replicas!
        texts = {name: replicas[name].text for name in names}
        assert len(set(texts.values())) == 1, f"Seed {seed} diverged: {texts}"
        final_len = len(next(iter(texts.values())))

        for name in names:
            assert replicas[name].pending_count == 0, f"Seed {seed} replica {name} has pending ops"
            # Every anchor created anywhere must resolve identically on ALL replicas within bounds
            for anc in saved_anchors[name]:
                positions = {p: replicas[p].resolve_anchor(anc) for p in names}
                assert len(set(positions.values())) == 1, f"Seed {seed} anchor {anc} diverged: {positions}"
                pos = next(iter(positions.values()))
                assert 0 <= pos <= final_len
