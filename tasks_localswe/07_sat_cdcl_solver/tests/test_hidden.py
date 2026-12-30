"""Hidden verification suite for frontier_v2/07_sat_cdcl_solver."""

from __future__ import annotations

import random
import signal
import time
from contextlib import contextmanager

import pytest

from sat import CNF, CDCLSolver, parse_dimacs, solve_cnf, solve_dimacs, verify_model


@contextmanager
def time_limit(seconds: float):
    def _handler(signum, frame):
        raise TimeoutError(f"Exceeded {seconds:.2f}s time limit")

    old_handler = signal.signal(signal.SIGALRM, _handler)
    signal.setitimer(signal.ITIMER_REAL, seconds)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, old_handler)


# ---------------------------------------------------------------------------
# Problem generators
# ---------------------------------------------------------------------------


def _gen_rand3sat(n: int, ratio: float, seed: int) -> CNF:
    rng = random.Random(seed)
    m = round(n * ratio)
    clauses: list[list[int]] = []
    for _ in range(m):
        vs = rng.sample(range(1, n + 1), 3)
        clauses.append([v if rng.random() < 0.5 else -v for v in vs])
    return CNF(n, clauses)


def _gen_php(pigeons: int, holes: int) -> CNF:
    clauses: list[list[int]] = []
    for p in range(pigeons):
        clauses.append([p * holes + h + 1 for h in range(holes)])
    for h in range(holes):
        for p1 in range(pigeons):
            for p2 in range(p1 + 1, pigeons):
                clauses.append([-(p1 * holes + h + 1), -(p2 * holes + h + 1)])
    return CNF(pigeons * holes, clauses)


def _gen_coloring(n_verts: int, edges: list[tuple[int, int]], k: int) -> CNF:
    clauses: list[list[int]] = []
    for v in range(n_verts):
        clauses.append([v * k + c + 1 for c in range(k)])
        for c1 in range(k):
            for c2 in range(c1 + 1, k):
                clauses.append([-(v * k + c1 + 1), -(v * k + c2 + 1)])
    for u, v in edges:
        for c in range(k):
            clauses.append([-(u * k + c + 1), -(v * k + c + 1)])
    return CNF(n_verts * k, clauses)


def _grotzsch_graph() -> tuple[int, list[tuple[int, int]]]:
    edges: list[tuple[int, int]] = []
    for i in range(5):
        edges.append((i, (i + 1) % 5))
    for i in range(5):
        edges.append((5 + i, (i + 1) % 5))
        edges.append((5 + i, (i - 1) % 5))
        edges.append((5 + i, 10))
    return 11, edges


def _gen_nqueens(n: int) -> CNF:
    def var(r: int, c: int) -> int:
        return r * n + c + 1

    clauses: list[list[int]] = []
    for r in range(n):
        clauses.append([var(r, c) for c in range(n)])
        for c1 in range(n):
            for c2 in range(c1 + 1, n):
                clauses.append([-var(r, c1), -var(r, c2)])
    for c in range(n):
        clauses.append([var(r, c) for r in range(n)])
        for r1 in range(n):
            for r2 in range(r1 + 1, n):
                clauses.append([-var(r1, c), -var(r2, c)])
    for r1 in range(n):
        for c1 in range(n):
            for r2 in range(r1 + 1, n):
                d = r2 - r1
                if c1 + d < n:
                    clauses.append([-var(r1, c1), -var(r2, c1 + d)])
                if c1 - d >= 0:
                    clauses.append([-var(r1, c1), -var(r2, c1 - d)])
    return CNF(n * n, clauses)


