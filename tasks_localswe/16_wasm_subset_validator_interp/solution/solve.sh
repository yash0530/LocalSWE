#!/usr/bin/env bash
set -euo pipefail

mkdir -p wasmvm

cat <<'EOF' > wasmvm/decoder.py
"""Strict WebAssembly 1.0 binary format decoder."""

from __future__ import annotations

from .types import (
    EXPORT_FUNC,
    EXPORT_GLOBAL,
    EXPORT_MEM,
    EXPORT_TABLE,
    FUNCREF,
    I32,
    I64,
    OP_BLOCK,
    OP_BR,
    OP_BR_IF,
    OP_BR_TABLE,
    OP_CALL,
    OP_CALL_INDIRECT,
    OP_DROP,
    OP_ELSE,
    OP_END,
    OP_I32_ADD,
    OP_I32_AND,
    OP_I32_CLZ,
    OP_I32_CONST,
    OP_I32_CTZ,
    OP_I32_DIV_S,
    OP_I32_DIV_U,
    OP_I32_EQ,
    OP_I32_EQZ,
    OP_I32_GE_S,
    OP_I32_GE_U,
    OP_I32_GT_S,
    OP_I32_GT_U,
    OP_I32_LE_S,
    OP_I32_LE_U,
    OP_I32_LOAD,
    OP_I32_LOAD8_S,
    OP_I32_LOAD8_U,
    OP_I32_LOAD16_S,
    OP_I32_LOAD16_U,
    OP_I32_LT_S,
    OP_I32_LT_U,
    OP_I32_MUL,
    OP_I32_NE,
    OP_I32_OR,
    OP_I32_POPCNT,
    OP_I32_REM_S,
    OP_I32_REM_U,
    OP_I32_ROTL,
    OP_I32_ROTR,
    OP_I32_SHL,
    OP_I32_SHR_S,
    OP_I32_SHR_U,
    OP_I32_STORE,
    OP_I32_STORE8,
    OP_I32_STORE16,
    OP_I32_SUB,
    OP_I32_WRAP_I64,
    OP_I32_XOR,
    OP_I64_ADD,
    OP_I64_AND,
    OP_I64_CLZ,
    OP_I64_CONST,
    OP_I64_CTZ,
    OP_I64_DIV_S,
    OP_I64_DIV_U,
    OP_I64_EQ,
    OP_I64_EQZ,
    OP_I64_EXTEND_I32_S,
    OP_I64_EXTEND_I32_U,
    OP_I64_GE_S,
    OP_I64_GE_U,
    OP_I64_GT_S,
    OP_I64_GT_U,
    OP_I64_LE_S,
    OP_I64_LE_U,
    OP_I64_LOAD,
    OP_I64_LOAD8_S,
    OP_I64_LOAD8_U,
    OP_I64_LOAD16_S,
    OP_I64_LOAD16_U,
    OP_I64_LOAD32_S,
    OP_I64_LOAD32_U,
    OP_I64_LT_S,
    OP_I64_LT_U,
    OP_I64_MUL,
    OP_I64_NE,
    OP_I64_OR,
    OP_I64_POPCNT,
    OP_I64_REM_S,
    OP_I64_REM_U,
    OP_I64_ROTL,
    OP_I64_ROTR,
    OP_I64_SHL,
    OP_I64_SHR_S,
    OP_I64_SHR_U,
    OP_I64_STORE,
    OP_I64_STORE8,
    OP_I64_STORE16,
    OP_I64_STORE32,
    OP_I64_SUB,
    OP_I64_XOR,
    OP_IF,
    OP_LOCAL_GET,
    OP_LOCAL_SET,
    OP_LOCAL_TEE,
    OP_LOOP,
    OP_MEMORY_GROW,
    OP_MEMORY_SIZE,
    OP_NOP,
    OP_RETURN,
    OP_SELECT,
    OP_UNREACHABLE,
    SEC_CODE,
    SEC_CUSTOM,
    SEC_DATA,
    SEC_ELEMENT,
    SEC_EXPORT,
    SEC_FUNCTION,
    SEC_MEMORY,
    SEC_TABLE,
    SEC_TYPE,
    VALTYPES,
    VOID,
    DataSegment,
    DecodeError,
    ElemSegment,
    Export,
    FuncBody,
    FuncType,
    Instr,
    Limits,
    LocalDecl,
    MemType,
    Module,
    TableType,
)

_MEM_OPS = {
    OP_I32_LOAD, OP_I64_LOAD,
    OP_I32_LOAD8_S, OP_I32_LOAD8_U, OP_I32_LOAD16_S, OP_I32_LOAD16_U,
    OP_I64_LOAD8_S, OP_I64_LOAD8_U, OP_I64_LOAD16_S, OP_I64_LOAD16_U,
    OP_I64_LOAD32_S, OP_I64_LOAD32_U,
    OP_I32_STORE, OP_I64_STORE,
    OP_I32_STORE8, OP_I32_STORE16,
    OP_I64_STORE8, OP_I64_STORE16, OP_I64_STORE32,
}

_SIMPLE_OPS = {
    OP_UNREACHABLE, OP_NOP, OP_ELSE, OP_END, OP_RETURN, OP_DROP, OP_SELECT,
    OP_I32_EQZ, OP_I32_EQ, OP_I32_NE,
    OP_I32_LT_S, OP_I32_LT_U, OP_I32_GT_S, OP_I32_GT_U,
    OP_I32_LE_S, OP_I32_LE_U, OP_I32_GE_S, OP_I32_GE_U,
    OP_I64_EQZ, OP_I64_EQ, OP_I64_NE,
    OP_I64_LT_S, OP_I64_LT_U, OP_I64_GT_S, OP_I64_GT_U,
    OP_I64_LE_S, OP_I64_LE_U, OP_I64_GE_S, OP_I64_GE_U,
    OP_I32_CLZ, OP_I32_CTZ, OP_I32_POPCNT,
    OP_I32_ADD, OP_I32_SUB, OP_I32_MUL,
    OP_I32_DIV_S, OP_I32_DIV_U, OP_I32_REM_S, OP_I32_REM_U,
    OP_I32_AND, OP_I32_OR, OP_I32_XOR,
    OP_I32_SHL, OP_I32_SHR_S, OP_I32_SHR_U, OP_I32_ROTL, OP_I32_ROTR,
    OP_I64_CLZ, OP_I64_CTZ, OP_I64_POPCNT,
    OP_I64_ADD, OP_I64_SUB, OP_I64_MUL,
    OP_I64_DIV_S, OP_I64_DIV_U, OP_I64_REM_S, OP_I64_REM_U,
    OP_I64_AND, OP_I64_OR, OP_I64_XOR,
    OP_I64_SHL, OP_I64_SHR_S, OP_I64_SHR_U, OP_I64_ROTL, OP_I64_ROTR,
    OP_I32_WRAP_I64, OP_I64_EXTEND_I32_S, OP_I64_EXTEND_I32_U,
}

_KNOWN_SECTIONS = {
    SEC_TYPE, SEC_FUNCTION, SEC_TABLE, SEC_MEMORY,
    SEC_EXPORT, SEC_ELEMENT, SEC_CODE, SEC_DATA,
}


