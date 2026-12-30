import random
import pytest

from ssa_ir import (
    BasicBlock,
    BinOp,
    Branch,
    Const,
    Copy,
    Function,
    Jump,
    Phi,
    Return,
    UnOp,
    Var,
    allocate_registers,
    build_interference,
    compute_dominance,
    compute_liveness,
    dce,
    dominates,
    execute,
    execute_allocated,
    from_ssa,
    iterated_df,
    sccp,
    split_critical_edges,
    to_ssa,
    verify_ssa,
)


def _reference_dom_sets(fn: Function) -> dict[str, set[str]]:
    rpo = fn.rpo()
    rpo_set = set(rpo)
    preds = fn.preds(only_reachable=True)
    dom = {b: ({fn.entry} if b == fn.entry else set(rpo_set)) for b in rpo}
    changed = True
    while changed:
        changed = False
        for b in rpo[1:]:
            ps = [p for p in preds[b] if p in rpo_set]
            nd = set.intersection(*(dom[p] for p in ps)) | {b}
            if nd != dom[b]:
                dom[b] = nd
                changed = True
    return dom


def _reference_df(fn: Function, dom_sets: dict[str, set[str]]) -> dict[str, set[str]]:
    rpo = fn.rpo()
    rpo_set = set(rpo)
    preds = fn.preds(only_reachable=True)
    df: dict[str, set[str]] = {b: set() for b in rpo}
    for b in rpo:
        for a in rpo:
            if any((a in dom_sets[p] and (a == b or a not in dom_sets[b])) for p in preds[b] if p in rpo_set):
                df[a].add(b)
    return df


def _reference_liveness(fn: Function) -> tuple[dict[str, set[str]], dict[str, set[str]]]:
    blocks = sorted(fn.blocks)
    use_m, def_m = {}, {}
    for b in blocks:
        u, d = set(), set()
        for ins in fn.blocks[b].instrs:
            for x in ins.uses():
                if x not in d:
                    u.add(x)
            for x in ins.defs():
                d.add(x)
        for x in fn.blocks[b].term.uses():
            if x not in d:
                u.add(x)
        use_m[b], def_m[b] = u, d
    li = {b: set() for b in blocks}
    lo = {b: set() for b in blocks}
    changed = True
    while changed:
        changed = False
        for b in reversed(blocks):
            new_lo = set().union(*(li[s] for s in fn.succs(b) if s in li)) if fn.succs(b) else set()
            new_li = use_m[b] | (new_lo - def_m[b])
            if new_lo != lo[b] or new_li != li[b]:
                lo[b], li[b] = new_lo, new_li
                changed = True
    return li, lo


def _verify_regalloc_invariants(res, k: int) -> None:
    fn = res.function
    valid_regs = {f"r{i}" for i in range(k)}
    for blk in fn.blocks.values():
        for ins in blk.instrs:
            assert not isinstance(ins, Phi)
            for v in ins.defs() + ins.uses():
                assert v in res.assignment, f"unassigned var {v}"
                assert res.assignment[v] in valid_regs
        for v in blk.term.uses():
            assert v in res.assignment, f"unassigned term var {v}"
            assert res.assignment[v] in valid_regs

    # Recompute exact liveness & interference from scratch on res.function
    li, lo = _reference_liveness(fn)
    p_slots = res.param_slots
    for lbl, blk in fn.blocks.items():
        live = set(lo[lbl])
        live.update(u for u in blk.term.uses() if u not in p_slots)
        for ins in reversed(blk.instrs):
            defs = [d for d in ins.defs() if d not in p_slots]
            copy_src = ins.src.name if isinstance(ins, Copy) and isinstance(ins.src, Var) else None
            for d in defs:
                for x in live:
                    if x != d and x != copy_src:
                        assert res.assignment[d] != res.assignment[x], (
                            f"interference conflict in {lbl}: {d} and {x} both assigned {res.assignment[d]}"
                        )
            for d in defs:
                live.discard(d)
            for u in ins.uses():
                if u not in p_slots:
                    live.add(u)

    entry_params = [p for p in fn.params if p not in p_slots]
    for i, p in enumerate(entry_params):
        for q in entry_params[i + 1 :]:
            assert res.assignment[p] != res.assignment[q], (
                f"param conflict: {p} and {q} share {res.assignment[p]}"
            )


