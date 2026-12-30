from __future__ import annotations

import itertools
import random
import time
from collections import deque

import pytest

from mcmf.errors import InfeasibleScheduleError, InvalidGraphError, NegativeCycleError
from mcmf.graph import FlowNetwork
from mcmf.scheduler import (
    IntervalJob,
    ShiftScheduleProblem,
    ShiftTask,
    Worker,
    solve_machine_job_schedule,
    solve_shift_schedule,
    validate_schedule,
)
from mcmf.solver import (
    CirculationResult,
    FlowResult,
    find_negative_cycle,
    has_negative_cycle,
    min_cost_circulation,
    min_cost_max_flow,
)


# ---------------------------------------------------------------------------
# Independent LP Dual / Complementary Slackness / Reduced-Cost Checker
# ---------------------------------------------------------------------------


def _assert_dual_optimal(net: FlowNetwork, flows: list[int], pi: list[int], reported_cost: int) -> None:
    assert len(flows) == len(net.edges)
    assert len(pi) == net.num_nodes
    exact_cost = 0
    for e, f in zip(net.edges, flows):
        assert e.lower_bound <= f <= e.capacity, f"edge {e.edge_id}: {f} outside [{e.lower_bound}, {e.capacity}]"
        exact_cost += e.cost * f
        if f < e.capacity:
            rc_fwd = e.cost + pi[e.src] - pi[e.dst]
            assert rc_fwd >= 0, (
                f"forward residual edge {e.edge_id} ({e.src}->{e.dst}, c={e.cost}, f={f}/{e.capacity}) "
                f"violates reduced cost >= 0: {rc_fwd} (pi[u]={pi[e.src]}, pi[v]={pi[e.dst]})"
            )
        if f > e.lower_bound:
            rc_rev = -e.cost + pi[e.dst] - pi[e.src]
            assert rc_rev >= 0, (
                f"reverse residual edge {e.edge_id} ({e.dst}->{e.src}, -c={-e.cost}, f={f}>{e.lower_bound}) "
                f"violates reduced cost >= 0: {rc_rev} (pi[v]={pi[e.dst]}, pi[u]={pi[e.src]})"
            )
    assert reported_cost == exact_cost, f"reported cost {reported_cost} != exact cost {exact_cost}"


def _assert_no_augmenting_path(net: FlowNetwork, flows: list[int], source: int, sink: int) -> None:
    adj: list[list[int]] = [[] for _ in range(net.num_nodes)]
    for e, f in zip(net.edges, flows):
        if f < e.capacity:
            adj[e.src].append(e.dst)
        if f > e.lower_bound:
            adj[e.dst].append(e.src)
    seen = {source}
    q = deque([source])
    while q:
        u = q.popleft()
        if u == sink:
            raise AssertionError(f"residual augmenting path still exists from {source} to {sink}")
        for v in adj[u]:
            if v not in seen:
                seen.add(v)
                q.append(v)


def _check_mcmf(
    net: FlowNetwork,
    source: int,
    sink: int,
    res: FlowResult,
    *,
    max_flow_limit: int | None = None,
) -> None:
    assert res.feasible is True
    ok, msg = net.validate_flow(res.edge_flows, source=source, sink=sink)
    assert ok, msg
    _assert_dual_optimal(net, res.edge_flows, res.potentials, res.total_cost)
    if max_flow_limit is None:
        _assert_no_augmenting_path(net, res.edge_flows, source, sink)
    else:
        assert res.max_flow <= max_flow_limit
        if res.max_flow < max_flow_limit:
            _assert_no_augmenting_path(net, res.edge_flows, source, sink)
    out_src = sum(f for e, f in zip(net.edges, res.edge_flows) if e.src == source) - sum(
        f for e, f in zip(net.edges, res.edge_flows) if e.dst == source
    )
    assert res.max_flow == out_src


def _check_circulation(net: FlowNetwork, res: CirculationResult) -> None:
    assert res.feasible is True
    ok, msg = net.validate_flow(res.edge_flows, require_demands=True)
    assert ok, msg
    _assert_dual_optimal(net, res.edge_flows, res.potentials, res.total_cost)


# ---------------------------------------------------------------------------
# Basic & Tricky MCMF Instances
# ---------------------------------------------------------------------------


