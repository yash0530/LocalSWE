from __future__ import annotations

import hashlib
import os
import random
import shutil
import signal
import stat
from contextlib import contextmanager
from pathlib import Path

import pytest

from bgraph import (
    ActionFailedError,
    BuildContext,
    BuildEngine,
    BuildError,
    ContentStore,
    CycleError,
    MissingInputError,
    SecurityError,
    StoreCorruptionError,
    Target,
    digest_path,
    parse_depfile,
    resolve_symlink_chain,
    validate_rel_path,
)


# ---------------------------------------------------------------------------
# 1. Merkle Digest Invariants
# ---------------------------------------------------------------------------


def test_digest_mtime_independent(tmp_path: Path) -> None:
    f = tmp_path / "data.txt"
    f.write_bytes(b"constant payload")
    d1 = digest_path(tmp_path, "data.txt")
    os.utime(f, (1_000_000, 1_000_000))
    d2 = digest_path(tmp_path, "data.txt")
    os.utime(f, (2_000_000, 2_000_000))
    d3 = digest_path(tmp_path, "data.txt")
    assert d1 == d2 == d3


def test_digest_tracks_permissions_type_relpath_and_empty_dirs(tmp_path: Path) -> None:
    # Mode sensitivity
    script = tmp_path / "run.sh"
    script.write_bytes(b"#!/bin/sh\necho hi\n")
    os.chmod(script, 0o644)
    d_644 = digest_path(tmp_path, "run.sh")
    os.chmod(script, 0o755)
    d_755 = digest_path(tmp_path, "run.sh")
    assert d_644 != d_755

    # Directory relative path sensitivity (move file between subdirs)
    tree = tmp_path / "tree"
    (tree / "a").mkdir(parents=True)
    (tree / "b").mkdir(parents=True)
    (tree / "a" / "f.txt").write_bytes(b"same")
    d_in_a = digest_path(tmp_path, "tree")
    shutil.move(str(tree / "a" / "f.txt"), str(tree / "b" / "f.txt"))
    d_in_b = digest_path(tmp_path, "tree")
    assert d_in_a != d_in_b

    # Empty directory addition must change digest
    (tree / "empty_new").mkdir()
    d_with_empty = digest_path(tmp_path, "tree")
    assert d_with_empty != d_in_b

    # Regular file vs symlink pointing to identical bytes must differ
    target = tmp_path / "real.txt"
    target.write_bytes(b"hello")
    os.chmod(target, 0o644)
    d_file = digest_path(tmp_path, "real.txt")
    link = tmp_path / "alias.txt"
    os.symlink("real.txt", link)
    d_link = digest_path(tmp_path, "alias.txt")
    assert d_file != d_link

    # Retargeting symlink inside workspace changes digest even with same target bytes
    other = tmp_path / "other.txt"
    other.write_bytes(b"hello")
    os.chmod(other, 0o644)
    link.unlink()
    os.symlink("other.txt", link)
    d_link2 = digest_path(tmp_path, "alias.txt")
    assert d_link2 != d_link

    # Modifying target of symlink changes symlink digest
    other.write_bytes(b"hello world")
    d_link3 = digest_path(tmp_path, "alias.txt")
    assert d_link3 != d_link2


# ---------------------------------------------------------------------------
# 2. Path Safety, Symlink Loops & Prefix Bypass
# ---------------------------------------------------------------------------


def test_prefix_collision_and_escape_rejected(tmp_path: Path) -> None:
    ws = tmp_path / "work"
    evil = tmp_path / "work_evil"
    ws.mkdir()
    evil.mkdir()
    (evil / "secret.txt").write_text("topsecret", encoding="utf-8")

    with pytest.raises(SecurityError):
        validate_rel_path(ws, "../work_evil/secret.txt")

    with pytest.raises(SecurityError):
        validate_rel_path(ws, "/etc/passwd")

    with pytest.raises(SecurityError):
        validate_rel_path(ws, "foo\x00bar")

    esc_link = ws / "escape.txt"
    os.symlink(str(evil / "secret.txt"), esc_link)
    with pytest.raises(SecurityError):
        validate_rel_path(ws, "escape.txt")
    with pytest.raises(SecurityError):
        resolve_symlink_chain(ws, esc_link)
    with pytest.raises(SecurityError):
        digest_path(ws, "escape.txt")