def _verify_minimal_phis(orig: Function, ssa_fn: Function) -> None:
    dom = compute_dominance(orig)
    reachable = set(dom.rpo)
    def_blocks: dict[str, set[str]] = {}
    for p in orig.params:
        def_blocks.setdefault(p, set()).add(orig.entry)
    for lbl in dom.rpo:
        for ins in orig.blocks[lbl].instrs:
            for d in ins.defs():
                def_blocks.setdefault(d, set()).add(lbl)
    expected_phi_counts: dict[str, int] = {lbl: 0 for lbl in reachable}
    for var, dbs in def_blocks.items():
        idf = iterated_df(dom, dbs)
        for b in idf:
            expected_phi_counts[b] += 1
    for lbl in reachable:
        actual = sum(1 for ins in ssa_fn.blocks[lbl].instrs if isinstance(ins, Phi))
        assert actual == expected_phi_counts[lbl], (
            f"block {lbl}: expected {expected_phi_counts[lbl]} minimal phis, got {actual}"
        )


def _make_nested_diamond() -> Function:
    return Function(
        name="nested_diamond",
        params=["a", "b", "c"],
        entry="entry",
        blocks={
            "entry": BasicBlock("entry", [Copy("x", Var("a"))], Branch(Var("b"), "l1", "r1")),
            "l1": BasicBlock("l1", [BinOp("x", "add", Var("x"), Const(1))], Branch(Var("c"), "l2", "l3")),
            "l2": BasicBlock("l2", [BinOp("x", "mul", Var("x"), Const(2))], Jump("ljoin")),
            "l3": BasicBlock("l3", [BinOp("x", "sub", Var("x"), Const(5))], Jump("ljoin")),
            "ljoin": BasicBlock("ljoin", [BinOp("y", "add", Var("x"), Var("a"))], Jump("merge")),
            "r1": BasicBlock("r1", [BinOp("x", "add", Var("a"), Var("c")), Copy("y", Var("x"))], Jump("merge")),
            "merge": BasicBlock("merge", [BinOp("res", "add", Var("x"), Var("y"))], Return(Var("res"))),
        },
    )


def _make_loop_sum() -> Function:
    return Function(
        name="loop_sum",
        params=["n", "step"],
        entry="entry",
        blocks={
            "entry": BasicBlock("entry", [Copy("i", Const(0)), Copy("acc", Const(0))], Jump("header")),
            "header": BasicBlock("header", [BinOp("cond", "lt", Var("i"), Var("n"))], Branch(Var("cond"), "body", "exit")),
            "body": BasicBlock(
                "body",
                [
                    BinOp("acc", "add", Var("acc"), Var("i")),
                    BinOp("acc", "xor", Var("acc"), Var("step")),
                    BinOp("i", "add", Var("i"), Const(1)),
                ],
                Jump("header"),
            ),
            "exit": BasicBlock("exit", [], Return(Var("acc"))),
        },
    )


def _make_irreducible_cfg() -> Function:
    # Classic irreducible two-entry loop: entry -> {A, B}, A <-> B, both exit to end
    return Function(
        name="irreducible",
        params=["flag", "k"],
        entry="entry",
        blocks={
            "entry": BasicBlock("entry", [Copy("x", Const(1)), Copy("cnt", Var("k"))], Branch(Var("flag"), "A", "B")),
            "A": BasicBlock(
                "A",
                [
                    BinOp("x", "add", Var("x"), Const(3)),
                    BinOp("cnt", "sub", Var("cnt"), Const(1)),
                    BinOp("go", "lt", Const(0), Var("cnt")),
                ],
                Branch(Var("go"), "B", "exit"),
            ),
            "B": BasicBlock(
                "B",
                [
                    BinOp("x", "mul", Var("x"), Const(2)),
                    BinOp("cnt", "sub", Var("cnt"), Const(1)),
                    BinOp("go", "lt", Const(0), Var("cnt")),
                ],
                Branch(Var("go"), "A", "exit"),
            ),
            "exit": BasicBlock("exit", [], Return(Var("x"))),
        },
    )


