"""Exception hierarchy for dagexec."""

from __future__ import annotations


class DAGError(Exception):
    """Base exception for all DAG executor errors."""


class CycleError(DAGError):
    """Raised when a DAG contains a dependency cycle."""


class DuplicateTaskError(DAGError):
    """Raised when two nodes share the same task_id."""


class MissingDependencyError(DAGError):
    """Raised when a node references an unknown dependency task_id."""


class SchedulerClosedError(DAGError):
    """Raised when submitting work to a closed pool or scheduler."""


class TaskCancelledError(DAGError):
    """Raised when a task is cancelled before or during execution."""


class PermanentTaskError(DAGError):
    """Helper exception signaling a non-retryable task failure."""


class RetryExhaustedError(DAGError):
    """Raised when a task exhausts all configured retry attempts."""

    def __init__(self, task_id: str, attempts: int, last_error: BaseException) -> None:
        self.task_id = task_id
        self.attempts = attempts
        self.last_error = last_error
        super().__init__(
            f"Task {task_id!r} failed after {attempts} attempt(s): {last_error}"
        )


class DownstreamCancelledError(DAGError):
    """Recorded/raised when a downstream task is skipped due to upstream failure."""

    def __init__(
        self,
        task_id: str,
        failed_upstream: str,
        cause: BaseException | None = None,
    ) -> None:
        self.task_id = task_id
        self.failed_upstream = failed_upstream
        self.cause = cause
        super().__init__(
            f"Task {task_id!r} skipped because upstream {failed_upstream!r} failed"
        )
