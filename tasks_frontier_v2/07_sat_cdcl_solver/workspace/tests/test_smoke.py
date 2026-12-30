"""Smoke tests for the SAT solver public API."""

from sat import CNF, CDCLSolver, parse_dimacs, solve_cnf, solve_dimacs, verify_model


def test_tiny_sat_dimacs():
    dimacs = """
    c Simple 3-variable satisfiable formula
    p cnf 3 3
    1 -2 0
    2 -3 0
    -1 3 0
    """
    cnf = parse_dimacs(dimacs)
    assert cnf.num_vars == 3
    sat, model = solve_dimacs(dimacs)
    assert sat is True
    assert isinstance(model, dict)
    assert verify_model(cnf, model)


def test_tiny_unsat_dimacs():
    dimacs = """
    c Simple 3-variable unsatisfiable formula
    p cnf 3 8
    1 2 3 0
    1 2 -3 0
    1 -2 3 0
    1 -2 -3 0
    -1 2 3 0
    -1 2 -3 0
    -1 -2 3 0
    -1 -2 -3 0
    """
    sat, model = solve_dimacs(dimacs)
    assert sat is False
    assert model is None


def test_solver_class_api():
    solver = CDCLSolver(3, [[1, 2], [-1, 3], [-2, -3]])
    sat, model = solver.solve()
    assert sat is True
    assert model is not None
    assert verify_model(CNF(3, [[1, 2], [-1, 3], [-2, -3]]), model)
    assert solver.stats.decisions >= 0
    assert solver.stats.propagations >= 0
    assert solver.stats.conflicts >= 0
    assert solver.stats.learned_clauses >= 0
    assert solver.stats.restarts >= 0
    assert solver.stats.backjumps >= 0


def test_solve_cnf_helper():
    cnf = CNF(2, [[1, 2], [-1], [-2]])
    sat, model = solve_cnf(cnf)
    assert sat is False
    assert model is None
