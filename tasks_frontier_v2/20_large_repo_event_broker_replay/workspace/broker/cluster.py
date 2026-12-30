"""High-level partitioned broker cluster facade."""

from __future__ import annotations

from pathlib import Path

from .backpressure import BackpressureController
from .compaction import CompactionStats, LogCompactor
from .consumer_group import ConsumerGroup
from .dlq import DeadLetterQueue
from .log import PartitionLog
from .offsets import OffsetStore
from .outbox import OutboxProcessor
from .producer import IdempotentProducer
from .rebalance import CooperativeRebalancer
from .records import TopicPartition
from .recovery import RecoveryReport, recover_partition_log


class BrokerCluster:
    """Self-contained disk-backed event broker supporting compaction and replay."""

    def __init__(
        self,
        data_dir: Path,
        *,
        max_segment_bytes: int = 1024,
        index_interval_bytes: int = 128,
        delete_retention_ms: int = 86_400_000,
    ) -> None:
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.max_segment_bytes = max_segment_bytes
        self.index_interval_bytes = index_interval_bytes
        self.logs: dict[TopicPartition, PartitionLog] = {}
        self.topic_partitions: dict[str, int] = {}
        self.offsets = OffsetStore()
        self.rebalancer = CooperativeRebalancer()
        self.compactor = LogCompactor(delete_retention_ms=delete_retention_ms)
        self.dlq = DeadLetterQueue()
        self.backpressure = BackpressureController()
        self._groups: dict[str, ConsumerGroup] = {}
        self._producers: dict[int, IdempotentProducer] = {}
        self._next_producer_id = 1

    def create_topic(self, topic: str, num_partitions: int = 1) -> list[TopicPartition]:
        if num_partitions <= 0:
            raise ValueError("num_partitions must be positive")
        self.topic_partitions[topic] = num_partitions
        created: list[TopicPartition] = []
        for p in range(num_partitions):
            tp = TopicPartition(topic, p)
            if tp not in self.logs:
                part_dir = self.data_dir / topic / f"p{p}"
                self.logs[tp] = PartitionLog(
                    part_dir,
                    max_segment_bytes=self.max_segment_bytes,
                    index_interval_bytes=self.index_interval_bytes,
                )
            created.append(tp)
        return created

    def get_log(self, topic: str, partition: int = 0) -> PartitionLog:
        return self.logs[TopicPartition(topic, partition)]

    def create_producer(self, producer_id: int | None = None) -> IdempotentProducer:
        if producer_id is None:
            producer_id = self._next_producer_id
            self._next_producer_id += 1
        prod = IdempotentProducer(producer_id, self.logs, self.topic_partitions)
        self._producers[producer_id] = prod
        return prod

    def create_consumer_group(self, group_id: str) -> ConsumerGroup:
        if group_id not in self._groups:
            self._groups[group_id] = ConsumerGroup(
                group_id, self.logs, self.offsets, self.rebalancer
            )
        return self._groups[group_id]

    def create_outbox(
        self,
        producer: IdempotentProducer,
        *,
        max_retries: int = 3,
        retry_backoff_ms: int = 1_000,
    ) -> OutboxProcessor:
        return OutboxProcessor(
            producer,
            self.dlq,
            max_retries=max_retries,
            retry_backoff_ms=retry_backoff_ms,
        )

    def recover_all(self) -> dict[TopicPartition, list[RecoveryReport]]:
        """Run startup crash recovery across every topic partition."""
        return {tp: recover_partition_log(log) for tp, log in self.logs.items()}

    def compact_all(self, *, now_ms: int) -> dict[TopicPartition, CompactionStats]:
        """Compact all sealed segments across every topic partition."""
        return {tp: self.compactor.compact(log, now_ms=now_ms) for tp, log in self.logs.items()}