def test_negative_initial_edge_costs_chain_and_bypass() -> None:
    net = FlowNetwork(6)
    net.add_edge(0, 1, 3, -10)
    net.add_edge(1, 2, 3, -5)
    net.add_edge(2, 5, 2, 1)
    net.add_edge(1, 3, 2, 2)
    net.add_edge(3, 4, 2, -4)
    net.add_edge(4, 5, 2, 0)
    net.add_edge(0, 4, 4, 3)
    res = min_cost_max_flow(net, 0, 5)
    _check_mcmf(net, 0, 5, res)
    assert res.max_flow == 4


def test_negative_cost_edges_with_cancellation() -> None:
    # Classic SSP trap where greedy path forces later cancellation via reverse edge
    net = FlowNetwork(4)
    net.add_edge(0, 1, 2, -10)
    net.add_edge(1, 2, 2, -10)
    net.add_edge(2, 3, 2, 5)
    net.add_edge(0, 2, 2, -1)
    net.add_edge(1, 3, 2, 1)
    res = min_cost_max_flow(net, 0, 3)
    _check_mcmf(net, 0, 3, res)
    assert res.max_flow == 4
    assert res.total_cost == 2 * (-10 + 1) + 2 * (-1 + 5)


def test_disconnected_component_with_negative_edge_dual_check() -> None:
    net = FlowNetwork(6)
    net.add_edge(0, 1, 3, 2)
    net.add_edge(1, 2, 3, 3)
    # Disconnected negative DAG component (no cycle)
    net.add_edge(3, 4, 5, -7)
    net.add_edge(4, 5, 5, -4)
    res = min_cost_max_flow(net, 0, 2)
    _check_mcmf(net, 0, 2, res)
    assert res.max_flow == 3 and res.total_cost == 15


def test_parallel_edges_and_self_loops() -> None:
    net = FlowNetwork(3)
    net.add_edge(0, 1, 2, 10)
    net.add_edge(0, 1, 2, -2)
    net.add_edge(0, 1, 2, 3)
    net.add_edge(1, 1, 5, 7)  # positive self-loop
    net.add_edge(1, 2, 5, 1)
    res = min_cost_max_flow(net, 0, 2)
    _check_mcmf(net, 0, 2, res)
    assert res.max_flow == 5
    # 2@(-2) + 2@3 + 1@10 + 5@1 = 17
    assert res.total_cost == 17


def test_negative_self_loop_detected_or_saturated() -> None:
    net = FlowNetwork(2)
    net.add_edge(0, 1, 3, 2)
    net.add_edge(0, 0, 4, -5)
    assert has_negative_cycle(net) is True
    cyc = find_negative_cycle(net)
    assert cyc is not None and len(cyc) == 1 and net.edges[cyc[0]].cost < 0
    with pytest.raises(NegativeCycleError):
        min_cost_max_flow(net, 0, 1, detect_negative_cycles=True)
    res = min_cost_max_flow(net, 0, 1, detect_negative_cycles=False)
    _check_mcmf(net, 0, 1, res)
    assert res.total_cost == 3 * 2 + 4 * (-5)


def test_negative_cycle_detection_and_recovery() -> None:
    net = FlowNetwork(5)
    net.add_edge(0, 1, 5, 1)
    net.add_edge(1, 2, 3, -4)
    net.add_edge(2, 3, 3, 1)
    net.add_edge(3, 1, 3, 1)  # cycle 1->2->3->1 has cost -2
    net.add_edge(3, 4, 5, 2)
    assert has_negative_cycle(net) is True
    cyc = find_negative_cycle(net)
    assert cyc is not None and len(cyc) == 3
    cyc_cost = sum(net.edges[eid].cost for eid in cyc)
    assert cyc_cost < 0
    for i in range(len(cyc)):
        assert net.edges[cyc[i]].dst == net.edges[cyc[(i + 1) % len(cyc)]].src
        assert net.edges[cyc[i]].capacity > net.edges[cyc[i]].lower_bound

    with pytest.raises(NegativeCycleError):
        min_cost_max_flow(net, 0, 4, detect_negative_cycles=True)

    res = min_cost_max_flow(net, 0, 4, detect_negative_cycles=False)
    _check_mcmf(net, 0, 4, res)
    assert res.max_flow == 3


def test_disconnected_negative_cycle_detected() -> None:
    net = FlowNetwork(5)
    net.add_edge(0, 1, 2, 3)
    net.add_edge(2, 3, 1, -5)
    net.add_edge(3, 4, 1, 2)
    net.add_edge(4, 2, 1, 1)
    assert has_negative_cycle(net) is True
    with pytest.raises(NegativeCycleError):
        min_cost_max_flow(net, 0, 1, detect_negative_cycles=True)


