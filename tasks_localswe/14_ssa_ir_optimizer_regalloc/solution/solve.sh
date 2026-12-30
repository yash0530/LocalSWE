#!/usr/bin/env bash
set -euo pipefail

python3 - <<'PY'
from pathlib import Path

# 1. Fix ssa_ir/dom.py (full CHK fixed-point + irreducible fallback + while-loop DF + iterated_df)
Path("ssa_ir/dom.py").write_text('''from __future__ import annotations

from dataclasses import dataclass

from .cfg import Function


@dataclass
class DominanceInfo:
    entry: str
    rpo: list[str]
    rpo_index: dict[str, int]
    idom: dict[str, str | None]
    dom_tree_children: dict[str, list[str]]
    df: dict[str, set[str]]


def _exact_dom_sets(rpo: list[str], entry: str, preds_map: dict[str, list[str]]) -> dict[str, str | None]:
    """Exact iterative dominator set solver (sound for arbitrary irreducible CFGs)."""
    rpo_set = set(rpo)
    dom_sets: dict[str, set[str]] = {
        b: ({entry} if b == entry else set(rpo_set)) for b in rpo
    }
    changed = True
    while changed:
        changed = False
        for b in rpo[1:]:
            ps = [p for p in preds_map[b] if p in rpo_set]
            if not ps:
                continue
            new_dom = set.intersection(*(dom_sets[p] for p in ps))
            new_dom.add(b)
            if new_dom != dom_sets[b]:
                dom_sets[b] = new_dom
                changed = True

    idom: dict[str, str | None] = {entry: None}
    for b in rpo[1:]:
        strict = dom_sets[b] - {b}
        if not strict:
            idom[b] = None
            continue
        # The immediate dominator is the strict dominator with the largest dominator set
        idom[b] = max(strict, key=lambda d: len(dom_sets[d]))
    return idom


def compute_dominance(fn: Function) -> DominanceInfo:
    """Compute exact immediate dominators, dominator tree, and dominance frontiers."""
    rpo = fn.rpo()
    rpo_index = {b: i for i, b in enumerate(rpo)}
    rpo_set = set(rpo)
    preds_map = fn.preds(only_reachable=True)

    idom: dict[str, str | None] = {fn.entry: None}

    def chk_solve() -> bool:
        def intersect(b1: str, b2: str) -> str | None:
            f1, f2 = b1, b2
            steps = 0
            limit = len(rpo) * len(rpo) + 16
            while f1 != f2:
                while rpo_index[f1] > rpo_index[f2]:
                    nxt = idom.get(f1)
                    if nxt is None:
                        return None
                    f1 = nxt
                    steps += 1
                    if steps > limit:
                        return None
                while rpo_index[f2] > rpo_index[f1]:
                    nxt = idom.get(f2)
                    if nxt is None:
                        return None
                    f2 = nxt
                    steps += 1
                    if steps > limit:
                        return None
            return f1

        changed = True
        iters = 0
        max_iters = len(rpo) * 4 + 16
        while changed:
            iters += 1
            if iters > max_iters:
                return False
            changed = False
            for b in rpo[1:]:
                processed = [p for p in preds_map[b] if p in rpo_set and p in idom]
                if not processed:
                    continue
                new_idom: str | None = processed[0]
                for p in processed[1:]:
                    assert new_idom is not None
                    new_idom = intersect(p, new_idom)
                    if new_idom is None:
                        return False
                if idom.get(b) != new_idom:
                    idom[b] = new_idom
                    changed = True
        # Verify monotonicity invariant; if violated (irreducible CFG), fall back to exact solver
        for b in rpo[1:]:
            par = idom.get(b)
            if par is None or rpo_index[par] >= rpo_index[b]:
                return False
        return True

    # Detect irreducibility or CHK edge cases and verify against exact dominators
    if not chk_solve():
        idom = _exact_dom_sets(rpo, fn.entry, preds_map)
    else:
        # Double-check against exact dominator sets on graphs with back-edges/cross-edges
        has_back_edge = any(
            rpo_index[p] >= rpo_index[b]
            for b in rpo
            for p in preds_map[b]
            if p in rpo_set
        )
        if has_back_edge:
            idom = _exact_dom_sets(rpo, fn.entry, preds_map)

    children: dict[str, list[str]] = {b: [] for b in rpo}
    for b in rpo:
        parent = idom.get(b)
        if parent is not None and parent in children:
            children[parent].append(b)
    for b in children:
        children[b].sort()

    df: dict[str, set[str]] = {b: set() for b in rpo}
    for b in rpo:
        ps = [p for p in preds_map[b] if p in rpo_set]
        if len(ps) >= 2:
            for p in ps:
                runner: str | None = p
                while runner is not None and runner != idom.get(b):
                    df[runner].add(b)
                    runner = idom.get(runner)

    return DominanceInfo(
        entry=fn.entry,
        rpo=rpo,
        rpo_index=rpo_index,
        idom=idom,
        dom_tree_children=children,
        df=df,
    )


def dominates(dom: DominanceInfo, a: str, b: str) -> bool:
    """Return True if block a dominates block b."""
    if a == b:
        return True
    cur: str | None = b
    visited: set[str] = set()
    while cur is not None and cur not in visited:
        visited.add(cur)
        if cur == a:
            return True
        cur = dom.idom.get(cur)
    return False


def iterated_df(dom: DominanceInfo, blocks: set[str]) -> set[str]:
    """Compute iterated dominance frontier DF+(blocks)."""
    result: set[str] = set()
    worklist = list(blocks)
    while worklist:
        b = worklist.pop()
        for f in dom.df.get(b, set()):
            if f not in result:
                result.add(f)
                worklist.append(f)
    return result
''')

