#!/usr/bin/env bash
set -euo pipefail

cat > mcmf/solver.py <<'EOF'
from __future__ import annotations

import heapq
from collections import deque
from dataclasses import dataclass

from .errors import InvalidGraphError, NegativeCycleError
from .graph import FlowNetwork


@dataclass
class FlowResult:
    max_flow: int
    total_cost: int
    edge_flows: list[int]
    potentials: list[int]
    feasible: bool = True
    iterations: int = 0


@dataclass
class CirculationResult:
    feasible: bool
    total_cost: int
    edge_flows: list[int]
    potentials: list[int]


def _compute_inf(edges_costs: list[int], n: int) -> int:
    total = sum(abs(c) for c in edges_costs)
    return max(1 << 60, total * max(n, 2) * 4 + 10**9)


def find_negative_cycle(network: FlowNetwork) -> list[int] | None:
    """Find a directed negative-cost cycle among edges with positive slack (hi - lo > 0)."""
    n = network.num_nodes
    if n == 0:
        return None
    slack_edges = [e for e in network.edges if e.capacity > e.lower_bound]
    if not slack_edges or all(e.cost >= 0 for e in slack_edges):
        return None

    dist = [0] * n
    prev_v = [-1] * n
    prev_e = [-1] * n
    last_updated = -1
    for _ in range(n):
        last_updated = -1
        for e in slack_edges:
            nd = dist[e.src] + e.cost
            if nd < dist[e.dst]:
                dist[e.dst] = nd
                prev_v[e.dst] = e.src
                prev_e[e.dst] = e.edge_id
                last_updated = e.dst
        if last_updated == -1:
            return None

    x = last_updated
    for _ in range(n):
        x = prev_v[x]
    cycle: list[int] = []
    cur = x
    while True:
        eid = prev_e[cur]
        cycle.append(eid)
        cur = prev_v[cur]
        if cur == x:
            break
    cycle.reverse()
    return cycle


def has_negative_cycle(network: FlowNetwork) -> bool:
    return find_negative_cycle(network) is not None


def _spfa_potentials(
    n: int,
    adj: list[list[list[int]]],
    *,
    inf: int,
    start: int | None = None,
) -> list[int] | None:
    if start is None:
        dist = [0] * n
        q: deque[int] = deque(range(n))
        in_q = [True] * n
    else:
        dist = [inf] * n
        dist[start] = 0
        q = deque([start])
        in_q = [False] * n
        in_q[start] = True
    cnt = [0] * n
    while q:
        u = q.popleft()
        in_q[u] = False
        du = dist[u]
        for v, cap, cost, _ in adj[u]:
            if cap <= 0:
                continue
            nd = du + cost
            if nd < dist[v]:
                dist[v] = nd
                if not in_q[v]:
                    cnt[v] += 1
                    if cnt[v] >= n:
                        return None
                    q.append(v)
                    in_q[v] = True
    return dist


def _dinic_max_flow(network: FlowNetwork, source: int, sink: int, limit: int | None = None) -> int:
    n = network.num_nodes
    adj: list[list[list[int]]] = [[] for _ in range(n)]
    for e in network.edges:
        fwd_idx = len(adj[e.src])
        rev_idx = len(adj[e.dst])
        adj[e.src].append([e.dst, e.capacity, rev_idx])
        adj[e.dst].append([e.src, 0, fwd_idx])

    flow = 0
    big = sum(e.capacity for e in network.edges if e.src == source) + 1
    while limit is None or flow < limit:
        level = [-1] * n
        level[source] = 0
        q: deque[int] = deque([source])
        while q:
            u = q.popleft()
            for v, cap, _ in adj[u]:
                if cap > 0 and level[v] == -1:
                    level[v] = level[u] + 1
                    q.append(v)
        if level[sink] == -1:
            break
        it = [0] * n

        def dfs(u: int, pushed: int) -> int:
            if u == sink or pushed == 0:
                return pushed
            total = 0
            edges_u = adj[u]
            while it[u] < len(edges_u):
                idx = it[u]
                v, cap, rev = edges_u[idx]
                if cap > 0 and level[v] == level[u] + 1:
                    got = dfs(v, pushed if pushed < cap else cap)
                    if got > 0:
                        edges_u[idx][1] -= got
                        adj[v][rev][1] += got
                        pushed -= got
                        total += got
                        if pushed == 0:
                            return total
                it[u] += 1
            return total

        cap_push = big if limit is None else (limit - flow)
        while cap_push > 0:
            pushed = dfs(source, cap_push)
            if pushed == 0:
                break
            flow += pushed
            cap_push -= pushed
    return flow


