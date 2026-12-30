"""Idempotent producer with deterministic key partitioning and deduplication."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass

from .log import PartitionLog
from .records import Record, TopicPartition


@dataclass(frozen=True)
class ProduceAck:
    topic_partition: TopicPartition
    offset: int
    deduplicated: bool


def partition_for_key(key: bytes, num_partitions: int) -> int:
    if num_partitions <= 0:
        raise ValueError("num_partitions must be positive")
    digest = hashlib.blake2b(key, digest_size=8).digest()
    return int.from_bytes(digest, "big") % num_partitions


class IdempotentProducer:
    """Produces records to topic partitions with per-``(producer_id, seq)`` dedup."""

    def __init__(
        self,
        producer_id: int,
        logs: dict[TopicPartition, PartitionLog],
        topic_partitions: dict[str, int],
    ) -> None:
        self.producer_id = producer_id
        self._logs = logs
        self._topic_partitions = topic_partitions
        # (tp, producer_id, producer_seq) -> assigned offset
        self._seen_sequences: dict[tuple[TopicPartition, int, int], int] = {}
        self._next_seq: dict[TopicPartition, int] = {}

    def _allocate_seq(self, tp: TopicPartition) -> int:
        seq = self._next_seq.get(tp, 1)
        self._next_seq[tp] = seq + 1
        return seq

    def send(
        self,
        topic: str,
        key: bytes,
        value: bytes | None,
        *,
        timestamp_ms: int = 0,
        partition: int | None = None,
        sequence: int | None = None,
        headers: dict[str, bytes] | None = None,
    ) -> ProduceAck:
        num_parts = self._topic_partitions[topic]
        part = partition if partition is not None else partition_for_key(key, num_parts)
        tp = TopicPartition(topic, part)
        log = self._logs[tp]

        seq = sequence if sequence is not None else self._allocate_seq(tp)
        dedup_key = (tp, self.producer_id, seq)
        if dedup_key in self._seen_sequences:
            return ProduceAck(tp, self._seen_sequences[dedup_key], deduplicated=True)

        rec: Record = log.append(
            key=key,
            value=value,
            timestamp_ms=timestamp_ms,
            producer_id=self.producer_id,
            producer_seq=seq,
            headers=headers,
        )
        self._seen_sequences[dedup_key] = rec.offset
        return ProduceAck(tp, rec.offset, deduplicated=False)

    def send_batch(
        self,
        topic: str,
        items: list[tuple[bytes, bytes | None]],
        *,
        timestamp_ms: int = 0,
    ) -> list[ProduceAck]:
        return [self.send(topic, k, v, timestamp_ms=timestamp_ms) for k, v in items]
