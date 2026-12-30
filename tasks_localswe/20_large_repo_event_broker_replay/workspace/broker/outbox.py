"""Transactional outbox table with ordered drain, retry backoff, and DLQ routing."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from .dlq import DeadLetterQueue, DeadLetterRecord
from .producer import IdempotentProducer


@dataclass
class OutboxEntry:
    entry_id: str
    topic: str
    partition_key: bytes
    payload: bytes | None
    seq_num: int
    status: str = "pending"  # pending | retry_wait | published | dead_letter
    attempts: int = 0
    next_retry_ms: int = 0
    last_error: str = ""


class OutboxProcessor:
    """Reliably publishes outbox entries via an ``IdempotentProducer``."""

    def __init__(
        self,
        producer: IdempotentProducer,
        dlq: DeadLetterQueue,
        *,
        max_retries: int = 3,
        retry_backoff_ms: int = 1_000,
    ) -> None:
        self._producer = producer
        self._dlq = dlq
        self.max_retries = max_retries
        self.retry_backoff_ms = retry_backoff_ms
        self._entries: dict[str, OutboxEntry] = {}
        self._attempt_seq_counter = 100_000

    def enqueue(
        self,
        *,
        entry_id: str,
        topic: str,
        partition_key: bytes,
        payload: bytes | None,
        seq_num: int,
        ready_at_ms: int = 0,
    ) -> OutboxEntry:
        if entry_id in self._entries:
            return self._entries[entry_id]
        entry = OutboxEntry(
            entry_id=entry_id,
            topic=topic,
            partition_key=partition_key,
            payload=payload,
            seq_num=seq_num,
            status="pending",
            next_retry_ms=ready_at_ms,
        )
        self._entries[entry_id] = entry
        return entry

    def get(self, entry_id: str) -> OutboxEntry:
        return self._entries[entry_id]

    def drain_due(
        self,
        now_ms: int,
        *,
        before_publish_hook: Callable[[OutboxEntry], None] | None = None,
        after_publish_hook: Callable[[OutboxEntry], None] | None = None,
    ) -> dict[str, list[str]]:
        """Attempt to publish all due outbox entries at ``now_ms``.

        Optional hooks simulate transient failures either before broker publish
        or after broker publish (before local outbox state is marked published).
        """
        due = [
            e
            for e in self._entries.values()
            if e.status in ("pending", "retry_wait") and e.next_retry_ms <= now_ms
        ]
        due.sort(key=lambda e: (e.next_retry_ms, e.entry_id))

        published: list[str] = []
        retried: list[str] = []
        dead_lettered: list[str] = []

        for entry in due:
            entry.attempts += 1
            self._attempt_seq_counter += 1
            try:
                if before_publish_hook is not None:
                    before_publish_hook(entry)
                self._producer.send(
                    entry.topic,
                    entry.partition_key,
                    entry.payload,
                    timestamp_ms=now_ms,
                    sequence=self._attempt_seq_counter,
                    headers={"outbox_entry_id": entry.entry_id.encode("utf-8")},
                )
                if after_publish_hook is not None:
                    after_publish_hook(entry)
                entry.status = "published"
                entry.last_error = ""
                published.append(entry.entry_id)
            except Exception as exc:
                entry.last_error = str(exc)
                if entry.attempts >= self.max_retries:
                    entry.status = "dead_letter"
                    self._dlq.push(
                        DeadLetterRecord(
                            entry_id=entry.entry_id,
                            topic=entry.topic,
                            partition_key=entry.partition_key,
                            seq_num=entry.seq_num,
                            payload=entry.payload,
                            attempts=entry.attempts,
                            error=str(exc),
                            dead_lettered_at_ms=now_ms,
                        )
                    )
                    dead_lettered.append(entry.entry_id)
                else:
                    entry.status = "retry_wait"
                    entry.next_retry_ms = now_ms + self.retry_backoff_ms
                    retried.append(entry.entry_id)

        return {
            "published": published,
            "retried": retried,
            "dead_lettered": dead_lettered,
        }