def _gen_sudoku(grid: list[list[int]]) -> CNF:
    def var(r: int, c: int, d: int) -> int:
        return (r * 9 + c) * 9 + d + 1

    clauses: list[list[int]] = []
    for r in range(9):
        for c in range(9):
            clauses.append([var(r, c, d) for d in range(9)])
            for d1 in range(9):
                for d2 in range(d1 + 1, 9):
                    clauses.append([-var(r, c, d1), -var(r, c, d2)])
            if grid[r][c] != 0:
                clauses.append([var(r, c, grid[r][c] - 1)])
    for d in range(9):
        for r in range(9):
            for c1 in range(9):
                for c2 in range(c1 + 1, 9):
                    clauses.append([-var(r, c1, d), -var(r, c2, d)])
        for c in range(9):
            for r1 in range(9):
                for r2 in range(r1 + 1, 9):
                    clauses.append([-var(r1, c, d), -var(r2, c, d)])
        for br in range(0, 9, 3):
            for bc in range(0, 9, 3):
                cells = [(br + dr, bc + dc) for dr in range(3) for dc in range(3)]
                for i in range(9):
                    for j in range(i + 1, 9):
                        clauses.append(
                            [
                                -var(cells[i][0], cells[i][1], d),
                                -var(cells[j][0], cells[j][1], d),
                            ]
                        )
    return CNF(729, clauses)


def _gen_tseitin_k(n_verts: int, odd: bool) -> CNF:
    edges = [(i, j) for i in range(n_verts) for j in range(i + 1, n_verts)]
    adj: list[list[int]] = [[] for _ in range(n_verts)]
    for ei, (u, v) in enumerate(edges, 1):
        adj[u].append(ei)
        adj[v].append(ei)
    clauses: list[list[int]] = []
    for v in range(n_verts):
        parity = 1 if (odd and v == 0) else 0
        vs = adj[v]
        d = len(vs)
        for mask in range(1 << d):
            if bin(mask).count("1") % 2 != parity:
                clauses.append([-vs[k] if (mask >> k) & 1 else vs[k] for k in range(d)])
    return CNF(len(edges), clauses)


def _gen_embedded_unsat_core(noise_vars: int, core: CNF, seed: int) -> CNF:
    rng = random.Random(seed)
    clauses: list[list[int]] = []
    # Noise variables come FIRST so naive sequential branching gets trapped.
    for _ in range(noise_vars):
        vs = rng.sample(range(1, noise_vars + 1), 3)
        clauses.append([v if rng.random() < 0.5 else -v for v in vs])
    for c in core.clauses:
        clauses.append([l + noise_vars if l > 0 else l - noise_vars for l in c])
    return CNF(noise_vars + core.num_vars, clauses)


def _check_solve(cnf: CNF, expected: bool, limit_s: float = 2.0) -> CDCLSolver:
    solver = CDCLSolver(cnf.num_vars, cnf.clauses)
    with time_limit(limit_s):
        sat, model = solver.solve()
    assert sat is expected, f"Expected sat={expected}, got {sat}"
    if expected:
        assert model is not None
        assert verify_model(cnf, model), "Returned model does not satisfy CNF"
    else:
        assert model is None
    return solver


# ---------------------------------------------------------------------------
# Hard performance gates placed first so naive baselines fail fast
# ---------------------------------------------------------------------------


def test_embedded_unsat_core_250_noise():
    cnf = _gen_embedded_unsat_core(250, _gen_php(5, 4), seed=7)
    _check_solve(cnf, False, limit_s=1.5)


def test_embedded_unsat_core_400_noise():
    cnf = _gen_embedded_unsat_core(400, _gen_coloring(5, [(i, j) for i in range(5) for j in range(i + 1, 5)], 4), seed=19)
    _check_solve(cnf, False, limit_s=1.5)


# Ground truth for random 3-SAT UNSAT cases independently verified via RUP proofs.
RAND3_CASES = [
    (50, 4.26, 5000, True),
    (50, 4.26, 5001, False),
    (50, 4.26, 5002, True),
    (50, 4.26, 5003, True),
    (50, 4.26, 5004, False),
    (65, 4.26, 6500, False),
    (65, 4.26, 6501, True),
    (65, 4.26, 6502, True),
    (65, 4.26, 6503, False),
    (65, 4.26, 6504, True),
    (80, 4.26, 8000, True),
    (80, 4.26, 8001, True),
    (80, 4.26, 8002, True),
    (80, 4.26, 8003, False),
    (80, 4.26, 8004, False),
    (95, 4.26, 9500, True),
    (95, 4.26, 9501, True),
    (95, 4.26, 9502, False),
    (95, 4.26, 9503, False),
    (95, 4.26, 9504, True),
    (100, 4.26, 10000, True),
    (100, 4.26, 10001, False),
    (100, 4.26, 10002, True),
    (100, 4.26, 10003, False),
    (100, 4.26, 10004, True),
]


