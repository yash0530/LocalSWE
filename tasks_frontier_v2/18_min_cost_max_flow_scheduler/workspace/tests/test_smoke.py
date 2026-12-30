from mcmf.graph import FlowNetwork
from mcmf.scheduler import IntervalJob, ShiftScheduleProblem, ShiftTask, Worker, solve_machine_job_schedule, solve_shift_schedule
from mcmf.solver import min_cost_circulation, min_cost_max_flow


def test_tiny_mcmf_with_negative_cost_edge() -> None:
    net = FlowNetwork(4)
    net.add_edge(0, 1, 2, -3)
    net.add_edge(1, 3, 2, 1)
    net.add_edge(0, 2, 2, 2)
    net.add_edge(2, 3, 2, 1)
    res = min_cost_max_flow(net, 0, 3)
    assert res.max_flow == 4
    assert res.total_cost == 2 * (-2) + 2 * 3
    ok, msg = net.validate_flow(res.edge_flows, source=0, sink=3)
    assert ok, msg


def test_tiny_lower_bound_circulation() -> None:
    net = FlowNetwork(3)
    net.add_edge(0, 1, 5, 2, lower_bound=2)
    net.add_edge(1, 2, 5, 1, lower_bound=1)
    net.add_edge(2, 0, 5, 0, lower_bound=0)
    res = min_cost_circulation(net)
    assert res.feasible is True
    assert res.total_cost == 2 * 2 + 2 * 1
    ok, msg = net.validate_flow(res.edge_flows, require_demands=True)
    assert ok, msg


def test_tiny_shift_and_interval_schedule() -> None:
    workers = [
        Worker("alice", frozenset({"a", "b"}), min_tasks=0, max_tasks=2, cost_per_task=5),
        Worker("bob", frozenset({"a"}), min_tasks=0, max_tasks=1, cost_per_task=3),
    ]
    tasks = [
        ShiftTask("t1", slot=0, required_skill="a", demand=1),
        ShiftTask("t2", slot=1, required_skill="b", demand=1),
    ]
    res = solve_shift_schedule(ShiftScheduleProblem(workers=workers, tasks=tasks))
    assert res.feasible is True
    assert res.total_cost == 8

    cost, chosen = solve_machine_job_schedule(
        [
            IntervalJob("j1", 0, 4, -5),
            IntervalJob("j2", 2, 6, -4),
            IntervalJob("j3", 4, 8, -6),
        ],
        num_machines=1,
    )
    assert cost == -11
    assert chosen == ["j1", "j3"]