def _make_swap_and_lost_copy_ssa() -> Function:
    # Loop with simultaneous swap (a, b) = (b, a + b) (Fibonacci) + critical exit edge
    return Function(
        name="fib_swap",
        params=["n"],
        entry="entry",
        blocks={
            "entry": BasicBlock("entry", [], Jump("loop")),
            "loop": BasicBlock(
                "loop",
                [
                    Phi("i", {"entry": Const(0), "body": Var("i_next")}),
                    Phi("a", {"entry": Const(0), "body": Var("b")}),
                    Phi("b", {"entry": Const(1), "body": Var("a")}),
                    Phi("acc", {"entry": Const(0), "body": Var("acc_next")}),
                    BinOp("cond", "lt", Var("i"), Var("n")),
                ],
                Branch(Var("cond"), "body", "exit"),
            ),
            "body": BasicBlock(
                "body",
                [
                    BinOp("i_next", "add", Var("i"), Const(1)),
                    BinOp("acc_next", "add", Var("acc"), Var("a")),
                ],
                Jump("loop"),
            ),
            "exit": BasicBlock("exit", [BinOp("r", "add", Var("acc"), Var("b"))], Return(Var("r"))),
        },
    )


def _make_lost_copy_ssa() -> Function:
    # Classic Briggs lost-copy pattern: x_old is used in exit while x_phi is updated in latch
    return Function(
        name="lost_copy",
        params=["n"],
        entry="entry",
        blocks={
            "entry": BasicBlock("entry", [], Jump("hdr")),
            "hdr": BasicBlock(
                "hdr",
                [
                    Phi("x", {"entry": Const(1), "hdr": Var("x_next")}),
                    Phi("i", {"entry": Const(0), "hdr": Var("i_next")}),
                    BinOp("x_next", "add", Var("x"), Const(10)),
                    BinOp("i_next", "add", Var("i"), Const(1)),
                    BinOp("cont", "lt", Var("i_next"), Var("n")),
                ],
                Branch(Var("cont"), "hdr", "exit"),
            ),
            "exit": BasicBlock("exit", [BinOp("out", "add", Var("x"), Const(0))], Return(Var("out"))),
        },
    )


def _make_high_pressure_fn() -> Function:
    # 6 simultaneously live values across operations -> requires spilling at k=2, 3, 4
    return Function(
        name="high_pressure",
        params=["p0", "p1", "p2", "p3"],
        entry="entry",
        blocks={
            "entry": BasicBlock(
                "entry",
                [
                    BinOp("v0", "add", Var("p0"), Var("p1")),
                    BinOp("v1", "sub", Var("p2"), Var("p3")),
                    BinOp("v2", "xor", Var("p0"), Var("p2")),
                    BinOp("v3", "add", Var("p1"), Var("p3")),
                    BinOp("v4", "mul", Var("v0"), Var("v1")),
                    BinOp("v5", "add", Var("v2"), Var("v3")),
                    BinOp("t0", "add", Var("v4"), Var("p0")),
                    BinOp("t1", "add", Var("v5"), Var("p1")),
                    BinOp("t2", "xor", Var("t0"), Var("p2")),
                    BinOp("t3", "add", Var("t1"), Var("p3")),
                    BinOp("t4", "add", Var("t2"), Var("v0")),
                    BinOp("t5", "add", Var("t3"), Var("v1")),
                    BinOp("t6", "sub", Var("t4"), Var("v2")),
                    BinOp("t7", "add", Var("t5"), Var("v3")),
                    BinOp("out", "add", Var("t6"), Var("t7")),
                ],
                Return(Var("out")),
            )
        },
    )


def _make_sccp_foldable_ssa() -> Function:
    return Function(
        name="sccp_fold",
        params=["x"],
        entry="entry",
        blocks={
            "entry": BasicBlock(
                "entry",
                [
                    Copy("c1", Const(3)),
                    Copy("c2", Const(4)),
                    BinOp("sum", "add", Var("c1"), Var("c2")),
                    BinOp("flag", "eq", Var("sum"), Const(7)),
                ],
                Branch(Var("flag"), "taken", "dead"),
            ),
            "taken": BasicBlock("taken", [Copy("v1", Const(42))], Jump("merge")),
            "dead": BasicBlock("dead", [BinOp("v2", "add", Var("x"), Const(99))], Jump("merge")),
            "merge": BasicBlock(
                "merge",
                [
                    Phi("m", {"taken": Var("v1"), "dead": Var("v2")}),
                    BinOp("r", "add", Var("m"), Const(8)),
                ],
                Return(Var("r")),
            ),
        },
    )