def test_phase_transition_random_3sat_hard():
    t0 = time.monotonic()
    for n, ratio, seed, expected in RAND3_CASES:
        cnf = _gen_rand3sat(n, ratio, seed)
        _check_solve(cnf, expected, limit_s=1.5)
    assert time.monotonic() - t0 < 10.0


# ---------------------------------------------------------------------------
# Structured benchmarks (PHP, Graph Coloring, Tseitin, N-Queens, Sudoku)
# ---------------------------------------------------------------------------


def test_pigeonhole_unsat():
    _check_solve(_gen_php(5, 4), False, limit_s=1.5)
    _check_solve(_gen_php(6, 5), False, limit_s=1.5)
    _check_solve(_gen_php(7, 6), False, limit_s=2.0)


def test_graph_coloring():
    k5 = [(i, j) for i in range(5) for j in range(i + 1, 5)]
    k6 = [(i, j) for i in range(6) for j in range(i + 1, 6)]
    _check_solve(_gen_coloring(5, k5, 4), False, limit_s=1.5)
    _check_solve(_gen_coloring(5, k5, 5), True, limit_s=1.5)
    _check_solve(_gen_coloring(6, k6, 5), False, limit_s=1.5)
    nv, edges = _grotzsch_graph()
    _check_solve(_gen_coloring(nv, edges, 3), False, limit_s=1.5)
    _check_solve(_gen_coloring(nv, edges, 4), True, limit_s=1.5)


def test_tseitin_parity():
    _check_solve(_gen_tseitin_k(5, odd=True), False, limit_s=1.5)
    _check_solve(_gen_tseitin_k(5, odd=False), True, limit_s=1.5)


def test_nqueens_sat_and_unsat():
    _check_solve(_gen_nqueens(2), False, limit_s=1.0)
    _check_solve(_gen_nqueens(3), False, limit_s=1.0)
    _check_solve(_gen_nqueens(8), True, limit_s=1.5)
    _check_solve(_gen_nqueens(12), True, limit_s=1.5)
    _check_solve(_gen_nqueens(16), True, limit_s=2.0)
    _check_solve(_gen_nqueens(20), True, limit_s=2.0)


def test_sudoku_hard_and_unsat():
    hard = [
        [8, 0, 0, 0, 0, 0, 0, 0, 0],
        [0, 0, 3, 6, 0, 0, 0, 0, 0],
        [0, 7, 0, 0, 9, 0, 2, 0, 0],
        [0, 5, 0, 0, 0, 7, 0, 0, 0],
        [0, 0, 0, 0, 4, 5, 7, 0, 0],
        [0, 0, 0, 1, 0, 0, 0, 3, 0],
        [0, 0, 1, 0, 0, 0, 0, 6, 8],
        [0, 0, 8, 5, 0, 0, 0, 1, 0],
        [0, 9, 0, 0, 0, 0, 4, 0, 0],
    ]
    _check_solve(_gen_sudoku(hard), True, limit_s=2.0)

    # Impossible Sudoku: row 0 already contains two 1s
    bad = [row[:] for row in hard]
    bad[0][1] = 8
    _check_solve(_gen_sudoku(bad), False, limit_s=1.5)


def test_cdcl_learning_and_backjump_stats():
    cnf = _gen_rand3sat(95, 4.26, 9502)
    solver = _check_solve(cnf, False, limit_s=2.0)
    assert solver.stats.conflicts > 0
    assert solver.stats.learned_clauses > 0
    assert solver.stats.backjumps > 0


# ---------------------------------------------------------------------------
# Edge cases, DIMACS robustness, and incremental solving
# ---------------------------------------------------------------------------