@contextmanager
def _time_limit(seconds: int, label: str):
    def _handler(signum, frame):
        raise TimeoutError(f"Timed out after {seconds}s: {label}")

    old = signal.signal(signal.SIGALRM, _handler)
    signal.alarm(seconds)
    try:
        yield
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, old)


def test_symlink_cycles_detected(tmp_path: Path) -> None:
    # Mutual file symlink loop
    a = tmp_path / "a"
    b = tmp_path / "b"
    os.symlink("b", a)
    os.symlink("a", b)
    with _time_limit(1, "resolve_symlink_chain cycle"):
        with pytest.raises(CycleError):
            resolve_symlink_chain(tmp_path, a)
    with _time_limit(1, "digest_path file symlink cycle"):
        with pytest.raises(CycleError):
            digest_path(tmp_path, "a")

    # Directory symlink loop pointing to ancestor
    d = tmp_path / "dir"
    sub = d / "sub"
    sub.mkdir(parents=True)
    os.symlink("..", sub / "loop")
    with _time_limit(1, "digest_path directory symlink cycle"):
        with pytest.raises(CycleError):
            digest_path(tmp_path, "dir")

    # Dangling symlink inside workspace raises MissingInputError
    os.symlink("does_not_exist.txt", tmp_path / "dangling")
    with _time_limit(1, "digest_path dangling symlink"):
        with pytest.raises(MissingInputError):
            digest_path(tmp_path, "dangling")


def test_depfile_parsing_edge_cases(tmp_path: Path) -> None:
    raw = """
# Leading comment
out/main.o: src/main.c \\
  inc/my\\ header.h inc/cost$$1.h \\
  inc/common.h # trailing comment
out/main.o: inc/common.h inc/extra.h
"""
    parsed = parse_depfile(raw)
    assert parsed == [
        "inc/common.h",
        "inc/cost$1.h",
        "inc/extra.h",
        "inc/my header.h",
        "src/main.c",
    ]

    with pytest.raises(SecurityError):
        parse_depfile("out.o: ../../outside.h", root=tmp_path)


# ---------------------------------------------------------------------------
# 3. CAS Atomicity & Corruption Detection
# ---------------------------------------------------------------------------


def test_cas_atomic_write_on_mid_write_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store = ContentStore(tmp_path / "cas")
    payload = b"important binary artifact " * 100
    expected_digest = hashlib.sha256(payload).hexdigest()
    dest = store.blob_path(expected_digest)

    real_fdopen = os.fdopen

    class FailingWriter:
        def __init__(self, fh):
            self._fh = fh

        def write(self, data):
            self._fh.write(data[:10])
            raise OSError("Simulated disk full mid-write")

        def flush(self):
            pass

        def fileno(self):
            return self._fh.fileno()

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            self._fh.close()
            return False

    def patched_fdopen(fd, mode="r", *args, **kwargs):
        fh = real_fdopen(fd, mode, *args, **kwargs)
        if "b" in mode and "w" in mode:
            return FailingWriter(fh)
        return fh

    monkeypatch.setattr(os, "fdopen", patched_fdopen)
    with pytest.raises(OSError):
        store.put(payload)

    monkeypatch.undo()
    assert not dest.exists(), "Partial artifact must not exist at final CAS path"
    # No stray temp files left behind
    leftovers = list((tmp_path / "cas" / "objects").rglob(".tmp-*"))
    assert leftovers == []

    # Subsequent healthy put succeeds cleanly
    assert store.put(payload) == expected_digest
    assert store.get(expected_digest) == payload