def _ssp_dijkstra(
    n: int,
    adj: list[list[list[int]]],
    source: int,
    sink: int,
    pi: list[int],
    *,
    inf: int,
    max_flow_limit: int | None = None,
) -> tuple[int, int, int]:
    total_flow = 0
    total_cost = 0
    iters = 0
    heappush = heapq.heappush
    heappop = heapq.heappop

    while max_flow_limit is None or total_flow < max_flow_limit:
        dist = [inf] * n
        prev_v = [-1] * n
        prev_e = [-1] * n
        dist[source] = 0
        pq: list[tuple[int, int]] = [(0, source)]
        while pq:
            d, u = heappop(pq)
            if d != dist[u]:
                continue
            pi_u = pi[u]
            for ei, (v, cap, cost, _) in enumerate(adj[u]):
                if cap <= 0:
                    continue
                nd = d + cost + pi_u - pi[v]
                if nd < dist[v]:
                    dist[v] = nd
                    prev_v[v] = u
                    prev_e[v] = ei
                    heappush(pq, (nd, v))
        if dist[sink] == inf:
            break
        # Maintain global dual feasibility rc >= 0 on ALL residual edges, including unreachable nodes
        cap_dist = 0
        for d in dist:
            if d < inf and d > cap_dist:
                cap_dist = d
        for v in range(n):
            pi[v] += dist[v] if dist[v] < inf else cap_dist

        aug = inf if max_flow_limit is None else (max_flow_limit - total_flow)
        v = sink
        while v != source:
            u = prev_v[v]
            cap = adj[u][prev_e[v]][1]
            if cap < aug:
                aug = cap
            v = u
        v = sink
        while v != source:
            u = prev_v[v]
            e = adj[u][prev_e[v]]
            e[1] -= aug
            adj[v][e[3]][1] += aug
            v = u
        total_flow += aug
        total_cost += aug * (pi[sink] - pi[source])
        iters += 1
    return total_flow, total_cost, iters


def min_cost_circulation(network: FlowNetwork) -> CirculationResult:
    """Solve minimum-cost feasible circulation with [lo, hi] bounds and node demands.

    Uses negative-edge pre-saturation so all residual edges start non-negative and
    negative-cost cycles are solved to global optimality with pure Dijkstra SSP.
    """
    n = network.num_nodes
    if sum(network.demands) != 0:
        return CirculationResult(False, 0, [], [])
    if n == 0:
        return CirculationResult(True, 0, [], [])

    ss = n
    tt = n + 1
    total_n = n + 2
    adj: list[list[list[int]]] = [[] for _ in range(total_n)]
    demand = list(network.demands)
    base_cost = 0
    meta: list[tuple[bool, int, int, int, int]] = []

    for e in network.edges:
        lo = e.lower_bound
        hi = e.capacity
        slack = hi - lo
        if e.cost >= 0:
            if lo:
                demand[e.src] += lo
                demand[e.dst] -= lo
                base_cost += lo * e.cost
            fwd_idx = len(adj[e.src])
            rev_idx = len(adj[e.dst])
            adj[e.src].append([e.dst, slack, e.cost, rev_idx])
            adj[e.dst].append([e.src, 0, -e.cost, fwd_idx])
            meta.append((False, e.src, fwd_idx, lo, hi))
        else:
            # Pre-send hi along e; remaining variable is y = hi - x in [0, hi - lo] along dst -> src with cost -e.cost > 0
            if hi:
                demand[e.src] += hi
                demand[e.dst] -= hi
                base_cost += hi * e.cost
            fwd_idx = len(adj[e.dst])
            rev_idx = len(adj[e.src])
            adj[e.dst].append([e.src, slack, -e.cost, rev_idx])
            adj[e.src].append([e.dst, 0, e.cost, fwd_idx])
            meta.append((True, e.dst, fwd_idx, lo, hi))

    need = 0
    for v in range(n):
        dv = demand[v]
        if dv < 0:
            cap = -dv
            need += cap
            fwd_idx = len(adj[ss])
            rev_idx = len(adj[v])
            adj[ss].append([v, cap, 0, rev_idx])
            adj[v].append([ss, 0, 0, fwd_idx])
        elif dv > 0:
            fwd_idx = len(adj[v])
            rev_idx = len(adj[tt])
            adj[v].append([tt, dv, 0, rev_idx])
            adj[tt].append([v, 0, 0, fwd_idx])

    inf = _compute_inf([e.cost for e in network.edges], total_n)
    pi = [0] * total_n
    pushed, add_cost, _ = _ssp_dijkstra(total_n, adj, ss, tt, pi, inf=inf)
    if pushed != need:
        return CirculationResult(False, 0, [], [])

    flows: list[int] = []
    for is_neg, node, ei, lo, hi in meta:
        rem = adj[node][ei][1]
        y = (hi - lo) - rem
        flows.append((hi - y) if is_neg else (lo + y))
    total_cost = sum(e.cost * f for e, f in zip(network.edges, flows))
    # Shift potentials so pi[0] == 0 (purely cosmetic, preserves all differences)
    shift = pi[0]
    norm_pi = [pi[v] - shift for v in range(n)]
    return CirculationResult(True, total_cost, flows, norm_pi)