class _Reader:
    def __init__(self, data: bytes) -> None:
        self.data = data
        self.pos = 0

    def read_byte(self, limit: int | None = None) -> int:
        end = len(self.data) if limit is None else limit
        if self.pos >= end:
            raise DecodeError("Unexpected end of binary")
        b = self.data[self.pos]
        self.pos += 1
        return b

    def read_bytes(self, n: int, limit: int | None = None) -> bytes:
        end = len(self.data) if limit is None else limit
        if n < 0 or self.pos + n > end:
            raise DecodeError("Unexpected end of binary")
        out = self.data[self.pos : self.pos + n]
        self.pos += n
        return out

    def read_u32(self, limit: int | None = None) -> int:
        result = 0
        shift = 0
        for _ in range(5):
            b = self.read_byte(limit)
            if shift == 28 and (b & 0xF0) != 0:
                raise DecodeError("u32 integer representation too long or overflow")
            result |= (b & 0x7F) << shift
            if (b & 0x80) == 0:
                return result
            shift += 7
        raise DecodeError("u32 integer representation too long")

    def read_s32(self, limit: int | None = None) -> int:
        result = 0
        shift = 0
        for _ in range(5):
            b = self.read_byte(limit)
            if shift == 28 and ((b & 0x80) != 0 or (b & 0x78) not in (0x00, 0x78)):
                raise DecodeError("s32 integer representation too long or overflow")
            result |= (b & 0x7F) << shift
            shift += 7
            if (b & 0x80) == 0:
                if shift < 32 and (b & 0x40):
                    result |= -(1 << shift)
                return result
        raise DecodeError("s32 integer representation too long")

    def read_s33(self, limit: int | None = None) -> int:
        result = 0
        shift = 0
        for _ in range(5):
            b = self.read_byte(limit)
            if shift == 28 and ((b & 0x80) != 0 or (b & 0x70) not in (0x00, 0x70)):
                raise DecodeError("s33 integer representation too long or overflow")
            result |= (b & 0x7F) << shift
            shift += 7
            if (b & 0x80) == 0:
                if shift < 33 and (b & 0x40):
                    result |= -(1 << shift)
                return result
        raise DecodeError("s33 integer representation too long")

    def read_s64(self, limit: int | None = None) -> int:
        result = 0
        shift = 0
        for _ in range(10):
            b = self.read_byte(limit)
            if shift == 63 and ((b & 0x80) != 0 or b not in (0x00, 0x7F)):
                raise DecodeError("s64 integer representation too long or overflow")
            result |= (b & 0x7F) << shift
            shift += 7
            if (b & 0x80) == 0:
                if shift < 64 and (b & 0x40):
                    result |= -(1 << shift)
                return result
        raise DecodeError("s64 integer representation too long")

    def read_name(self, limit: int | None = None) -> str:
        nlen = self.read_u32(limit)
        raw = self.read_bytes(nlen, limit)
        try:
            return raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise DecodeError(f"Invalid UTF-8 name: {exc}") from exc

    def read_valtype(self, limit: int | None = None) -> int:
        vt = self.read_byte(limit)
        if vt not in VALTYPES:
            raise DecodeError(f"Unsupported or invalid valtype: {vt:#x}")
        return vt

    def read_limits(self, limit: int | None = None) -> Limits:
        flag = self.read_byte(limit)
        if flag == 0x00:
            lo = self.read_u32(limit)
            return Limits(lo, None)
        if flag == 0x01:
            lo = self.read_u32(limit)
            hi = self.read_u32(limit)
            return Limits(lo, hi)
        raise DecodeError(f"Invalid limits flag: {flag:#x}")

    def read_blocktype(self, limit: int | None = None) -> tuple[str, int]:
        start = self.pos
        b = self.read_byte(limit)
        if b == VOID:
            return ("empty", VOID)
        if b in (I32, I64):
            return ("valtype", b)
        self.pos = start
        idx = self.read_s33(limit)
        if idx < 0:
            raise DecodeError(f"Invalid blocktype: {idx}")
        return ("typeidx", idx)

    def read_expr(self, limit: int, is_func: bool) -> tuple[Instr, ...]:
        instrs: list[Instr] = []
        block_stack: list[int] = []  # track OP_BLOCK / OP_LOOP / OP_IF / OP_ELSE
        while True:
            if self.pos >= limit:
                raise DecodeError("Missing END opcode in expression")
            op = self.read_byte(limit)
            if op in (OP_BLOCK, OP_LOOP, OP_IF):
                bt = self.read_blocktype(limit)
                instrs.append(Instr(op, (bt,)))
                block_stack.append(op)
            elif op == OP_ELSE:
                if not is_func or not block_stack or block_stack[-1] != OP_IF:
                    raise DecodeError("Unexpected ELSE opcode")
                block_stack[-1] = OP_ELSE
                instrs.append(Instr(op))
            elif op == OP_END:
                instrs.append(Instr(op))
                if not block_stack:
                    break
                block_stack.pop()
            elif op in (OP_BR, OP_BR_IF, OP_CALL, OP_LOCAL_GET, OP_LOCAL_SET, OP_LOCAL_TEE):
                instrs.append(Instr(op, (self.read_u32(limit),)))
            elif op == OP_BR_TABLE:
                cnt = self.read_u32(limit)
                targets = tuple(self.read_u32(limit) for _ in range(cnt))
                default = self.read_u32(limit)
                instrs.append(Instr(op, (targets, default)))
            elif op == OP_CALL_INDIRECT:
                tidx = self.read_u32(limit)
                tbl = self.read_byte(limit)
                if tbl != 0x00:
                    raise DecodeError(f"call_indirect reserved table byte must be 0x00, got {tbl:#x}")
                instrs.append(Instr(op, (tidx, 0)))
            elif op in (OP_MEMORY_SIZE, OP_MEMORY_GROW):
                mem = self.read_byte(limit)
                if mem != 0x00:
                    raise DecodeError(f"memory op reserved byte must be 0x00, got {mem:#x}")
                instrs.append(Instr(op, (0,)))
            elif op in _MEM_OPS:
                align = self.read_u32(limit)
                offset = self.read_u32(limit)
                instrs.append(Instr(op, (align, offset)))
            elif op == OP_I32_CONST:
                instrs.append(Instr(op, (self.read_s32(limit),)))
            elif op == OP_I64_CONST:
                instrs.append(Instr(op, (self.read_s64(limit),)))
            elif op in _SIMPLE_OPS:
                instrs.append(Instr(op))
            else:
                raise DecodeError(f"Unknown or unsupported opcode: {op:#x}")
        return tuple(instrs)


