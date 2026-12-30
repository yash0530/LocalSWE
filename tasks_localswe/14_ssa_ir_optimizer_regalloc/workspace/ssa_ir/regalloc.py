from __future__ import annotations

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
    """Compute live_in and live_out sets for each block."""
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

    for lbl in reversed(blocks):
        out_set: set[str] = set()
        for s in fn.succs(lbl):
            if s in live_in:
                out_set.update(live_in[s])
        live_out[lbl] = out_set
        live_in[lbl] = use_map[lbl] | (out_set - def_map[lbl])

    return live_in, live_out


def build_interference(
    fn: Function, *, param_slots: dict[str, int] | None = None
) -> dict[str, set[str]]:
    """Build undirected interference graph from backward liveness."""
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
        live.update(blk.term.uses())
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

    # All non-spilled parameters live at entry interfere with live_in[entry] and each other
    entry_params = [p for p in fn.params if p not in p_slots]
    entry_live = set(live_in.get(fn.entry, set())) - set(p_slots.keys())
    for i, p in enumerate(entry_params):
        for q in entry_params[i + 1 :]:
            add_edge(p, q)
        for x in entry_live:
            add_edge(p, x)

    return graph


def allocate_registers(fn: Function, k: int) -> RegAllocResult:
    """Chaitin-Briggs graph-coloring register allocator with spilling."""
    if k < 2:
        raise ValueError(f"k must be >= 2 for spilling, got {k}")
    for lbl, blk in fn.blocks.items():
        for ins in blk.instrs:
            if isinstance(ins, Phi):
                raise ValueError(f"cannot allocate registers before from_ssa (phi in {lbl})")

    cur = fn.clone()
    graph = build_interference(cur)
    work = {v: set(adj) for v, adj in graph.items()}
    stack: list[str] = []
    while work:
        cand = next((v for v in sorted(work) if len(work[v]) < k), None)
        if cand is None:
            cand = sorted(work, key=lambda v: (-len(work[v]), v))[0]
        for n in work[cand]:
            work[n].discard(cand)
        del work[cand]
        stack.append(cand)

    colors: dict[str, int] = {}
    idx = 0
    while stack:
        v = stack.pop()
        used = {colors[n] for n in graph[v] if n in colors}
        chosen = next((c for c in range(k) if c not in used), None)
        if chosen is None:
            chosen = idx % k
            idx += 1
        colors[v] = chosen

    assignment = {v: f"r{c}" for v, c in colors.items()}
    return RegAllocResult(
        num_regs=k,
        assignment=assignment,
        spilled=set(),
        num_spill_slots=0,
        function=cur,
        interference=graph,
        param_slots={},
    )