def min_cost_max_flow(
    network: FlowNetwork,
    source: int,
    sink: int,
    *,
    max_flow_limit: int | None = None,
    detect_negative_cycles: bool = True,
) -> FlowResult:
    n = network.num_nodes
    if not (0 <= source < n and 0 <= sink < n):
        raise InvalidGraphError("source or sink out of range")
    if source == sink:
        raise InvalidGraphError("source and sink must differ")
    if max_flow_limit is not None and (not isinstance(max_flow_limit, int) or max_flow_limit < 0):
        raise InvalidGraphError("max_flow_limit must be a non-negative integer or None")

    has_lb = any(e.lower_bound > 0 for e in network.edges)
    if has_lb:
        # Compute maximum feasible s -> t flow respecting [lo, hi] bounds via return edge
        net_max = network.clone()
        net_max.demands = [0] * n
        upper_cap = sum(e.capacity for e in network.edges if e.src == source)
        if max_flow_limit is not None:
            upper_cap = min(upper_cap, max_flow_limit)
        big = sum(abs(e.cost) for e in network.edges) + 1
        ret_id = net_max.add_edge(sink, source, upper_cap, cost=-big, lower_bound=0)
        res_max = min_cost_circulation(net_max)
        if not res_max.feasible:
            return FlowResult(0, 0, [], [], feasible=False, iterations=0)
        f_val = res_max.edge_flows[ret_id]
        # Re-solve without the artificial return edge so returned potentials are dual-feasible for the original graph
        net_opt = network.clone()
        net_opt.demands = [0] * n
        net_opt.set_demand(source, -f_val)
        net_opt.set_demand(sink, f_val)
        res_opt = min_cost_circulation(net_opt)
        if not res_opt.feasible:
            return FlowResult(0, 0, [], [], feasible=False, iterations=0)
        return FlowResult(f_val, res_opt.total_cost, res_opt.edge_flows, res_opt.potentials, True, 0)

    # Standard lower_bound == 0 case
    adj: list[list[list[int]]] = [[] for _ in range(n)]
    refs: list[tuple[int, int]] = []
    has_neg = False
    for e in network.edges:
        if e.capacity > 0 and e.cost < 0:
            has_neg = True
        fwd_idx = len(adj[e.src])
        rev_idx = len(adj[e.dst])
        adj[e.src].append([e.dst, e.capacity, e.cost, rev_idx])
        adj[e.dst].append([e.src, 0, -e.cost, fwd_idx])
        refs.append((e.src, fwd_idx))

    inf = _compute_inf([e.cost for e in network.edges], n)
    if has_neg:
        init_pi = _spfa_potentials(n, adj, inf=inf, start=None)
        if init_pi is None:
            if detect_negative_cycles:
                raise NegativeCycleError("negative-cost cycle detected in residual graph")
            f_val = _dinic_max_flow(network, source, sink, limit=max_flow_limit)
            net_opt = network.clone()
            net_opt.demands = [0] * n
            net_opt.set_demand(source, -f_val)
            net_opt.set_demand(sink, f_val)
            res_opt = min_cost_circulation(net_opt)
            return FlowResult(f_val, res_opt.total_cost, res_opt.edge_flows, res_opt.potentials, res_opt.feasible, 0)
        pi = init_pi
    else:
        pi = [0] * n

    total_flow, total_cost, iters = _ssp_dijkstra(
        n, adj, source, sink, pi, inf=inf, max_flow_limit=max_flow_limit
    )
    flows = [network.edges[i].capacity - adj[u][ei][1] for i, (u, ei) in enumerate(refs)]
    exact_cost = sum(e.cost * f for e, f in zip(network.edges, flows))
    shift = pi[source]
    norm_pi = [p - shift for p in pi]
    return FlowResult(total_flow, exact_cost, flows, norm_pi, True, iters)
