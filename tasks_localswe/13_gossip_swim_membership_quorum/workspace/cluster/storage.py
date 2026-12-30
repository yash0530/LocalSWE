from __future__ import annotations

from .types import Hint, ValueRecord, Version


class KVStorage:
    """Last-write-wins versioned key-value store."""

    def __init__(self) -> None:
        self._data: dict[str, ValueRecord] = {}

    def apply(self, key: str, record: ValueRecord) -> bool:
        existing = self._data.get(key)
        if existing is None or record.version.is_newer_than(existing.version):
            self._data[key] = record
            return True
        return False

    def get(self, key: str) -> ValueRecord | None:
        return self._data.get(key)

    def keys(self) -> list[str]:
        return sorted(self._data.keys())

    def items(self) -> list[tuple[str, ValueRecord]]:
        return sorted(self._data.items())

    def snapshot(self) -> dict[str, ValueRecord]:
        return dict(self._data)

    def __len__(self) -> int:
        return len(self._data)


class HintStore:
    """Durable store for hinted-handoff writes awaiting replay to recovering replicas."""

    def __init__(self) -> None:
        self._hints: dict[tuple[str, str], Hint] = {}

    def add_hint(self, target_id: str, key: str, record: ValueRecord, tick: int) -> bool:
        hkey = (target_id, key)
        existing = self._hints.get(hkey)
        if existing is None or record.version.is_newer_than(existing.record.version):
            self._hints[hkey] = Hint(
                target_id=target_id,
                key=key,
                record=record,
                created_tick=tick,
            )
            return True
        return False

    def hints_for(self, target_id: str) -> list[Hint]:
        return [
            hint
            for (tid, _), hint in sorted(self._hints.items())
            if tid == target_id
        ]

    def all_hints(self) -> list[Hint]:
        return [hint for _, hint in sorted(self._hints.items())]

    def remove_hint(self, target_id: str, key: str, version: Version) -> bool:
        hkey = (target_id, key)
        if hkey in self._hints:
            del self._hints[hkey]
            return True
        return False

    def hint_count(self) -> int:
        return len(self._hints)
