from __future__ import annotations

from .types import LogEntry


class RaftLog:
    """1-indexed Raft log with a sentinel entry at index 0 (term 0)."""

    def __init__(self, entries: list[LogEntry] | None = None) -> None:
        self._entries: list[LogEntry] = [LogEntry(term=0, index=0, command=None)]
        if entries:
            for e in entries:
                if e.index == 0:
                    continue
                if e.index != len(self._entries):
                    raise ValueError(
                        f"Non-contiguous log entry index {e.index}, expected {len(self._entries)}"
                    )
                self._entries.append(e)

    @property
    def last_index(self) -> int:
        return len(self._entries) - 1

    @property
    def last_term(self) -> int:
        return self._entries[-1].term

    def __len__(self) -> int:
        return len(self._entries) - 1

    def term_at(self, index: int) -> int:
        if 0 <= index < len(self._entries):
            return self._entries[index].term
        return -1

    def entry_at(self, index: int) -> LogEntry | None:
        if 1 <= index < len(self._entries):
            return self._entries[index]
        return None

    def entries_list(self) -> list[LogEntry]:
        """Return a copy of all non-sentinel entries (1-indexed)."""
        return list(self._entries[1:])

    def slice_from(self, start_index: int) -> tuple[LogEntry, ...]:
        if start_index < 1:
            start_index = 1
        return tuple(self._entries[start_index:])

    def append(self, term: int, command: object) -> LogEntry:
        entry = LogEntry(term=term, index=len(self._entries), command=command)
        self._entries.append(entry)
        return entry

    def append_entry(self, entry: LogEntry) -> None:
        if entry.index != len(self._entries):
            raise ValueError(
                f"Cannot append entry with index {entry.index} at position {len(self._entries)}"
            )
        self._entries.append(entry)

    def truncate_from(self, index: int) -> None:
        if index < 1:
            index = 1
        if index < len(self._entries):
            del self._entries[index:]

    def matches(self, prev_log_index: int, prev_log_term: int) -> bool:
        if prev_log_index < 0 or prev_log_index >= len(self._entries):
            return False
        return self._entries[prev_log_index].term == prev_log_term

    def is_candidate_up_to_date(self, candidate_last_index: int, candidate_last_term: int) -> bool:
        return candidate_last_index >= self.last_index
