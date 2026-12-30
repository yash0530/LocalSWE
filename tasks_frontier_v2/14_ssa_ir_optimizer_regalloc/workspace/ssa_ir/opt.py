from __future__ import annotations

from collections import deque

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
)

_TOP = object()
_BOTTOM = object()


def _meet(a: object, b: object) -> object:
    if a is _TOP or b is _TOP:
        return _BOTTOM
    if a is _BOTTOM or b is _BOTTOM:
        return _BOTTOM
    if a == b:
        return a
    return _BOTTOM


def sccp(fn: Function) -> Function:
    """Sparse conditional constant propagation on an SSA Function."""
    out = fn.clone()
    lat: dict[str, object] = {}
    for p in out.params:
        lat[p] = _BOTTOM

    def get_lat(op: Operand) -> object:
        if isinstance(op, Const):
            return op.value
        return lat.get(op.name, _TOP)

    exec_blocks: set[str] = set()
    exec_edges: set[tuple[str, str]] = set()
    cfg_wl: deque[tuple[str | None, str]] = deque([(None, out.entry)])
    ssa_wl: deque[str] = deque()

    # Map var -> list of (block_label, instr_index_or_None_for_term)
    users: dict[str, list[tuple[str, int | None]]] = {}
    for lbl, blk in out.blocks.items():
        for idx, ins in enumerate(blk.instrs):
            for u in ins.uses():
                users.setdefault(u, []).append((lbl, idx))
        for u in blk.term.uses():
            users.setdefault(u, []).append((lbl, None))

    def set_lat(var: str, new_val: object) -> None:
        old_val = lat.get(var, _TOP)
        merged = _meet(old_val, new_val)
        if merged is not old_val and merged != old_val:
            lat[var] = merged
            ssa_wl.append(var)

    def eval_instr(lbl: str, idx: int) -> None:
        ins = out.blocks[lbl].instrs[idx]
        if isinstance(ins, Phi):
            val: object = _TOP
            # Evaluates across all incoming edges regardless of executability
            for _, op in ins.args.items():
                val = _meet(val, get_lat(op))
            set_lat(ins.dst, val)
        elif isinstance(ins, Copy):
            set_lat(ins.dst, get_lat(ins.src))
        elif isinstance(ins, BinOp):
            lv = get_lat(ins.lhs)
            rv = get_lat(ins.rhs)
            if isinstance(lv, int) and isinstance(rv, int):
                set_lat(ins.dst, eval_binop(ins.op, lv, rv))
            elif lv is _BOTTOM or rv is _BOTTOM:
                set_lat(ins.dst, _BOTTOM)
        elif isinstance(ins, UnOp):
            sv = get_lat(ins.src)
            if isinstance(sv, int):
                set_lat(ins.dst, eval_unop(ins.op, sv))
            elif sv is _BOTTOM:
                set_lat(ins.dst, _BOTTOM)
        elif isinstance(ins, Load):
            set_lat(ins.dst, _BOTTOM)

    def eval_term(lbl: str) -> None:
        term = out.blocks[lbl].term
        if isinstance(term, Jump):
            edge = (lbl, term.target)
            if edge not in exec_edges:
                exec_edges.add(edge)
                cfg_wl.append(edge)
        elif isinstance(term, Branch):
            for target in (term.then_label, term.else_label):
                edge = (lbl, target)
                if edge not in exec_edges:
                    exec_edges.add(edge)
                    cfg_wl.append(edge)

    while cfg_wl or ssa_wl:
        while cfg_wl:
            _, dst = cfg_wl.popleft()
            blk = out.blocks[dst]
            first_visit = dst not in exec_blocks
            exec_blocks.add(dst)
            for idx, ins in enumerate(blk.instrs):
                if isinstance(ins, Phi) or first_visit:
                    eval_instr(dst, idx)
            if first_visit:
                eval_term(dst)
        while ssa_wl:
            var = ssa_wl.popleft()
            for lbl, idx in users.get(var, []):
                if lbl not in exec_blocks:
                    continue
                if idx is None:
                    eval_term(lbl)
                else:
                    eval_instr(lbl, idx)

    def subst(op: Operand) -> Operand:
        if isinstance(op, Var):
            v = lat.get(op.name, _TOP)
            if isinstance(v, int):
                return Const(v)
        return op

    out.blocks = {lbl: blk for lbl, blk in out.blocks.items() if lbl in exec_blocks}
    for lbl, blk in out.blocks.items():
        new_instrs = []
        for ins in blk.instrs:
            if isinstance(ins, (Phi, Copy, BinOp, UnOp)) and isinstance(lat.get(ins.dst), int):
                continue
            if isinstance(ins, Phi):
                ins.args = {
                    p: subst(op)
                    for p, op in ins.args.items()
                    if (p, lbl) in exec_edges
                }
                new_instrs.append(ins)
            elif isinstance(ins, Copy):
                ins.src = subst(ins.src)
                new_instrs.append(ins)
            elif isinstance(ins, BinOp):
                ins.lhs = subst(ins.lhs)
                ins.rhs = subst(ins.rhs)
                new_instrs.append(ins)
            elif isinstance(ins, UnOp):
                ins.src = subst(ins.src)
                new_instrs.append(ins)
            elif isinstance(ins, Store):
                ins.src = subst(ins.src)
                new_instrs.append(ins)
            else:
                new_instrs.append(ins)
        blk.instrs = new_instrs

        if isinstance(blk.term, Branch):
            blk.term.cond = subst(blk.term.cond)
        elif isinstance(blk.term, Return):
            blk.term.value = subst(blk.term.value)

    return out


