"""Execution metrics and task state tracking."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
import time


class TaskState(str, Enum):
    """Lifecycle states of a DAG node."""

    PENDING = "pending"
    QUEUED = "queued"
    RUNNING = "running"
    RETRYING = "retrying"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    SKIPPED = "skipped"
    CANCELLED = "cancelled"


TERMINAL_STATES = frozenset(
    {TaskState.SUCCEEDED, TaskState.FAILED, TaskState.SKIPPED, TaskState.CANCELLED}
)


@dataclass
class TaskRecord:
    """Per-task execution record."""

    task_id: str
    state: TaskState = TaskState.PENDING
    attempts: int = 0
    priority: int = 0
    effective_priority: int = 0
    worker_id: int | None = None
    started_at: float | None = None
    finished_at: float | None = None
    error: BaseException | None = None
    deduplicated: bool = False


@dataclass
class ExecutionMetrics:
    """Aggregate execution telemetry for a scheduler run."""

    records: dict[str, TaskRecord] = field(default_factory=dict)
    peak_concurrency: int = 0
    current_concurrency: int = 0
    steals: int = 0
    total_executions: int = 0
    total_retries: int = 0

    def ensure_record(
        self, task_id: str, priority: int = 0, effective_priority: int = 0
    ) -> TaskRecord:
        rec = self.records.get(task_id)
        if rec is None:
            rec = TaskRecord(
                task_id=task_id,
                priority=priority,
                effective_priority=effective_priority,
            )
            self.records[task_id] = rec
        return rec

    def record_start(self, task_id: str, worker_id: int | None = None) -> None:
        rec = self.ensure_record(task_id)
        rec.state = TaskState.RUNNING
        rec.worker_id = worker_id
        rec.attempts += 1
        if rec.started_at is None:
            rec.started_at = time.monotonic()
        self.total_executions += 1
        if rec.attempts > 1:
            self.total_retries += 1
        self.current_concurrency += 1
        if self.current_concurrency > self.peak_concurrency:
            self.peak_concurrency = self.current_concurrency

    def record_finish(self, task_id: str, state: TaskState, error: BaseException | None = None) -> None:
        rec = self.ensure_record(task_id)
        rec.state = state
        rec.error = error
        rec.finished_at = time.monotonic()
        if self.current_concurrency > 0:
            self.current_concurrency -= 1

    def record_steal(self) -> None:
        self.steals += 1

    def snapshot(self) -> dict[str, object]:
        return {
            "peak_concurrency": self.peak_concurrency,
            "current_concurrency": self.current_concurrency,
            "steals": self.steals,
            "total_executions": self.total_executions,
            "total_retries": self.total_retries,
            "states": {tid: rec.state.value for tid, rec in self.records.items()},
        }