def decode_module(data: bytes) -> Module:
    if not isinstance(data, (bytes, bytearray, memoryview)):
        raise DecodeError("Module input must be bytes-like")
    raw = bytes(data)
    r = _Reader(raw)
    if r.read_bytes(4) != b"\x00asm":
        raise DecodeError("Invalid magic header")
    if r.read_bytes(4) != b"\x01\x00\x00\x00":
        raise DecodeError("Unsupported WebAssembly version")

    types: list[FuncType] = []
    funcs: list[int] = []
    tables: list[TableType] = []
    mems: list[MemType] = []
    exports: list[Export] = []
    elems: list[ElemSegment] = []
    codes: list[FuncBody] = []
    datas: list[DataSegment] = []

    last_sec_id = 0

    while r.pos < len(raw):
        sec_id = r.read_byte()
        sec_size = r.read_u32()
        sec_end = r.pos + sec_size
        if sec_end > len(raw):
            raise DecodeError("Section extends past end of binary")

        if sec_id == SEC_CUSTOM:
            # Custom section must begin with a valid UTF-8 name
            _ = r.read_name(sec_end)
            r.pos = sec_end
            continue

        if sec_id not in _KNOWN_SECTIONS:
            raise DecodeError(f"Unknown or unsupported section ID: {sec_id}")
        if sec_id <= last_sec_id:
            raise DecodeError(f"Section {sec_id} out of order or duplicate (last was {last_sec_id})")
        last_sec_id = sec_id

        if sec_id == SEC_TYPE:
            count = r.read_u32(sec_end)
            for _ in range(count):
                tag = r.read_byte(sec_end)
                if tag != 0x60:
                    raise DecodeError(f"Expected functype tag 0x60, got {tag:#x}")
                pn = r.read_u32(sec_end)
                params = tuple(r.read_valtype(sec_end) for _ in range(pn))
                rn = r.read_u32(sec_end)
                results = tuple(r.read_valtype(sec_end) for _ in range(rn))
                types.append(FuncType(params, results))
        elif sec_id == SEC_FUNCTION:
            count = r.read_u32(sec_end)
            for _ in range(count):
                funcs.append(r.read_u32(sec_end))
        elif sec_id == SEC_TABLE:
            count = r.read_u32(sec_end)
            for _ in range(count):
                et = r.read_byte(sec_end)
                if et != FUNCREF:
                    raise DecodeError(f"Invalid table elemtype: {et:#x}")
                tables.append(TableType(et, r.read_limits(sec_end)))
        elif sec_id == SEC_MEMORY:
            count = r.read_u32(sec_end)
            for _ in range(count):
                mems.append(MemType(r.read_limits(sec_end)))
        elif sec_id == SEC_EXPORT:
            count = r.read_u32(sec_end)
            for _ in range(count):
                name = r.read_name(sec_end)
                kind = r.read_byte(sec_end)
                if kind not in (EXPORT_FUNC, EXPORT_TABLE, EXPORT_MEM, EXPORT_GLOBAL):
                    raise DecodeError(f"Invalid export kind: {kind:#x}")
                idx = r.read_u32(sec_end)
                exports.append(Export(name, kind, idx))
        elif sec_id == SEC_ELEMENT:
            count = r.read_u32(sec_end)
            for _ in range(count):
                tidx = r.read_u32(sec_end)
                offset_expr = r.read_expr(sec_end, is_func=False)
                fcnt = r.read_u32(sec_end)
                fidxs = tuple(r.read_u32(sec_end) for _ in range(fcnt))
                elems.append(ElemSegment(tidx, offset_expr, fidxs))
        elif sec_id == SEC_CODE:
            count = r.read_u32(sec_end)
            for _ in range(count):
                bsize = r.read_u32(sec_end)
                bend = r.pos + bsize
                if bend > sec_end:
                    raise DecodeError("Code body extends past code section")
                lcount = r.read_u32(bend)
                locals_list: list[LocalDecl] = []
                total_locals = 0
                for _ in range(lcount):
                    lc = r.read_u32(bend)
                    lt = r.read_valtype(bend)
                    total_locals += lc
                    if total_locals > 0xFFFFFFFF:
                        raise DecodeError("Too many locals in function body")
                    locals_list.append(LocalDecl(lc, lt))
                body = r.read_expr(bend, is_func=True)
                if r.pos != bend:
                    raise DecodeError("Trailing bytes after function body END")
                codes.append(FuncBody(tuple(locals_list), body))
        elif sec_id == SEC_DATA:
            count = r.read_u32(sec_end)
            for _ in range(count):
                midx = r.read_u32(sec_end)
                offset_expr = r.read_expr(sec_end, is_func=False)
                dlen = r.read_u32(sec_end)
                dbytes = r.read_bytes(dlen, sec_end)
                datas.append(DataSegment(midx, offset_expr, dbytes))

        if r.pos != sec_end:
            raise DecodeError(f"Section {sec_id} size mismatch: expected end {sec_end}, got {r.pos}")

    return Module(
        types=tuple(types),
        funcs=tuple(funcs),
        tables=tuple(tables),
        mems=tuple(mems),
        exports=tuple(exports),
        elems=tuple(elems),
        codes=tuple(codes),
        datas=tuple(datas),
    )
EOF

cat <<'EOF' > wasmvm/validator.py
"""Exact WebAssembly 1.0 Appendix A stack-polymorphic module & bytecode validator."""

from __future__ import annotations

from dataclasses import dataclass

from .types import (
    EXPORT_FUNC,
    EXPORT_MEM,
    EXPORT_TABLE,
    I32,
    I64,
    MAX_MEM_PAGES,
    OP_BLOCK,
    OP_BR,
    OP_BR_IF,
    OP_BR_TABLE,
    OP_CALL,
    OP_CALL_INDIRECT,
    OP_DROP,
    OP_ELSE,
    OP_END,
    OP_I32_ADD,
    OP_I32_AND,
    OP_I32_CLZ,
    OP_I32_CONST,
    OP_I32_CTZ,
    OP_I32_DIV_S,
    OP_I32_DIV_U,
    OP_I32_EQ,
    OP_I32_EQZ,
    OP_I32_GE_S,
    OP_I32_GE_U,
    OP_I32_GT_S,
    OP_I32_GT_U,
    OP_I32_LE_S,
    OP_I32_LE_U,
    OP_I32_LOAD,
    OP_I32_LOAD8_S,
    OP_I32_LOAD8_U,
    OP_I32_LOAD16_S,
    OP_I32_LOAD16_U,
    OP_I32_LT_S,
    OP_I32_LT_U,
    OP_I32_MUL,
    OP_I32_NE,
    OP_I32_OR,
    OP_I32_POPCNT,
    OP_I32_REM_S,
    OP_I32_REM_U,
    OP_I32_ROTL,
    OP_I32_ROTR,
    OP_I32_SHL,
    OP_I32_SHR_S,
    OP_I32_SHR_U,
    OP_I32_STORE,
    OP_I32_STORE8,
    OP_I32_STORE16,
    OP_I32_SUB,
    OP_I32_WRAP_I64,
    OP_I32_XOR,
    OP_I64_ADD,
    OP_I64_AND,
    OP_I64_CLZ,
    OP_I64_CONST,
    OP_I64_CTZ,
    OP_I64_DIV_S,
    OP_I64_DIV_U,
    OP_I64_EQ,
    OP_I64_EQZ,
    OP_I64_EXTEND_I32_S,
    OP_I64_EXTEND_I32_U,
    OP_I64_GE_S,
    OP_I64_GE_U,
    OP_I64_GT_S,
    OP_I64_GT_U,
    OP_I64_LE_S,
    OP_I64_LE_U,
    OP_I64_LOAD,
    OP_I64_LOAD8_S,
    OP_I64_LOAD8_U,
    OP_I64_LOAD16_S,
    OP_I64_LOAD16_U,
    OP_I64_LOAD32_S,
    OP_I64_LOAD32_U,
    OP_I64_LT_S,
    OP_I64_LT_U,
    OP_I64_MUL,
    OP_I64_NE,
    OP_I64_OR,
    OP_I64_POPCNT,
    OP_I64_REM_S,
    OP_I64_REM_U,
    OP_I64_ROTL,
    OP_I64_ROTR,
    OP_I64_SHL,
    OP_I64_SHR_S,
    OP_I64_SHR_U,
    OP_I64_STORE,
    OP_I64_STORE8,
    OP_I64_STORE16,
    OP_I64_STORE32,
    OP_I64_SUB,
    OP_I64_XOR,
    OP_IF,
    OP_LOCAL_GET,
    OP_LOCAL_SET,
    OP_LOCAL_TEE,
    OP_LOOP,
    OP_MEMORY_GROW,
    OP_MEMORY_SIZE,
    OP_NOP,
    OP_RETURN,
    OP_SELECT,
    OP_UNREACHABLE,
    FuncBody,
    FuncType,
    Instr,
    Limits,
    Module,
    ValidationError,
)

# (valtype, max_align_log2)
_LOAD_SPECS: dict[int, tuple[int, int]] = {
    OP_I32_LOAD: (I32, 2),
    OP_I64_LOAD: (I64, 3),
    OP_I32_LOAD8_S: (I32, 0),
    OP_I32_LOAD8_U: (I32, 0),
    OP_I32_LOAD16_S: (I32, 1),
    OP_I32_LOAD16_U: (I32, 1),
    OP_I64_LOAD8_S: (I64, 0),
    OP_I64_LOAD8_U: (I64, 0),
    OP_I64_LOAD16_S: (I64, 1),
    OP_I64_LOAD16_U: (I64, 1),
    OP_I64_LOAD32_S: (I64, 2),
    OP_I64_LOAD32_U: (I64, 2),
}

_STORE_SPECS: dict[int, tuple[int, int]] = {
    OP_I32_STORE: (I32, 2),
    OP_I64_STORE: (I64, 3),
    OP_I32_STORE8: (I32, 0),
    OP_I32_STORE16: (I32, 1),
    OP_I64_STORE8: (I64, 0),
    OP_I64_STORE16: (I64, 1),
    OP_I64_STORE32: (I64, 2),
}

_I32_UNARY = {OP_I32_CLZ, OP_I32_CTZ, OP_I32_POPCNT}
_I64_UNARY = {OP_I64_CLZ, OP_I64_CTZ, OP_I64_POPCNT}

