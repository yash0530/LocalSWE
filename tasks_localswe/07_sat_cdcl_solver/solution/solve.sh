#!/usr/bin/env bash
set -euo pipefail

cat > sat/cnf.py <<'EOF'
"""DIMACS CNF representation, parsing, and model verification."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class CNF:
    """Conjunctive Normal Form formula with variables numbered 1..num_vars."""

    num_vars: int
    clauses: list[list[int]] = field(default_factory=list)


def parse_dimacs(text: str) -> CNF:
    """Parse a DIMACS CNF string into a CNF instance.

    Supports comments ('c'), standard 'p cnf <vars> <clauses>' header,
    multi-line clauses, multiple clauses per line, trailing '%' EOF marker
    (SATLIB convention), blank lines, CRLF line endings, empty clauses,
    duplicate literals, and tautological clauses.
    """
    num_vars: int | None = None
    clauses: list[list[int]] = []
    current: list[int] = []

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("c"):
            continue
        if line.startswith("%"):
            break
        if line.startswith("p"):
            if num_vars is not None:
                raise ValueError(f"Duplicate DIMACS problem line: {raw_line!r}")
            parts = line.split()
            if len(parts) != 4 or parts[1] != "cnf":
                raise ValueError(f"Invalid DIMACS problem line: {raw_line!r}")
            try:
                nv = int(parts[2])
                nc = int(parts[3])
            except ValueError as exc:
                raise ValueError(f"Invalid header counts: {raw_line!r}") from exc
            if nv < 0 or nc < 0:
                raise ValueError(f"Negative header counts: {raw_line!r}")
            num_vars = nv
            continue

        if num_vars is None:
            raise ValueError("Clause encountered before 'p cnf' header")

        for tok in line.split():
            try:
                lit = int(tok)
            except ValueError as exc:
                raise ValueError(f"Invalid literal token: {tok!r}") from exc
            if lit == 0:
                clauses.append(current)
                current = []
            else:
                if abs(lit) > num_vars:
                    raise ValueError(
                        f"Literal {lit} exceeds declared num_vars={num_vars}"
                    )
                current.append(lit)

    if num_vars is None:
        raise ValueError("Missing 'p cnf' header")
    if current:
        raise ValueError(f"Unterminated clause at end of DIMACS input: {current!r}")

    return CNF(num_vars=num_vars, clauses=clauses)


def verify_model(cnf: CNF, model: dict[int, bool]) -> bool:
    """Return True iff model assigns all variables 1..num_vars to bool and satisfies cnf."""
    if not isinstance(model, dict):
        return False
    for v in range(1, cnf.num_vars + 1):
        val = model.get(v)
        if not isinstance(val, bool):
            return False
    for clause in cnf.clauses:
        satisfied = False
        for lit in clause:
            if lit > 0:
                if model[lit]:
                    satisfied = True
                    break
            elif lit < 0:
                if not model[-lit]:
                    satisfied = True
                    break
        if not satisfied:
            return False
    return True
EOF

cat > sat/solver.py <<'EOF'
"""Pure-Python Conflict-Driven Clause Learning (CDCL) SAT solver.

