"""Starter WebAssembly interpreter (basic integer & structured control flow)."""

from __future__ import annotations

from dataclasses import dataclass

from .decoder import decode_module
from .types import (
    EXPORT_FUNC,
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
    PAGE_SIZE,
    VOID,
    Instr,
    Module,
    Trap,
    WasmError,
    s32,
)
from .validator import validate_module


class Memory:
    def __init__(self, initial_pages: int = 0, max_pages: int | None = None) -> None:
        self.data = bytearray(initial_pages * PAGE_SIZE)
        self.max_pages = max_pages

    @property
    def pages(self) -> int:
        return len(self.data) // PAGE_SIZE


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
    arity: int


class Instance:
    def __init__(self, module: Module) -> None:
        self.module = module
        self.memory: Memory | None = None
        self.table: Table | None = None
        self._exports = {e.name: e for e in module.exports if e.kind == EXPORT_FUNC}
        self._jumps = [self._build_jumps(fb.body) for fb in module.codes]

    def _build_jumps(self, body: tuple[Instr, ...]) -> tuple[dict[int, int], dict[int, int]]:
        stack: list[tuple[int, int]] = []
        end_map: dict[int, int] = {}
        else_map: dict[int, int] = {}
        for pc, ins in enumerate(body):
            if ins.opcode in (OP_BLOCK, OP_LOOP, OP_IF):
                stack.append((pc, ins.opcode))
            elif ins.opcode == OP_ELSE:
                if_pc, _ = stack[-1]
                else_map[if_pc] = pc
            elif ins.opcode == OP_END and stack:
                start_pc, _ = stack.pop()
                end_map[start_pc] = pc
        return end_map, else_map

    def call(self, name: str, *args: int) -> int | tuple[int, ...] | None:
        exp = self._exports.get(name)
        if exp is None:
            raise WasmError(f"Unknown exported function: {name}")
        res = self._invoke(exp.index, list(args))
        if len(res) == 0:
            return None
        if len(res) == 1:
            return res[0]
        return tuple(res)

    def _invoke(self, func_idx: int, args: list[int]) -> list[int]:
        ftype = self.module.types[self.module.funcs[func_idx]]
        fbody = self.module.codes[func_idx]
        if len(args) != len(ftype.params):
            raise WasmError("Argument count mismatch")
        locals_arr = [s32(a) for a in args]
        for ld in fbody.locals:
            locals_arr.extend([0] * ld.count)
        body = fbody.body
        end_map, else_map = self._jumps[func_idx]
        stack: list[int] = []
        ctrl: list[_Ctrl] = [_Ctrl(OP_BLOCK, -1, len(body) - 1, None, 0, len(ftype.results))]
        pc = 0
        while pc < len(body):
            ins = body[pc]
            op = ins.opcode
            if op == OP_NOP:
                pc += 1
            elif op == OP_I32_CONST:
                stack.append(s32(ins.operands[0]))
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
            elif op == OP_I32_EQZ:
                stack.append(1 if stack.pop() == 0 else 0)
                pc += 1
            elif op == OP_I32_LT_S:
                b, a = stack.pop(), stack.pop()
                stack.append(1 if a < b else 0)
                pc += 1
            elif op == OP_I32_GT_S:
                b, a = stack.pop(), stack.pop()
                stack.append(1 if a > b else 0)
                pc += 1
            elif op == OP_I32_LE_S:
                b, a = stack.pop(), stack.pop()
                stack.append(1 if a <= b else 0)
                pc += 1
            elif op == OP_I32_GE_S:
                b, a = stack.pop(), stack.pop()
                stack.append(1 if a >= b else 0)
                pc += 1
            elif op in (OP_BLOCK, OP_LOOP):
                bt = ins.operands[0]
                arity = 0 if bt == VOID else 1
                ctrl.append(_Ctrl(op, pc, end_map[pc], None, len(stack), arity))
                pc += 1
            elif op == OP_IF:
                cond = stack.pop()
                bt = ins.operands[0]
                arity = 0 if bt == VOID else 1
                ep = else_map.get(pc)
                endp = end_map[pc]
                ctrl.append(_Ctrl(op, pc, endp, ep, len(stack), arity))
                if cond:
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
                ctrl.pop()
                pc += 1
                if not ctrl:
                    break
            elif op in (OP_BR, OP_BR_IF):
                depth = ins.operands[0]
                take = True
                if op == OP_BR_IF:
                    take = stack.pop() != 0
                if not take:
                    pc += 1
                    continue
                target_idx = len(ctrl) - 1 - depth
                target = ctrl[target_idx]
                if target.opcode == OP_LOOP:
                    del ctrl[target_idx + 1 :]
                    del stack[target.stack_height :]
                    pc = target.start_pc + 1
                else:
                    res = stack[-target.arity :] if target.arity else []
                    del ctrl[target_idx:]
                    del stack[target.stack_height :]
                    stack.extend(res)
                    pc = target.end_pc + 1
                    if not ctrl:
                        return res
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
                stack.extend(self._invoke(cidx, cargs))
                pc += 1
            else:
                raise Trap(f"Unsupported opcode {op:#x}")
        return stack[-len(ftype.results) :] if ftype.results else []

    def read_memory(self, offset: int, length: int) -> bytes:
        raise Trap("No memory")

    def write_memory(self, offset: int, data: bytes) -> None:
        raise Trap("No memory")

    def memory_size(self) -> int:
        return 0


def instantiate(module: Module) -> Instance:
    return Instance(module)


def load(data: bytes) -> Instance:
    mod = decode_module(data)
    validate_module(mod)
    return instantiate(mod)