EOF

cat > mcmf/scheduler.py <<'EOF'
from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field

from .errors import InfeasibleScheduleError, InvalidGraphError
from .graph import FlowNetwork
from .solver import min_cost_circulation


@dataclass(frozen=True)
class Worker:
    worker_id: str
    skills: frozenset[str]
    min_tasks: int = 0
    max_tasks: int = 1
    available_slots: frozenset[int] | None = None
    available_windows: list[tuple[int, int]] | None = None
    cost_per_task: int = 0
    task_costs: dict[str, int] | None = None


@dataclass(frozen=True)
class ShiftTask:
    task_id: str
    slot: int
    required_skill: str
    demand: int = 1
    start: int | None = None
    end: int | None = None
    priority_bonus: int = 0
    predecessors: tuple[str, ...] = ()

    @property
    def eff_start(self) -> int:
        return self.slot if self.start is None else self.start

    @property
    def eff_end(self) -> int:
        return (self.slot + 1) if self.end is None else self.end


@dataclass
class ShiftScheduleProblem:
    workers: list[Worker]
    tasks: list[ShiftTask]
    max_per_slot_skill: dict[tuple[int, str], int] | None = None
    time_slot_capacity: dict[int, int] | None = None
    max_tasks_per_skill: dict[str, int] | None = None
    require_all_tasks: bool = True
    unassigned_penalty: int = 0


@dataclass(frozen=True)
class Assignment:
    worker_id: str
    task_id: str
    cost: int


@dataclass
class ScheduleResult:
    feasible: bool
    total_cost: int
    assignments: list[Assignment] = field(default_factory=list)
    unassigned: dict[str, int] = field(default_factory=dict)
    worker_load: dict[str, int] = field(default_factory=dict)


@dataclass(frozen=True)
class IntervalJob:
    job_id: str
    start: int
    end: int
    cost: int
    machine_group: str = "default"


def _worker_eligible(worker: Worker, task: ShiftTask) -> bool:
    if task.required_skill not in worker.skills:
        return False
    if worker.available_slots is not None and task.slot not in worker.available_slots:
        return False
    if worker.available_windows is not None:
        s, e = task.eff_start, task.eff_end
        if not any(ws <= s and e <= we for ws, we in worker.available_windows):
            return False
    return True


def _assignment_cost(worker: Worker, task: ShiftTask) -> int:
    extra = worker.task_costs.get(task.task_id, 0) if worker.task_costs else 0
    return worker.cost_per_task + extra - task.priority_bonus


def _validate_precedence(tasks: list[ShiftTask]) -> None:
    by_id: dict[str, ShiftTask] = {}
    for t in tasks:
        if t.task_id in by_id:
            raise InvalidGraphError(f"duplicate task_id: {t.task_id!r}")
        if t.demand < 0:
            raise InvalidGraphError(f"negative demand on task {t.task_id!r}")
        if t.eff_start >= t.eff_end:
            raise InvalidGraphError(f"invalid interval [{t.eff_start}, {t.eff_end}) on task {t.task_id!r}")
        by_id[t.task_id] = t

    indeg = {t.task_id: 0 for t in tasks}
    children: dict[str, list[str]] = {t.task_id: [] for t in tasks}
    for t in tasks:
        for pid in t.predecessors:
            if pid not in by_id:
                raise InfeasibleScheduleError(f"unknown predecessor {pid!r} for task {t.task_id!r}")
            pred = by_id[pid]
            if pred.eff_end > t.eff_start:
                raise InfeasibleScheduleError(
                    f"precedence violation: {pid!r} ends at {pred.eff_end} > {t.task_id!r} start {t.eff_start}"
                )
            children[pid].append(t.task_id)
            indeg[t.task_id] += 1

    q = deque(tid for tid, d in indeg.items() if d == 0)
    visited = 0
    while q:
        u = q.popleft()
        visited += 1
        for v in children[u]:
            indeg[v] -= 1
            if indeg[v] == 0:
                q.append(v)
    if visited != len(tasks):
        raise InfeasibleScheduleError("precedence graph contains a cycle")


