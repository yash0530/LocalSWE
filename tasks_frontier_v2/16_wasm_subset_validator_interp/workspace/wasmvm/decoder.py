"""Starter WebAssembly binary decoder."""

from __future__ import annotations

from .types import (
    I32,
    I64,
    OP_BLOCK,
    OP_BR,
    OP_BR_IF,
    OP_CALL,
    OP_ELSE,
    OP_END,
    OP_I32_ADD,
    OP_I32_CONST,
    OP_I32_EQZ,
    OP_I32_GE_S,
    OP_I32_GT_S,
    OP_I32_LE_S,
    OP_I32_LT_S,
    OP_I32_MUL,
    OP_I32_SUB,
    OP_IF,
    OP_LOCAL_GET,
    OP_LOCAL_SET,
    OP_LOCAL_TEE,
    OP_LOOP,
    OP_NOP,
    OP_RETURN,
    SEC_CODE,
    SEC_CUSTOM,
    SEC_EXPORT,
    SEC_FUNCTION,
    SEC_TYPE,
    VOID,
    DecodeError,
    Export,
    FuncBody,
    FuncType,
    Instr,
    LocalDecl,
    Module,
)


class _Reader:
    def __init__(self, data: bytes) -> None:
        self.data = data
        self.pos = 0

    def read_byte(self) -> int:
        if self.pos >= len(self.data):
            raise DecodeError("Unexpected EOF")
        b = self.data[self.pos]
        self.pos += 1
        return b

    def read_bytes(self, n: int) -> bytes:
        if self.pos + n > len(self.data):
            raise DecodeError("Unexpected EOF")
        out = self.data[self.pos : self.pos + n]
        self.pos += n
        return out

    def read_u32(self) -> int:
        result = 0
        shift = 0
        while True:
            b = self.read_byte()
            result |= (b & 0x7F) << shift
            if (b & 0x80) == 0:
                return result
            shift += 7

    def read_s32(self) -> int:
        result = 0
        shift = 0
        while True:
            b = self.read_byte()
            result |= (b & 0x7F) << shift
            shift += 7
            if (b & 0x80) == 0:
                if shift < 32 and (b & 0x40):
                    result |= -(1 << shift)
                return result


def decode_module(data: bytes) -> Module:
    r = _Reader(data)
    if r.read_bytes(4) != b"\x00asm":
        raise DecodeError("Bad magic header")
    if r.read_bytes(4) != b"\x01\x00\x00\x00":
        raise DecodeError("Unsupported wasm version")

    types: list[FuncType] = []
    funcs: list[int] = []
    exports: list[Export] = []
    codes: list[FuncBody] = []

    while r.pos < len(r.data):
        sec_id = r.read_byte()
        sec_size = r.read_u32()
        end_pos = r.pos + sec_size
        if sec_id == SEC_CUSTOM:
            r.pos = end_pos
        elif sec_id == SEC_TYPE:
            count = r.read_u32()
            for _ in range(count):
                tag = r.read_byte()
                if tag != 0x60:
                    raise DecodeError("Expected functype 0x60")
                pn = r.read_u32()
                params = tuple(r.read_byte() for _ in range(pn))
                rn = r.read_u32()
                results = tuple(r.read_byte() for _ in range(rn))
                types.append(FuncType(params, results))
        elif sec_id == SEC_FUNCTION:
            count = r.read_u32()
            funcs.extend(r.read_u32() for _ in range(count))
        elif sec_id == SEC_EXPORT:
            count = r.read_u32()
            for _ in range(count):
                nlen = r.read_u32()
                name = r.read_bytes(nlen).decode("utf-8")
                kind = r.read_byte()
                idx = r.read_u32()
                exports.append(Export(name, kind, idx))
        elif sec_id == SEC_CODE:
            count = r.read_u32()
            for _ in range(count):
                bsize = r.read_u32()
                bend = r.pos + bsize
                lcount = r.read_u32()
                locals_list = [LocalDecl(r.read_u32(), r.read_byte()) for _ in range(lcount)]
                instrs: list[Instr] = []
                while r.pos < bend:
                    op = r.read_byte()
                    if op in (OP_BLOCK, OP_LOOP, OP_IF):
                        bt = r.read_byte()
                        if bt not in (VOID, I32, I64):
                            raise DecodeError(f"Unsupported blocktype {bt:#x}")
                        instrs.append(Instr(op, (bt,)))
                    elif op in (OP_BR, OP_BR_IF, OP_CALL, OP_LOCAL_GET, OP_LOCAL_SET, OP_LOCAL_TEE):
                        instrs.append(Instr(op, (r.read_u32(),)))
                    elif op == OP_I32_CONST:
                        instrs.append(Instr(op, (r.read_s32(),)))
                    elif op in (
                        OP_NOP, OP_ELSE, OP_END, OP_RETURN,
                        OP_I32_ADD, OP_I32_SUB, OP_I32_MUL,
                        OP_I32_EQZ, OP_I32_LT_S, OP_I32_GT_S, OP_I32_LE_S, OP_I32_GE_S,
                    ):
                        instrs.append(Instr(op))
                    else:
                        raise DecodeError(f"Unsupported opcode {op:#x}")
                codes.append(FuncBody(tuple(locals_list), tuple(instrs)))
        else:
            raise DecodeError(f"Unsupported section {sec_id}")

    return Module(
        types=tuple(types),
        funcs=tuple(funcs),
        exports=tuple(exports),
        codes=tuple(codes),
    )