def test_cas_corruption_detected_and_healed_on_build(tmp_path: Path) -> None:
    (tmp_path / "in.txt").write_bytes(b"source-data")
    calls = 0

    def cmd(ctx: BuildContext) -> None:
        nonlocal calls
        calls += 1
        ctx.outputs[0].write_bytes(ctx.inputs[0].read_bytes() + b"-built")
        os.chmod(ctx.outputs[0], 0o755)

    engine = BuildEngine(tmp_path)
    engine.add_target(Target(name="t", inputs=("in.txt",), outputs=("out/t.bin",), command=cmd))
    res1 = engine.build()
    assert res1.executed == ["t"]
    blob_digest = res1.actions["t"].outputs["out/t.bin"]

    # Corrupt CAS blob
    blob_path = engine.store.blob_path(blob_digest)
    blob_path.write_bytes(b"CORRUPTED")
    assert engine.store.exists(blob_digest) is False
    assert engine.store.verify(blob_digest) is False
    with pytest.raises(StoreCorruptionError):
        engine.store.get(blob_digest)

    # Also remove output on disk to force rebuild (must NOT materialize corrupt bytes)
    (tmp_path / "out/t.bin").unlink()
    res2 = engine.build()
    assert res2.executed == ["t"]
    assert (tmp_path / "out/t.bin").read_bytes() == b"source-data-built"
    assert stat.S_IMODE(os.stat(tmp_path / "out/t.bin").st_mode) == 0o755
    assert engine.store.get(blob_digest) == b"source-data-built"


def test_restore_preserves_executable_mode(tmp_path: Path) -> None:
    (tmp_path / "src.sh").write_text("#!/bin/sh\necho ok\n", encoding="utf-8")
    engine = BuildEngine(tmp_path)

    def cmd(ctx: BuildContext) -> None:
        ctx.outputs[0].write_bytes(ctx.inputs[0].read_bytes())
        os.chmod(ctx.outputs[0], 0o755)

    engine.add_target(Target(name="tool", inputs=("src.sh",), outputs=("bin/tool",), command=cmd))
    engine.build()
    (tmp_path / "bin/tool").unlink()
    res = engine.build()
    assert res.restored == ["tool"]
    assert stat.S_IMODE(os.stat(tmp_path / "bin/tool").st_mode) == 0o755


# ---------------------------------------------------------------------------
# 4. Dynamic Depfiles & Early Cutoff
# ---------------------------------------------------------------------------


