from __future__ import annotations

from collections.abc import Iterator
from enum import IntEnum
from typing import Any

from .opcodes import CodeObject


class GCColor(IntEnum):
    WHITE = 0
    GRAY = 1
    BLACK = 2


class VMError(Exception):
    def __init__(self, value: Any) -> None:
        super().__init__(str(value))
        self.value = value


class StackOverflowError(VMError):
    pass


class GCObject:
    """Base class for GC-managed runtime heap objects."""

    def __init__(self) -> None:
        self.color: int = GCColor.WHITE
        self.alive: bool = True

    def iter_children(self) -> Iterator[GCObject]:
        return iter(())

    def clear_refs(self) -> None:
        pass


class UpvalueObject(GCObject):
    """Starter stub: always closed value snapshot (not Lua open/closed)."""

    def __init__(self, closed_value: Any = None, stack_index: int = -1) -> None:
        super().__init__()
        self.is_open: bool = False
        self.stack_index: int = -1
        self.closed_value: Any = closed_value

    def clear_refs(self) -> None:
        self.closed_value = None


class ClosureObject(GCObject):
    def __init__(self, code: CodeObject, upvalues: list[UpvalueObject] | None = None) -> None:
        super().__init__()
        self.code = code
        self.upvalues: list[UpvalueObject] = list(upvalues) if upvalues else []

    def clear_refs(self) -> None:
        self.upvalues.clear()


class ArrayObject(GCObject):
    def __init__(self, items: list[Any] | None = None) -> None:
        super().__init__()
        self.items: list[Any] = list(items) if items else []

    def clear_refs(self) -> None:
        self.items.clear()


class TableObject(GCObject):
    def __init__(self, entries: dict[Any, Any] | None = None) -> None:
        super().__init__()
        self.entries: dict[Any, Any] = dict(entries) if entries else {}

    def clear_refs(self) -> None:
        self.entries.clear()