def dce(fn: Function) -> Function:
    """Dead code elimination: prune unreachable blocks and unused pure definitions."""
    out = fn.clone()
    reachable = out.reachable_blocks()
    out.blocks = {lbl: blk for lbl, blk in out.blocks.items() if lbl in reachable}

    # Trim dead incoming edges in Phi nodes
    preds_map = out.preds(only_reachable=True)
    for lbl, blk in out.blocks.items():
        valid_preds = set(preds_map[lbl])
        for ins in blk.instrs:
            if isinstance(ins, Phi):
                ins.args = {p: op for p, op in ins.args.items() if p in valid_preds}

    # Mark-sweep liveness over instructions
    def_site: dict[str, tuple[str, int]] = {}
    for lbl, blk in out.blocks.items():
        for idx, ins in enumerate(blk.instrs):
            for d in ins.defs():
                def_site[d] = (lbl, idx)

    live_instrs: set[tuple[str, int]] = set()
    wl: deque[tuple[str, int]] = deque()

    def mark_var(var: str) -> None:
        loc = def_site.get(var)
        if loc is not None and loc not in live_instrs:
            live_instrs.add(loc)
            wl.append(loc)

    for lbl, blk in out.blocks.items():
        for idx, ins in enumerate(blk.instrs):
            if isinstance(ins, Store):
                live_instrs.add((lbl, idx))
                wl.append((lbl, idx))
        for u in blk.term.uses():
            mark_var(u)

    while wl:
        lbl, idx = wl.popleft()
        ins = out.blocks[lbl].instrs[idx]
        for u in ins.uses():
            mark_var(u)

    for lbl, blk in out.blocks.items():
        blk.instrs = [ins for idx, ins in enumerate(blk.instrs) if (lbl, idx) in live_instrs]
    return out


def split_critical_edges(fn: Function) -> Function:
    """Split every edge (u, v) where len(succs(u)) > 1 and len(preds(v)) > 1."""
    out = fn.clone()
    preds_map = out.preds()
    to_split: list[tuple[str, str]] = []
    for u in sorted(out.blocks):
        succs = out.succs(u)
        if len(succs) > 2:
            for v in succs:
                if len(preds_map.get(v, [])) > 1:
                    to_split.append((u, v))
    for u, v in to_split:
        lbl = out.fresh_label(f"crit_{u}_{v}")
        from .cfg import BasicBlock

        out.blocks[lbl] = BasicBlock(label=lbl, instrs=[], term=Jump(v))
        term = out.blocks[u].term
        if isinstance(term, Branch):
            if term.then_label == v:
                term.then_label = lbl
            if term.else_label == v:
                term.else_label = lbl
        for ins in out.blocks[v].instrs:
            if isinstance(ins, Phi) and u in ins.args:
                ins.args[lbl] = ins.args.pop(u)
    return out


def from_ssa(fn: Function) -> Function:
    """Destroy SSA form by lowering Phi instructions into predecessor copies."""
    out = fn.clone()
    for lbl in sorted(out.blocks):
        blk = out.blocks[lbl]
        phis = [ins for ins in blk.instrs if isinstance(ins, Phi)]
        if not phis:
            continue
        non_phis = [ins for ins in blk.instrs if not isinstance(ins, Phi)]
        for phi in phis:
            for pred, src in sorted(phi.args.items()):
                if pred in out.blocks:
                    if not (isinstance(src, Var) and src.name == phi.dst):
                        out.blocks[pred].instrs.append(Copy(dst=phi.dst, src=src))
        blk.instrs = non_phis
    return out