def test_dynamic_depfile_invalidation_and_replacement(tmp_path: Path) -> None:
    (tmp_path / "inc").mkdir()
    (tmp_path / "inc/a.h").write_text("V1", encoding="utf-8")
    (tmp_path / "inc/b.h").write_text("B1", encoding="utf-8")
    (tmp_path / "inc/c.h").write_text("C1", encoding="utf-8")
    (tmp_path / "main.c").write_text('#include "a.h"\n', encoding="utf-8")

    def compile_main(ctx: BuildContext) -> None:
        src = ctx.inputs[0].read_text(encoding="utf-8")
        headers = ["inc/a.h"]
        if "use_c" in (tmp_path / "inc/a.h").read_text(encoding="utf-8"):
            headers.append("inc/c.h")
        else:
            headers.append("inc/b.h")
        vals = [src.strip()] + [(tmp_path / h).read_text(encoding="utf-8").strip() for h in headers]
        ctx.outputs[0].write_text("|".join(vals), encoding="utf-8")
        assert ctx.depfile is not None
        ctx.depfile.write_text(f"out/main.o: main.c {' '.join(headers)}\n", encoding="utf-8")

    engine = BuildEngine(tmp_path)
    engine.add_target(
        Target(
            name="main",
            inputs=("main.c",),
            outputs=("out/main.o",),
            depfile="out/main.d",
            command=compile_main,
        )
    )
    engine.add_target(
        Target(
            name="link",
            inputs=("out/main.o",),
            outputs=("out/app",),
            deps=("main",),
            command=lambda ctx: ctx.outputs[0].write_text("APP:" + ctx.inputs[0].read_text(encoding="utf-8")),
        )
    )

    r1 = engine.build()
    assert r1.executed == ["main", "link"]

    # Touch mtime only -> ZERO rebuilds
    os.utime(tmp_path / "inc/b.h", (9_999_999, 9_999_999))
    os.utime(tmp_path / "main.c", (9_999_999, 9_999_999))
    r2 = engine.build()
    assert r2.executed == []

    # Edit discovered header inc/b.h -> rebuilds main & link!
    (tmp_path / "inc/b.h").write_text("B2", encoding="utf-8")
    r3 = engine.build()
    assert r3.executed == ["main", "link"]
    assert (tmp_path / "out/app").read_text(encoding="utf-8").endswith("|B2")

    # Switch inc/a.h to include inc/c.h instead of inc/b.h
    (tmp_path / "inc/a.h").write_text("use_c", encoding="utf-8")
    r4 = engine.build()
    assert r4.executed == ["main", "link"]
    assert (tmp_path / "out/app").read_text(encoding="utf-8").endswith("|C1")

    # Now editing old header inc/b.h MUST NOT rebuild main!
    (tmp_path / "inc/b.h").write_text("B3_UNUSED", encoding="utf-8")
    r5 = engine.build()
    assert r5.executed == []

    # Editing new header inc/c.h MUST rebuild main & link!
    (tmp_path / "inc/c.h").write_text("C2", encoding="utf-8")
    r6 = engine.build()
    assert r6.executed == ["main", "link"]
    assert (tmp_path / "out/app").read_text(encoding="utf-8").endswith("|C2")


def test_early_cutoff_on_byte_identical_output(tmp_path: Path) -> None:
    (tmp_path / "src.txt").write_text("hello # comment 1", encoding="utf-8")
    engine = BuildEngine(tmp_path)
    engine.add_target(
        Target(
            name="strip",
            inputs=("src.txt",),
            outputs=("out/stripped.txt",),
            command=lambda ctx: ctx.outputs[0].write_text(
                ctx.inputs[0].read_text(encoding="utf-8").split("#")[0].strip()
            ),
        )
    )
    engine.add_target(
        Target(
            name="down",
            inputs=("out/stripped.txt",),
            outputs=("out/final.txt",),
            deps=("strip",),
            command=lambda ctx: ctx.outputs[0].write_text(ctx.inputs[0].read_text(encoding="utf-8").upper()),
        )
    )
    engine.build()
    (tmp_path / "src.txt").write_text("hello # comment 2", encoding="utf-8")
    res = engine.build()
    assert res.executed == ["strip"]
    assert res.cached == ["down"]


# ---------------------------------------------------------------------------
# 5. Stale Output Pruning & Failed-Action Rollback
# ---------------------------------------------------------------------------


def test_stale_output_pruning_and_orphan_removal(tmp_path: Path) -> None:
    (tmp_path / "in.txt").write_text("x", encoding="utf-8")
    engine = BuildEngine(tmp_path)
    engine.add_target(
        Target(
            name="gen",
            inputs=("in.txt",),
            outputs=("out/a.txt", "out/b.txt"),
            command=lambda ctx: [p.write_text(p.name) for p in ctx.outputs],
        )
    )
    engine.add_target(
        Target(
            name="orphan",
            inputs=("in.txt",),
            outputs=("out/orphan.txt",),
            command=lambda ctx: ctx.outputs[0].write_text("orphan"),
        )
    )
    engine.build()
    assert (tmp_path / "out/b.txt").is_file()
    assert (tmp_path / "out/orphan.txt").is_file()

    # Shrink outputs of gen and remove orphan target
    engine.set_targets(
        [
            Target(
                name="gen",
                inputs=("in.txt",),
                outputs=("out/a.txt",),
                command=lambda ctx: ctx.outputs[0].write_text("a-only"),
            )
        ]
    )
    res = engine.build()
    assert (tmp_path / "out/a.txt").read_text(encoding="utf-8") == "a-only"
    assert not (tmp_path / "out/b.txt").exists()
    assert not (tmp_path / "out/orphan.txt").exists()
    assert set(res.pruned) == {"out/b.txt", "out/orphan.txt"}