def test_max_flow_limit_and_unreachable_sink() -> None:
    net = FlowNetwork(4)
    net.add_edge(0, 1, 5, 1)
    net.add_edge(1, 3, 5, 1)
    net.add_edge(0, 2, 5, 5)
    net.add_edge(2, 3, 5, 5)
    r0 = min_cost_max_flow(net, 0, 3, max_flow_limit=0)
    _check_mcmf(net, 0, 3, r0, max_flow_limit=0)
    assert r0.max_flow == 0 and r0.total_cost == 0

    r4 = min_cost_max_flow(net, 0, 3, max_flow_limit=4)
    _check_mcmf(net, 0, 3, r4, max_flow_limit=4)
    assert r4.max_flow == 4 and r4.total_cost == 8

    r7 = min_cost_max_flow(net, 0, 3, max_flow_limit=7)
    _check_mcmf(net, 0, 3, r7, max_flow_limit=7)
    assert r7.max_flow == 7 and r7.total_cost == 30

    net_disc = FlowNetwork(3)
    net_disc.add_edge(0, 1, 3, -5)
    rd = min_cost_max_flow(net_disc, 0, 2)
    _check_mcmf(net_disc, 0, 2, rd)
    assert rd.max_flow == 0 and rd.total_cost == 0


def test_huge_integer_costs_exact() -> None:
    big = 10**15
    net = FlowNetwork(4)
    net.add_edge(0, 1, 2, -big)
    net.add_edge(1, 3, 2, 3 * big)
    net.add_edge(0, 2, 2, big)
    net.add_edge(2, 3, 2, 5)
    res = min_cost_max_flow(net, 0, 3)
    _check_mcmf(net, 0, 3, res)
    assert res.total_cost == 2 * (2 * big) + 2 * (big + 5)


# ---------------------------------------------------------------------------
# Lower-Bound Circulation Feasibility & Negative-Cost Cycles
# ---------------------------------------------------------------------------


def test_circulation_feasible_with_lower_bounds_and_negative_costs() -> None:
    net = FlowNetwork(4)
    net.add_edge(0, 1, 6, -4, lower_bound=2)
    net.add_edge(1, 2, 6, 1, lower_bound=1)
    net.add_edge(2, 3, 5, -2, lower_bound=1)
    net.add_edge(3, 0, 5, 1, lower_bound=2)
    net.add_edge(1, 3, 4, 3, lower_bound=0)
    res = min_cost_circulation(net)
    _check_circulation(net, res)
    # Negative cycle 0->1->2->3->0 has cost -4 has cap 5 -> push 5 around cycle: cost = -20
    assert res.total_cost == -20


def test_circulation_with_explicit_demands() -> None:
    net = FlowNetwork(4)
    net.add_edge(0, 1, 5, 2, lower_bound=1)
    net.add_edge(0, 2, 5, -3, lower_bound=0)
    net.add_edge(1, 3, 5, 1, lower_bound=0)
    net.add_edge(2, 3, 3, 4, lower_bound=1)
    net.add_edge(2, 1, 4, 1, lower_bound=0)
    net.set_demand(0, -4)
    net.set_demand(3, 4)
    res = min_cost_circulation(net)
    _check_circulation(net, res)


def test_circulation_infeasible_cases() -> None:
    # sum(demands) != 0
    n1 = FlowNetwork(3)
    n1.add_edge(0, 1, 5, 0)
    n1.set_demand(0, -2)
    n1.set_demand(1, 1)
    assert min_cost_circulation(n1).feasible is False

    # Bottleneck cut cannot satisfy lower bound
    n2 = FlowNetwork(3)
    n2.add_edge(0, 1, 5, 1, lower_bound=4)
    n2.add_edge(1, 2, 2, 1, lower_bound=0)
    n2.add_edge(2, 0, 5, 1, lower_bound=0)
    assert min_cost_circulation(n2).feasible is False

    # Demand exceeds cut capacity
    n3 = FlowNetwork(4)
    n3.add_edge(0, 1, 2, 1)
    n3.add_edge(1, 3, 10, 1)
    n3.set_demand(0, -3)
    n3.set_demand(3, 3)
    assert min_cost_circulation(n3).feasible is False


