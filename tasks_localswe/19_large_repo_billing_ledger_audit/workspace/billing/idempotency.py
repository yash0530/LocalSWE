"""Idempotency store supporting event-level and step-level checkpoints."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from typing import Any

from .models import IdempotencyConflictError


def compute_payload_fingerprint(payload: Any) -> str:
    """Compute a stable SHA-256 hex fingerprint for a JSON-serializable payload."""
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


@dataclass
class IdempotencyRecord:
    key: str
    fingerprint: str
    status: str = "in_progress"  # in_progress | completed | failed
    result: Any = None
    completed_steps: dict[str, Any] = field(default_factory=dict)


class IdempotencyStore:
    """In-memory idempotency ledger with per-step durable checkpoints."""

    def __init__(self) -> None:
        self._records: dict[str, IdempotencyRecord] = {}

    def begin(self, key: str, fingerprint: str) -> IdempotencyRecord:
        rec = self._records.get(key)
        if rec is None:
            rec = IdempotencyRecord(key=key, fingerprint=fingerprint, status="in_progress")
            self._records[key] = rec
            return rec
        if rec.fingerprint != fingerprint:
            raise IdempotencyConflictError(
                f"idempotency key {key!r} reused with conflicting payload fingerprint"
            )
        return rec

    def get(self, key: str) -> IdempotencyRecord | None:
        return self._records.get(key)

    def mark_step_completed(self, key: str, step_id: str, step_result: Any = None) -> None:
        rec = self._records[key]
        rec.completed_steps[step_id] = step_result

    def is_step_completed(self, key: str, step_id: str) -> bool:
        rec = self._records.get(key)
        return rec is not None and step_id in rec.completed_steps

    def get_step_result(self, key: str, step_id: str) -> Any:
        return self._records[key].completed_steps[step_id]

    def mark_completed(self, key: str, result: Any) -> None:
        rec = self._records[key]
        rec.status = "completed"
        rec.result = result

    def mark_failed(self, key: str) -> None:
        rec = self._records.get(key)
        if rec is not None and rec.status != "completed":
            rec.status = "failed"