Features:
- Two-watched literals (2WL) unit propagation with unsigned literal encoding.
- First-UIP conflict analysis with recursive local clause minimization.
- Non-chronological backjumping to the asserting decision level.
- VSIDS variable activity heuristic with decay, rescaling, and indexed binary max-heap.
- Phase saving across backtracks.
- Luby restart schedule.
- LBD-aware periodic learned-clause database reduction (lazy deletion).
- Safe incremental clause addition and repeated solve() calls.
"""

from __future__ import annotations

from dataclasses import dataclass

from .cnf import CNF, parse_dimacs


def _luby(index: int) -> int:
    """Return the index-th (0-based) term of the Luby sequence: 1,1,2,1,1,2,4,..."""
    size = 1
    seq = 0
    while size < index + 1:
        seq += 1
        size = 2 * size + 1
    while size - 1 != index:
        size = (size - 1) >> 1
        seq -= 1
        index %= size
    return 1 << seq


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
    """CDCL SAT solver using 2WL, First-UIP learning, VSIDS, phase saving, and Luby restarts."""

    def __init__(
        self,
        num_vars: int,
        clauses: list[list[int]] | None = None,
        *,
        var_decay: float = 0.95,
        restart_base: int = 100,
    ) -> None:
        if num_vars < 0:
            raise ValueError(f"num_vars must be non-negative, got {num_vars}")
        self.num_vars = num_vars
        self.stats = SolverStats()

        self._var_decay = var_decay
        self._var_inc = 1.0
        self._clause_decay = 0.999
        self._clause_inc = 1.0
        self._restart_base = max(1, restart_base)

        n = num_vars
        # Unsigned literals: +v -> v<<1, -v -> (v<<1)|1, negation = lit ^ 1
        self._lit_val: list[int] = [0] * (2 * n + 2)
        self._level: list[int] = [0] * (n + 1)
        self._reason: list[int] = [-1] * (n + 1)
        self._phase: list[int] = [1] * (n + 1)  # default negative (MiniSat convention)
        self._activity: list[float] = [0.0] * (n + 1)

        self._seen: list[int] = [0] * (n + 1)
        self._seen_stamp = 0
        self._min_seen: list[int] = [0] * (n + 1)
        self._min_stamp = 0

        self._trail: list[int] = []
        self._trail_lim: list[int] = []
        self._qhead = 0

        self._clauses: list[list[int]] = []
        self._clause_lbd: list[int] = []
        self._clause_act: list[float] = []
        self._is_learned: list[bool] = []
        self._deleted: list[bool] = []
        self._watches: list[list[int]] = [[] for _ in range(2 * n + 2)]

        # Indexed binary max-heap for VSIDS variable selection
        self._heap: list[int] = []
        self._heap_pos: list[int] = [-1] * (n + 1)

        # Clause DB management
        self._learnts_count = 0
        self._max_learnts = 0
        self._learnt_inc = 100
        self._conflicts_before_reduce = 2000

        self._unsat = False
        self._pending_units: list[int] = []
        self._num_orig_clauses = 0

        for v in range(1, n + 1):
            self._heap_push(v)

        if clauses:
            for clause in clauses:
                self.add_clause(clause)

    # ------------------------------------------------------------------
    # Heap operations (indexed max-heap by _activity[v])
    # ------------------------------------------------------------------

    def _sift_up(self, pos: int) -> None:
        heap = self._heap
        hpos = self._heap_pos
        act = self._activity
        var = heap[pos]
        v_act = act[var]
        while pos > 0:
            parent = (pos - 1) >> 1
            pvar = heap[parent]
            if act[pvar] >= v_act:
                break
            heap[pos] = pvar
            hpos[pvar] = pos
            pos = parent
        heap[pos] = var
        hpos[var] = pos

    def _sift_down(self, pos: int) -> None:
        heap = self._heap
        hpos = self._heap_pos
        act = self._activity
        n = len(heap)
        var = heap[pos]
        v_act = act[var]
        half = n >> 1
        while pos < half:
            left = (pos << 1) + 1
            right = left + 1
            best = left
            best_act = act[heap[left]]
            if right < n:
                r_act = act[heap[right]]
                if r_act > best_act:
                    best = right
                    best_act = r_act
            if v_act >= best_act:
                break
            bvar = heap[best]
            heap[pos] = bvar
            hpos[bvar] = pos
            pos = best
        heap[pos] = var
        hpos[var] = pos

    def _heap_push(self, var: int) -> None:
        if self._heap_pos[var] >= 0:
            return
        pos = len(self._heap)
        self._heap.append(var)
        self._heap_pos[var] = pos
        self._sift_up(pos)

    def _heap_pop(self) -> int:
        heap = self._heap
        hpos = self._heap_pos
        if not heap:
            return 0
        top = heap[0]
        hpos[top] = -1
        last = heap.pop()
        if heap:
            heap[0] = last
            hpos[last] = 0
            self._sift_down(0)
        return top

    def _bump_var(self, var: int) -> None:
        act = self._activity
        new_act = act[var] + self._var_inc
        act[var] = new_act
        if new_act > 1e100:
            for i in range(1, self.num_vars + 1):
                act[i] *= 1e-100
            self._var_inc *= 1e-100
        pos = self._heap_pos[var]
        if pos >= 0:
            self._sift_up(pos)

    def _decay_vars(self) -> None:
        self._var_inc /= self._var_decay

    def _bump_clause(self, ci: int) -> None:
        new_act = self._clause_act[ci] + self._clause_inc
        self._clause_act[ci] = new_act
        if new_act > 1e20:
            c_act = self._clause_act
            is_l = self._is_learned
            for i in range(len(c_act)):
                if is_l[i]:
                    c_act[i] *= 1e-20
            self._clause_inc *= 1e-20

    def _decay_clauses(self) -> None:
        self._clause_inc /= self._clause_decay

    # ------------------------------------------------------------------
    # Trail & assignment operations
    # ------------------------------------------------------------------

    def _decision_level(self) -> int:
        return len(self._trail_lim)

    def _enqueue(self, lit: int, reason: int) -> bool:
        lv = self._lit_val[lit]
        if lv != 0:
            return lv > 0
        var = lit >> 1
        self._lit_val[lit] = 1
        self._lit_val[lit ^ 1] = -1
        self._level[var] = len(self._trail_lim)
        self._reason[var] = reason
        self._trail.append(lit)
        return True

    def _backtrack(self, target_level: int) -> None:
        trail_lim = self._trail_lim
        if len(trail_lim) <= target_level:
            return
        trail = self._trail
        lit_val = self._lit_val
        phase = self._phase
        reason = self._reason
        level = self._level
        cutoff = trail_lim[target_level]
        heap_pos = self._heap_pos
        heap_push = self._heap_push

        for i in range(len(trail) - 1, cutoff - 1, -1):
            lit = trail[i]
            var = lit >> 1
            lit_val[lit] = 0
            lit_val[lit ^ 1] = 0
            phase[var] = lit & 1
            reason[var] = -1
            level[var] = 0
            if heap_pos[var] < 0:
                heap_push(var)

        del trail[cutoff:]
        del trail_lim[target_level:]
        self._qhead = len(trail)

    # ------------------------------------------------------------------
    # Clause addition
    # ------------------------------------------------------------------

    def add_clause(self, literals: list[int]) -> None:
        """Add a clause in DIMACS signed-integer literal format."""
        n = self.num_vars
        for raw in literals:
            if not isinstance(raw, int) or isinstance(raw, bool):
                raise ValueError(f"Literal must be an int, got {raw!r}")
            if raw == 0 or abs(raw) > n:
                raise ValueError(f"Invalid literal {raw} for num_vars={n}")

        # Ensure safe incremental addition: backtrack to level 0 first.
        if self._trail_lim:
            self._backtrack(0)

        if self._unsat:
            return

        # Deduplicate, detect tautologies, and simplify against level-0 units.
        lit_val = self._lit_val
        seen_set: set[int] = set()
        lits: list[int] = []
        for raw in literals:
            lit = (raw << 1) if raw > 0 else ((-raw) << 1) | 1
            if (lit ^ 1) in seen_set:
                return  # tautology
            if lit in seen_set:
                continue
            val = lit_val[lit]
            if val == 1:
                return  # satisfied at level 0
            if val == -1:
                continue  # falsified at level 0
            seen_set.add(lit)
            lits.append(lit)

        if not lits:
            self._unsat = True
            return

        if len(lits) == 1:
            unit = lits[0]
            if not self._enqueue(unit, -1):
                self._unsat = True
            return

        ci = len(self._clauses)
        self._clauses.append(lits)
        self._clause_lbd.append(0)
        self._clause_act.append(0.0)
        self._is_learned.append(False)
        self._deleted.append(False)
        self._watches[lits[0]].append(ci)
        self._watches[lits[1]].append(ci)
        self._num_orig_clauses += 1

    # ------------------------------------------------------------------
    # Two-watched literals unit propagation
    # ------------------------------------------------------------------

    def _propagate(self) -> int:
        """Propagate unit clauses via 2WL. Returns conflicting clause index or -1."""
        trail = self._trail
        lit_val = self._lit_val
        watches = self._watches
        clauses = self._clauses
        deleted = self._deleted
        level = self._level
        reason = self._reason
        qhead = self._qhead
        cur_level = len(self._trail_lim)
        props = 0

        while qhead < len(trail):
            p = trail[qhead]
            qhead += 1
            props += 1
            false_lit = p ^ 1
            ws = watches[false_lit]
            i = 0
            j = 0
            wlen = len(ws)

            while i < wlen:
                ci = ws[i]
                i += 1
                if deleted[ci]:
                    continue
                c = clauses[ci]
                # Ensure false_lit is in c[1].
                if c[0] == false_lit:
                    c[0] = c[1]
                    c[1] = false_lit

                first = c[0]
                if lit_val[first] == 1:
                    ws[j] = ci
                    j += 1
                    continue

                found = False
                clen = len(c)
                for k in range(2, clen):
                    ck = c[k]
                    if lit_val[ck] != -1:
                        c[1] = ck
                        c[k] = false_lit
                        watches[ck].append(ci)
                        found = True
                        break

                if found:
                    continue

                ws[j] = ci
                j += 1
                if lit_val[first] == -1:
                    # Conflict: keep remaining watches and restore cursor.
                    while i < wlen:
                        ws[j] = ws[i]
                        i += 1
                        j += 1
                    del ws[j:]
                    self._qhead = qhead
                    self.stats.propagations += props
                    return ci

                # Unit propagation on first.
                lit_val[first] = 1
                lit_val[first ^ 1] = -1
                fvar = first >> 1
                level[fvar] = cur_level
                reason[fvar] = ci
                trail.append(first)

            if j != wlen:
                del ws[j:]

        self._qhead = qhead
        self.stats.propagations += props
        return -1

    # ------------------------------------------------------------------
    # First-UIP conflict analysis + recursive local minimization
    # ------------------------------------------------------------------

    def _analyze(self, confl_ci: int) -> tuple[list[int], int, int]:
        """Return (learned_clause, backtrack_level, lbd)."""
        seen = self._seen
        self._seen_stamp += 1
        stamp = self._seen_stamp
        level = self._level
        reason = self._reason
        trail = self._trail
        clauses = self._clauses
        is_learned = self._is_learned
        cur_level = len(self._trail_lim)
        bump_var = self._bump_var
        bump_clause = self._bump_clause

        learned: list[int] = [0]
        path_c = 0
        p = -1
        idx = len(trail) - 1

        while True:
            if is_learned[confl_ci]:
                bump_clause(confl_ci)
            c = clauses[confl_ci]
            start = 0 if p == -1 else 1
            for k in range(start, len(c)):
                q = c[k]
                v = q >> 1
                if seen[v] != stamp and level[v] > 0:
                    seen[v] = stamp
                    bump_var(v)
                    if level[v] >= cur_level:
                        path_c += 1
                    else:
                        learned.append(q)

            while seen[trail[idx] >> 1] != stamp:
                idx -= 1
            p = trail[idx]
            idx -= 1
            confl_ci = reason[p >> 1]
            seen[p >> 1] = 0
            path_c -= 1
            if path_c <= 0:
                break

        learned[0] = p ^ 1

        # Recursive local learned-clause minimization (MiniSat style).
        if len(learned) > 2:
            learned = self._minimize_clause(learned)

        # Determine backtrack level and place highest-level non-asserting lit at index 1.
        bt_level = 0
        if len(learned) > 1:
            max_i = 1
            max_lv = level[learned[1] >> 1]
            for i in range(2, len(learned)):
                lv = level[learned[i] >> 1]
                if lv > max_lv:
                    max_lv = lv
                    max_i = i
            if max_i != 1:
                learned[1], learned[max_i] = learned[max_i], learned[1]
            bt_level = max_lv

        # Compute LBD (number of distinct decision levels in learned clause).
        lbd_levels = {level[lit >> 1] for lit in learned}
        lbd = len(lbd_levels)
        return learned, bt_level, lbd

    def _minimize_clause(self, learned: list[int]) -> list[int]:
        """Remove redundant literals from learned[1:] using implication graph DFS."""
        self._min_stamp += 1
        mstamp = self._min_stamp
        min_seen = self._min_seen
        level = self._level
        reason = self._reason
        clauses = self._clauses

        abstract_levels = 0
        for lit in learned:
            v = lit >> 1
            min_seen[v] = mstamp
            abstract_levels |= 1 << (level[v] & 31)

        def is_redundant(root_lit: int) -> bool:
            root_var = root_lit >> 1
            if reason[root_var] == -1:
                return False
            stack = [root_var]
            visited: list[int] = []
            while stack:
                v = stack.pop()
                rci = reason[v]
                if rci == -1:
                    for u in visited:
                        min_seen[u] = -mstamp
                    return False
                c = clauses[rci]
                for k in range(1, len(c)):
                    q = c[k]
                    qv = q >> 1
                    qlv = level[qv]
                    if qlv == 0 or min_seen[qv] == mstamp:
                        continue
                    if (
                        min_seen[qv] == -mstamp
                        or reason[qv] == -1
                        or (abstract_levels & (1 << (qlv & 31))) == 0
                    ):
                        for u in visited:
                            min_seen[u] = -mstamp
                        return False
                    min_seen[qv] = mstamp
                    visited.append(qv)
                    stack.append(qv)
            return True

        out = [learned[0]]
        for i in range(1, len(learned)):
            lit = learned[i]
            if not is_redundant(lit):
                out.append(lit)
        return out

    # ------------------------------------------------------------------
    # Learned clause database reduction
    # ------------------------------------------------------------------

    def _reduce_db(self) -> None:
        reason = self._reason
        trail = self._trail
        locked: set[int] = set()
        for lit in trail:
            r = reason[lit >> 1]
            if r >= 0:
                locked.add(r)

        deleted = self._deleted
        is_learned = self._is_learned
        c_lbd = self._clause_lbd
        c_act = self._clause_act
        clauses = self._clauses

        candidates: list[tuple[int, float, int]] = []
        for ci in range(len(clauses)):
            if (
                is_learned[ci]
                and not deleted[ci]
                and ci not in locked
                and c_lbd[ci] > 2
                and len(clauses[ci]) > 2
            ):
                candidates.append((c_lbd[ci], -c_act[ci], ci))

        if not candidates:
            return

        # Delete the worst half (highest LBD, lowest activity).
        candidates.sort(reverse=True)
        lim = len(candidates) // 2
        for i in range(lim):
            ci = candidates[i][2]
            deleted[ci] = True
            self._learnts_count -= 1

    # ------------------------------------------------------------------
    # Decision heuristic (VSIDS + phase saving)
    # ------------------------------------------------------------------

    def _pick_branch_lit(self) -> int:
        lit_val = self._lit_val
        while True:
            var = self._heap_pop()
            if var == 0:
                return 0
            if lit_val[var << 1] == 0:
                return (var << 1) | self._phase[var]

    # ------------------------------------------------------------------
    # Main CDCL solve loop
    # ------------------------------------------------------------------

    def solve(self) -> tuple[bool, dict[int, bool] | None]:
        """Solve the current formula, returning (True, model) or (False, None)."""
        self.stats = SolverStats()
        if self._unsat:
            return False, None

        # Always start from decision level 0 so repeated solve() calls stay sound.
        if self._trail_lim:
            self._backtrack(0)

        # Ensure initial level-0 propagation is complete.
        confl = self._propagate()
        if confl != -1:
            self._unsat = True
            self.stats.conflicts += 1
            return False, None

        if self.num_vars == 0:
            return True, {}

        restart_idx = 0
        conflicts_since_restart = 0
        next_restart = self._restart_base * _luby(restart_idx)
        max_learnts = max(200, self._num_orig_clauses // 3)
        self._max_learnts = max_learnts
        learnt_size_inc = 1.1

        while True:
            confl = self._propagate()
            if confl != -1:
                self.stats.conflicts += 1
                conflicts_since_restart += 1
                cur_level = len(self._trail_lim)
                if cur_level == 0:
                    self._unsat = True
                    return False, None

                learned, bt_level, lbd = self._analyze(confl)
                if bt_level < cur_level - 1:
                    self.stats.backjumps += 1

                self._backtrack(bt_level)

                if len(learned) == 1:
                    self._enqueue(learned[0], -1)
                else:
                    ci = len(self._clauses)
                    self._clauses.append(learned)
                    self._clause_lbd.append(lbd)
                    self._clause_act.append(0.0)
                    self._is_learned.append(True)
                    self._deleted.append(False)
                    self._watches[learned[0]].append(ci)
                    self._watches[learned[1]].append(ci)
                    self._bump_clause(ci)
                    self._learnts_count += 1
                    self.stats.learned_clauses += 1
                    self._enqueue(learned[0], ci)

                self._decay_vars()
                self._decay_clauses()

                if self._learnts_count > max_learnts:
                    self._reduce_db()
                    max_learnts = int(max_learnts * learnt_size_inc) + 50
                    self._max_learnts = max_learnts
            else:
                if conflicts_since_restart >= next_restart and len(self._trail_lim) > 0:
                    self._backtrack(0)
                    self.stats.restarts += 1
                    restart_idx += 1
                    conflicts_since_restart = 0
                    next_restart = self._restart_base * _luby(restart_idx)
                    continue

                branch_lit = self._pick_branch_lit()
                if branch_lit == 0:
                    lit_val = self._lit_val
                    model = {v: (lit_val[v << 1] == 1) for v in range(1, self.num_vars + 1)}
                    return True, model

                self.stats.decisions += 1
                self._trail_lim.append(len(self._trail))
                self._enqueue(branch_lit, -1)


def solve_cnf(cnf: CNF) -> tuple[bool, dict[int, bool] | None]:
    """Solve a CNF instance and return (satisfiable, model_or_none)."""
    solver = CDCLSolver(cnf.num_vars, cnf.clauses)
    return solver.solve()


def solve_dimacs(text: str) -> tuple[bool, dict[int, bool] | None]:
    """Parse a DIMACS CNF string and solve it."""
    return solve_cnf(parse_dimacs(text))
EOF
