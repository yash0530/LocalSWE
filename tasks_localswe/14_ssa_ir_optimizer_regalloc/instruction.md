# Task: Fix SSA Compiler Backend (Dominators, Minimal SSA, SCCP/DCE, SSA Destruction, and Chaitin-Briggs Register Allocation)

You are given a Python >=3.11 SSA compiler backend under `ssa_ir/`:

- `ssa_ir/cfg.py` — IR definitions (`Var`, `Const`, `Copy`, `BinOp`, `UnOp`, `Phi`, `Load`, `Store`, `Jump`, `Branch`, `Return`, `BasicBlock`, `Function`), CFG helpers, and 32-bit signed arithmetic helpers.
- `ssa_ir/interp.py` — reference virtual-register interpreter (`execute`) and physical-register + stack-slot interpreter (`execute_allocated`).
- `ssa_ir/dom.py` — dominator tree and dominance frontier computation (`DominanceInfo`, `compute_dominance`, `dominates`, `iterated_df`).
- `ssa_ir/ssa.py` — Cytron-style minimal SSA construction (`to_ssa`) and SSA invariant checker (`verify_ssa`).
- `ssa_ir/opt.py` — sparse conditional constant propagation (`sccp`), dead code elimination (`dce`), critical-edge splitting (`split_critical_edges`), and SSA destruction (`from_ssa`).
- `ssa_ir/regalloc.py` — backward liveness analysis (`compute_liveness`), interference graph construction (`build_interference`), and Chaitin-Briggs graph-coloring register allocator with spilling (`allocate_registers`, `RegAllocResult`).

The tiny linear-CFG smoke tests currently pass:

```bash
pytest tests/test_smoke.py
```

However, on general control-flow graphs (loops, nested branches, diamonds, irreducible CFGs, parallel swaps, and tight register budgets `k = 2, 3, 4`), the compiler backend produces wrong dominators, invalid/non-minimal SSA, unsound optimizations, lost-copy/swap miscompilations, and invalid register assignments.

## Engineering Specification

1. **Dominators & Dominance Frontiers (`ssa_ir/dom.py`)**
   - `compute_dominance(fn)` must compute exact immediate dominators (`idom`), dominator tree children (`dom_tree_children`), and dominance frontiers (`df`) for all reachable blocks, including loops, nested branches, and irreducible CFGs.
   - `iterated_df(dom, blocks)` must return the full iterated dominance frontier `DF+(blocks)`.

2. **Minimal SSA Construction (`ssa_ir/ssa.py`)**
   - `to_ssa(fn)` must insert `Phi` nodes at the exact iterated dominance frontier `DF+(defs(v))` for each variable `v` with definitions (treating `fn.params` as defined in `fn.entry`), restricted to reachable blocks.
   - Renaming must preserve `fn.params` names, satisfy `verify_ssa(ssa_fn)` (unique static definitions, `Phi`s before non-`Phi`s, `Phi.args` keys matching `preds(b)` exactly, every use dominated by its def), and preserve exact execution semantics relative to `interp.execute`.

3. **SCCP, DCE, Critical-Edge Splitting & SSA Destruction (`ssa_ir/opt.py`)**
   - `sccp(fn)` must implement Wegman-Zadeck sparse conditional constant propagation:
     - Lattice `{TOP, CONST(int), BOTTOM}` with `TOP` as meet identity.
     - Evaluate `Phi` nodes exclusively over executable incoming edges.
     - Propagate only taken branch edges when a branch condition is constant, folding constant `Branch` terminators to `Jump` and pruning dead edges/blocks.
   - `dce(fn)` must eliminate unreachable blocks and unused pure definitions iteratively to fixpoint.
   - `split_critical_edges(fn)` must split every edge `(u, v)` with `len(unique_succs(u)) > 1` and `len(unique_preds(v)) > 1`, updating both `u`'s terminator and `v`'s `Phi.args` keys.
   - `from_ssa(fn)` must split critical edges and lower all `Phi` nodes cleanly, correctly sequentializing parallel copies to handle both the **lost-copy** and **swap/cycle** problems.

4. **Chaitin-Briggs Register Allocation (`ssa_ir/regalloc.py`)**
   - `compute_liveness(fn)` must iterate backward dataflow equations to a fixed point.
   - `allocate_registers(fn, k)` (for `k >= 2`) must produce a valid `k`-coloring (`r0`..`r{k-1}`) of the interference graph of the rewritten `result.function` with zero interfering virtual variables sharing a physical register.
   - When the graph is not `k`-colorable, it must spill variables to stack slots (`Load`/`Store`), rewrite live ranges with short-lived non-spillable temps, and repeat until a valid coloring is found. Spilled function parameters must be recorded in `result.param_slots`.
   - `execute_allocated(result, args)` must match `execute(orig_fn, args)` on all inputs.

## Constraints

- Pure Python stdlib + `pytest` only.
- Do not modify `tests/test_smoke.py`.
- Keep all public module paths, class names, and function signatures intact.
