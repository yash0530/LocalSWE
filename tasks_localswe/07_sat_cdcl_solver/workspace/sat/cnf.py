"""DIMACS CNF representation, parsing, and model verification."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class CNF:
    """Conjunctive Normal Form formula with variables numbered 1..num_vars."""

    num_vars: int
    clauses: list[list[int]] = field(default_factory=list)


def parse_dimacs(text: str) -> CNF:
    """Parse a DIMACS CNF string into a CNF instance."""
    num_vars: int | None = None
    clauses: list[list[int]] = []

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("c"):
            continue
        if line.startswith("p"):
            parts = line.split()
            if len(parts) != 4 or parts[1] != "cnf":
                raise ValueError(f"Invalid DIMACS problem line: {raw_line!r}")
            num_vars = int(parts[2])
            continue
        if num_vars is None:
            raise ValueError("Clause encountered before 'p cnf' header")
        lits = [int(tok) for tok in line.split()]
        if not lits or lits[-1] != 0:
            raise ValueError(f"Clause line must end with 0: {raw_line!r}")
        clauses.append(lits[:-1])

    if num_vars is None:
        raise ValueError("Missing 'p cnf' header")

    return CNF(num_vars=num_vars, clauses=clauses)


def verify_model(cnf: CNF, model: dict[int, bool]) -> bool:
    """Return True iff model assigns all variables 1..num_vars and satisfies cnf."""
    for v in range(1, cnf.num_vars + 1):
        if v not in model or not isinstance(model[v], bool):
            return False
    for clause in cnf.clauses:
        if not any((lit > 0 and model[lit]) or (lit < 0 and not model[-lit]) for lit in clause):
            return False
    return True