_I32_BINOP = {
    OP_I32_ADD, OP_I32_SUB, OP_I32_MUL,
    OP_I32_DIV_S, OP_I32_DIV_U, OP_I32_REM_S, OP_I32_REM_U,
    OP_I32_AND, OP_I32_OR, OP_I32_XOR,
    OP_I32_SHL, OP_I32_SHR_S, OP_I32_SHR_U, OP_I32_ROTL, OP_I32_ROTR,
}
_I64_BINOP = {
    OP_I64_ADD, OP_I64_SUB, OP_I64_MUL,
    OP_I64_DIV_S, OP_I64_DIV_U, OP_I64_REM_S, OP_I64_REM_U,
    OP_I64_AND, OP_I64_OR, OP_I64_XOR,
    OP_I64_SHL, OP_I64_SHR_S, OP_I64_SHR_U, OP_I64_ROTL, OP_I64_ROTR,
}
_I32_RELOP = {
    OP_I32_EQ, OP_I32_NE,
    OP_I32_LT_S, OP_I32_LT_U, OP_I32_GT_S, OP_I32_GT_U,
    OP_I32_LE_S, OP_I32_LE_U, OP_I32_GE_S, OP_I32_GE_U,
}
_I64_RELOP = {
    OP_I64_EQ, OP_I64_NE,
    OP_I64_LT_S, OP_I64_LT_U, OP_I64_GT_S, OP_I64_GT_U,
    OP_I64_LE_S, OP_I64_LE_U, OP_I64_GE_S, OP_I64_GE_U,
}


@dataclass
class _CtrlFrame:
    opcode: int
    start_types: tuple[int, ...]
    end_types: tuple[int, ...]
    height: int
    unreachable: bool = False


def _label_types(frame: _CtrlFrame) -> tuple[int, ...]:
    return frame.start_types if frame.opcode == OP_LOOP else frame.end_types


def _validate_limits(limits: Limits, max_allowed: int | None = None) -> None:
    if limits.min < 0:
        raise ValidationError("Limits min must be non-negative")
    if max_allowed is not None and limits.min > max_allowed:
        raise ValidationError(f"Limits min {limits.min} exceeds maximum {max_allowed}")
    if limits.max is not None:
        if max_allowed is not None and limits.max > max_allowed:
            raise ValidationError(f"Limits max {limits.max} exceeds maximum {max_allowed}")
        if limits.min > limits.max:
            raise ValidationError(f"Limits min {limits.min} > max {limits.max}")


def _validate_const_i32_expr(expr: tuple[Instr, ...]) -> None:
    if len(expr) != 2 or expr[0].opcode != OP_I32_CONST or expr[1].opcode != OP_END:
        raise ValidationError("Offset expression must be a constant i32.const expression")


def _resolve_blocktype(module: Module, bt: tuple[str, int]) -> tuple[tuple[int, ...], tuple[int, ...]]:
    kind, val = bt
    if kind == "empty":
        return (), ()
    if kind == "valtype":
        return (), (val,)
    if kind == "typeidx":
        if val < 0 or val >= len(module.types):
            raise ValidationError(f"Invalid block type index: {val}")
        ft = module.types[val]
        return ft.params, ft.results
    raise ValidationError(f"Invalid blocktype tag: {kind}")


def validate_module(module: Module) -> None:
    if len(module.funcs) != len(module.codes):
        raise ValidationError("Function section and code section counts must match")
    if len(module.tables) > 1:
        raise ValidationError("Multiple tables are not allowed in WebAssembly 1.0")
    if len(module.mems) > 1:
        raise ValidationError("Multiple memories are not allowed in WebAssembly 1.0")

    for t in module.tables:
        _validate_limits(t.limits, 0xFFFFFFFF)
    for m in module.mems:
        _validate_limits(m.limits, MAX_MEM_PAGES)

    for tidx in module.funcs:
        if tidx < 0 or tidx >= len(module.types):
            raise ValidationError(f"Invalid function type index: {tidx}")

    seen_exports: set[str] = set()
    for exp in module.exports:
        if exp.name in seen_exports:
            raise ValidationError(f"Duplicate export name: {exp.name!r}")
        seen_exports.add(exp.name)
        if exp.kind == EXPORT_FUNC:
            if exp.index >= len(module.funcs):
                raise ValidationError(f"Invalid exported func index: {exp.index}")
        elif exp.kind == EXPORT_TABLE:
            if exp.index >= len(module.tables):
                raise ValidationError(f"Invalid exported table index: {exp.index}")
        elif exp.kind == EXPORT_MEM:
            if exp.index >= len(module.mems):
                raise ValidationError(f"Invalid exported memory index: {exp.index}")
        else:
            raise ValidationError(f"Unsupported export kind: {exp.kind}")

    for el in module.elems:
        if el.table_idx >= len(module.tables):
            raise ValidationError(f"Unknown table index {el.table_idx} in element segment")
        _validate_const_i32_expr(el.offset_expr)
        for fidx in el.func_indices:
            if fidx >= len(module.funcs):
                raise ValidationError(f"Unknown function index {fidx} in element segment")

    for ds in module.datas:
        if ds.mem_idx >= len(module.mems):
            raise ValidationError(f"Unknown memory index {ds.mem_idx} in data segment")
        _validate_const_i32_expr(ds.offset_expr)

    for func_idx, fbody in enumerate(module.codes):
        ftype = module.types[module.funcs[func_idx]]
        _validate_func(module, ftype, fbody)