# ---------------------------------------------------------------------------
# 1. Dominators & Dominance Frontiers
# ---------------------------------------------------------------------------


def test_dominance_nested_diamond_and_loop():
    for fn in (_make_nested_diamond(), _make_loop_sum()):
        dom = compute_dominance(fn)
        ref_dom_sets = _reference_dom_sets(fn)
        ref_df = _reference_df(fn, ref_dom_sets)
        for b in dom.rpo:
            for a in dom.rpo:
                assert dominates(dom, a, b) == (a in ref_dom_sets[b]), (
                    f"{fn.name}: dominates({a}, {b}) mismatch"
                )
            assert dom.df[b] == ref_df[b], (
                f"{fn.name}: DF[{b}] mismatch: got {dom.df[b]}, expected {ref_df[b]}"
            )


def test_dominance_irreducible_cfg_and_iterated_df():
    fn = _make_irreducible_cfg()
    dom = compute_dominance(fn)
    ref_dom_sets = _reference_dom_sets(fn)
    ref_df = _reference_df(fn, ref_dom_sets)
    for b in dom.rpo:
        for a in dom.rpo:
            assert dominates(dom, a, b) == (a in ref_dom_sets[b]), (
                f"{fn.name}: dominates({a}, {b}) mismatch"
            )
        assert dom.df[b] == ref_df[b], (
            f"{fn.name}: DF[{b}] mismatch: got {dom.df[b]}, expected {ref_df[b]}"
        )
    # Full iterated dominance frontier for A and B includes both A and B
    assert iterated_df(dom, {"A"}) >= {"A", "B", "exit"}
    assert iterated_df(dom, {"B"}) >= {"A", "B", "exit"}


# ---------------------------------------------------------------------------
# 2. Minimal SSA & verify_ssa
# ---------------------------------------------------------------------------


def test_minimal_ssa_diamond_and_loop():
    cases = [
        (_make_nested_diamond(), [{"a": 3, "b": 1, "c": 1}, {"a": 3, "b": 1, "c": 0}, {"a": 7, "b": 0, "c": 1}]),
        (_make_loop_sum(), [{"n": 0, "step": 3}, {"n": 10, "step": 5}, {"n": 25, "step": 17}]),
    ]
    for fn, inputs in cases:
        ssa_fn = to_ssa(fn)
        verify_ssa(ssa_fn)
        _verify_minimal_phis(fn, ssa_fn)
        for args in inputs:
            assert execute(ssa_fn, args) == execute(fn, args), f"{fn.name} mismatch on {args}"


def test_minimal_ssa_irreducible_cfg():
    fn = _make_irreducible_cfg()
    ssa_fn = to_ssa(fn)
    verify_ssa(ssa_fn)
    _verify_minimal_phis(fn, ssa_fn)
    for args in ({"flag": 1, "k": 5}, {"flag": 0, "k": 6}, {"flag": 1, "k": 1}):
        assert execute(ssa_fn, args) == execute(fn, args), f"{fn.name} mismatch on {args}"


# ---------------------------------------------------------------------------
# 3. SCCP, DCE, Critical-Edge Splitting, Lost-Copy & Swap SSA Destruction
# ---------------------------------------------------------------------------


def test_sccp_folds_constant_branch_and_phi():
    fn = _make_sccp_foldable_ssa()
    verify_ssa(fn)
    opt = dce(sccp(fn))
    assert "dead" not in opt.blocks
    assert isinstance(opt.blocks["entry"].term, Jump)
    assert opt.blocks["entry"].term.target == "taken"
    assert isinstance(opt.blocks["merge"].term, Return)
    assert opt.blocks["merge"].term.value == Const(50)
    assert execute(opt, {"x": 123}) == 50
    assert execute(opt, {"x": -999}) == 50


