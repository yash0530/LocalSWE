# Min-Cost Max-Flow, Constrained Circulation & Scheduler

Implement and fix the pure-Python integer min-cost max-flow, lower-bound circulation, and shift/job-shop scheduling library in `mcmf/` using only the Python standard library (`>= 3.11`).

## Module Layout

- `mcmf/errors.py` — `MCMFError`, `InvalidGraphError`, `NegativeCycleError`, `InfeasibleCirculationError`, `InfeasibleScheduleError`.
- `mcmf/graph.py` — Directed flow network representation:
  - `Edge` dataclass: `edge_id: int`, `src: int`, `dst: int`, `capacity: int`, `cost: int`, `lower_bound: int = 0`, `label: str = ""`.
  - `FlowNetwork(num_nodes: int = 0)`:
    - `add_node() -> int`
    - `add_edge(src: int, dst: int, capacity: int, cost: int = 0, lower_bound: int = 0, label: str = "") -> int`
      - Validates integer node indices, `0 <= src, dst < num_nodes`, `capacity >= 0`, `0 <= lower_bound <= capacity`, integer `cost`.
    - `set_demand(node: int, demand: int) -> None` and `get_demand(node: int) -> int`
      - Sign convention: `in_flow(v) - out_flow(v) == demand[v]` (positive demand requires net inflow; negative demand supplies net outflow).
    - `demands: list[int]`, `edges: list[Edge]`, `num_nodes: int`, `clone() -> FlowNetwork`.
    - `validate_flow(edge_flows: list[int], *, source: int | None = None, sink: int | None = None, require_demands: bool = False) -> tuple[bool, str]`
- `mcmf/solver.py` — Exact integer flow & circulation algorithms:
  - `FlowResult`: `max_flow: int`, `total_cost: int`, `edge_flows: list[int]`, `potentials: list[int]`, `feasible: bool = True`, `iterations: int = 0`.
  - `CirculationResult`: `feasible: bool`, `total_cost: int`, `edge_flows: list[int]`, `potentials: list[int]`.
  - `has_negative_cycle(network: FlowNetwork) -> bool`
  - `find_negative_cycle(network: FlowNetwork) -> list[int] | None`
    - Returns a list of `edge_id`s forming a directed cycle of strictly negative total cost using edges with positive slack (`capacity - lower_bound > 0`), or `None`.
  - `min_cost_max_flow(network: FlowNetwork, source: int, sink: int, *, max_flow_limit: int | None = None, detect_negative_cycles: bool = True) -> FlowResult`
    - Raises `InvalidGraphError` if `source == sink`, node indices are invalid, or `max_flow_limit < 0`.
    - Uses **successive shortest augmenting paths with Johnson potentials** initialized via Bellman-Ford/SPFA so **negative initial edge costs** are supported cleanly and every augmenting path search runs Dijkstra in $O(E \log V)$.
    - Supports `max_flow_limit` (non-negative integer cap on flow pushed from `source` to `sink`).
    - When `detect_negative_cycles=True`, raises `NegativeCycleError` if the initial residual graph contains a negative-cost cycle with positive capacity.
    - When `detect_negative_cycles=False`, computes the globally optimal min-cost max-flow even when negative-cost cycles exist.
    - Supports non-zero `lower_bound` edges (returning `feasible=False` or raising `InfeasibleCirculationError` if no feasible `[lo, hi]` flow exists).
    - Returned `potentials` must satisfy dual optimality: `edge.cost + potentials[u] - potentials[v] >= 0` for **every** residual edge `(u -> v)` with positive residual capacity (including reverse edges of edges carrying `flow > lower_bound`, and disconnected components).
  - `min_cost_circulation(network: FlowNetwork) -> CirculationResult`
    - Solves minimum-cost feasible circulation with arbitrary integer lower/upper bounds `[lo, hi]` and node demands (`in_flow(v) - out_flow(v) == demand[v]`).
    - Must handle **negative edge costs and negative-cost cycles** natively to global optimality (pre-saturating negative-cost edges or equivalent exact transformation).
    - Returns `CirculationResult(feasible=False, total_cost=0, edge_flows=[], potentials=[])` when infeasible (e.g., `sum(demands) != 0` or capacity bottleneck prevents satisfying lower bounds/demands).
    - Returned `potentials` must satisfy `edge.cost + potentials[u] - potentials[v] >= 0` for every residual edge with positive residual capacity.
- `mcmf/scheduler.py` — Exact scheduling reductions onto `min_cost_circulation`:
  - `Worker(worker_id: str, skills: frozenset[str], min_tasks: int = 0, max_tasks: int = 1, available_slots: frozenset[int] | None = None, available_windows: list[tuple[int, int]] | None = None, cost_per_task: int = 0, task_costs: dict[str, int] | None = None)`
  - `ShiftTask(task_id: str, slot: int, required_skill: str, demand: int = 1, start: int | None = None, end: int | None = None, priority_bonus: int = 0, predecessors: tuple[str, ...] = ())`
  - `ShiftScheduleProblem(workers: list[Worker], tasks: list[ShiftTask], max_per_slot_skill: dict[tuple[int, str], int] | None = None, time_slot_capacity: dict[int, int] | None = None, max_tasks_per_skill: dict[str, int] | None = None, require_all_tasks: bool = True, unassigned_penalty: int = 0)`
    - Note: if both `time_slot_capacity` and `max_tasks_per_skill` are simultaneously specified (non-laminar global cuts), raise `InvalidGraphError`.
  - `Assignment(worker_id: str, task_id: str, cost: int)`
  - `ScheduleResult(feasible: bool, total_cost: int, assignments: list[Assignment], unassigned: dict[str, int], worker_load: dict[str, int])`
  - `solve_shift_schedule(problem: ShiftScheduleProblem) -> ScheduleResult`
    - Validates precedence DAG is acyclic and temporally consistent (`pred.end <= task.start`); raises `InfeasibleScheduleError` otherwise.
    - Enforces worker skills, `available_slots`, `available_windows` (`[start, end)` contained in at least one window), per-worker `[min_tasks, max_tasks]`, at most 1 task per worker per slot, task demand (or penalty when `require_all_tasks=False`), `max_per_slot_skill`, and `time_slot_capacity` (or `max_tasks_per_skill`).
    - Computes globally minimum-cost feasible assignment via `min_cost_circulation`. Effective assignment cost for `(worker, task)` is `(worker.task_costs[task.task_id] if present else worker.cost_per_task) - task.priority_bonus`.
  - `validate_schedule(problem: ShiftScheduleProblem, result: ScheduleResult) -> tuple[bool, str]`
  - `IntervalJob(job_id: str, start: int, end: int, cost: int, machine_group: str = "default")`
  - `solve_machine_job_schedule(jobs: list[IntervalJob], num_machines: int) -> tuple[int, list[str]]`
    - Selects a maximum-value (minimum total cost) subset of jobs (may be empty/skip jobs with `cost >= 0`) such that at most `num_machines` jobs execute concurrently (no more than `num_machines` overlapping `[start, end)` intervals at any point in time). Raises `InvalidGraphError` if `num_machines < 0` or any job has `end <= start`. Must support negative `cost` (i.e. profitable jobs). Returns `(total_cost, sorted_job_ids)`.

## Smoke Test

Run:
```bash
pytest tests/test_smoke.py
```

Do not modify `tests/test_smoke.py`.