def solve_shift_schedule(problem: ShiftScheduleProblem) -> ScheduleResult:
    if problem.time_slot_capacity is not None and problem.max_tasks_per_skill is not None:
        raise InvalidGraphError(
            "cannot specify both time_slot_capacity and max_tasks_per_skill simultaneously"
        )
    worker_ids: set[str] = set()
    for w in problem.workers:
        if w.worker_id in worker_ids:
            raise InvalidGraphError(f"duplicate worker_id: {w.worker_id!r}")
        worker_ids.add(w.worker_id)
        if w.min_tasks < 0 or w.max_tasks < w.min_tasks:
            raise InvalidGraphError(f"invalid task bounds [{w.min_tasks}, {w.max_tasks}] for {w.worker_id!r}")
    _validate_precedence(problem.tasks)

    net = FlowNetwork()
    src = net.add_node()
    snk = net.add_node()

    total_demand = sum(t.demand for t in problem.tasks)
    total_worker_cap = sum(w.max_tasks for w in problem.workers)
    if problem.require_all_tasks and total_worker_cap < total_demand:
        return ScheduleResult(False, 0)
    if sum(w.min_tasks for w in problem.workers) > total_demand:
        return ScheduleResult(False, 0)

    # Return edge closes the s -> t flow into a circulation
    net.add_edge(snk, src, max(total_demand, total_worker_cap), cost=0, lower_bound=0)

    task_in_nodes = [net.add_node() for _ in problem.tasks]
    task_out_nodes = [net.add_node() for _ in problem.tasks]
    task_edge_ids: list[int] = []
    penalty = 0 if problem.require_all_tasks else problem.unassigned_penalty
    base_unassigned_cost = 0

    for ti, t in enumerate(problem.tasks):
        lo = t.demand if problem.require_all_tasks else 0
        c = 0 if problem.require_all_tasks else -penalty
        if not problem.require_all_tasks:
            base_unassigned_cost += penalty * t.demand
        eid = net.add_edge(task_in_nodes[ti], task_out_nodes[ti], t.demand, cost=c, lower_bound=lo)
        task_edge_ids.append(eid)

    assign_edges: list[tuple[int, int, int, int]] = []  # (edge_id, w_idx, t_idx, cost)
    for wi, w in enumerate(problem.workers):
        wn = net.add_node()
        net.add_edge(src, wn, w.max_tasks, cost=0, lower_bound=w.min_tasks)
        slot_nodes: dict[int, int] = {}
        for ti, t in enumerate(problem.tasks):
            if not _worker_eligible(w, t):
                continue
            sn = slot_nodes.get(t.slot)
            if sn is None:
                sn = net.add_node()
                slot_nodes[t.slot] = sn
                # Enforce at most one task per worker per discrete slot
                net.add_edge(wn, sn, 1, cost=0, lower_bound=0)
            c = _assignment_cost(w, t)
            eid = net.add_edge(sn, task_in_nodes[ti], 1, cost=c, lower_bound=0)
            assign_edges.append((eid, wi, ti, c))

    slot_skill_nodes: dict[tuple[int, str], int] = {}
    slot_skill_demand: dict[tuple[int, str], int] = {}
    for ti, t in enumerate(problem.tasks):
        key = (t.slot, t.required_skill)
        ssn = slot_skill_nodes.get(key)
        if ssn is None:
            ssn = net.add_node()
            slot_skill_nodes[key] = ssn
            slot_skill_demand[key] = 0
        slot_skill_demand[key] += t.demand
        net.add_edge(task_out_nodes[ti], ssn, t.demand, cost=0, lower_bound=0)

    if problem.max_tasks_per_skill is not None:
        skill_nodes: dict[str, int] = {}
        for (slot, skill), ssn in slot_skill_nodes.items():
            cap = slot_skill_demand[(slot, skill)]
            if problem.max_per_slot_skill is not None and (slot, skill) in problem.max_per_slot_skill:
                cap = min(cap, problem.max_per_slot_skill[(slot, skill)])
            skn = skill_nodes.get(skill)
            if skn is None:
                skn = net.add_node()
                skill_nodes[skill] = skn
                sk_cap = problem.max_tasks_per_skill.get(skill, total_demand)
                if sk_cap < 0:
                    raise InvalidGraphError(f"negative skill capacity for {skill!r}")
                net.add_edge(skn, snk, sk_cap, cost=0, lower_bound=0)
            if cap < 0:
                raise InvalidGraphError(f"negative (slot, skill) capacity for {(slot, skill)!r}")
            net.add_edge(ssn, skn, cap, cost=0, lower_bound=0)
    else:
        slot_cap_nodes: dict[int, int] = {}
        for (slot, skill), ssn in slot_skill_nodes.items():
            cap = slot_skill_demand[(slot, skill)]
            if problem.max_per_slot_skill is not None and (slot, skill) in problem.max_per_slot_skill:
                cap = min(cap, problem.max_per_slot_skill[(slot, skill)])
            scn = slot_cap_nodes.get(slot)
            if scn is None:
                scn = net.add_node()
                slot_cap_nodes[slot] = scn
                sl_cap = (
                    problem.time_slot_capacity.get(slot, total_demand)
                    if problem.time_slot_capacity is not None
                    else total_demand
                )
                if sl_cap < 0:
                    raise InvalidGraphError(f"negative slot capacity for slot {slot}")
                net.add_edge(scn, snk, sl_cap, cost=0, lower_bound=0)
            if cap < 0:
                raise InvalidGraphError(f"negative (slot, skill) capacity for {(slot, skill)!r}")
            net.add_edge(ssn, scn, cap, cost=0, lower_bound=0)

    res = min_cost_circulation(net)
    if not res.feasible:
        return ScheduleResult(False, 0)

    assignments: list[Assignment] = []
    worker_load = {w.worker_id: 0 for w in problem.workers}
    for eid, wi, ti, c in assign_edges:
        if res.edge_flows[eid] == 1:
            wid = problem.workers[wi].worker_id
            tid = problem.tasks[ti].task_id
            assignments.append(Assignment(wid, tid, c))
            worker_load[wid] += 1
    assignments.sort(key=lambda a: (a.task_id, a.worker_id))

    unassigned: dict[str, int] = {}
    for ti, t in enumerate(problem.tasks):
        rem = t.demand - res.edge_flows[task_edge_ids[ti]]
        if rem > 0:
            unassigned[t.task_id] = rem

    total_cost = res.total_cost + base_unassigned_cost
    return ScheduleResult(True, total_cost, assignments, unassigned, worker_load)