def test_mcmf_with_lower_bounds_feasible_and_infeasible() -> None:
    net = FlowNetwork(4)
    net.add_edge(0, 1, 5, 2, lower_bound=2)
    net.add_edge(1, 3, 5, -1, lower_bound=1)
    net.add_edge(0, 2, 4, 3, lower_bound=1)
    net.add_edge(2, 3, 4, 1, lower_bound=1)
    net.add_edge(1, 2, 3, 0, lower_bound=0)
    res = min_cost_max_flow(net, 0, 3)
    _check_mcmf(net, 0, 3, res)
    assert res.max_flow == 9

    bad = FlowNetwork(3)
    bad.add_edge(0, 1, 5, 0, lower_bound=4)
    bad.add_edge(1, 2, 2, 0, lower_bound=0)
    assert min_cost_max_flow(bad, 0, 2).feasible is False


# ---------------------------------------------------------------------------
# Randomized Stress Tests with Independent LP Dual Optimality Verification
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("seed", list(range(10)))
def test_random_mcmf_dag_with_negative_costs(seed: int) -> None:
    rng = random.Random(1000 + seed)
    n = rng.randint(15, 35)
    net = FlowNetwork(n)
    for u in range(n - 1):
        # ensure path backbone + random forward edges (DAG => no negative cycles!)
        net.add_edge(u, u + 1, rng.randint(1, 10), rng.randint(-20, 20))
        for _ in range(rng.randint(2, 5)):
            v = rng.randint(u + 1, n - 1)
            net.add_edge(u, v, rng.randint(1, 12), rng.randint(-50, 50))
    res = min_cost_max_flow(net, 0, n - 1)
    _check_mcmf(net, 0, n - 1, res)


@pytest.mark.parametrize("seed", list(range(10)))
def test_random_bounded_circulation_with_negative_cycles(seed: int) -> None:
    rng = random.Random(2000 + seed)
    n = rng.randint(12, 25)
    net = FlowNetwork(n)
    # Construct a guaranteed-feasible random flow first to ensure feasibility
    true_flows: list[int] = []
    balance = [0] * n
    m = rng.randint(n * 3, n * 5)
    for _ in range(m):
        u = rng.randrange(n)
        v = rng.randrange(n)
        f = rng.randint(0, 8)
        lo = rng.randint(0, f)
        hi = rng.randint(f, f + 10)
        c = rng.randint(-40, 40)
        net.add_edge(u, v, hi, c, lower_bound=lo)
        true_flows.append(f)
        balance[u] -= f
        balance[v] += f
    for v in range(n):
        net.set_demand(v, balance[v])
    res = min_cost_circulation(net)
    _check_circulation(net, res)
    witness_cost = sum(e.cost * f for e, f in zip(net.edges, true_flows))
    assert res.total_cost <= witness_cost


# ---------------------------------------------------------------------------
# Large Sparse Graph Performance (Johnson Potentials + Dijkstra)
# ---------------------------------------------------------------------------


def test_large_sparse_mcmf_with_negative_initial_costs() -> None:
    rng = random.Random(42)
    layers = 40
    width = 30
    n = 2 + layers * width  # 1202 nodes
    src, snk = 0, n - 1
    net = FlowNetwork(n)

    def nid(l: int, w: int) -> int:
        return 1 + l * width + w

    for w in range(width):
        net.add_edge(src, nid(0, w), rng.randint(3, 8), rng.randint(-15, 15))
        net.add_edge(nid(layers - 1, w), snk, rng.randint(3, 8), rng.randint(-15, 15))
    for l in range(layers - 1):
        for w in range(width):
            u = nid(l, w)
            for _ in range(4):
                w2 = rng.randrange(width)
                net.add_edge(u, nid(l + 1, w2), rng.randint(1, 6), rng.randint(-25, 25))

    t0 = time.monotonic()
    res = min_cost_max_flow(net, src, snk)
    elapsed = time.monotonic() - t0
    _check_mcmf(net, src, snk, res)
    assert res.max_flow > 50
    assert elapsed < 5.0, f"large sparse MCMF too slow: {elapsed:.2f}s"