def test_failed_action_rollback(tmp_path: Path) -> None:
    (tmp_path / "in.txt").write_text("good", encoding="utf-8")
    should_fail = False

    def flaky(ctx: BuildContext) -> None:
        ctx.outputs[0].write_text("partial-write", encoding="utf-8")
        if ctx.depfile is not None:
            ctx.depfile.write_text("out/f1.txt: in.txt\n", encoding="utf-8")
        if should_fail:
            raise RuntimeError("boom mid-action")
        ctx.outputs[1].write_text("complete", encoding="utf-8")

    engine = BuildEngine(tmp_path)
    engine.add_target(
        Target(
            name="ok",
            inputs=("in.txt",),
            outputs=("out/ok.txt",),
            command=lambda ctx: ctx.outputs[0].write_text("ok:" + ctx.inputs[0].read_text()),
        )
    )
    engine.add_target(
        Target(
            name="flaky",
            inputs=("in.txt",),
            outputs=("out/f1.txt", "out/f2.txt"),
            depfile="out/f.d",
            command=flaky,
        )
    )
    engine.build()
    assert (tmp_path / "out/f1.txt").is_file()
    assert (tmp_path / "out/f2.txt").is_file()

    # Now mutate input and fail mid-action
    should_fail = True
    (tmp_path / "in.txt").write_text("bad", encoding="utf-8")
    with pytest.raises(ActionFailedError):
        engine.build()

    # No partial or stale outputs from flaky may remain on disk
    assert not (tmp_path / "out/f1.txt").exists()
    assert not (tmp_path / "out/f2.txt").exists()
    assert not (tmp_path / "out/f.d").exists()
    # Unrelated target ok still valid
    assert (tmp_path / "out/ok.txt").is_file()

    # Recovering must rebuild flaky cleanly from scratch (no stale cache hit!)
    should_fail = False
    res = engine.build()
    assert "flaky" in res.executed
    assert (tmp_path / "out/f1.txt").read_text(encoding="utf-8") == "partial-write"
    assert (tmp_path / "out/f2.txt").read_text(encoding="utf-8") == "complete"


def test_output_collision_with_non_dep_input_rejected(tmp_path: Path) -> None:
    (tmp_path / "shared.txt").write_text("src", encoding="utf-8")
    engine = BuildEngine(tmp_path)
    engine.add_target(Target(name="a", outputs=("shared.txt",), command=lambda ctx: ctx.outputs[0].write_text("gen")))
    engine.add_target(Target(name="b", inputs=("shared.txt",), outputs=("out.txt",), command=lambda ctx: None))
    with pytest.raises(BuildError):
        engine.build()


# ---------------------------------------------------------------------------
# 6. 40-Step Randomized Mutation Differential Test vs Clean Reference Build
# ---------------------------------------------------------------------------


def _snapshot_tree(root: Path, paths: list[str]) -> dict[str, tuple[bytes, int] | None]:
    snap: dict[str, tuple[bytes, int] | None] = {}
    for rel in sorted(paths):
        p = root / rel
        if p.is_file() and not p.is_symlink():
            snap[rel] = (p.read_bytes(), stat.S_IMODE(os.stat(p).st_mode))
        else:
            snap[rel] = None
    return snap


