# Task: High-Efficiency CDCL SAT Solver

Implement a pure-Python **Conflict-Driven Clause Learning (CDCL)** Boolean satisfiability solver in this repository (`sat/cnf.py` and `sat/solver.py`).

The repository currently contains a minimal DIMACS parser and a slow naive recursive DPLL baseline that passes the smoke tests on tiny formulas, but fails or times out on larger, harder SAT/UNSAT formulas and does not handle all DIMACS edge cases cleanly.

## Requirements

### 1. Public API

Preserve and support the following public interface (re-exported from `sat`):

- `sat.cnf`:
  - `CNF(num_vars: int, clauses: list[list[int]])` — dataclass representing a formula in Conjunctive Normal Form with variables numbered `1..num_vars`.
  - `parse_dimacs(text: str) -> CNF` — parses DIMACS CNF input. Must handle:
    - Comment lines beginning with `c`.
    - Problem line `p cnf <num_vars> <num_clauses>`.
    - Single-line, multi-line, and multiple-clauses-per-line formats terminated by `0`.
    - Optional trailing `%` end-of-file marker (SATLIB convention) and text after `%`.
    - Leading/trailing whitespace, blank lines, and CRLF line endings.
    - Empty formulas (0 variables and/or 0 clauses) and empty clauses (`0`).
    - Unit clauses, duplicate literals within a clause, and tautological clauses.
    - Raising `ValueError` on missing problem line, malformed headers, unterminated clauses (missing trailing `0`), invalid literals, or variables exceeding `num_vars`.
  - `verify_model(cnf: CNF, model: dict[int, bool]) -> bool` — returns `True` iff `model` assigns every variable in `1..cnf.num_vars` to a boolean value and satisfies every clause in `cnf.clauses`.
- `sat.solver`:
  - `SolverStats` — dataclass tracking `decisions`, `propagations`, `conflicts`, `learned_clauses`, `restarts`, and `backjumps` (all non-negative `int`).
  - `CDCLSolver(num_vars: int, clauses: list[list[int]] | None = None)`:
    - `.add_clause(literals: list[int]) -> None` — adds a clause (handling duplicates, tautologies, empty clauses, and unit clauses; raises `ValueError` for invalid/out-of-range literals).
    - `.solve() -> tuple[bool, dict[int, bool] | None]` — returns `(True, model)` with `model` mapping every variable `1..num_vars` to `bool` if satisfiable, or `(False, None)` if unsatisfiable. Must remain safe across repeated or incremental calls.
    - `.stats: SolverStats`
  - `solve_cnf(cnf: CNF) -> tuple[bool, dict[int, bool] | None]`
  - `solve_dimacs(text: str) -> tuple[bool, dict[int, bool] | None]`

### 2. Algorithmic & Performance Requirements

To solve hard structured and random benchmarks comfortably within strict time budgets using pure Python (stdlib only):

- Implement genuine **CDCL** with:
  - **Two-watched literals (2WL)** unit propagation.
  - **First-UIP conflict analysis** with learned clause generation (and clause minimization or clean resolution).
  - **Non-chronological backjumping** to the asserting decision level.
  - **VSIDS** variable activity heuristic with decay (and rescaling) using an efficient priority queue / heap.
  - **Phase saving** across backtracks.
  - **Restarts** (e.g., Luby or geometric schedule).
- Do **not** use external binaries, C extensions, or third-party SAT libraries; pure Python stdlib only.
- Correctly handle degenerate and tricky inputs: 0 variables, 0 clauses, empty clause, unit propagation chains (including long chains without hitting recursion limits), duplicate literals, tautologies, disconnected components, and unsatisfiable cores embedded in many irrelevant variables.

### 3. Verification

Run the smoke tests with:

```bash
pytest tests/test_smoke.py
```

Do not modify `tests/test_smoke.py`. Evaluation will run both `tests/test_smoke.py` and a hidden test suite covering DIMACS edge cases, hard phase-transition random 3-SAT instances, and structured SAT/UNSAT benchmarks under strict per-instance time limits.