def validate_schedule(problem: ShiftScheduleProblem, result: ScheduleResult) -> tuple[bool, str]:
    if not result.feasible:
        return False, "result marked infeasible"
    try:
        _validate_precedence(problem.tasks)
    except Exception as exc:
        return False, str(exc)

    w_map = {w.worker_id: w for w in problem.workers}
    t_map = {t.task_id: t for t in problem.tasks}
    seen_pairs: set[tuple[str, str]] = set()
    w_slots: dict[tuple[str, int], int] = {}
    w_load: dict[str, int] = {w.worker_id: 0 for w in problem.workers}
    t_filled: dict[str, int] = {t.task_id: 0 for t in problem.tasks}
    slot_skill_cnt: dict[tuple[int, str], int] = {}
    slot_cnt: dict[int, int] = {}
    skill_cnt: dict[str, int] = {}
    cost = 0

    for a in result.assignments:
        if a.worker_id not in w_map:
            return False, f"unknown worker {a.worker_id!r}"
        if a.task_id not in t_map:
            return False, f"unknown task {a.task_id!r}"
        pair = (a.worker_id, a.task_id)
        if pair in seen_pairs:
            return False, f"duplicate assignment {pair!r}"
        seen_pairs.add(pair)
        w = w_map[a.worker_id]
        t = t_map[a.task_id]
        if not _worker_eligible(w, t):
            return False, f"worker {w.worker_id!r} ineligible for task {t.task_id!r}"
        expected_c = _assignment_cost(w, t)
        if a.cost != expected_c:
            return False, f"assignment cost mismatch for {pair!r}: {a.cost} != {expected_c}"
        cost += expected_c
        ws_key = (w.worker_id, t.slot)
        w_slots[ws_key] = w_slots.get(ws_key, 0) + 1
        if w_slots[ws_key] > 1:
            return False, f"worker {w.worker_id!r} double-booked in slot {t.slot}"
        w_load[w.worker_id] += 1
        t_filled[t.task_id] += 1
        sk_key = (t.slot, t.required_skill)
        slot_skill_cnt[sk_key] = slot_skill_cnt.get(sk_key, 0) + 1
        slot_cnt[t.slot] = slot_cnt.get(t.slot, 0) + 1
        skill_cnt[t.required_skill] = skill_cnt.get(t.required_skill, 0) + 1

    for w in problem.workers:
        if not (w.min_tasks <= w_load[w.worker_id] <= w.max_tasks):
            return False, f"worker {w.worker_id!r} load {w_load[w.worker_id]} outside [{w.min_tasks}, {w.max_tasks}]"

    for t in problem.tasks:
        rem = t.demand - t_filled[t.task_id]
        if rem < 0:
            return False, f"task {t.task_id!r} over-assigned"
        if problem.require_all_tasks and rem > 0:
            return False, f"task {t.task_id!r} under-assigned by {rem}"
        if not problem.require_all_tasks:
            cost += rem * problem.unassigned_penalty

    if problem.max_per_slot_skill:
        for key, cap in problem.max_per_slot_skill.items():
            if slot_skill_cnt.get(key, 0) > cap:
                return False, f"(slot, skill) cap exceeded at {key!r}"
    if problem.time_slot_capacity:
        for slot, cap in problem.time_slot_capacity.items():
            if slot_cnt.get(slot, 0) > cap:
                return False, f"time slot cap exceeded at slot {slot}"
    if problem.max_tasks_per_skill:
        for skill, cap in problem.max_tasks_per_skill.items():
            if skill_cnt.get(skill, 0) > cap:
                return False, f"skill cap exceeded for {skill!r}"
    if cost != result.total_cost:
        return False, f"total_cost mismatch: {result.total_cost} != {cost}"
    return True, "ok"