def test_large_sparse_circulation_with_bounds_and_neg_costs() -> None:
    rng = random.Random(99)
    n = 600
    net = FlowNetwork(n)
    balance = [0] * n
    for u in range(n):
        for step in (1, 2, 7, 31):
            v = (u + step) % n
            f = rng.randint(0, 5)
            lo = rng.randint(0, f)
            hi = f + rng.randint(1, 6)
            cost = rng.randint(-30, 30)
            net.add_edge(u, v, hi, cost, lower_bound=lo)
            balance[u] -= f
            balance[v] += f
    for v in range(n):
        net.set_demand(v, balance[v])

    t0 = time.monotonic()
    res = min_cost_circulation(net)
    elapsed = time.monotonic() - t0
    _check_circulation(net, res)
    assert elapsed < 5.0, f"large sparse circulation too slow: {elapsed:.2f}s"


# ---------------------------------------------------------------------------
# Shift & Interval Job-Shop Scheduling Reductions
# ---------------------------------------------------------------------------


def test_shift_schedule_skills_windows_caps_and_optimality() -> None:
    workers = [
        Worker("w1", frozenset({"a", "b"}), min_tasks=1, max_tasks=2, available_windows=[(0, 3)], cost_per_task=5),
        Worker("w2", frozenset({"a", "b"}), min_tasks=0, max_tasks=2, available_windows=[(0, 2)], cost_per_task=2, task_costs={"t1": 10}),
        Worker("w3", frozenset({"b"}), min_tasks=1, max_tasks=2, available_slots=frozenset({1, 2}), cost_per_task=4),
    ]
    tasks = [
        ShiftTask("t1", slot=0, required_skill="a", demand=1, start=0, end=1),
        ShiftTask("t2", slot=1, required_skill="b", demand=2, start=1, end=2, priority_bonus=3, predecessors=("t1",)),
        ShiftTask("t3", slot=2, required_skill="b", demand=1, start=2, end=3, predecessors=("t2",)),
    ]
    prob = ShiftScheduleProblem(
        workers=workers,
        tasks=tasks,
        max_per_slot_skill={(1, "b"): 2},
        time_slot_capacity={0: 1, 1: 2, 2: 1},
    )
    res = solve_shift_schedule(prob)
    assert res.feasible is True
    ok, msg = validate_schedule(prob, res)
    assert ok, msg
    # Brute-force check optimal cost
    # t1 (slot 0, skill a): w1 (5) vs w2 (12). w1 must take >= 1 task.
    # t2 (slot 1, skill b, demand 2): any 2 of {w1 (2), w2 (-1), w3 (1)}.
    # t3 (slot 2, skill b, demand 1): w1 (5) or w3 (4).
    # Best: t1<-w1(5), t2<-{w2(-1), w3(1)}, t3<-w3(4) => total 9
    assert res.total_cost == 9


def test_shift_schedule_prevents_double_booking_same_slot() -> None:
    workers = [
        Worker("solo", frozenset({"a"}), min_tasks=0, max_tasks=2, cost_per_task=1),
    ]
    tasks = [
        ShiftTask("t1", slot=0, required_skill="a", demand=1),
        ShiftTask("t2", slot=0, required_skill="a", demand=1),
    ]
    prob = ShiftScheduleProblem(workers=workers, tasks=tasks, require_all_tasks=True)
    res = solve_shift_schedule(prob)
    assert res.feasible is False


def test_shift_schedule_optional_tasks_with_penalty() -> None:
    workers = [
        Worker("cheap", frozenset({"a"}), min_tasks=0, max_tasks=1, cost_per_task=3),
        Worker("pricey", frozenset({"a"}), min_tasks=0, max_tasks=1, cost_per_task=20),
    ]
    tasks = [
        ShiftTask("t1", slot=0, required_skill="a", demand=2),
    ]
    prob = ShiftScheduleProblem(workers=workers, tasks=tasks, require_all_tasks=False, unassigned_penalty=10)
    res = solve_shift_schedule(prob)
    assert res.feasible is True
    ok, msg = validate_schedule(prob, res)
    assert ok, msg
    # Assign cheap (3) and leave 1 unassigned (10) => total 13 < 23
    assert res.total_cost == 13
    assert res.unassigned == {"t1": 1}


