from __future__ import annotations

from .types import PersistentState


class Storage:
    """In-memory simulation of crash-safe persistent disk storage."""

    def __init__(self, initial: PersistentState | None = None) -> None:
        self._state: PersistentState = initial.copy() if initial is not None else PersistentState()
        self.save_count: int = 0

    def save(self, state: PersistentState) -> None:
        self._state = state.copy()
        self.save_count += 1

    def load(self) -> PersistentState:
        return self._state.copy()