def test_sccp_non_constant_phi_and_loop_soundness():
    # Two distinct constants meeting at a phi MUST become BOTTOM (never over-fold)
    fn = Function(
        name="sccp_bottom",
        params=["cond"],
        entry="entry",
        blocks={
            "entry": BasicBlock("entry", [], Branch(Var("cond"), "t", "f")),
            "t": BasicBlock("t", [Copy("v1", Const(1))], Jump("m")),
            "f": BasicBlock("f", [Copy("v2", Const(2))], Jump("m")),
            "m": BasicBlock("m", [Phi("p", {"t": Var("v1"), "f": Var("v2")}), BinOp("r", "add", Var("p"), Const(10))], Return(Var("r"))),
        },
    )
    verify_ssa(fn)
    opt = dce(sccp(fn))
    assert execute(opt, {"cond": 1}) == 11
    assert execute(opt, {"cond": 0}) == 12

    # Loop counter phi initialized to 0 and incremented MUST stay sound under SCCP
    loop_ssa = to_ssa(_make_loop_sum())
    opt_loop = dce(sccp(loop_ssa))
    verify_ssa(opt_loop)
    for args in ({"n": 0, "step": 3}, {"n": 6, "step": 1}, {"n": 12, "step": 7}):
        assert execute(opt_loop, args) == execute(_make_loop_sum(), args)


def test_critical_edge_splitting():
    fn = _make_lost_copy_ssa()
    assert fn.is_critical_edge("hdr", "hdr")
    split = split_critical_edges(fn)
    for u in split.blocks:
        for v in split.succs(u):
            assert not split.is_critical_edge(u, v), f"critical edge ({u}, {v}) not split"
    verify_ssa(split)
    for n in (1, 2, 5, 8):
        assert execute(split, {"n": n}) == execute(fn, {"n": n})


def test_ssa_destruction_parallel_swap():
    fn = _make_swap_and_lost_copy_ssa()
    verify_ssa(fn)
    out = from_ssa(fn)
    for blk in out.blocks.values():
        assert all(not isinstance(ins, Phi) for ins in blk.instrs)
    for n in (0, 1, 2, 4, 7, 12):
        assert execute(out, {"n": n}) == execute(fn, {"n": n}), (
            f"{fn.name} failed after from_ssa for n={n}"
        )


def test_ssa_destruction_lost_copy():
    fn = _make_lost_copy_ssa()
    verify_ssa(fn)
    out = from_ssa(fn)
    for blk in out.blocks.values():
        assert all(not isinstance(ins, Phi) for ins in blk.instrs)
    for n in (0, 1, 2, 4, 7, 12):
        assert execute(out, {"n": n}) == execute(fn, {"n": n}), (
            f"{fn.name} failed after from_ssa for n={n}"
        )


# ---------------------------------------------------------------------------
# 4. Liveness & Chaitin-Briggs Register Allocation with Spilling (k=2,3,4)
# ---------------------------------------------------------------------------


def test_liveness_fixed_point_on_loop():
    fn = _make_loop_sum()
    li, lo = compute_liveness(fn)
    ref_li, ref_lo = _reference_liveness(fn)
    assert li == ref_li
    assert lo == ref_lo


def test_regalloc_high_pressure_spilling_k2_k3_k4():
    fn = _make_high_pressure_fn()
    inputs = [{"p0": 1, "p1": 2, "p2": 3, "p3": 4}, {"p0": -7, "p1": 11, "p2": 5, "p3": 9}]
    work = from_ssa(dce(sccp(to_ssa(fn))))
    for k in (2, 3, 4):
        res = allocate_registers(work, k=k)
        _verify_regalloc_invariants(res, k)
        for args in inputs:
            expected = execute(fn, args)
            actual = execute_allocated(res, args)
            assert actual == expected, f"{fn.name} k={k} args={args}: got {actual}, expected {expected}"