# 2. Fix ssa_ir/ssa.py (iterated_df phi placement + proper rename stack popping)
ssa_path = Path("ssa_ir/ssa.py")
ssa_src = ssa_path.read_text()

old_imp = "from .dom import compute_dominance, dominates"
new_imp = "from .dom import compute_dominance, dominates, iterated_df"
assert old_imp in ssa_src
ssa_src = ssa_src.replace(old_imp, new_imp, 1)

old_phi = """    for var in sorted(def_blocks):
        for db in sorted(def_blocks[var]):
            for f in sorted(dom.df.get(db, set())):
                if var not in phi_at[f]:
                    phi_at[f].add(var)
                    out.blocks[f].instrs.insert(0, Phi(dst=var, args={}))"""
new_phi = """    for var in sorted(def_blocks):
        for f in sorted(iterated_df(dom, def_blocks[var])):
            if var not in phi_at[f]:
                phi_at[f].add(var)
                out.blocks[f].instrs.insert(0, Phi(dst=var, args={}))"""
assert old_phi in ssa_src
ssa_src = ssa_src.replace(old_phi, new_phi, 1)

old_rename = """    def rename_block(lbl: str) -> None:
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
            rename_block(child)"""

new_rename = """    def rename_block(lbl: str) -> None:
        blk = out.blocks[lbl]
        pushed: list[str] = []
        phi_count = 0
        while phi_count < len(blk.instrs) and isinstance(blk.instrs[phi_count], Phi):
            phi = blk.instrs[phi_count]
            assert isinstance(phi, Phi)
            orig = orig_phi_var[(lbl, phi_count)]
            new_name = fresh_ssa_name(orig)
            phi.dst = new_name
            stacks.setdefault(orig, []).append(new_name)
            pushed.append(orig)
            phi_count += 1

        for ins in blk.instrs[phi_count:]:
            rewrite_instr_uses(ins)
            if isinstance(ins, (Copy, BinOp, UnOp, Load)):
                orig = ins.dst
                new_name = fresh_ssa_name(orig)
                ins.dst = new_name
                stacks.setdefault(orig, []).append(new_name)
                pushed.append(orig)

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

        for orig in reversed(pushed):
            stacks[orig].pop()"""
assert old_rename in ssa_src
ssa_src = ssa_src.replace(old_rename, new_rename, 1)
ssa_path.write_text(ssa_src)

