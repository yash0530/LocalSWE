from __future__ import annotations

from .cfg import (
    BinOp,
    Branch,
    Const,
    Copy,
    Function,
    Load,
    Operand,
    Phi,
    Return,
    Store,
    UnOp,
    Var,
)
from .dom import compute_dominance, dominates


def to_ssa(fn: Function) -> Function:
    """Convert a CFG Function into minimal SSA form using Cytron-style phi placement."""
    out = fn.clone()
    dom = compute_dominance(out)
    reachable = set(dom.rpo)
    out.blocks = {lbl: blk for lbl, blk in out.blocks.items() if lbl in reachable}

    # Collect definition blocks for each original variable (params defined at entry)
    def_blocks: dict[str, set[str]] = {}
    for p in out.params:
        def_blocks.setdefault(p, set()).add(out.entry)
    for lbl in dom.rpo:
        blk = out.blocks[lbl]
        for ins in blk.instrs:
            for d in ins.defs():
                def_blocks.setdefault(d, set()).add(lbl)

    # Track original variable name for each inserted Phi
    orig_phi_var: dict[tuple[str, int], str] = {}
    phi_at: dict[str, set[str]] = {lbl: set() for lbl in dom.rpo}

    for var in sorted(def_blocks):
        for db in sorted(def_blocks[var]):
            for f in sorted(dom.df.get(db, set())):
                if var not in phi_at[f]:
                    phi_at[f].add(var)
                    out.blocks[f].instrs.insert(0, Phi(dst=var, args={}))

    # Sort inserted phis deterministically by variable name
    for lbl in dom.rpo:
        blk = out.blocks[lbl]
        phis = [ins for ins in blk.instrs if isinstance(ins, Phi)]
        non_phis = [ins for ins in blk.instrs if not isinstance(ins, Phi)]
        phis.sort(key=lambda p: p.dst)
        for idx, phi in enumerate(phis):
            orig_phi_var[(lbl, idx)] = phi.dst
        blk.instrs = [*phis, *non_phis]

    used_names: set[str] = set(out.all_vars())
    stacks: dict[str, list[str]] = {}
    counters: dict[str, int] = {}

    # Preserve original param names as version 0
    for p in out.params:
        stacks.setdefault(p, []).append(p)
        counters.setdefault(p, 1)

    def fresh_ssa_name(base: str) -> str:
        c = counters.get(base, 0)
        while True:
            cand = f"{base}_{c}"
            c += 1
            if cand not in used_names:
                used_names.add(cand)
                counters[base] = c
                return cand

    def lookup(op: Operand) -> Operand:
        if isinstance(op, Const):
            return op
        stk = stacks.get(op.name)
        if stk:
            return Var(stk[-1])
        return Const(0)

    def rewrite_instr_uses(ins) -> None:
        if isinstance(ins, Copy):
            ins.src = lookup(ins.src)
        elif isinstance(ins, BinOp):
            ins.lhs = lookup(ins.lhs)
            ins.rhs = lookup(ins.rhs)
        elif isinstance(ins, UnOp):
            ins.src = lookup(ins.src)
        elif isinstance(ins, Store):
            ins.src = lookup(ins.src)

    def rename_block(lbl: str) -> None:
        blk = out.blocks[lbl]
        phi_count = 0
        while phi_count < len(blk.instrs) and isinstance(blk.instrs[phi_count], Phi):
            phi = blk.instrs[phi_count]
            assert isinstance(phi, Phi)
            orig = orig_phi_var[(lbl, phi_count)]
            new_name = fresh_ssa_name(orig)
            phi.dst = new_name
            stacks.setdefault(orig, []).append(new_name)
            phi_count += 1

        for ins in blk.instrs[phi_count:]:
            rewrite_instr_uses(ins)
            if isinstance(ins, (Copy, BinOp, UnOp, Load)):
                orig = ins.dst
                new_name = fresh_ssa_name(orig)
                ins.dst = new_name
                stacks.setdefault(orig, []).append(new_name)

        if isinstance(blk.term, Branch):
            blk.term.cond = lookup(blk.term.cond)
        elif isinstance(blk.term, Return):
            blk.term.value = lookup(blk.term.value)

        for s in out.succs(lbl):
            sblk = out.blocks[s]
            idx = 0
            while idx < len(sblk.instrs) and isinstance(sblk.instrs[idx], Phi):
                phi = sblk.instrs[idx]
                assert isinstance(phi, Phi)
                orig = orig_phi_var[(s, idx)]
                phi.args[lbl] = lookup(Var(orig))
                idx += 1

        for child in dom.dom_tree_children.get(lbl, []):
            rename_block(child)

    rename_block(out.entry)
    return out


def verify_ssa(fn: Function) -> None:
    """Validate structural and dominance invariants of an SSA Function."""
    dom = compute_dominance(fn)
    preds_map = fn.preds(only_reachable=True)
    reachable = set(dom.rpo)

    def_loc: dict[str, tuple[str, int]] = {}
    for p in fn.params:
        if p in def_loc:
            raise AssertionError(f"duplicate param definition: {p}")
        def_loc[p] = (fn.entry, -1)

    for lbl in dom.rpo:
        blk = fn.blocks[lbl]
        seen_non_phi = False
        for idx, ins in enumerate(blk.instrs):
            if isinstance(ins, Phi):
                if seen_non_phi:
                    raise AssertionError(f"phi {ins.dst} after non-phi in {lbl}")
                expected_preds = set(p for p in preds_map[lbl] if p in reachable)
                if set(ins.args.keys()) != expected_preds:
                    raise AssertionError(
                        f"phi {ins.dst} in {lbl} args keys {set(ins.args.keys())} != preds {expected_preds}"
                    )
            else:
                seen_non_phi = True
            for d in ins.defs():
                if d in def_loc:
                    raise AssertionError(f"SSA violation: {d} defined multiple times")
                def_loc[d] = (lbl, idx)

    def check_use(var: str, use_blk: str, use_idx: int, is_phi_edge: bool = False) -> None:
        if var not in def_loc:
            raise AssertionError(f"use of undefined variable {var} in {use_blk}")
        d_blk, d_idx = def_loc[var]
        if d_blk == use_blk and not is_phi_edge:
            if d_idx >= use_idx:
                raise AssertionError(f"use of {var} before def in {use_blk}")
        else:
            if not dominates(dom, d_blk, use_blk):
                raise AssertionError(
                    f"def of {var} in {d_blk} does not dominate use in {use_blk}"
                )

    for lbl in dom.rpo:
        blk = fn.blocks[lbl]
        for idx, ins in enumerate(blk.instrs):
            if isinstance(ins, Phi):
                for p, op in ins.args.items():
                    if isinstance(op, Var):
                        check_use(op.name, p, len(fn.blocks[p].instrs), is_phi_edge=True)
            else:
                for u in ins.uses():
                    check_use(u, lbl, idx)
        for u in blk.term.uses():
            check_use(u, lbl, len(blk.instrs))