def test_regalloc_loops_swaps_and_irreducible_k2_k3_k4():
    cases = [
        (_make_nested_diamond(), [{"a": 5, "b": 1, "c": 1}, {"a": -3, "b": 0, "c": 1}]),
        (_make_loop_sum(), [{"n": 8, "step": 3}, {"n": 15, "step": 7}]),
        (_make_irreducible_cfg(), [{"flag": 1, "k": 5}, {"flag": 0, "k": 4}]),
        (_make_swap_and_lost_copy_ssa(), [{"n": 7}, {"n": 12}]),
        (_make_lost_copy_ssa(), [{"n": 5}, {"n": 9}]),
    ]
    for fn, inputs in cases:
        has_phi = any(isinstance(ins, Phi) for b in fn.blocks.values() for ins in b.instrs)
        work = fn if has_phi else to_ssa(fn)
        work = from_ssa(dce(sccp(work)))
        for k in (2, 3, 4):
            res = allocate_registers(work, k=k)
            _verify_regalloc_invariants(res, k)
            for args in inputs:
                expected = execute(fn, args)
                actual = execute_allocated(res, args)
                assert actual == expected, f"{fn.name} k={k} args={args}: got {actual}, expected {expected}"


# ---------------------------------------------------------------------------
# 5. Randomized CFGs (loops, diamonds, nested branches, irreducible) x k=2,3,4
# ---------------------------------------------------------------------------


def _gen_random_cfg(seed: int) -> Function:
    rng = random.Random(seed)
    ops = ["add", "sub", "mul", "xor", "and", "or", "lt", "eq"]
    params = ["a", "b", "c"]
    vars_pool = ["x", "y", "z"]
    kind = rng.choice(["diamond", "nested", "loop", "irreducible", "multi_exit_loop"])

    def rand_op(avail):
        if rng.random() < 0.35:
            return Const(rng.randint(-8, 12))
        return Var(rng.choice(avail))

    def rand_block_instrs(avail, count):
        instrs = []
        cur_avail = list(avail)
        for _ in range(count):
            dst = rng.choice(vars_pool)
            if rng.random() < 0.25:
                instrs.append(UnOp(dst, rng.choice(["neg", "not"]), rand_op(cur_avail)))
            else:
                instrs.append(BinOp(dst, rng.choice(ops), rand_op(cur_avail), rand_op(cur_avail)))
            if dst not in cur_avail:
                cur_avail.append(dst)
        return instrs

    init_instrs = [
        BinOp("x", "add", Var("a"), Const(rng.randint(1, 5))),
        BinOp("y", "sub", Var("b"), Const(rng.randint(0, 4))),
        BinOp("z", "xor", Var("c"), Var("a")),
    ]
    avail = params + vars_pool

    if kind == "diamond":
        blocks = {
            "entry": BasicBlock("entry", init_instrs, Branch(Var("a"), "t", "e")),
            "t": BasicBlock("t", rand_block_instrs(avail, 3), Jump("m")),
            "e": BasicBlock("e", rand_block_instrs(avail, 3), Jump("m")),
            "m": BasicBlock("m", [BinOp("r", "add", Var("x"), Var("y")), BinOp("r", "xor", Var("r"), Var("z"))], Return(Var("r"))),
        }
    elif kind == "nested":
        blocks = {
            "entry": BasicBlock("entry", init_instrs, Branch(Var("a"), "l1", "r1")),
            "l1": BasicBlock("l1", rand_block_instrs(avail, 2), Branch(Var("b"), "l2", "l3")),
            "l2": BasicBlock("l2", rand_block_instrs(avail, 2), Jump("lm")),
            "l3": BasicBlock("l3", rand_block_instrs(avail, 2), Jump("lm")),
            "lm": BasicBlock("lm", rand_block_instrs(avail, 1), Jump("end")),
            "r1": BasicBlock("r1", rand_block_instrs(avail, 2), Branch(Var("c"), "r2", "end")),
            "r2": BasicBlock("r2", rand_block_instrs(avail, 2), Jump("end")),
            "end": BasicBlock("end", [BinOp("r", "add", Var("x"), Var("y")), BinOp("r", "add", Var("r"), Var("z"))], Return(Var("r"))),
        }
    elif kind == "loop":
        blocks = {
            "entry": BasicBlock("entry", init_instrs + [Copy("i", Const(0)), Copy("lim", Const(rng.randint(2, 7)))], Jump("hdr")),
            "hdr": BasicBlock("hdr", [BinOp("cc", "lt", Var("i"), Var("lim"))], Branch(Var("cc"), "body", "exit")),
            "body": BasicBlock(
                "body",
                rand_block_instrs(avail + ["i"], 3) + [BinOp("i", "add", Var("i"), Const(1))],
                Branch(Var("b"), "even", "odd"),
            ),
            "even": BasicBlock("even", rand_block_instrs(avail + ["i"], 2), Jump("hdr")),
            "odd": BasicBlock("odd", rand_block_instrs(avail + ["i"], 2), Jump("hdr")),
            "exit": BasicBlock("exit", [BinOp("r", "add", Var("x"), Var("y")), BinOp("r", "xor", Var("r"), Var("z"))], Return(Var("r"))),
        }
    elif kind == "irreducible":
        blocks = {
            "entry": BasicBlock("entry", init_instrs + [Copy("i", Const(rng.randint(2, 6)))], Branch(Var("a"), "A", "B")),
            "A": BasicBlock(
                "A",
                rand_block_instrs(avail, 2) + [BinOp("i", "sub", Var("i"), Const(1)), BinOp("go", "lt", Const(0), Var("i"))],
                Branch(Var("go"), "B", "exit"),
            ),
            "B": BasicBlock(
                "B",
                rand_block_instrs(avail, 2) + [BinOp("i", "sub", Var("i"), Const(1)), BinOp("go", "lt", Const(0), Var("i"))],
                Branch(Var("go"), "A", "exit"),
            ),
            "exit": BasicBlock("exit", [BinOp("r", "add", Var("x"), Var("y")), BinOp("r", "sub", Var("r"), Var("z"))], Return(Var("r"))),
        }
    else:  # multi_exit_loop
        blocks = {
            "entry": BasicBlock("entry", init_instrs + [Copy("i", Const(0))], Jump("hdr")),
            "hdr": BasicBlock("hdr", [BinOp("cc", "lt", Var("i"), Const(5))], Branch(Var("cc"), "b1", "exit")),
            "b1": BasicBlock("b1", rand_block_instrs(avail, 2), Branch(Var("x"), "b2", "exit")),
            "b2": BasicBlock("b2", rand_block_instrs(avail, 2) + [BinOp("i", "add", Var("i"), Const(1))], Jump("hdr")),
            "exit": BasicBlock("exit", [BinOp("r", "add", Var("x"), Var("z"))], Return(Var("r"))),
        }
    return Function(name=f"rand_{seed}_{kind}", params=params, entry="entry", blocks=blocks)


