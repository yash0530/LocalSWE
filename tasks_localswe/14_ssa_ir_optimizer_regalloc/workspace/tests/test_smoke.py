from ssa_ir import (
    BasicBlock,
    BinOp,
    Const,
    Copy,
    Function,
    Return,
    UnOp,
    Var,
    allocate_registers,
    compute_dominance,
    dce,
    execute,
    execute_allocated,
    from_ssa,
    sccp,
    to_ssa,
    verify_ssa,
)


def _linear_fn() -> Function:
    return Function(
        name="linear",
        params=["a", "b"],
        entry="entry",
        blocks={
            "entry": BasicBlock(
                label="entry",
                instrs=[
                    BinOp("t1", "add", Var("a"), Var("b")),
                    BinOp("t2", "mul", Var("t1"), Const(3)),
                    Copy("t3", Var("t2")),
                    UnOp("t4", "neg", Var("t3")),
                    BinOp("dead", "add", Const(1), Const(2)),
                ],
                term=Return(Var("t4")),
            )
        },
    )


def test_linear_ssa_and_verify():
    fn = _linear_fn()
    ssa_fn = to_ssa(fn)
    verify_ssa(ssa_fn)
    assert execute(ssa_fn, {"a": 4, "b": 6}) == execute(fn, {"a": 4, "b": 6}) == -30


def test_linear_sccp_and_dce():
    fn = _linear_fn()
    ssa_fn = to_ssa(fn)
    opt_fn = dce(sccp(ssa_fn))
    assert execute(opt_fn, {"a": 2, "b": 5}) == -21
    assert all(
        not any("dead" in d for d in ins.defs())
        for blk in opt_fn.blocks.values()
        for ins in blk.instrs
    )


def test_linear_regalloc():
    fn = _linear_fn()
    ssa_fn = to_ssa(fn)
    opt_fn = dce(sccp(ssa_fn))
    out_fn = from_ssa(opt_fn)
    res = allocate_registers(out_fn, k=4)
    assert execute_allocated(res, {"a": 4, "b": 6}) == -30


def test_linear_dominance():
    fn = _linear_fn()
    dom = compute_dominance(fn)
    assert dom.rpo == ["entry"]
    assert dom.idom == {"entry": None}
    assert dom.df == {"entry": set()}
