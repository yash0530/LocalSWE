from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class Version:
    """An immutable committed version of a key."""

    key: str
    value: Any
    commit_ts: int
    txn_id: int
    is_tombstone: bool = False