def test_randomized_cfgs_full_pipeline_equivalence():
    for seed in range(40):
        fn = _gen_random_cfg(seed)
        rng = random.Random(seed + 1000)
        inputs = [
            {"a": rng.randint(-10, 10), "b": rng.randint(-10, 10), "c": rng.randint(-10, 10)}
            for _ in range(3)
        ]

        # 1. Exact dominators & DF
        dom = compute_dominance(fn)
        ref_dom = _reference_dom_sets(fn)
        ref_df = _reference_df(fn, ref_dom)
        for b in dom.rpo:
            for a in dom.rpo:
                assert dominates(dom, a, b) == (a in ref_dom[b])
            assert dom.df[b] == ref_df[b]

        # 2. Minimal SSA + verify_ssa + semantics
        ssa_fn = to_ssa(fn)
        verify_ssa(ssa_fn)
        _verify_minimal_phis(fn, ssa_fn)

        # 3. SCCP + DCE + verify_ssa + semantics
        opt_fn = dce(sccp(ssa_fn))
        verify_ssa(opt_fn)

        # 4. Critical-edge split + SSA destruction
        non_ssa = from_ssa(opt_fn)
        for blk in non_ssa.blocks.values():
            assert all(not isinstance(ins, Phi) for ins in blk.instrs)

        for args in inputs:
            expected = execute(fn, args)
            assert execute(ssa_fn, args) == expected, f"seed={seed}: SSA mismatch"
            assert execute(opt_fn, args) == expected, f"seed={seed}: opt mismatch"
            assert execute(non_ssa, args) == expected, f"seed={seed}: from_ssa mismatch"

        # 5. Chaitin-Briggs regalloc at tight budgets k=2, 3, 4
        for k in (2, 3, 4):
            res = allocate_registers(non_ssa, k=k)
            _verify_regalloc_invariants(res, k)
            for args in inputs:
                expected = execute(fn, args)
                assert execute_allocated(res, args) == expected, (
                    f"seed={seed} k={k}: regalloc mismatch"
                )