def _validate_func(module: Module, ftype: FuncType, fbody: FuncBody) -> None:
    locals_types: list[int] = list(ftype.params)
    for ld in fbody.locals:
        if ld.val_type not in (I32, I64):
            raise ValidationError(f"Invalid local value type: {ld.val_type:#x}")
        locals_types.extend([ld.val_type] * ld.count)

    val_stack: list[int | None] = []  # None == Unknown (polymorphic)
    ctrl_stack: list[_CtrlFrame] = [
        _CtrlFrame(opcode=OP_BLOCK, start_types=(), end_types=ftype.results, height=0, unreachable=False)
    ]

    def push_val(t: int | None) -> None:
        val_stack.append(t)

    def push_vals(types: tuple[int, ...] | list[int | None]) -> None:
        val_stack.extend(types)

    def pop_val() -> int | None:
        if not ctrl_stack:
            raise ValidationError("Control stack underflow")
        top = ctrl_stack[-1]
        if len(val_stack) == top.height:
            if top.unreachable:
                return None
            raise ValidationError("Type stack underflow")
        return val_stack.pop()

    def pop_val_expect(expect: int | None) -> int | None:
        actual = pop_val()
        if actual is not None and expect is not None and actual != expect:
            raise ValidationError(f"Type mismatch: expected {expect:#x}, got {actual:#x}")
        return expect if actual is None else actual

    def pop_vals(types: tuple[int, ...]) -> list[int | None]:
        out: list[int | None] = []
        for t in reversed(types):
            out.append(pop_val_expect(t))
        out.reverse()
        return out

    def mark_unreachable() -> None:
        top = ctrl_stack[-1]
        del val_stack[top.height :]
        top.unreachable = True

    def pop_ctrl() -> _CtrlFrame:
        if not ctrl_stack:
            raise ValidationError("Control stack underflow")
        frame = ctrl_stack[-1]
        pop_vals(frame.end_types)
        if len(val_stack) != frame.height:
            raise ValidationError("Type mismatch: leftover values on stack at block end")
        ctrl_stack.pop()
        return frame

    for ins in fbody.body:
        op = ins.opcode
        if op == OP_NOP:
            continue
        elif op == OP_UNREACHABLE:
            mark_unreachable()
        elif op == OP_DROP:
            pop_val()
        elif op == OP_SELECT:
            pop_val_expect(I32)
            t1 = pop_val()
            t2 = pop_val()
            if t1 is not None and t2 is not None and t1 != t2:
                raise ValidationError(f"select operand type mismatch: {t2:#x} vs {t1:#x}")
            push_val(t2 if t1 is None else t1)
        elif op == OP_LOCAL_GET:
            idx = ins.operands[0]
            if idx >= len(locals_types):
                raise ValidationError(f"Unknown local index: {idx}")
            push_val(locals_types[idx])
        elif op == OP_LOCAL_SET:
            idx = ins.operands[0]
            if idx >= len(locals_types):
                raise ValidationError(f"Unknown local index: {idx}")
            pop_val_expect(locals_types[idx])
        elif op == OP_LOCAL_TEE:
            idx = ins.operands[0]
            if idx >= len(locals_types):
                raise ValidationError(f"Unknown local index: {idx}")
            lt = locals_types[idx]
            pop_val_expect(lt)
            push_val(lt)
        elif op == OP_I32_CONST:
            push_val(I32)
        elif op == OP_I64_CONST:
            push_val(I64)
        elif op == OP_I32_EQZ:
            pop_val_expect(I32)
            push_val(I32)
        elif op == OP_I64_EQZ:
            pop_val_expect(I64)
            push_val(I32)
        elif op in _I32_UNARY:
            pop_val_expect(I32)
            push_val(I32)
        elif op in _I64_UNARY:
            pop_val_expect(I64)
            push_val(I64)
        elif op in _I32_BINOP:
            pop_val_expect(I32)
            pop_val_expect(I32)
            push_val(I32)
        elif op in _I64_BINOP:
            pop_val_expect(I64)
            pop_val_expect(I64)
            push_val(I64)
        elif op in _I32_RELOP:
            pop_val_expect(I32)
            pop_val_expect(I32)
            push_val(I32)
        elif op in _I64_RELOP:
            pop_val_expect(I64)
            pop_val_expect(I64)
            push_val(I32)
        elif op == OP_I32_WRAP_I64:
            pop_val_expect(I64)
            push_val(I32)
        elif op in (OP_I64_EXTEND_I32_S, OP_I64_EXTEND_I32_U):
            pop_val_expect(I32)
            push_val(I64)
        elif op in _LOAD_SPECS:
            if not module.mems:
                raise ValidationError("Unknown memory 0")
            val_t, max_align = _LOAD_SPECS[op]
            align = ins.operands[0]
            if align > max_align:
                raise ValidationError(f"Alignment {align} exceeds natural alignment {max_align}")
            pop_val_expect(I32)
            push_val(val_t)
        elif op in _STORE_SPECS:
            if not module.mems:
                raise ValidationError("Unknown memory 0")
            val_t, max_align = _STORE_SPECS[op]
            align = ins.operands[0]
            if align > max_align:
                raise ValidationError(f"Alignment {align} exceeds natural alignment {max_align}")
            pop_val_expect(val_t)
            pop_val_expect(I32)
        elif op == OP_MEMORY_SIZE:
            if not module.mems:
                raise ValidationError("Unknown memory 0")
            push_val(I32)
        elif op == OP_MEMORY_GROW:
            if not module.mems:
                raise ValidationError("Unknown memory 0")
            pop_val_expect(I32)
            push_val(I32)
        elif op in (OP_BLOCK, OP_LOOP):
            st, et = _resolve_blocktype(module, ins.operands[0])
            pop_vals(st)
            ctrl_stack.append(_CtrlFrame(op, st, et, len(val_stack), False))
            push_vals(st)
        elif op == OP_IF:
            st, et = _resolve_blocktype(module, ins.operands[0])
            pop_val_expect(I32)
            pop_vals(st)
            ctrl_stack.append(_CtrlFrame(OP_IF, st, et, len(val_stack), False))
            push_vals(st)
        elif op == OP_ELSE:
            frame = pop_ctrl()
            if frame.opcode != OP_IF:
                raise ValidationError("ELSE without matching IF")
            ctrl_stack.append(_CtrlFrame(OP_ELSE, frame.start_types, frame.end_types, len(val_stack), False))
            push_vals(frame.start_types)
        elif op == OP_END:
            frame = pop_ctrl()
            if frame.opcode == OP_IF and frame.start_types != frame.end_types:
                raise ValidationError("IF without ELSE must preserve stack type")
            push_vals(frame.end_types)
        elif op == OP_BR:
            depth = ins.operands[0]
            if depth >= len(ctrl_stack):
                raise ValidationError(f"Unknown label depth: {depth}")
            lt = _label_types(ctrl_stack[-1 - depth])
            pop_vals(lt)
            mark_unreachable()
        elif op == OP_BR_IF:
            depth = ins.operands[0]
            if depth >= len(ctrl_stack):
                raise ValidationError(f"Unknown label depth: {depth}")
            pop_val_expect(I32)
            lt = _label_types(ctrl_stack[-1 - depth])
            pop_vals(lt)
            push_vals(lt)
        elif op == OP_BR_TABLE:
            targets, default = ins.operands
            if default >= len(ctrl_stack):
                raise ValidationError(f"Unknown default label depth in br_table: {default}")
            default_lt = _label_types(ctrl_stack[-1 - default])
            pop_val_expect(I32)
            for t in targets:
                if t >= len(ctrl_stack):
                    raise ValidationError(f"Unknown target label depth in br_table: {t}")
                t_lt = _label_types(ctrl_stack[-1 - t])
                if t_lt != default_lt:
                    raise ValidationError("br_table target label types must match")
            pop_vals(default_lt)
            mark_unreachable()
        elif op == OP_RETURN:
            pop_vals(ftype.results)
            mark_unreachable()
        elif op == OP_CALL:
            cidx = ins.operands[0]
            if cidx >= len(module.funcs):
                raise ValidationError(f"Unknown function index: {cidx}")
            ct = module.types[module.funcs[cidx]]
            pop_vals(ct.params)
            push_vals(ct.results)
        elif op == OP_CALL_INDIRECT:
            if not module.tables:
                raise ValidationError("Unknown table 0")
            tidx = ins.operands[0]
            if tidx >= len(module.types):
                raise ValidationError(f"Unknown type index in call_indirect: {tidx}")
            ct = module.types[tidx]
            pop_val_expect(I32)
            pop_vals(ct.params)
            push_vals(ct.results)
        else:
            raise ValidationError(f"Unsupported opcode in validator: {op:#x}")

    if ctrl_stack:
        raise ValidationError("Unclosed control block at end of function")
EOF

cat <<'EOF' > wasmvm/interp.py
"""Bounds-checked WebAssembly 1.0 subset interpreter."""

from __future__ import annotations

import struct
from dataclasses import dataclass

from .decoder import decode_module
from .types import (
    EXPORT_FUNC,
    I32,
    I64,
    MAX_MEM_PAGES,
    OP_BLOCK,
    OP_BR,
    OP_BR_IF,
    OP_BR_TABLE,
    OP_CALL,
    OP_CALL_INDIRECT,
    OP_DROP,
    OP_ELSE,
    OP_END,
    OP_I32_ADD,
    OP_I32_AND,
    OP_I32_CLZ,
    OP_I32_CONST,
    OP_I32_CTZ,
    OP_I32_DIV_S,
    OP_I32_DIV_U,
    OP_I32_EQ,
    OP_I32_EQZ,
    OP_I32_GE_S,
    OP_I32_GE_U,
    OP_I32_GT_S,
    OP_I32_GT_U,
    OP_I32_LE_S,
    OP_I32_LE_U,
    OP_I32_LOAD,
    OP_I32_LOAD8_S,
    OP_I32_LOAD8_U,
    OP_I32_LOAD16_S,
    OP_I32_LOAD16_U,
    OP_I32_LT_S,
    OP_I32_LT_U,
    OP_I32_MUL,
    OP_I32_NE,
    OP_I32_OR,
    OP_I32_POPCNT,
    OP_I32_REM_S,
    OP_I32_REM_U,
    OP_I32_ROTL,
    OP_I32_ROTR,
    OP_I32_SHL,
    OP_I32_SHR_S,
    OP_I32_SHR_U,
    OP_I32_STORE,
    OP_I32_STORE8,
    OP_I32_STORE16,
    OP_I32_SUB,
    OP_I32_WRAP_I64,
    OP_I32_XOR,
    OP_I64_ADD,
    OP_I64_AND,
    OP_I64_CLZ,
    OP_I64_CONST,
    OP_I64_CTZ,
    OP_I64_DIV_S,
    OP_I64_DIV_U,
    OP_I64_EQ,
    OP_I64_EQZ,
    OP_I64_EXTEND_I32_S,
    OP_I64_EXTEND_I32_U,
    OP_I64_GE_S,
    OP_I64_GE_U,
    OP_I64_GT_S,
    OP_I64_GT_U,
    OP_I64_LE_S,
    OP_I64_LE_U,
    OP_I64_LOAD,
    OP_I64_LOAD8_S,
    OP_I64_LOAD8_U,
    OP_I64_LOAD16_S,
    OP_I64_LOAD16_U,
    OP_I64_LOAD32_S,
    OP_I64_LOAD32_U,
    OP_I64_LT_S,
    OP_I64_LT_U,
    OP_I64_MUL,
    OP_I64_NE,
    OP_I64_OR,
    OP_I64_POPCNT,
    OP_I64_REM_S,
    OP_I64_REM_U,
    OP_I64_ROTL,
    OP_I64_ROTR,
    OP_I64_SHL,
    OP_I64_SHR_S,
    OP_I64_SHR_U,
    OP_I64_STORE,
    OP_I64_STORE8,
    OP_I64_STORE16,
    OP_I64_STORE32,
    OP_I64_SUB,
    OP_I64_XOR,
    OP_IF,
    OP_LOCAL_GET,
    OP_LOCAL_SET,
    OP_LOCAL_TEE,
    OP_LOOP,
    OP_MEMORY_GROW,
    OP_MEMORY_SIZE,
    OP_NOP,
    OP_RETURN,
    OP_SELECT,
    OP_UNREACHABLE,
    PAGE_SIZE,
    Instr,
    Module,
    Trap,
    WasmError,
    clz_bits,
    ctz_bits,
    popcnt_bits,
    rotl_bits,
    rotr_bits,
    s32,
    s64,
    trunc_div_s,
    trunc_rem_s,
    u32,
    u64,
)
from .validator import validate_module

