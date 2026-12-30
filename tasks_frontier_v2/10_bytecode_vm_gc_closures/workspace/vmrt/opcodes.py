from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum, auto
from typing import Any


class OpCode(Enum):
    # Stack & constants
    LOAD_CONST = auto()
    LOAD_NIL = auto()
    POP = auto()
    DUP = auto()

    # Locals / upvalues / globals
    LOAD_LOCAL = auto()
    STORE_LOCAL = auto()
    LOAD_UPVAL = auto()
    STORE_UPVAL = auto()
    CLOSE_UPVALS = auto()
    LOAD_GLOBAL = auto()
    STORE_GLOBAL = auto()

    # Closures
    MAKE_CLOSURE = auto()

    # Arithmetic / logic / comparison
    ADD = auto()
    SUB = auto()
    MUL = auto()
    DIV = auto()
    IDIV = auto()
    MOD = auto()
    NEG = auto()
    NOT = auto()
    EQ = auto()
    NEQ = auto()
    LT = auto()
    LE = auto()
    GT = auto()
    GE = auto()

    # Control flow
    JUMP = auto()
    JUMP_IF_FALSE = auto()
    JUMP_IF_TRUE = auto()

    # Calls & returns
    CALL = auto()
    TAIL_CALL = auto()
    RETURN = auto()

    # Structured exception handling
    SETUP_TRY = auto()    # arg = (catch_pc: int | None, finally_pc: int | None)
    EXIT_TRY = auto()     # normal exit from try body
    EXIT_CATCH = auto()   # normal exit from catch body
    END_FINALLY = auto()  # end of finally body; resumes pending action
    RAISE = auto()        # pops exception value and unwinds

    # Heap containers
    NEW_ARRAY = auto()    # arg = element count
    ARRAY_GET = auto()
    ARRAY_SET = auto()
    ARRAY_LEN = auto()
    NEW_TABLE = auto()
    TABLE_GET = auto()
    TABLE_SET = auto()
    TABLE_DELETE = auto()

    HALT = auto()


@dataclass(frozen=True)
class Instruction:
    op: OpCode
    arg: Any = None


@dataclass(frozen=True)
class CodeObject:
    name: str
    instructions: tuple[Instruction, ...]
    constants: tuple[Any, ...] = ()
    param_count: int = 0
    local_count: int = 0
    upvalue_specs: tuple[tuple[bool, int], ...] = field(default_factory=tuple)

    def __post_init__(self) -> None:
        if self.local_count < self.param_count:
            object.__setattr__(self, "local_count", self.param_count)
