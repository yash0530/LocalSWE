from __future__ import annotations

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


def solve_shift_schedule(problem: ShiftScheduleProblem) -> ScheduleResult:
    raise NotImplementedError("solve_shift_schedule not implemented")


def validate_schedule(problem: ShiftScheduleProblem, result: ScheduleResult) -> tuple[bool, str]:
    raise NotImplementedError("validate_schedule not implemented")


def solve_machine_job_schedule(jobs: list[IntervalJob], num_machines: int) -> tuple[int, list[str]]:
    if num_machines <= 0 or not jobs:
        return 0, []
    sorted_jobs = sorted(jobs, key=lambda j: (j.end, j.cost))
    chosen: list[str] = []
    last_end = -10**30
    total = 0
    for j in sorted_jobs:
        if j.cost < 0 and j.start >= last_end:
            chosen.append(j.job_id)
            total += j.cost
            last_end = j.end
    return total, sorted(chosen)
