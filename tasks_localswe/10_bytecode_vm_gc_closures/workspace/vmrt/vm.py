from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .gc import TriColorGC
from .objects import (
    ArrayObject,
    ClosureObject,
    StackOverflowError,
    TableObject,
    UpvalueObject,
    VMError,
)
from .opcodes import CodeObject, OpCode


@dataclass
class CallFrame:
    closure: ClosureObject
    ip: int
    base: int
    stack_base: int


class VM:
    """Naive starter bytecode VM (snapshot closures, no TCO, no try/catch/finally, no GC)."""

    def __init__(self, *, gc_threshold: int = 64, max_call_depth: int = 1000, auto_gc: bool = True) -> None:
        self.gc = TriColorGC(threshold=gc_threshold, auto_collect=auto_gc)
        self.max_call_depth = max_call_depth
        self.stack: list[Any] = []
        self.frames: list[CallFrame] = []
        self.globals: dict[Any, Any] = {}
        self.open_upvalues: list[UpvalueObject] = []
        self.max_frame_depth: int = 0
        self.tail_calls_executed: int = 0

    def collect_garbage(self) -> int:
        return self.gc.collect(lambda: [])

    def execute(self, code: CodeObject, args: list[Any] | tuple[Any, ...] = ()) -> Any:
        entry = ClosureObject(code)
        self.gc.allocate(entry)
        return self.call_closure(entry, args)

    def call_closure(self, closure: ClosureObject, args: list[Any] | tuple[Any, ...] = ()) -> Any:
        if len(args) != closure.code.param_count:
            raise VMError(f"Expected {closure.code.param_count} args, got {len(args)}")
        base = len(self.stack)
        self.stack.extend(args)
        self.stack.extend([None] * (closure.code.local_count - len(args)))
        self.frames.append(CallFrame(closure=closure, ip=0, base=base, stack_base=len(self.stack)))
        self.max_frame_depth = max(self.max_frame_depth, len(self.frames))
        target_depth = len(self.frames) - 1

        while len(self.frames) > target_depth:
            frame = self.frames[-1]
            ins = frame.closure.code.instructions[frame.ip]
            frame.ip += 1
            op = ins.op
            arg = ins.arg

            if op is OpCode.LOAD_CONST:
                self.stack.append(frame.closure.code.constants[arg])
            elif op is OpCode.LOAD_NIL:
                self.stack.append(None)
            elif op is OpCode.POP:
                self.stack.pop()
            elif op is OpCode.DUP:
                self.stack.append(self.stack[-1])
            elif op is OpCode.LOAD_LOCAL:
                self.stack.append(self.stack[frame.base + arg])
            elif op is OpCode.STORE_LOCAL:
                self.stack[frame.base + arg] = self.stack.pop()
            elif op is OpCode.LOAD_UPVAL:
                self.stack.append(frame.closure.upvalues[arg].closed_value)
            elif op is OpCode.STORE_UPVAL:
                frame.closure.upvalues[arg].closed_value = self.stack.pop()
            elif op is OpCode.CLOSE_UPVALS:
                pass
            elif op is OpCode.LOAD_GLOBAL:
                if arg not in self.globals:
                    raise VMError(f"Undefined global: {arg}")
                self.stack.append(self.globals[arg])
            elif op is OpCode.STORE_GLOBAL:
                self.globals[arg] = self.stack.pop()
            elif op is OpCode.MAKE_CLOSURE:
                child_code = arg if isinstance(arg, CodeObject) else frame.closure.code.constants[arg]
                upvals = []
                for is_local, idx in child_code.upvalue_specs:
                    val = self.stack[frame.base + idx] if is_local else frame.closure.upvalues[idx].closed_value
                    uv = UpvalueObject(closed_value=val)
                    self.gc.allocate(uv)
                    upvals.append(uv)
                cl = ClosureObject(child_code, upvals)
                self.gc.allocate(cl)
                self.stack.append(cl)
            elif op is OpCode.ADD:
                b, a = self.stack.pop(), self.stack.pop()
                self.stack.append(a + b)
            elif op is OpCode.SUB:
                b, a = self.stack.pop(), self.stack.pop()
                self.stack.append(a - b)
            elif op is OpCode.MUL:
                b, a = self.stack.pop(), self.stack.pop()
                self.stack.append(a * b)
            elif op is OpCode.DIV:
                b, a = self.stack.pop(), self.stack.pop()
                self.stack.append(a / b)
            elif op is OpCode.IDIV:
                b, a = self.stack.pop(), self.stack.pop()
                self.stack.append(a // b)
            elif op is OpCode.MOD:
                b, a = self.stack.pop(), self.stack.pop()
                self.stack.append(a % b)
            elif op is OpCode.NEG:
                self.stack.append(-self.stack.pop())
            elif op is OpCode.NOT:
                self.stack.append(not self.stack.pop())
            elif op is OpCode.EQ:
                b, a = self.stack.pop(), self.stack.pop()
                self.stack.append(a == b)
            elif op is OpCode.NEQ:
                b, a = self.stack.pop(), self.stack.pop()
                self.stack.append(a != b)
            elif op is OpCode.LT:
                b, a = self.stack.pop(), self.stack.pop()
                self.stack.append(a < b)
            elif op is OpCode.LE:
                b, a = self.stack.pop(), self.stack.pop()
                self.stack.append(a <= b)
            elif op is OpCode.GT:
                b, a = self.stack.pop(), self.stack.pop()
                self.stack.append(a > b)
            elif op is OpCode.GE:
                b, a = self.stack.pop(), self.stack.pop()
                self.stack.append(a >= b)
            elif op is OpCode.JUMP:
                frame.ip = arg
            elif op is OpCode.JUMP_IF_FALSE:
                if not self.stack.pop():
                    frame.ip = arg
            elif op is OpCode.JUMP_IF_TRUE:
                if self.stack.pop():
                    frame.ip = arg
            elif op is OpCode.CALL or op is OpCode.TAIL_CALL:
                call_args = [self.stack.pop() for _ in range(arg)]
                call_args.reverse()
                callee = self.stack.pop()
                if not isinstance(callee, ClosureObject):
                    raise VMError(f"Attempt to call non-closure: {callee!r}")
                if len(call_args) != callee.code.param_count:
                    raise VMError(f"Expected {callee.code.param_count} args, got {len(call_args)}")
                if len(self.frames) >= self.max_call_depth:
                    raise StackOverflowError("Call stack overflow")
                new_base = len(self.stack)
                self.stack.extend(call_args)
                self.stack.extend([None] * (callee.code.local_count - len(call_args)))
                self.frames.append(CallFrame(closure=callee, ip=0, base=new_base, stack_base=len(self.stack)))
                self.max_frame_depth = max(self.max_frame_depth, len(self.frames))
            elif op is OpCode.RETURN:
                ret_val = self.stack.pop()
                popped = self.frames.pop()
                del self.stack[popped.base :]
                if len(self.frames) == target_depth:
                    return ret_val
                self.stack.append(ret_val)
            elif op is OpCode.HALT:
                val = self.stack.pop() if len(self.stack) > frame.stack_base else None
                popped = self.frames.pop()
                del self.stack[popped.base :]
                return val
            elif op is OpCode.NEW_ARRAY:
                items = [self.stack.pop() for _ in range(arg)]
                items.reverse()
                arr = ArrayObject(items)
                self.gc.allocate(arr)
                self.stack.append(arr)
            elif op is OpCode.ARRAY_GET:
                idx, arr = self.stack.pop(), self.stack.pop()
                self.stack.append(arr.items[idx])
            elif op is OpCode.ARRAY_SET:
                val, idx, arr = self.stack.pop(), self.stack.pop(), self.stack.pop()
                arr.items[idx] = val
            elif op is OpCode.ARRAY_LEN:
                arr = self.stack.pop()
                self.stack.append(len(arr.items))
            elif op is OpCode.NEW_TABLE:
                tbl = TableObject()
                self.gc.allocate(tbl)
                self.stack.append(tbl)
            elif op is OpCode.TABLE_GET:
                key, tbl = self.stack.pop(), self.stack.pop()
                self.stack.append(tbl.entries.get(key))
            elif op is OpCode.TABLE_SET:
                val, key, tbl = self.stack.pop(), self.stack.pop(), self.stack.pop()
                tbl.entries[key] = val
            elif op is OpCode.TABLE_DELETE:
                key, tbl = self.stack.pop(), self.stack.pop()
                tbl.entries.pop(key, None)
            elif op is OpCode.RAISE:
                raise VMError(self.stack.pop())
            else:
                raise VMError(f"Unsupported opcode: {op}")
        return None
