from __future__ import annotations

from typing import TYPE_CHECKING

from .cfg import (
    BinOp,
    Branch,
    Const,
    Copy,
    Function,
    Jump,
    Load,
    Operand,
    Phi,
    Return,
    Store,
    UnOp,
    Var,
    eval_binop,
    eval_unop,
    to_i32,
)

if TYPE_CHECKING:
    from .regalloc import RegAllocResult


def _eval_op(op: Operand, env: dict[str, int]) -> int:
    if isinstance(op, Const):
        return op.value
    return env.get(op.name, 0)


def execute(fn: Function, args: dict[str, int], max_steps: int = 50000) -> int:
    """Reference interpreter for CFG / SSA / non-SSA IR functions."""
    env: dict[str, int] = {p: to_i32(args.get(p, 0)) for p in fn.params}
    slots: dict[int, int] = {}
    cur = fn.entry
    prev: str | None = None
    steps = 0

    while True:
        steps += 1
        if steps > max_steps:
            raise RuntimeError(f"execution exceeded max_steps={max_steps}")
        blk = fn.blocks[cur]

        # Simultaneous evaluation of Phi nodes along incoming edge (prev -> cur)
        phi_updates: dict[str, int] = {}
        non_phi_start = 0
        while non_phi_start < len(blk.instrs) and isinstance(blk.instrs[non_phi_start], Phi):
            phi = blk.instrs[non_phi_start]
            assert isinstance(phi, Phi)
            if prev is None:
                raise RuntimeError(f"phi node in entry block {cur}")
            if prev not in phi.args:
                raise RuntimeError(f"phi {phi.dst} in {cur} missing operand for pred {prev}")
            phi_updates[phi.dst] = _eval_op(phi.args[prev], env)
            non_phi_start += 1
        env.update(phi_updates)

        for ins in blk.instrs[non_phi_start:]:
            if isinstance(ins, Phi):
                raise RuntimeError(f"misplaced phi {ins.dst} in {cur}")
            if isinstance(ins, Copy):
                env[ins.dst] = _eval_op(ins.src, env)
            elif isinstance(ins, BinOp):
                env[ins.dst] = eval_binop(ins.op, _eval_op(ins.lhs, env), _eval_op(ins.rhs, env))
            elif isinstance(ins, UnOp):
                env[ins.dst] = eval_unop(ins.op, _eval_op(ins.src, env))
            elif isinstance(ins, Load):
                env[ins.dst] = slots.get(ins.slot, 0)
            elif isinstance(ins, Store):
                slots[ins.slot] = _eval_op(ins.src, env)
            else:
                raise TypeError(f"unknown instruction: {ins!r}")

        term = blk.term
        if isinstance(term, Jump):
            prev, cur = cur, term.target
        elif isinstance(term, Branch):
            cond_val = _eval_op(term.cond, env)
            prev, cur = cur, (term.then_label if cond_val != 0 else term.else_label)
        elif isinstance(term, Return):
            return _eval_op(term.value, env)
        else:
            raise TypeError(f"unknown terminator: {term!r}")


def execute_allocated(
    result: "RegAllocResult", args: dict[str, int], max_steps: int = 50000
) -> int:
    """Execute a register-allocated Function strictly through physical registers & stack slots."""
    fn = result.function
    assignment = result.assignment
    param_slots = result.param_slots
    valid_regs = {f"r{i}" for i in range(result.num_regs)}

    regs: dict[str, int] = {r: 0 for r in valid_regs}
    slots: dict[int, int] = {}

    for p in fn.params:
        val = to_i32(args.get(p, 0))
        if p in param_slots:
            slots[param_slots[p]] = val
        elif p in assignment:
            reg = assignment[p]
            if reg not in valid_regs:
                raise RuntimeError(f"invalid physical register {reg!r} for param {p!r}")
            regs[reg] = val

    def read_op(op: Operand) -> int:
        if isinstance(op, Const):
            return op.value
        if op.name not in assignment:
            return 0
        reg = assignment[op.name]
        if reg not in valid_regs:
            raise RuntimeError(f"invalid physical register {reg!r} for var {op.name!r}")
        return regs.get(reg, 0)

    def write_var(name: str, value: int) -> None:
        if name not in assignment:
            raise RuntimeError(f"unassigned virtual variable {name!r}")
        reg = assignment[name]
        if reg not in valid_regs:
            raise RuntimeError(f"invalid physical register {reg!r} for var {name!r}")
        regs[reg] = to_i32(value)

    cur = fn.entry
    steps = 0
    while True:
        steps += 1
        if steps > max_steps:
            raise RuntimeError(f"allocated execution exceeded max_steps={max_steps}")
        blk = fn.blocks[cur]
        for ins in blk.instrs:
            if isinstance(ins, Phi):
                raise RuntimeError("allocated IR must not contain Phi instructions")
            if isinstance(ins, Copy):
                write_var(ins.dst, read_op(ins.src))
            elif isinstance(ins, BinOp):
                write_var(ins.dst, eval_binop(ins.op, read_op(ins.lhs), read_op(ins.rhs)))
            elif isinstance(ins, UnOp):
                write_var(ins.dst, eval_unop(ins.op, read_op(ins.src)))
            elif isinstance(ins, Load):
                write_var(ins.dst, slots.get(ins.slot, 0))
            elif isinstance(ins, Store):
                slots[ins.slot] = read_op(ins.src)
            else:
                raise TypeError(f"unknown instruction: {ins!r}")

        term = blk.term
        if isinstance(term, Jump):
            cur = term.target
        elif isinstance(term, Branch):
            cur = term.then_label if read_op(term.cond) != 0 else term.else_label
        elif isinstance(term, Return):
            return read_op(term.value)
        else:
            raise TypeError(f"unknown terminator: {term!r}")
