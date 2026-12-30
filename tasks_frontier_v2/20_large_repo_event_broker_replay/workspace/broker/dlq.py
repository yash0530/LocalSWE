"""Dead-letter queue storage and controlled replay back into target topics."""

from __future__ import annotations

from dataclasses import dataclass

from .producer import IdempotentProducer


@dataclass(frozen=True)
class DeadLetterRecord:
    entry_id: str
    topic: str
    partition_key: bytes
    seq_num: int
    payload: bytes | None
    attempts: int
    error: str
    dead_lettered_at_ms: int


class DeadLetterQueue:
    """Stores terminally failed outbox/consumer messages for inspection and replay."""

    def __init__(self) -> None:
        self._records: list[DeadLetterRecord] = []
        self._by_id: dict[str, DeadLetterRecord] = {}

    def push(self, record: DeadLetterRecord) -> None:
        if record.entry_id in self._by_id:
            return
        self._records.append(record)
        self._by_id[record.entry_id] = record

    @property
    def records(self) -> tuple[DeadLetterRecord, ...]:
        return tuple(self._records)

    def get(self, entry_id: str) -> DeadLetterRecord | None:
        return self._by_id.get(entry_id)

    def replay_all(
        self,
        producer: IdempotentProducer,
        *,
        timestamp_ms: int = 0,
    ) -> list[str]:
        """Replay all DLQ entries in original ``seq_num`` order per key."""
        ordered = sorted(self._records, key=lambda r: (r.partition_key, r.seq_num, r.entry_id))
        replayed: list[str] = []
        for rec in ordered:
            producer.send(
                rec.topic,
                rec.partition_key,
                rec.payload,
                timestamp_ms=timestamp_ms,
                sequence=rec.seq_num,
                headers={"dlq_replay": b"1", "entry_id": rec.entry_id.encode("utf-8")},
            )
            replayed.append(rec.entry_id)
        self._records.clear()
        self._by_id.clear()
        return replayed

    def __len__(self) -> int:
        return len(self._records)