def test_degenerate_formulas():
    sat, model = solve_cnf(CNF(0, []))
    assert sat is True and model == {}

    sat, model = solve_cnf(CNF(5, []))
    assert sat is True and model is not None
    assert verify_model(CNF(5, []), model)

    sat, model = solve_cnf(CNF(0, [[]]))
    assert sat is False and model is None

    sat, model = solve_cnf(CNF(3, [[1, 2], [], [-1]]))
    assert sat is False and model is None

    sat, model = solve_cnf(CNF(1, [[1]]))
    assert sat is True and model == {1: True}

    sat, model = solve_cnf(CNF(1, [[-1]]))
    assert sat is True and model == {1: False}

    sat, model = solve_cnf(CNF(1, [[1], [-1]]))
    assert sat is False and model is None


def test_duplicates_and_tautologies():
    # Duplicates in unit/binary/ternary clauses plus tautology
    cnf = CNF(
        4,
        [
            [1, -1, 2],
            [3, 3, 3],
            [-3, -3, 4, 4],
            [-4, -4],
        ],
    )
    sat, model = solve_cnf(cnf)
    assert sat is False and model is None

    cnf_sat = CNF(
        4,
        [
            [1, -1],
            [2, 2, -3, -3],
            [3, 3],
            [-2, 4, 4],
            [-4, 4],
        ],
    )
    sat, model = solve_cnf(cnf_sat)
    assert sat is True and model is not None
    assert verify_model(cnf_sat, model)


def test_long_unit_propagation_chain():
    n = 1200
    clauses = [[1]] + [[-(i), i + 1] for i in range(1, n)]
    _check_solve(CNF(n, clauses), True, limit_s=1.5)

    clauses_unsat = clauses + [[-n]]
    _check_solve(CNF(n, clauses_unsat), False, limit_s=1.5)


def test_dimacs_parsing_edge_cases():
    raw = (
        "c leading comment\r\n"
        "\r\n"
        "p cnf 4 5\r\n"
        "1 2\r\n"
        "  3 0  -1 -2 3 0\r\n"
        "c mid comment\r\n"
        "4 4 -4 0\r\n"
        "1 0\r\n"
        "-1 2 0\r\n"
        "%\r\n"
        "0\r\n"
        "trailing garbage ignored\r\n"
    )
    cnf = parse_dimacs(raw)
    assert cnf.num_vars == 4
    assert len(cnf.clauses) == 5
    sat, model = solve_dimacs(raw)
    assert sat is True and model is not None
    assert verify_model(cnf, model)

    # Empty clause via DIMACS
    sat, model = solve_dimacs("p cnf 2 1\n0\n")
    assert sat is False and model is None

    # Invalid DIMACS inputs
    with pytest.raises(ValueError):
        parse_dimacs("1 2 0\n")
    with pytest.raises(ValueError):
        parse_dimacs("p cnf 2 1\n1 3 0\n")
    with pytest.raises(ValueError):
        parse_dimacs("p cnf 2 1\n1 2\n")
    with pytest.raises(ValueError):
        parse_dimacs("p dnf 2 1\n1 2 0\n")
    with pytest.raises(ValueError):
        parse_dimacs("p cnf -1 0\n")


def test_incremental_and_repeated_solve():
    solver = CDCLSolver(4, [[1, 2], [-1, 3]])
    sat1, m1 = solver.solve()
    assert sat1 is True and m1 is not None
    assert verify_model(CNF(4, [[1, 2], [-1, 3]]), m1)

    # Repeated call without changes stays consistent
    sat2, m2 = solver.solve()
    assert sat2 is True and m2 is not None
    assert verify_model(CNF(4, [[1, 2], [-1, 3]]), m2)

    # Block the current model incrementally and add forcing clauses
    solver.add_clause([1])
    solver.add_clause([-3])
    sat3, m3 = solver.solve()
    assert sat3 is False and m3 is None

    # Repeated UNSAT call remains UNSAT
    sat4, m4 = solver.solve()
    assert sat4 is False and m4 is None

    # Out-of-range literal rejected
    with pytest.raises(ValueError):
        solver.add_clause([5])
    with pytest.raises(ValueError):
        solver.add_clause([0])
