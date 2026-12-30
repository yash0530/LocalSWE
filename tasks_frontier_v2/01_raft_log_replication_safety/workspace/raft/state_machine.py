from __future__ import annotations

from typing import Any

from .types import LogEntry


class KVStateMachine:
    """Deterministic replicated key-value state machine."""

    def __init__(self) -> None:
        self.store: dict[str, Any] = {}
        self.applied: dict[int, LogEntry] = {}
        self.history: list[tuple[LogEntry, Any]] = []

    def apply(self, entry: LogEntry) -> Any:
        if entry.index in self.applied:
            prev = self.applied[entry.index]
            if prev != entry:
                raise RuntimeError(
                    f"State machine conflict at index {entry.index}: {prev!r} vs {entry!r}"
                )
            return None

        cmd = entry.command
        result: Any = None
        if isinstance(cmd, tuple) and cmd:
            op = cmd[0]
            if op == "noop":
                result = None
            elif op == "set":
                _, key, val = cmd
                self.store[key] = val
                result = val
            elif op == "del":
                _, key = cmd
                result = self.store.pop(key, None)
            elif op == "cas":
                _, key, expected, new_val = cmd
                if self.store.get(key) == expected:
                    self.store[key] = new_val
                    result = True
                else:
                    result = False
            else:
                result = cmd
        else:
            result = cmd

        self.applied[entry.index] = entry
        self.history.append((entry, result))
        return result

    def snapshot(self) -> dict[str, Any]:
        return dict(self.store)