# 3. Fix ssa_ir/opt.py (Wegman-Zadeck SCCP, critical-edge splitting, parallel-copy from_ssa)
Path("ssa_ir/opt.py").write_text('''from __future__ import annotations

from collections import deque

from .cfg import (
    BasicBlock,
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
    if a is _TOP:
        return b
    if b is _TOP:
        return a
    if a is _BOTTOM or b is _BOTTOM:
        return _BOTTOM
    if a == b:
        return a
    return _BOTTOM


def sccp(fn: Function) -> Function:
    """Wegman-Zadeck sparse conditional constant propagation on an SSA Function."""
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
            for pred, op in ins.args.items():
                if (pred, lbl) in exec_edges:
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
            cv = get_lat(term.cond)
            if isinstance(cv, int):
                target = term.then_label if cv != 0 else term.else_label
                edge = (lbl, target)
                if edge not in exec_edges:
                    exec_edges.add(edge)
                    cfg_wl.append(edge)
            elif cv is _BOTTOM:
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
        phis = []
        extra_copies = []
        non_phis = []
        for ins in blk.instrs:
            if isinstance(ins, (Phi, Copy, BinOp, UnOp)) and isinstance(lat.get(ins.dst), int):
                continue
            if isinstance(ins, Phi):
                new_args = {
                    p: subst(op)
                    for p, op in ins.args.items()
                    if (p, lbl) in exec_edges and p in exec_blocks
                }
                if len(new_args) == 1:
                    only_op = next(iter(new_args.values()))
                    extra_copies.append(Copy(dst=ins.dst, src=only_op))
                elif len(new_args) > 1:
                    ins.args = new_args
                    phis.append(ins)
            elif isinstance(ins, Copy):
                ins.src = subst(ins.src)
                non_phis.append(ins)
            elif isinstance(ins, BinOp):
                ins.lhs = subst(ins.lhs)
                ins.rhs = subst(ins.rhs)
                non_phis.append(ins)
            elif isinstance(ins, UnOp):
                ins.src = subst(ins.src)
                non_phis.append(ins)
            elif isinstance(ins, Store):
                ins.src = subst(ins.src)
                non_phis.append(ins)
            else:
                non_phis.append(ins)
        blk.instrs = [*phis, *extra_copies, *non_phis]

        if isinstance(blk.term, Branch):
            cond = subst(blk.term.cond)
            if isinstance(cond, Const):
                blk.term = Jump(blk.term.then_label if cond.value != 0 else blk.term.else_label)
            else:
                blk.term.cond = cond
        elif isinstance(blk.term, Return):
            blk.term.value = subst(blk.term.value)

    return out


def dce(fn: Function) -> Function:
    """Dead code elimination: prune unreachable blocks and unused pure definitions."""
    out = fn.clone()
    reachable = out.reachable_blocks()
    out.blocks = {lbl: blk for lbl, blk in out.blocks.items() if lbl in reachable}

    preds_map = out.preds(only_reachable=True)
    for lbl, blk in out.blocks.items():
        valid_preds = set(preds_map[lbl])
        for ins in blk.instrs:
            if isinstance(ins, Phi):
                ins.args = {p: op for p, op in ins.args.items() if p in valid_preds}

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
        if len(succs) > 1:
            for v in succs:
                if len(preds_map.get(v, [])) > 1:
                    to_split.append((u, v))
    for u, v in to_split:
        lbl = out.fresh_label(f"crit_{u}_{v}")
        out.blocks[lbl] = BasicBlock(label=lbl, instrs=[], term=Jump(v))
        term = out.blocks[u].term
        if isinstance(term, Branch):
            if term.then_label == v:
                term.then_label = lbl
            if term.else_label == v:
                term.else_label = lbl
        elif isinstance(term, Jump) and term.target == v:
            term.target = lbl
        for ins in out.blocks[v].instrs:
            if isinstance(ins, Phi) and u in ins.args:
                ins.args[lbl] = ins.args.pop(u)
    return out


def _sequentialize_parallel_copies(
    pairs: list[tuple[str, Operand]], fn: Function, used_vars: set[str]
) -> list[Copy]:
    """Emit sequential Copy instructions equivalent to simultaneous parallel assignment."""
    pending: list[tuple[str, Operand]] = [
        (dst, src) for dst, src in pairs if not (isinstance(src, Var) and src.name == dst)
    ]
    emitted: list[Copy] = []
    while pending:
        # Collect all variable names read as sources in pending copies
        src_vars = {src.name for _, src in pending if isinstance(src, Var)}
        # Find a copy whose destination is NOT read by any pending copy (avoids lost-copy)
        ready_idx = next((i for i, (dst, _) in enumerate(pending) if dst not in src_vars), None)
        if ready_idx is not None:
            dst, src = pending.pop(ready_idx)
            emitted.append(Copy(dst=dst, src=src))
        else:
            # Break cycle by saving one destination into a fresh temporary
            dst, _ = pending[0]
            tmp = fn.fresh_var("__pcopy", used_vars)
            emitted.append(Copy(dst=tmp, src=Var(dst)))
            pending = [
                (d, Var(tmp) if (isinstance(s, Var) and s.name == dst) else s)
                for d, s in pending
            ]
    return emitted


def from_ssa(fn: Function) -> Function:
    """Destroy SSA form safely: split critical edges and sequentialize parallel phi copies."""
    out = split_critical_edges(fn)
    preds_map = out.preds()
    used_vars = out.all_vars()

    edge_copies: dict[str, list[Copy]] = {}
    top_copies: dict[str, list[Copy]] = {}

    for lbl in sorted(out.blocks):
        blk = out.blocks[lbl]
        phis = [ins for ins in blk.instrs if isinstance(ins, Phi)]
        if not phis:
            continue
        preds = [p for p in preds_map.get(lbl, []) if p in out.blocks]
        if len(preds) == 1:
            p = preds[0]
            pairs = [(phi.dst, phi.args[p]) for phi in phis if p in phi.args]
            top_copies[lbl] = _sequentialize_parallel_copies(pairs, out, used_vars)
        else:
            for p in preds:
                pairs = [(phi.dst, phi.args[p]) for phi in phis if p in phi.args]
                seq = _sequentialize_parallel_copies(pairs, out, used_vars)
                edge_copies.setdefault(p, []).extend(seq)
        blk.instrs = [ins for ins in blk.instrs if not isinstance(ins, Phi)]

    for lbl, copies in top_copies.items():
        out.blocks[lbl].instrs = [*copies, *out.blocks[lbl].instrs]
    for pred, copies in edge_copies.items():
        out.blocks[pred].instrs.extend(copies)

    return out
''')