def solve_machine_job_schedule(jobs: list[IntervalJob], num_machines: int) -> tuple[int, list[str]]:
    """Exact minimum-cost (maximum-value) k-machine interval job scheduling via circulation."""
    if num_machines < 0:
        raise InvalidGraphError("num_machines must be non-negative")
    if num_machines == 0 or not jobs:
        return 0, []
    coords_set: set[int] = set()
    seen_ids: set[str] = set()
    for j in jobs:
        if j.job_id in seen_ids:
            raise InvalidGraphError(f"duplicate job_id: {j.job_id!r}")
        seen_ids.add(j.job_id)
        if j.start >= j.end:
            raise InvalidGraphError(f"invalid job interval [{j.start}, {j.end}) on {j.job_id!r}")
        coords_set.add(j.start)
        coords_set.add(j.end)

    coords = sorted(coords_set)
    idx = {t: i for i, t in enumerate(coords)}
    net = FlowNetwork(len(coords))
    for i in range(len(coords) - 1):
        net.add_edge(i, i + 1, num_machines, cost=0)
    job_edges: list[tuple[int, str]] = []
    for j in jobs:
        eid = net.add_edge(idx[j.start], idx[j.end], 1, cost=j.cost)
        job_edges.append((eid, j.job_id))
    net.set_demand(0, -num_machines)
    net.set_demand(len(coords) - 1, num_machines)

    res = min_cost_circulation(net)
    if not res.feasible:
        raise InfeasibleScheduleError("interval circulation unexpectedly infeasible")
    chosen = sorted(jid for eid, jid in job_edges if res.edge_flows[eid] == 1)
    return res.total_cost, chosen
EOF