def test_shift_schedule_skill_cap_and_incompatible_caps() -> None:
    workers = [
        Worker("w1", frozenset({"a", "b"}), min_tasks=0, max_tasks=2, cost_per_task=1),
        Worker("w2", frozenset({"a", "b"}), min_tasks=0, max_tasks=2, cost_per_task=1),
    ]
    tasks = [
        ShiftTask("t1", slot=0, required_skill="a", demand=2),
        ShiftTask("t2", slot=1, required_skill="b", demand=1),
    ]
    p_ok = ShiftScheduleProblem(workers=workers, tasks=tasks, max_tasks_per_skill={"a": 1})
    assert solve_shift_schedule(p_ok).feasible is False

    p_bad = ShiftScheduleProblem(
        workers=workers,
        tasks=tasks,
        time_slot_capacity={0: 2},
        max_tasks_per_skill={"a": 2},
    )
    with pytest.raises(InvalidGraphError):
        solve_shift_schedule(p_bad)


def test_shift_schedule_precedence_dag_errors() -> None:
    w = [Worker("w1", frozenset({"a"}), min_tasks=0, max_tasks=3)]
    # Cycle
    cyc_tasks = [
        ShiftTask("a", slot=0, required_skill="a", start=0, end=1, predecessors=("b",)),
        ShiftTask("b", slot=1, required_skill="a", start=1, end=2, predecessors=("a",)),
    ]
    with pytest.raises(InfeasibleScheduleError):
        solve_shift_schedule(ShiftScheduleProblem(workers=w, tasks=cyc_tasks))
    # Temporal violation
    bad_time = [
        ShiftTask("a", slot=0, required_skill="a", start=0, end=3),
        ShiftTask("b", slot=1, required_skill="a", start=2, end=4, predecessors=("a",)),
    ]
    with pytest.raises(InfeasibleScheduleError):
        solve_shift_schedule(ShiftScheduleProblem(workers=w, tasks=bad_time))
    # Unknown predecessor
    bad_ref = [
        ShiftTask("a", slot=0, required_skill="a", predecessors=("missing",)),
    ]
    with pytest.raises(InfeasibleScheduleError):
        solve_shift_schedule(ShiftScheduleProblem(workers=w, tasks=bad_ref))


@pytest.mark.parametrize("seed", [0, 1, 2, 3, 4])
def test_machine_job_schedule_matches_brute_force(seed: int) -> None:
    rng = random.Random(3000 + seed)
    num_machines = rng.randint(1, 3)
    jobs: list[IntervalJob] = []
    for i in range(10):
        s = rng.randint(0, 10)
        e = s + rng.randint(1, 6)
        cost = rng.randint(-15, 5)
        jobs.append(IntervalJob(f"j{i}", s, e, cost))

    got_cost, got_ids = solve_machine_job_schedule(jobs, num_machines)
    job_map = {j.job_id: j for j in jobs}
    # Verify feasibility: max concurrency <= num_machines
    events: list[tuple[int, int]] = []
    for jid in got_ids:
        j = job_map[jid]
        events.append((j.start, 1))
        events.append((j.end, -1))
    # End (-1) before start (+1) at same timestamp for half-open [start, end)
    events.sort(key=lambda x: (x[0], x[1]))
    cur = 0
    for _, delta in events:
        cur += delta
        assert cur <= num_machines
    assert got_cost == sum(job_map[jid].cost for jid in got_ids)

    # Brute-force optimal cost across all 2^10 subsets
    best = 0
    for r in range(1, len(jobs) + 1):
        for comb in itertools.combinations(jobs, r):
            c = sum(j.cost for j in comb)
            if c >= best:
                continue
            evs = []
            for j in comb:
                evs.append((j.start, 1))
                evs.append((j.end, -1))
            evs.sort(key=lambda x: (x[0], x[1]))
            active = 0
            ok = True
            for _, d in evs:
                active += d
                if active > num_machines:
                    ok = False
                    break
            if ok:
                best = c
    assert got_cost == best


def test_invalid_inputs_raise() -> None:
    net = FlowNetwork(3)
    with pytest.raises(InvalidGraphError):
        net.add_edge(0, 1, 5, 0, lower_bound=6)
    with pytest.raises(InvalidGraphError):
        net.add_edge(0, 1, -1, 0)
    with pytest.raises(InvalidGraphError):
        net.add_edge(0, 5, 1, 0)
    with pytest.raises(InvalidGraphError):
        min_cost_max_flow(net, 0, 0)
    with pytest.raises(InvalidGraphError):
        solve_machine_job_schedule([], -1)
    with pytest.raises(InvalidGraphError):
        solve_machine_job_schedule([IntervalJob("bad", 5, 5, -1)], 1)
