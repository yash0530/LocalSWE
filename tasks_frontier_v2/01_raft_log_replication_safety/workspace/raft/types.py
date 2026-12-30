from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class Role(Enum):
    FOLLOWER = "follower"
    CANDIDATE = "candidate"
    LEADER = "leader"


@dataclass(frozen=True)
class LogEntry:
    term: int
    index: int
    command: Any


@dataclass
class PersistentState:
    current_term: int = 0
    voted_for: str | None = None
    log: list[LogEntry] = field(default_factory=list)

    def copy(self) -> PersistentState:
        return PersistentState(
            current_term=self.current_term,
            voted_for=self.voted_for,
            log=list(self.log),
        )


@dataclass(frozen=True)
class RequestVoteArgs:
    term: int
    candidate_id: str
    last_log_index: int
    last_log_term: int


@dataclass(frozen=True)
class RequestVoteReply:
    term: int
    vote_granted: bool


@dataclass(frozen=True)
class AppendEntriesArgs:
    term: int
    leader_id: str
    prev_log_index: int
    prev_log_term: int
    entries: tuple[LogEntry, ...]
    leader_commit: int


@dataclass(frozen=True)
class AppendEntriesReply:
    term: int
    success: bool
    match_index: int


RpcPayload = RequestVoteArgs | RequestVoteReply | AppendEntriesArgs | AppendEntriesReply


@dataclass(frozen=True)
class Message:
    src: str
    dst: str
    payload: RpcPayload