_HARD_MAX_PAGES = 2048
_MAX_CALL_DEPTH = 1000

_LOAD_FMTS: dict[int, tuple[str, int, bool]] = {
    # op: (struct_fmt, byte_width, is_i32_result)
    OP_I32_LOAD: ("<i", 4, True),
    OP_I64_LOAD: ("<q", 8, False),
    OP_I32_LOAD8_S: ("<b", 1, True),
    OP_I32_LOAD8_U: ("<B", 1, True),
    OP_I32_LOAD16_S: ("<h", 2, True),
    OP_I32_LOAD16_U: ("<H", 2, True),
    OP_I64_LOAD8_S: ("<b", 1, False),
    OP_I64_LOAD8_U: ("<B", 1, False),
    OP_I64_LOAD16_S: ("<h", 2, False),
    OP_I64_LOAD16_U: ("<H", 2, False),
    OP_I64_LOAD32_S: ("<i", 4, False),
    OP_I64_LOAD32_U: ("<I", 4, False),
}

_STORE_FMTS: dict[int, tuple[str, int, int]] = {
    # op: (struct_fmt, byte_width, mask)
    OP_I32_STORE: ("<I", 4, 0xFFFFFFFF),
    OP_I64_STORE: ("<Q", 8, 0xFFFFFFFFFFFFFFFF),
    OP_I32_STORE8: ("<B", 1, 0xFF),
    OP_I32_STORE16: ("<H", 2, 0xFFFF),
    OP_I64_STORE8: ("<B", 1, 0xFF),
    OP_I64_STORE16: ("<H", 2, 0xFFFF),
    OP_I64_STORE32: ("<I", 4, 0xFFFFFFFF),
}


class Memory:
    def __init__(self, initial_pages: int = 0, max_pages: int | None = None) -> None:
        if initial_pages > _HARD_MAX_PAGES:
            raise Trap("memory allocation exceeds host limit")
        self.data = bytearray(initial_pages * PAGE_SIZE)
        self.max_pages = max_pages if max_pages is not None else MAX_MEM_PAGES

    @property
    def pages(self) -> int:
        return len(self.data) // PAGE_SIZE

    def _check_bounds(self, ea: int, size: int) -> None:
        if ea < 0 or size < 0 or ea + size > len(self.data):
            raise Trap("out of bounds memory access")

    def read(self, offset: int, length: int) -> bytes:
        self._check_bounds(offset, length)
        return bytes(self.data[offset : offset + length])

    def write(self, offset: int, data: bytes) -> None:
        self._check_bounds(offset, len(data))
        self.data[offset : offset + len(data)] = data

    def grow(self, delta: int) -> int:
        d = u32(delta)
        old_pages = self.pages
        new_pages = old_pages + d
        if new_pages > self.max_pages or new_pages > _HARD_MAX_PAGES:
            return -1
        self.data.extend(b"\x00" * (d * PAGE_SIZE))
        return old_pages


class Table:
    def __init__(self, size: int = 0, max_size: int | None = None) -> None:
        self.elements: list[int | None] = [None] * size
        self.max_size = max_size


@dataclass
class _Ctrl:
    opcode: int
    start_pc: int
    end_pc: int
    else_pc: int | None
    stack_height: int
    start_arity: int
    end_arity: int


