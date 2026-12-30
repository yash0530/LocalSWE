"""Baseline naive recursive DPLL SAT solver (to be replaced with full CDCL)."""

from __future__ import annotations

from dataclasses import dataclass

from .cnf import CNF, parse_dimacs


@dataclass
class SolverStats:
    """Search statistics collected during solving."""

    decisions: int = 0
    propagations: int = 0
    conflicts: int = 0
    learned_clauses: int = 0
    restarts: int = 0
    backjumps: int = 0


class CDCLSolver:
    """Baseline solver using naive chronological backtracking without clause learning."""

    def __init__(self, num_vars: int, clauses: list[list[int]] | None = None) -> None:
        if num_vars < 0:
            raise ValueError(f"num_vars must be non-negative, got {num_vars}")
        self.num_vars = num_vars
        self.clauses: list[list[int]] = []
        self.stats = SolverStats()
        if clauses:
            for clause in clauses:
                self.add_clause(clause)

    def add_clause(self, literals: list[int]) -> None:
        for lit in literals:
            if lit == 0 or abs(lit) > self.num_vars:
                raise ValueError(f"Invalid literal {lit} for num_vars={self.num_vars}")
        self.clauses.append(list(literals))

    def solve(self) -> tuple[bool, dict[int, bool] | None]:
        self.stats = SolverStats()
        assign: dict[int, bool] = {}
        ok = self._dpll(assign)
        if not ok:
            return False, None
        model = {v: assign.get(v, False) for v in range(1, self.num_vars + 1)}
        return True, model

    def _dpll(self, assign: dict[int, bool]) -> bool:
        while True:
            unit_lit = 0
            for clause in self.clauses:
                unassigned: list[int] = []
                sat = False
                for lit in clause:
                    var = abs(lit)
                    if var not in assign:
                        unassigned.append(lit)
                    elif (lit > 0 and assign[var]) or (lit < 0 and not assign[var]):
                        sat = True
                        break
                if sat:
                    continue
                if not unassigned:
                    self.stats.conflicts += 1
                    return False
                if len(unassigned) == 1:
                    unit_lit = unassigned[0]
                    break
            if unit_lit == 0:
                break
            self.stats.propagations += 1
            assign[abs(unit_lit)] = unit_lit > 0

        for var in range(1, self.num_vars + 1):
            if var not in assign:
                self.stats.decisions += 1
                branch = assign.copy()
                branch[var] = True
                if self._dpll(branch):
                    assign.update(branch)
                    return True
                branch = assign.copy()
                branch[var] = False
                if self._dpll(branch):
                    assign.update(branch)
                    return True
                return False
        return True


def solve_cnf(cnf: CNF) -> tuple[bool, dict[int, bool] | None]:
    """Solve a CNF instance and return (satisfiable, model_or_none)."""
    solver = CDCLSolver(cnf.num_vars, cnf.clauses)
    return solver.solve()


def solve_dimacs(text: str) -> tuple[bool, dict[int, bool] | None]:
    """Parse a DIMACS CNF string and solve it."""
    return solve_cnf(parse_dimacs(text))
