from __future__ import annotations

from crdt import Replica


def test_two_replica_sequential_insert_and_delete() -> None:
    a = Replica("A")
    b = Replica("B")

    ops1 = a.insert(0, "hi")
    b.apply_many(ops1)
    assert b.text == "hi"

    ops2 = b.insert(2, "!")
    a.apply_many(ops2)
    assert a.text == "hi!"
    assert b.text == "hi!"

    ops3 = a.delete(0, 1)
    b.apply_many(ops3)
    assert a.text == "i!"
    assert b.text == "i!"


def test_duplicate_delivery_is_idempotent() -> None:
    a = Replica("A")
    b = Replica("B")

    ops = a.insert(0, "abc")
    b.apply_many(ops)
    b.apply_many(ops)
    assert b.text == "abc"


def test_basic_cursor_tracking() -> None:
    a = Replica("A")
    b = Replica("B")

    ops = a.insert(0, "world")
    b.apply_many(ops)
    a.set_cursor("c", 5, assoc="after")

    suffix_ops = b.insert(5, "!")
    a.apply_many(suffix_ops)
    assert a.text == "world!"
    assert a.get_cursor("c") == 5


def test_basic_single_replica_undo_redo() -> None:
    a = Replica("A")
    a.insert(0, "hello")
    a.insert(5, " world")
    assert a.text == "hello world"
    a.undo()
    assert a.text == "hello"
    a.redo()
    assert a.text == "hello world"
    a.delete(0, 5)
    assert a.text == " world"
    a.undo()
    assert a.text == "hello world"