# 4. Fix ssa_ir/regalloc.py (fixed-point liveness + Chaitin-Briggs spill/rewrite loop)
Path("ssa_ir/regalloc.py").write_text('''from __future__ import annotations

from dataclasses import dataclass, field

from .cfg import BinOp, Branch, Const, Copy, Function, Load, Operand, Phi, Return, Store, UnOp, Var


@dataclass
class RegAllocResult:
    num_regs: int
    assignment: dict[str, str]
    spilled: set[str]
    num_spill_slots: int
    function: Function
    interference: dict[str, set[str]]
    param_slots: dict[str, int] = field(default_factory=dict)


def compute_liveness(fn: Function) -> tuple[dict[str, set[str]], dict[str, set[str]]]:
    """Compute exact live_in and live_out sets via fixed-point backward dataflow."""
    blocks = sorted(fn.blocks)
    use_map: dict[str, set[str]] = {}
    def_map: dict[str, set[str]] = {}
    for lbl in blocks:
        blk = fn.blocks[lbl]
        uses: set[str] = set()
        defs: set[str] = set()
        for ins in blk.instrs:
            for u in ins.uses():
                if u not in defs:
                    uses.add(u)
            for d in ins.defs():
                defs.add(d)
        for u in blk.term.uses():
            if u not in defs:
                uses.add(u)
        use_map[lbl] = uses
        def_map[lbl] = defs

    live_in: dict[str, set[str]] = {lbl: set() for lbl in blocks}
    live_out: dict[str, set[str]] = {lbl: set() for lbl in blocks}

    changed = True
    while changed:
        changed = False
        for lbl in reversed(blocks):
            out_set: set[str] = set()
            for s in fn.succs(lbl):
                if s in live_in:
                    out_set.update(live_in[s])
            in_set = use_map[lbl] | (out_set - def_map[lbl])
            if out_set != live_out[lbl] or in_set != live_in[lbl]:
                live_out[lbl] = out_set
                live_in[lbl] = in_set
                changed = True

    return live_in, live_out


def build_interference(
    fn: Function, *, param_slots: dict[str, int] | None = None
) -> dict[str, set[str]]:
    """Build exact undirected interference graph from backward liveness."""
    p_slots = param_slots or {}
    live_in, live_out = compute_liveness(fn)
    all_vars = fn.all_vars() - set(p_slots.keys())
    graph: dict[str, set[str]] = {v: set() for v in all_vars}

    def add_edge(a: str, b: str) -> None:
        if a == b or a in p_slots or b in p_slots:
            return
        graph.setdefault(a, set()).add(b)
        graph.setdefault(b, set()).add(a)

    for lbl, blk in fn.blocks.items():
        live = set(live_out.get(lbl, set()))
        live.update(u for u in blk.term.uses() if u not in p_slots)
        for ins in reversed(blk.instrs):
            defs = [d for d in ins.defs() if d not in p_slots]
            copy_src = ins.src.name if isinstance(ins, Copy) and isinstance(ins.src, Var) else None
            for d in defs:
                for x in live:
                    if x != d and x != copy_src:
                        add_edge(d, x)
            for d in defs:
                live.discard(d)
            for u in ins.uses():
                if u not in p_slots:
                    live.add(u)

    # All non-spilled parameters are simultaneously live at entry (ABI) and interfere with live_in[entry]
    entry_live_set = set(live_in.get(fn.entry, set())) - set(p_slots.keys())
    entry_params = [p for p in fn.params if p not in p_slots]
    for i, p in enumerate(entry_params):
        for q in entry_params[i + 1 :]:
            add_edge(p, q)
        for x in entry_live_set:
            add_edge(p, x)

    return graph


def _spill_costs(fn: Function) -> dict[str, float]:
    """Estimate spill cost weighted by simple back-edge loop heuristic."""
    costs: dict[str, float] = {}
    rpo = fn.rpo()
    rpo_idx = {b: i for i, b in enumerate(rpo)}
    in_loop: set[str] = set()
    for lbl in rpo:
        for s in fn.succs(lbl):
            if s in rpo_idx and rpo_idx[s] <= rpo_idx[lbl]:
                in_loop.add(lbl)
                in_loop.add(s)
    for lbl, blk in fn.blocks.items():
        weight = 10.0 if lbl in in_loop else 1.0
        for ins in blk.instrs:
            for d in ins.defs():
                costs[d] = costs.get(d, 0.0) + weight
            for u in ins.uses():
                costs[u] = costs.get(u, 0.0) + weight
        for u in blk.term.uses():
            costs[u] = costs.get(u, 0.0) + weight
    return costs


def _rewrite_spills(
    fn: Function,
    spills: set[str],
    slot_map: dict[str, int],
    param_slots: dict[str, int],
    spill_temps: set[str],
    next_slot: int,
) -> int:
    used_vars = fn.all_vars() | spill_temps
    for v in sorted(spills):
        if v not in slot_map:
            slot_map[v] = next_slot
            next_slot += 1
        if v in fn.params and v not in param_slots:
            param_slots[v] = slot_map[v]

    def new_temp() -> str:
        t = fn.fresh_var("__spill", used_vars)
        spill_temps.add(t)
        return t

    for lbl in sorted(fn.blocks):
        blk = fn.blocks[lbl]
        new_instrs = []
        for ins in blk.instrs:
            if isinstance(ins, Copy):
                src_spilled = isinstance(ins.src, Var) and ins.src.name in spills
                dst_spilled = ins.dst in spills
                if src_spilled and dst_spilled:
                    assert isinstance(ins.src, Var)
                    t = new_temp()
                    new_instrs.append(Load(dst=t, slot=slot_map[ins.src.name]))
                    new_instrs.append(Store(slot=slot_map[ins.dst], src=Var(t)))
                elif src_spilled:
                    assert isinstance(ins.src, Var)
                    new_instrs.append(Load(dst=ins.dst, slot=slot_map[ins.src.name]))
                elif dst_spilled:
                    new_instrs.append(Store(slot=slot_map[ins.dst], src=ins.src))
                else:
                    new_instrs.append(ins)
            elif isinstance(ins, BinOp):
                loaded: dict[str, str] = {}
                lhs = ins.lhs
                rhs = ins.rhs
                if isinstance(lhs, Var) and lhs.name in spills:
                    t = new_temp()
                    loaded[lhs.name] = t
                    new_instrs.append(Load(dst=t, slot=slot_map[lhs.name]))
                    lhs = Var(t)
                if isinstance(rhs, Var) and rhs.name in spills:
                    if rhs.name in loaded:
                        t = loaded[rhs.name]
                    else:
                        t = new_temp()
                        loaded[rhs.name] = t
                        new_instrs.append(Load(dst=t, slot=slot_map[rhs.name]))
                    rhs = Var(t)
                if ins.dst in spills:
                    if loaded:
                        t_dst = next(iter(loaded.values()))
                    else:
                        t_dst = new_temp()
                    new_instrs.append(BinOp(dst=t_dst, op=ins.op, lhs=lhs, rhs=rhs))
                    new_instrs.append(Store(slot=slot_map[ins.dst], src=Var(t_dst)))
                else:
                    new_instrs.append(BinOp(dst=ins.dst, op=ins.op, lhs=lhs, rhs=rhs))
            elif isinstance(ins, UnOp):
                src = ins.src
                t_src: str | None = None
                if isinstance(src, Var) and src.name in spills:
                    t_src = new_temp()
                    new_instrs.append(Load(dst=t_src, slot=slot_map[src.name]))
                    src = Var(t_src)
                if ins.dst in spills:
                    t_dst = t_src if t_src is not None else new_temp()
                    new_instrs.append(UnOp(dst=t_dst, op=ins.op, src=src))
                    new_instrs.append(Store(slot=slot_map[ins.dst], src=Var(t_dst)))
                else:
                    new_instrs.append(UnOp(dst=ins.dst, op=ins.op, src=src))
            elif isinstance(ins, Load):
                if ins.dst in spills:
                    t = new_temp()
                    new_instrs.append(Load(dst=t, slot=ins.slot))
                    new_instrs.append(Store(slot=slot_map[ins.dst], src=Var(t)))
                else:
                    new_instrs.append(ins)
            elif isinstance(ins, Store):
                if isinstance(ins.src, Var) and ins.src.name in spills:
                    t = new_temp()
                    new_instrs.append(Load(dst=t, slot=slot_map[ins.src.name]))
                    new_instrs.append(Store(slot=ins.slot, src=Var(t)))
                else:
                    new_instrs.append(ins)
            else:
                new_instrs.append(ins)

        term = blk.term
        if isinstance(term, Branch) and isinstance(term.cond, Var) and term.cond.name in spills:
            t = new_temp()
            new_instrs.append(Load(dst=t, slot=slot_map[term.cond.name]))
            term.cond = Var(t)
        elif isinstance(term, Return) and isinstance(term.value, Var) and term.value.name in spills:
            t = new_temp()
            new_instrs.append(Load(dst=t, slot=slot_map[term.value.name]))
            term.value = Var(t)

        blk.instrs = new_instrs

    return next_slot


def allocate_registers(fn: Function, k: int) -> RegAllocResult:
    """Chaitin-Briggs optimistic graph-coloring register allocator with spilling."""
    if k < 2:
        raise ValueError(f"k must be >= 2 for spilling, got {k}")
    for lbl, blk in fn.blocks.items():
        for ins in blk.instrs:
            if isinstance(ins, Phi):
                raise ValueError(f"cannot allocate registers before from_ssa (phi in {lbl})")

    cur = fn.clone()
    all_spilled: set[str] = set()
    slot_map: dict[str, int] = {}
    param_slots: dict[str, int] = {}
    spill_temps: set[str] = set()
    next_slot = 0

    # Ensure pre-existing Store/Load slots aren't collided with
    for blk in cur.blocks.values():
        for ins in blk.instrs:
            if isinstance(ins, (Load, Store)):
                next_slot = max(next_slot, ins.slot + 1)

    max_rounds = len(fn.all_vars()) + 16
    for _ in range(max_rounds):
        graph = build_interference(cur, param_slots=param_slots)
        costs = _spill_costs(cur)
        work = {v: set(adj) for v, adj in graph.items()}
        stack: list[str] = []

        # Simplify & optimistic potential-spill phase
        while work:
            cand = next((v for v in sorted(work) if len(work[v]) < k), None)
            if cand is None:
                # Prefer spilling non-spill-temp variables with lowest cost/degree
                spillable = [v for v in work if v not in spill_temps]
                pool = spillable if spillable else sorted(work)
                cand = min(pool, key=lambda v: (costs.get(v, 1.0) / max(1, len(work[v])), v))
            for n in work[cand]:
                work[n].discard(cand)
            del work[cand]
            stack.append(cand)

        # Select phase
        colors: dict[str, int] = {}
        actual_spills: set[str] = set()
        while stack:
            v = stack.pop()
            used = {colors[n] for n in graph[v] if n in colors}
            chosen = next((c for c in range(k) if c not in used), None)
            if chosen is None:
                actual_spills.add(v)
            else:
                colors[v] = chosen

        if not actual_spills:
            assignment = {v: f"r{c}" for v, c in colors.items()}
            return RegAllocResult(
                num_regs=k,
                assignment=assignment,
                spilled=all_spilled,
                num_spill_slots=len(slot_map),
                function=cur,
                interference=graph,
                param_slots=param_slots,
            )

        # Never re-spill short-lived spill temps if any original variable interfered
        spillable_actual = actual_spills - spill_temps
        if not spillable_actual:
            neighbors: set[str] = set()
            for t in actual_spills:
                neighbors.update(graph.get(t, set()))
            spillable_actual = neighbors - spill_temps
        if not spillable_actual:
            raise RuntimeError("unable to find spillable variable to break interference clique")

        all_spilled.update(spillable_actual)
        next_slot = _rewrite_spills(
            cur, spillable_actual, slot_map, param_slots, spill_temps, next_slot
        )

    raise RuntimeError("register allocation failed to converge")
''')
PY