def _build_demo_graph(
    root: Path,
    *,
    include_extra_out: bool,
    mode_flag: str,
) -> BuildEngine:
    engine = BuildEngine(root)

    def gen_cfg(ctx: BuildContext) -> None:
        items = []
        assets_dir = ctx.inputs[0]
        for dp, dns, fns in os.walk(assets_dir):
            dns.sort()
            fns.sort()
            for dn in dns:
                rel = os.path.relpath(Path(dp) / dn, assets_dir).replace(os.sep, "/")
                items.append(f"D:{rel}")
            for fn in fns:
                fp = Path(dp) / fn
                rel = os.path.relpath(fp, assets_dir).replace(os.sep, "/")
                m = stat.S_IMODE(os.stat(fp).st_mode)
                items.append(f"F:{rel}:{m:o}:{fp.read_text(encoding='utf-8')}")
        body = "\n".join(items)
        ctx.outputs[0].write_text(f"{body}|flag={mode_flag}", encoding="utf-8")
        if include_extra_out:
            ctx.outputs[1].write_text(f"EXTRA:{len(body)}", encoding="utf-8")

    def compile_unit(unit: str):
        def _cmd(ctx: BuildContext) -> None:
            src = ctx.inputs[0].read_text(encoding="utf-8")
            # Dynamically include headers referenced by @inc:<rel>
            headers: list[str] = []
            parts = [src]
            for line in src.splitlines():
                if line.startswith("@inc:"):
                    hrel = line.split(":", 1)[1].strip()
                    headers.append(hrel)
                    hp = root / hrel
                    parts.append(hp.read_text(encoding="utf-8"))
            ctx.outputs[0].write_text(f"{unit}::" + "|".join(parts), encoding="utf-8")
            assert ctx.depfile is not None
            dep_line = f"out/{unit}.o: src/{unit}.txt " + " ".join(headers) + "\n"
            ctx.depfile.write_text(dep_line, encoding="utf-8")
        return _cmd

    def link_all(ctx: BuildContext) -> None:
        chunks = [p.read_text(encoding="utf-8") for p in ctx.inputs]
        ctx.outputs[0].write_text("\n===\n".join(chunks), encoding="utf-8")
        os.chmod(ctx.outputs[0], 0o755 if mode_flag == "exec" else 0o644)

    cfg_outs = ("out/cfg.txt", "out/cfg.extra") if include_extra_out else ("out/cfg.txt",)
    engine.add_target(
        Target(
            name="cfg",
            inputs=("assets",),
            outputs=cfg_outs,
            params={"mode": mode_flag},
            command=gen_cfg,
        )
    )

    engine.add_target(
        Target(
            name="u1",
            inputs=("src/u1.txt",),
            outputs=("out/u1.o",),
            depfile="out/u1.d",
            command=compile_unit("u1"),
        )
    )
    engine.add_target(
        Target(
            name="u2",
            inputs=("src/u2.txt",),
            outputs=("out/u2.o",),
            depfile="out/u2.d",
            command=compile_unit("u2"),
        )
    )
    engine.add_target(
        Target(
            name="link",
            inputs=("out/cfg.txt", "out/u1.o", "out/u2.o"),
            outputs=("out/app.bin",),
            deps=("cfg", "u1", "u2"),
            command=link_all,
        )
    )
    return engine


