"""Core WebAssembly types, opcodes, module AST, exceptions, and integer helpers."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

# Value & reference types
I32 = 0x7F
I64 = 0x7E
FUNCREF = 0x70
VOID = 0x40
VALTYPES = (I32, I64)

# Export kinds
EXPORT_FUNC = 0x00
EXPORT_TABLE = 0x01
EXPORT_MEM = 0x02
EXPORT_GLOBAL = 0x03

# Section IDs
SEC_CUSTOM = 0
SEC_TYPE = 1
SEC_FUNCTION = 3
SEC_TABLE = 4
SEC_MEMORY = 5
SEC_EXPORT = 7
SEC_ELEMENT = 9
SEC_CODE = 10
SEC_DATA = 11

# Opcodes
OP_UNREACHABLE = 0x00
OP_NOP = 0x01
OP_BLOCK = 0x02
OP_LOOP = 0x03
OP_IF = 0x04
OP_ELSE = 0x05
OP_END = 0x0B
OP_BR = 0x0C
OP_BR_IF = 0x0D
OP_BR_TABLE = 0x0E
OP_RETURN = 0x0F
OP_CALL = 0x10
OP_CALL_INDIRECT = 0x11

OP_DROP = 0x1A
OP_SELECT = 0x1B

OP_LOCAL_GET = 0x20
OP_LOCAL_SET = 0x21
OP_LOCAL_TEE = 0x22

OP_I32_LOAD = 0x28
OP_I64_LOAD = 0x29
OP_I32_LOAD8_S = 0x2C
OP_I32_LOAD8_U = 0x2D
OP_I32_LOAD16_S = 0x2E
OP_I32_LOAD16_U = 0x2F
OP_I64_LOAD8_S = 0x30
OP_I64_LOAD8_U = 0x31
OP_I64_LOAD16_S = 0x32
OP_I64_LOAD16_U = 0x33
OP_I64_LOAD32_S = 0x34
OP_I64_LOAD32_U = 0x35
OP_I32_STORE = 0x36
OP_I64_STORE = 0x37
OP_I32_STORE8 = 0x3A
OP_I32_STORE16 = 0x3B
OP_I64_STORE8 = 0x3C
OP_I64_STORE16 = 0x3D
OP_I64_STORE32 = 0x3E
OP_MEMORY_SIZE = 0x3F
OP_MEMORY_GROW = 0x40

OP_I32_CONST = 0x41
OP_I64_CONST = 0x42

OP_I32_EQZ = 0x45
OP_I32_EQ = 0x46
OP_I32_NE = 0x47
OP_I32_LT_S = 0x48
OP_I32_LT_U = 0x49
OP_I32_GT_S = 0x4A
OP_I32_GT_U = 0x4B
OP_I32_LE_S = 0x4C
OP_I32_LE_U = 0x4D
OP_I32_GE_S = 0x4E
OP_I32_GE_U = 0x4F

OP_I64_EQZ = 0x50
OP_I64_EQ = 0x51
OP_I64_NE = 0x52
OP_I64_LT_S = 0x53
OP_I64_LT_U = 0x54
OP_I64_GT_S = 0x55
OP_I64_GT_U = 0x56
OP_I64_LE_S = 0x57
OP_I64_LE_U = 0x58
OP_I64_GE_S = 0x59
OP_I64_GE_U = 0x5A

OP_I32_CLZ = 0x67
OP_I32_CTZ = 0x68
OP_I32_POPCNT = 0x69
OP_I32_ADD = 0x6A
OP_I32_SUB = 0x6B
OP_I32_MUL = 0x6C
OP_I32_DIV_S = 0x6D
OP_I32_DIV_U = 0x6E
OP_I32_REM_S = 0x6F
OP_I32_REM_U = 0x70
OP_I32_AND = 0x71
OP_I32_OR = 0x72
OP_I32_XOR = 0x73
OP_I32_SHL = 0x74
OP_I32_SHR_S = 0x75
OP_I32_SHR_U = 0x76
OP_I32_ROTL = 0x77
OP_I32_ROTR = 0x78

OP_I64_CLZ = 0x79
OP_I64_CTZ = 0x7A
OP_I64_POPCNT = 0x7B
OP_I64_ADD = 0x7C
OP_I64_SUB = 0x7D
OP_I64_MUL = 0x7E
OP_I64_DIV_S = 0x7F
OP_I64_DIV_U = 0x80
OP_I64_REM_S = 0x81
OP_I64_REM_U = 0x82
OP_I64_AND = 0x83
OP_I64_OR = 0x84
OP_I64_XOR = 0x85
OP_I64_SHL = 0x86
OP_I64_SHR_S = 0x87
OP_I64_SHR_U = 0x88
OP_I64_ROTL = 0x89
OP_I64_ROTR = 0x8A

OP_I32_WRAP_I64 = 0xA7
OP_I64_EXTEND_I32_S = 0xAC
OP_I64_EXTEND_I32_U = 0xAD

PAGE_SIZE = 65536
MAX_MEM_PAGES = 65536


class WasmError(Exception):
    """Base exception for WebAssembly errors."""


class DecodeError(WasmError):
    """Raised when a WebAssembly binary is malformed."""


class ValidationError(WasmError):
    """Raised when a decoded WebAssembly module fails validation."""


class Trap(WasmError):
    """Raised on runtime WebAssembly traps."""


@dataclass(frozen=True)
class FuncType:
    params: tuple[int, ...]
    results: tuple[int, ...]


@dataclass(frozen=True)
class Limits:
    min: int
    max: int | None = None


@dataclass(frozen=True)
class TableType:
    elem_type: int
    limits: Limits


@dataclass(frozen=True)
class MemType:
    limits: Limits


@dataclass(frozen=True)
class Export:
    name: str
    kind: int
    index: int


@dataclass(frozen=True)
class Instr:
    opcode: int
    operands: tuple[Any, ...] = ()


@dataclass(frozen=True)
class LocalDecl:
    count: int
    val_type: int


@dataclass(frozen=True)
class FuncBody:
    locals: tuple[LocalDecl, ...]
    body: tuple[Instr, ...]


@dataclass(frozen=True)
class ElemSegment:
    table_idx: int
    offset_expr: tuple[Instr, ...]
    func_indices: tuple[int, ...]


@dataclass(frozen=True)
class DataSegment:
    mem_idx: int
    offset_expr: tuple[Instr, ...]
    data: bytes


@dataclass(frozen=True)
class Module:
    types: tuple[FuncType, ...] = field(default_factory=tuple)
    funcs: tuple[int, ...] = field(default_factory=tuple)
    tables: tuple[TableType, ...] = field(default_factory=tuple)
    mems: tuple[MemType, ...] = field(default_factory=tuple)
    exports: tuple[Export, ...] = field(default_factory=tuple)
    elems: tuple[ElemSegment, ...] = field(default_factory=tuple)
    codes: tuple[FuncBody, ...] = field(default_factory=tuple)
    datas: tuple[DataSegment, ...] = field(default_factory=tuple)


# ---------------------------------------------------------------------------
# Exact 32-bit and 64-bit two's complement helpers
# ---------------------------------------------------------------------------

MASK32 = 0xFFFFFFFF
MASK64 = 0xFFFFFFFFFFFFFFFF
I32_MIN = -(1 << 31)
I64_MIN = -(1 << 63)


def u32(x: int) -> int:
    return x & MASK32


def s32(x: int) -> int:
    v = x & MASK32
    return v - (1 << 32) if v & 0x80000000 else v


def u64(x: int) -> int:
    return x & MASK64


def s64(x: int) -> int:
    v = x & MASK64
    return v - (1 << 64) if v & (1 << 63) else v


def trunc_div_s(a: int, b: int, bits: int) -> int:
    if b == 0:
        raise Trap("integer divide by zero")
    min_val = -(1 << (bits - 1))
    if a == min_val and b == -1:
        raise Trap("integer overflow")
    q = abs(a) // abs(b)
    return -q if (a < 0) ^ (b < 0) else q


def trunc_rem_s(a: int, b: int, bits: int) -> int:
    if b == 0:
        raise Trap("integer divide by zero")
    min_val = -(1 << (bits - 1))
    if a == min_val and b == -1:
        return 0
    r = abs(a) % abs(b)
    return -r if a < 0 else r


def clz_bits(val: int, bits: int) -> int:
    mask = (1 << bits) - 1
    u = val & mask
    if u == 0:
        return bits
    return bits - u.bit_length()


def ctz_bits(val: int, bits: int) -> int:
    mask = (1 << bits) - 1
    u = val & mask
    if u == 0:
        return bits
    return (u & -u).bit_length() - 1


def popcnt_bits(val: int, bits: int) -> int:
    return (val & ((1 << bits) - 1)).bit_count()


def rotl_bits(val: int, shift: int, bits: int) -> int:
    mask = (1 << bits) - 1
    u = val & mask
    s = shift & (bits - 1)
    return ((u << s) | (u >> (bits - s))) & mask if s else u


def rotr_bits(val: int, shift: int, bits: int) -> int:
    mask = (1 << bits) - 1
    u = val & mask
    s = shift & (bits - 1)
    return ((u >> s) | (u << (bits - s))) & mask if s else u
