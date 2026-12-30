from __future__ import annotations

from dataclasses import dataclass, field
from enum import IntEnum
from typing import Any


class MemberState(IntEnum):
    ALIVE = 0
    SUSPECT = 1
    DEAD = 2


@dataclass
class MemberInfo:
    node_id: str
    state: MemberState
    incarnation: int = 0
    last_change_tick: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "node_id": self.node_id,
            "state": int(self.state),
            "incarnation": self.incarnation,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any], tick: int = 0) -> "MemberInfo":
        return cls(
            node_id=str(data["node_id"]),
            state=MemberState(int(data["state"])),
            incarnation=int(data["incarnation"]),
            last_change_tick=tick,
        )


@dataclass(frozen=True, order=True)
class Version:
    timestamp: int
    writer_id: str

    def is_newer_than(self, other: "Version | None") -> bool:
        if other is None:
            return True
        return (self.timestamp, self.writer_id) > (other.timestamp, other.writer_id)

    def to_dict(self) -> dict[str, Any]:
        return {"timestamp": self.timestamp, "writer_id": self.writer_id}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Version":
        return cls(timestamp=int(data["timestamp"]), writer_id=str(data["writer_id"]))


@dataclass(frozen=True)
class ValueRecord:
    value: str | None
    version: Version

    def to_dict(self) -> dict[str, Any]:
        return {"value": self.value, "version": self.version.to_dict()}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ValueRecord":
        return cls(value=data["value"], version=Version.from_dict(data["version"]))


@dataclass(frozen=True)
class Hint:
    target_id: str
    key: str
    record: ValueRecord
    created_tick: int


@dataclass(frozen=True)
class Message:
    src: str
    dst: str
    kind: str
    payload: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class QuorumConfig:
    n: int
    r: int
    w: int

    def validate(self) -> None:
        if self.n < 1:
            raise ValueError(f"replication factor n must be >= 1, got {self.n}")
        if not (1 <= self.r <= self.n):
            raise ValueError(f"read quorum r must be in [1, {self.n}], got {self.r}")
        if not (1 <= self.w <= self.n):
            raise ValueError(f"write quorum w must be in [1, {self.n}], got {self.w}")
        if self.r + self.w < self.n:
            raise ValueError(
                f"quorum overlap required: r ({self.r}) + w ({self.w}) must be > n ({self.n})"
            )


@dataclass(frozen=True)
class ClientResult:
    ok: bool
    key: str
    value: str | None = None
    version: Version | None = None
    acks: int = 0
    hint_acks: int = 0
    error: str | None = None
