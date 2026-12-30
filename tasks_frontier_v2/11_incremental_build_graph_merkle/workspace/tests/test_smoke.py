from __future__ import annotations

from pathlib import Path

import pytest

from bgraph import BuildContext, BuildEngine, ContentStore, CycleError, Target


def test_basic_build_and_cache_hit(tmp_path: Path) -> None:
    (tmp_path / "src.txt").write_text("hello", encoding="utf-8")
    calls: list[str] = []

    def gen_a(ctx: BuildContext) -> None:
        calls.append("a")
        ctx.outputs[0].write_text(ctx.inputs[0].read_text(encoding="utf-8").upper(), encoding="utf-8")

    def gen_b(ctx: BuildContext) -> None:
        calls.append("b")
        ctx.outputs[0].write_text(ctx.inputs[0].read_text(encoding="utf-8") + "!", encoding="utf-8")

    engine = BuildEngine(tmp_path)
    engine.add_target(Target(name="a", inputs=("src.txt",), outputs=("out/a.txt",), command=gen_a))
    engine.add_target(Target(name="b", inputs=("out/a.txt",), outputs=("out/b.txt",), deps=("a",), command=gen_b))

    res1 = engine.build()
    assert res1.executed == ["a", "b"]
    assert (tmp_path / "out/b.txt").read_text(encoding="utf-8") == "HELLO!"

    res2 = engine.build()
    assert res2.executed == []
    assert set(res2.cached) == {"a", "b"}
    assert calls == ["a", "b"]


def test_declared_input_change_rebuilds_downstream(tmp_path: Path) -> None:
    (tmp_path / "src.txt").write_text("one", encoding="utf-8")
    engine = BuildEngine(tmp_path)
    engine.add_target(
        Target(
            name="a",
            inputs=("src.txt",),
            outputs=("out/a.txt",),
            command=lambda ctx: ctx.outputs[0].write_text(ctx.inputs[0].read_text() + "_a"),
        )
    )
    engine.add_target(
        Target(
            name="b",
            inputs=("out/a.txt",),
            outputs=("out/b.txt",),
            deps=("a",),
            command=lambda ctx: ctx.outputs[0].write_text(ctx.inputs[0].read_text() + "_b"),
        )
    )

    engine.build()
    (tmp_path / "src.txt").write_text("two", encoding="utf-8")
    res = engine.build()
    assert res.executed == ["a", "b"]
    assert (tmp_path / "out/b.txt").read_text(encoding="utf-8") == "two_a_b"


def test_dependency_cycle_raises(tmp_path: Path) -> None:
    engine = BuildEngine(tmp_path)
    engine.add_target(Target(name="a", deps=("b",)))
    engine.add_target(Target(name="b", deps=("a",)))
    with pytest.raises(CycleError):
        engine.build()


def test_content_store_roundtrip(tmp_path: Path) -> None:
    store = ContentStore(tmp_path / "cas")
    digest = store.put(b"payload")
    assert store.exists(digest)
    assert store.get(digest) == b"payload"
    assert store.verify(digest) is True
