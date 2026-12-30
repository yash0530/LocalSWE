"""Credit-based inflight backpressure controller."""

from __future__ import annotations

from .records import BackpressureError


class BackpressureController:
    """Tracks inflight byte and record budgets with high/low watermarks."""

    def __init__(
        self,
        max_inflight_bytes: int = 65_536,
        max_inflight_records: int = 1_000,
        low_watermark_ratio: float = 0.5,
    ) -> None:
        self.max_inflight_bytes = max_inflight_bytes
        self.max_inflight_records = max_inflight_records
        self.low_watermark_bytes = int(max_inflight_bytes * low_watermark_ratio)
        self.low_watermark_records = int(max_inflight_records * low_watermark_ratio)
        self.inflight_bytes = 0
        self.inflight_records = 0
        self.paused = False

    def acquire(self, num_bytes: int, num_records: int = 1) -> None:
        if self.paused:
            raise BackpressureError("broker producer paused due to backpressure")
        if (
            self.inflight_bytes + num_bytes > self.max_inflight_bytes
            or self.inflight_records + num_records > self.max_inflight_records
        ):
            self.paused = True
            raise BackpressureError(
                f"inflight limit exceeded (bytes={self.inflight_bytes}+{num_bytes}, "
                f"records={self.inflight_records}+{num_records})"
            )
        self.inflight_bytes += num_bytes
        self.inflight_records += num_records

    def release(self, num_bytes: int, num_records: int = 1) -> None:
        self.inflight_bytes = max(0, self.inflight_bytes - num_bytes)
        self.inflight_records = max(0, self.inflight_records - num_records)
        if (
            self.paused
            and self.inflight_bytes <= self.low_watermark_bytes
            and self.inflight_records <= self.low_watermark_records
        ):
            self.paused = False

    @property
    def utilization(self) -> float:
        byte_u = self.inflight_bytes / self.max_inflight_bytes if self.max_inflight_bytes else 0.0
        rec_u = (
            self.inflight_records / self.max_inflight_records if self.max_inflight_records else 0.0
        )
        return max(byte_u, rec_u)