class Instance:
    def __init__(self, module: Module) -> None:
        self.module = module
        self.memory: Memory | None = None
        self.table: Table | None = None
        if module.mems:
            lim = module.mems[0].limits
            self.memory = Memory(lim.min, lim.max)
        if module.tables:
            lim = module.tables[0].limits
            self.table = Table(lim.min, lim.max)

        # Initialize element segments
        for el in module.elems:
            if self.table is None:
                raise Trap("out of bounds table access")
            offset = u32(el.offset_expr[0].operands[0])
            if offset + len(el.func_indices) > len(self.table.elements):
                raise Trap("out of bounds table access")
            for i, fidx in enumerate(el.func_indices):
                self.table.elements[offset + i] = fidx

        # Initialize data segments
        for ds in module.datas:
            if self.memory is None:
                raise Trap("out of bounds memory access")
            offset = u32(ds.offset_expr[0].operands[0])
            self.memory.write(offset, ds.data)

        self._exports = {e.name: e for e in module.exports if e.kind == EXPORT_FUNC}
        self._jumps = [self._build_jumps(fb.body) for fb in module.codes]

    def _build_jumps(self, body: tuple[Instr, ...]) -> tuple[dict[int, int], dict[int, int]]:
        stack: list[int] = []
        end_map: dict[int, int] = {}
        else_map: dict[int, int] = {}
        for pc, ins in enumerate(body):
            if ins.opcode in (OP_BLOCK, OP_LOOP, OP_IF):
                stack.append(pc)
            elif ins.opcode == OP_ELSE:
                else_map[stack[-1]] = pc
            elif ins.opcode == OP_END and stack:
                end_map[stack.pop()] = pc
        return end_map, else_map

    def _block_arities(self, bt: tuple[str, int]) -> tuple[int, int]:
        kind, val = bt
        if kind == "empty":
            return 0, 0
        if kind == "valtype":
            return 0, 1
        ft = self.module.types[val]
        return len(ft.params), len(ft.results)

    def read_memory(self, offset: int, length: int) -> bytes:
        if self.memory is None:
            raise Trap("No memory")
        return self.memory.read(offset, length)

    def write_memory(self, offset: int, data: bytes) -> None:
        if self.memory is None:
            raise Trap("No memory")
        self.memory.write(offset, data)

    def memory_size(self) -> int:
        if self.memory is None:
            raise Trap("No memory")
        return self.memory.pages

    def call(self, name: str, *args: int) -> int | tuple[int, ...] | None:
        exp = self._exports.get(name)
        if exp is None:
            raise WasmError(f"Unknown exported function: {name}")
        res = self._invoke(exp.index, list(args), depth=0)
        if len(res) == 0:
            return None
        if len(res) == 1:
            return res[0]
        return tuple(res)

    def _invoke(self, func_idx: int, args: list[int], depth: int) -> list[int]:
        if depth > _MAX_CALL_DEPTH:
            raise Trap("call stack exhausted")
        ftype = self.module.types[self.module.funcs[func_idx]]
        fbody = self.module.codes[func_idx]
        if len(args) != len(ftype.params):
            raise WasmError(f"Expected {len(ftype.params)} arguments, got {len(args)}")

        locals_arr = [s32(a) if t == I32 else s64(a) for a, t in zip(args, ftype.params)]
        for ld in fbody.locals:
            locals_arr.extend([0] * ld.count)

        body = fbody.body
        end_map, else_map = self._jumps[func_idx]
        stack: list[int] = []
        ctrl: list[_Ctrl] = [_Ctrl(OP_BLOCK, -1, len(body) - 1, None, 0, 0, len(ftype.results))]
        pc = 0

        def do_branch(branch_depth: int) -> int | list[int]:
            target_idx = len(ctrl) - 1 - branch_depth
            target = ctrl[target_idx]
            if target.opcode == OP_LOOP:
                arity = target.start_arity
                vals = stack[-arity:] if arity else []
                del ctrl[target_idx + 1 :]
                del stack[target.stack_height :]
                stack.extend(vals)
                return target.start_pc + 1
            arity = target.end_arity
            vals = stack[-arity:] if arity else []
            del ctrl[target_idx:]
            del stack[target.stack_height :]
            stack.extend(vals)
            if not ctrl:
                return vals
            return target.end_pc + 1

        while pc < len(body):
            ins = body[pc]
            op = ins.opcode
            if op == OP_NOP:
                pc += 1
            elif op == OP_UNREACHABLE:
                raise Trap("unreachable")
            elif op == OP_DROP:
                stack.pop()
                pc += 1
            elif op == OP_SELECT:
                cond = stack.pop()
                v2 = stack.pop()
                v1 = stack.pop()
                stack.append(v1 if cond != 0 else v2)
                pc += 1
            elif op == OP_I32_CONST:
                stack.append(s32(ins.operands[0]))
                pc += 1
            elif op == OP_I64_CONST:
                stack.append(s64(ins.operands[0]))
                pc += 1
            elif op == OP_LOCAL_GET:
                stack.append(locals_arr[ins.operands[0]])
                pc += 1
            elif op == OP_LOCAL_SET:
                locals_arr[ins.operands[0]] = stack.pop()
                pc += 1
            elif op == OP_LOCAL_TEE:
                locals_arr[ins.operands[0]] = stack[-1]
                pc += 1
            # i32 comparisons
            elif op == OP_I32_EQZ:
                stack.append(1 if s32(stack.pop()) == 0 else 0)
                pc += 1
            elif op == OP_I32_EQ:
                b, a = stack.pop(), stack.pop()
                stack.append(1 if s32(a) == s32(b) else 0)
                pc += 1
            elif op == OP_I32_NE:
                b, a = stack.pop(), stack.pop()
                stack.append(1 if s32(a) != s32(b) else 0)
                pc += 1
            elif op == OP_I32_LT_S:
                b, a = stack.pop(), stack.pop()
                stack.append(1 if s32(a) < s32(b) else 0)
                pc += 1
            elif op == OP_I32_LT_U:
                b, a = stack.pop(), stack.pop()
                stack.append(1 if u32(a) < u32(b) else 0)
                pc += 1
            elif op == OP_I32_GT_S:
                b, a = stack.pop(), stack.pop()
                stack.append(1 if s32(a) > s32(b) else 0)
                pc += 1
            elif op == OP_I32_GT_U:
                b, a = stack.pop(), stack.pop()
                stack.append(1 if u32(a) > u32(b) else 0)
                pc += 1
            elif op == OP_I32_LE_S:
                b, a = stack.pop(), stack.pop()
                stack.append(1 if s32(a) <= s32(b) else 0)
                pc += 1
            elif op == OP_I32_LE_U:
                b, a = stack.pop(), stack.pop()
                stack.append(1 if u32(a) <= u32(b) else 0)
                pc += 1
            elif op == OP_I32_GE_S:
                b, a = stack.pop(), stack.pop()
                stack.append(1 if s32(a) >= s32(b) else 0)
                pc += 1
            elif op == OP_I32_GE_U:
                b, a = stack.pop(), stack.pop()
                stack.append(1 if u32(a) >= u32(b) else 0)
                pc += 1
            # i64 comparisons
            elif op == OP_I64_EQZ:
                stack.append(1 if s64(stack.pop()) == 0 else 0)
                pc += 1
            elif op == OP_I64_EQ:
                b, a = stack.pop(), stack.pop()
                stack.append(1 if s64(a) == s64(b) else 0)
                pc += 1
            elif op == OP_I64_NE:
                b, a = stack.pop(), stack.pop()
                stack.append(1 if s64(a) != s64(b) else 0)
                pc += 1
            elif op == OP_I64_LT_S:
                b, a = stack.pop(), stack.pop()
                stack.append(1 if s64(a) < s64(b) else 0)
                pc += 1
            elif op == OP_I64_LT_U:
                b, a = stack.pop(), stack.pop()
                stack.append(1 if u64(a) < u64(b) else 0)
                pc += 1
            elif op == OP_I64_GT_S:
                b, a = stack.pop(), stack.pop()
                stack.append(1 if s64(a) > s64(b) else 0)
                pc += 1
            elif op == OP_I64_GT_U:
                b, a = stack.pop(), stack.pop()
                stack.append(1 if u64(a) > u64(b) else 0)
                pc += 1
            elif op == OP_I64_LE_S:
                b, a = stack.pop(), stack.pop()
                stack.append(1 if s64(a) <= s64(b) else 0)
                pc += 1
            elif op == OP_I64_LE_U:
                b, a = stack.pop(), stack.pop()
                stack.append(1 if u64(a) <= u64(b) else 0)
                pc += 1
            elif op == OP_I64_GE_S:
                b, a = stack.pop(), stack.pop()
                stack.append(1 if s64(a) >= s64(b) else 0)
                pc += 1
            elif op == OP_I64_GE_U:
                b, a = stack.pop(), stack.pop()
                stack.append(1 if u64(a) >= u64(b) else 0)
                pc += 1
            # i32 numeric
            elif op == OP_I32_CLZ:
                stack.append(clz_bits(stack.pop(), 32))
                pc += 1
            elif op == OP_I32_CTZ:
                stack.append(ctz_bits(stack.pop(), 32))
                pc += 1
            elif op == OP_I32_POPCNT:
                stack.append(popcnt_bits(stack.pop(), 32))
                pc += 1
            elif op == OP_I32_ADD:
                b, a = stack.pop(), stack.pop()
                stack.append(s32(a + b))
                pc += 1
            elif op == OP_I32_SUB:
                b, a = stack.pop(), stack.pop()
                stack.append(s32(a - b))
                pc += 1
            elif op == OP_I32_MUL:
                b, a = stack.pop(), stack.pop()
                stack.append(s32(a * b))
                pc += 1
            elif op == OP_I32_DIV_S:
                b, a = stack.pop(), stack.pop()
                stack.append(s32(trunc_div_s(s32(a), s32(b), 32)))
                pc += 1
            elif op == OP_I32_DIV_U:
                b, a = stack.pop(), stack.pop()
                ub = u32(b)
                if ub == 0:
                    raise Trap("integer divide by zero")
                stack.append(s32(u32(a) // ub))
                pc += 1
            elif op == OP_I32_REM_S:
                b, a = stack.pop(), stack.pop()
                stack.append(s32(trunc_rem_s(s32(a), s32(b), 32)))
                pc += 1
            elif op == OP_I32_REM_U:
                b, a = stack.pop(), stack.pop()
                ub = u32(b)
                if ub == 0:
                    raise Trap("integer divide by zero")
                stack.append(s32(u32(a) % ub))
                pc += 1
            elif op == OP_I32_AND:
                b, a = stack.pop(), stack.pop()
                stack.append(s32(a & b))
                pc += 1
            elif op == OP_I32_OR:
                b, a = stack.pop(), stack.pop()
                stack.append(s32(a | b))
                pc += 1
            elif op == OP_I32_XOR:
                b, a = stack.pop(), stack.pop()
                stack.append(s32(a ^ b))
                pc += 1
            elif op == OP_I32_SHL:
                b, a = stack.pop(), stack.pop()
                stack.append(s32(u32(a) << (b & 31)))
                pc += 1
            elif op == OP_I32_SHR_S:
                b, a = stack.pop(), stack.pop()
                stack.append(s32(s32(a) >> (b & 31)))
                pc += 1
            elif op == OP_I32_SHR_U:
                b, a = stack.pop(), stack.pop()
                stack.append(s32(u32(a) >> (b & 31)))
                pc += 1
            elif op == OP_I32_ROTL:
                b, a = stack.pop(), stack.pop()
                stack.append(s32(rotl_bits(a, b, 32)))
                pc += 1
            elif op == OP_I32_ROTR:
                b, a = stack.pop(), stack.pop()
                stack.append(s32(rotr_bits(a, b, 32)))
                pc += 1
            # i64 numeric
            elif op == OP_I64_CLZ:
                stack.append(clz_bits(stack.pop(), 64))
                pc += 1
            elif op == OP_I64_CTZ:
                stack.append(ctz_bits(stack.pop(), 64))
                pc += 1
            elif op == OP_I64_POPCNT:
                stack.append(popcnt_bits(stack.pop(), 64))
                pc += 1
            elif op == OP_I64_ADD:
                b, a = stack.pop(), stack.pop()
                stack.append(s64(a + b))
                pc += 1
            elif op == OP_I64_SUB:
                b, a = stack.pop(), stack.pop()
                stack.append(s64(a - b))
                pc += 1
            elif op == OP_I64_MUL:
                b, a = stack.pop(), stack.pop()
                stack.append(s64(a * b))
                pc += 1
            elif op == OP_I64_DIV_S:
                b, a = stack.pop(), stack.pop()
                stack.append(s64(trunc_div_s(s64(a), s64(b), 64)))
                pc += 1
            elif op == OP_I64_DIV_U:
                b, a = stack.pop(), stack.pop()
                ub = u64(b)
                if ub == 0:
                    raise Trap("integer divide by zero")
                stack.append(s64(u64(a) // ub))
                pc += 1
            elif op == OP_I64_REM_S:
                b, a = stack.pop(), stack.pop()
                stack.append(s64(trunc_rem_s(s64(a), s64(b), 64)))
                pc += 1
            elif op == OP_I64_REM_U:
                b, a = stack.pop(), stack.pop()
                ub = u64(b)
                if ub == 0:
                    raise Trap("integer divide by zero")
                stack.append(s64(u64(a) % ub))
                pc += 1
            elif op == OP_I64_AND:
                b, a = stack.pop(), stack.pop()
                stack.append(s64(a & b))
                pc += 1
            elif op == OP_I64_OR:
                b, a = stack.pop(), stack.pop()
                stack.append(s64(a | b))
                pc += 1
            elif op == OP_I64_XOR:
                b, a = stack.pop(), stack.pop()
                stack.append(s64(a ^ b))
                pc += 1
            elif op == OP_I64_SHL:
                b, a = stack.pop(), stack.pop()
                stack.append(s64(u64(a) << (b & 63)))
                pc += 1
            elif op == OP_I64_SHR_S:
                b, a = stack.pop(), stack.pop()
                stack.append(s64(s64(a) >> (b & 63)))
                pc += 1
            elif op == OP_I64_SHR_U:
                b, a = stack.pop(), stack.pop()
                stack.append(s64(u64(a) >> (b & 63)))
                pc += 1
            elif op == OP_I64_ROTL:
                b, a = stack.pop(), stack.pop()
                stack.append(s64(rotl_bits(a, b, 64)))
                pc += 1
            elif op == OP_I64_ROTR:
                b, a = stack.pop(), stack.pop()
                stack.append(s64(rotr_bits(a, b, 64)))
                pc += 1
            # Conversions
            elif op == OP_I32_WRAP_I64:
                stack.append(s32(stack.pop()))
                pc += 1
            elif op == OP_I64_EXTEND_I32_S:
                stack.append(s32(stack.pop()))
                pc += 1
            elif op == OP_I64_EXTEND_I32_U:
                stack.append(u32(stack.pop()))
                pc += 1
            # Memory ops
            elif op in _LOAD_FMTS:
                assert self.memory is not None
                fmt, width, is_i32 = _LOAD_FMTS[op]
                offset = ins.operands[1]
                base = u32(stack.pop())
                # Unbounded mathematical integer effective address (NO 32-bit wrap!)
                ea = base + u32(offset)
                self.memory._check_bounds(ea, width)
                val = struct.unpack_from(fmt, self.memory.data, ea)[0]
                stack.append(s32(val) if is_i32 else s64(val))
                pc += 1
            elif op in _STORE_FMTS:
                assert self.memory is not None
                fmt, width, mask = _STORE_FMTS[op]
                offset = ins.operands[1]
                val = stack.pop()
                base = u32(stack.pop())
                ea = base + u32(offset)
                self.memory._check_bounds(ea, width)
                struct.pack_into(fmt, self.memory.data, ea, val & mask)
                pc += 1
            elif op == OP_MEMORY_SIZE:
                assert self.memory is not None
                stack.append(self.memory.pages)
                pc += 1
            elif op == OP_MEMORY_GROW:
                assert self.memory is not None
                delta = stack.pop()
                stack.append(self.memory.grow(delta))
                pc += 1
            # Control flow
            elif op in (OP_BLOCK, OP_LOOP):
                sa, ea_arity = self._block_arities(ins.operands[0])
                ctrl.append(_Ctrl(op, pc, end_map[pc], None, len(stack) - sa, sa, ea_arity))
                pc += 1
            elif op == OP_IF:
                cond = stack.pop()
                sa, ea_arity = self._block_arities(ins.operands[0])
                ep = else_map.get(pc)
                endp = end_map[pc]
                ctrl.append(_Ctrl(op, pc, endp, ep, len(stack) - sa, sa, ea_arity))
                if cond != 0:
                    pc += 1
                elif ep is not None:
                    pc = ep + 1
                else:
                    ctrl.pop()
                    pc = endp + 1
            elif op == OP_ELSE:
                frame = ctrl.pop()
                pc = frame.end_pc + 1
            elif op == OP_END:
                frame = ctrl.pop()
                pc += 1
                if not ctrl:
                    return stack[-frame.end_arity :] if frame.end_arity else []
            elif op == OP_BR:
                nxt = do_branch(ins.operands[0])
                if isinstance(nxt, list):
                    return nxt
                pc = nxt
            elif op == OP_BR_IF:
                cond = stack.pop()
                if cond != 0:
                    nxt = do_branch(ins.operands[0])
                    if isinstance(nxt, list):
                        return nxt
                    pc = nxt
                else:
                    pc += 1
            elif op == OP_BR_TABLE:
                targets, default = ins.operands
                idx = u32(stack.pop())
                target = targets[idx] if idx < len(targets) else default
                nxt = do_branch(target)
                if isinstance(nxt, list):
                    return nxt
                pc = nxt
            elif op == OP_RETURN:
                arity = len(ftype.results)
                return stack[-arity:] if arity else []
            elif op == OP_CALL:
                cidx = ins.operands[0]
                ct = self.module.types[self.module.funcs[cidx]]
                np = len(ct.params)
                cargs = stack[-np:] if np else []
                if np:
                    del stack[-np:]
                stack.extend(self._invoke(cidx, cargs, depth + 1))
                pc += 1
            elif op == OP_CALL_INDIRECT:
                assert self.table is not None
                tidx = ins.operands[0]
                expected_type = self.module.types[tidx]
                elem_idx = u32(stack.pop())
                if elem_idx >= len(self.table.elements):
                    raise Trap("undefined element")
                cidx = self.table.elements[elem_idx]
                if cidx is None:
                    raise Trap("uninitialized element")
                actual_type = self.module.types[self.module.funcs[cidx]]
                if actual_type != expected_type:
                    raise Trap("indirect call type mismatch")
                np = len(expected_type.params)
                cargs = stack[-np:] if np else []
                if np:
                    del stack[-np:]
                stack.extend(self._invoke(cidx, cargs, depth + 1))
                pc += 1
            else:
                raise Trap(f"Unsupported opcode: {op:#x}")

        return stack[-len(ftype.results) :] if ftype.results else []


def instantiate(module: Module) -> Instance:
    return Instance(module)


def load(data: bytes) -> Instance:
    mod = decode_module(data)
    validate_module(mod)
    return instantiate(mod)
EOF