def test_40_step_randomized_differential_against_clean_build(tmp_path: Path) -> None:
    rng = random.Random(20261230)
    inc_root = tmp_path / "inc"
    ref_root = tmp_path / "ref"

    def init_ws(root: Path) -> None:
        (root / "assets" / "sub").mkdir(parents=True)
        (root / "assets" / "a.txt").write_text("alpha", encoding="utf-8")
        (root / "assets" / "sub" / "b.txt").write_text("beta", encoding="utf-8")
        (root / "inc").mkdir()
        (root / "inc" / "h1.h").write_text("H1_0", encoding="utf-8")
        (root / "inc" / "h2.h").write_text("H2_0", encoding="utf-8")
        (root / "inc" / "h3.h").write_text("H3_0", encoding="utf-8")
        (root / "src").mkdir()
        (root / "src" / "u1.txt").write_text("@inc:inc/h1.h\nu1_0", encoding="utf-8")
        (root / "src" / "u2.txt").write_text("@inc:inc/h2.h\nu2_0", encoding="utf-8")

    init_ws(inc_root)
    init_ws(ref_root)

    tracked_outputs = ["out/cfg.txt", "out/cfg.extra", "out/u1.o", "out/u2.o", "out/app.bin"]
    include_extra = True
    mode_flag = "exec"

    inc_engine = _build_demo_graph(inc_root, include_extra_out=include_extra, mode_flag=mode_flag)
    r0 = inc_engine.build()
    assert len(r0.executed) == 4

    for step in range(40):
        op = rng.choice(
            [
                "edit_header",
                "edit_src_includes",
                "chmod_asset",
                "add_remove_empty_dir",
                "utime_only",
                "toggle_extra_out",
                "toggle_mode_flag",
                "delete_output_file",
                "noop",
            ]
        )
        expect_zero_exec = False

        if op == "edit_header":
            h = rng.choice(["h1.h", "h2.h", "h3.h"])
            val = f"{h}_v{step}_{rng.randint(10, 99)}"
            for r in (inc_root, ref_root):
                (r / "inc" / h).write_text(val, encoding="utf-8")
        elif op == "edit_src_includes":
            u = rng.choice(["u1.txt", "u2.txt"])
            h = rng.choice(["h1.h", "h2.h", "h3.h"])
            val = f"@inc:inc/{h}\n{u}_v{step}"
            for r in (inc_root, ref_root):
                (r / "src" / u).write_text(val, encoding="utf-8")
        elif op == "chmod_asset":
            m = rng.choice([0o644, 0o755])
            for r in (inc_root, ref_root):
                os.chmod(r / "assets" / "a.txt", m)
        elif op == "add_remove_empty_dir":
            dname = f"empty_{rng.randint(1, 3)}"
            for r in (inc_root, ref_root):
                dp = r / "assets" / dname
                if dp.exists():
                    dp.rmdir()
                else:
                    dp.mkdir()
        elif op == "utime_only":
            expect_zero_exec = True
            ts = 1_700_000_000 + step * 10
            os.utime(inc_root / "src" / "u1.txt", (ts, ts))
            os.utime(inc_root / "inc" / "h1.h", (ts, ts))
            os.utime(inc_root / "assets" / "a.txt", (ts, ts))
        elif op == "toggle_extra_out":
            include_extra = not include_extra
        elif op == "toggle_mode_flag":
            mode_flag = "plain" if mode_flag == "exec" else "exec"
        elif op == "delete_output_file":
            expect_zero_exec = True
            target_out = rng.choice(["out/u1.o", "out/app.bin"])
            p = inc_root / target_out
            if p.exists():
                p.unlink()
        elif op == "noop":
            expect_zero_exec = True

        inc_engine = _build_demo_graph(inc_root, include_extra_out=include_extra, mode_flag=mode_flag)
        inc_res = inc_engine.build()
        if expect_zero_exec:
            assert inc_res.executed == [], f"step {step} ({op}) unexpectedly rebuilt: {inc_res.executed}"

        # Clean from-scratch reference build in ref_root
        shutil.rmtree(ref_root / ".bgraph", ignore_errors=True)
        shutil.rmtree(ref_root / "out", ignore_errors=True)
        ref_engine = _build_demo_graph(ref_root, include_extra_out=include_extra, mode_flag=mode_flag)
        ref_res = ref_engine.build()
        assert len(inc_res.executed) <= len(ref_res.executed)

        assert _snapshot_tree(inc_root, tracked_outputs) == _snapshot_tree(
            ref_root, tracked_outputs
        ), f"Mismatch vs clean build at step {step} (op={op})"
