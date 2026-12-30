#!/usr/bin/env bash
set -euo pipefail

cat <<'EOF' > vmrt/objects.py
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
    """Lua-style open/closed mutable upvalue cell."""

    def __init__(self, closed_value: Any = None, stack_index: int = -1) -> None:
        super().__init__()
        if stack_index >= 0:
            self.is_open: bool = True
            self.stack_index: int = stack_index
            self.closed_value: Any = None
        else:
            self.is_open = False
            self.stack_index = -1
            self.closed_value = closed_value

    def get(self, stack: list[Any]) -> Any:
        if self.is_open:
            return stack[self.stack_index]
        return self.closed_value

    def set(self, stack: list[Any], value: Any) -> None:
        if self.is_open:
            stack[self.stack_index] = value
        else:
            self.closed_value = value

    def close(self, stack: list[Any]) -> Any:
        if self.is_open:
            self.closed_value = stack[self.stack_index]
            self.is_open = False
            self.stack_index = -1
        return self.closed_value

    def iter_children(self) -> Iterator[GCObject]:
        if not self.is_open and isinstance(self.closed_value, GCObject):
            yield self.closed_value

    def clear_refs(self) -> None:
        self.is_open = False
        self.stack_index = -1
        self.closed_value = None


class ClosureObject(GCObject):
    def __init__(self, code: CodeObject, upvalues: list[UpvalueObject] | None = None) -> None:
        super().__init__()
        self.code = code
        self.upvalues: list[UpvalueObject] = list(upvalues) if upvalues else []

    def iter_children(self) -> Iterator[GCObject]:
        for uv in self.upvalues:
            if isinstance(uv, GCObject):
                yield uv

    def clear_refs(self) -> None:
        self.upvalues.clear()


class ArrayObject(GCObject):
    def __init__(self, items: list[Any] | None = None) -> None:
        super().__init__()
        self.items: list[Any] = list(items) if items else []

    def iter_children(self) -> Iterator[GCObject]:
        for item in self.items:
            if isinstance(item, GCObject):
                yield item

    def clear_refs(self) -> None:
        self.items.clear()


class TableObject(GCObject):
    def __init__(self, entries: dict[Any, Any] | None = None) -> None:
        super().__init__()
        self.entries: dict[Any, Any] = dict(entries) if entries else {}

    def iter_children(self) -> Iterator[GCObject]:
        for k, v in self.entries.items():
            if isinstance(k, GCObject):
                yield k
            if isinstance(v, GCObject):
                yield v

    def clear_refs(self) -> None:
        self.entries.clear()
EOF

cat <<'EOF' > vmrt/gc.py
from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import Any

from .objects import GCColor, GCObject


class TriColorGC:
    """Tri-color (WHITE/GRAY/BLACK) mark-and-sweep GC with incremental stepping and write barrier."""

    def __init__(self, threshold: int = 64, growth_factor: float = 2.0, auto_collect: bool = True) -> None:
        self._initial_threshold = max(1, threshold)
        self.threshold = self._initial_threshold
        self.growth_factor = growth_factor
        self.auto_collect = auto_collect
        self.paused = False
        self.total_allocated = 0
        self.total_collected = 0
        self.collections = 0
        self._objects: list[GCObject] = []
        self._gray_stack: list[GCObject] = []
        self._in_cycle: bool = False
        self._sweep_callbacks: list[Callable[[], None]] = []

    @property
    def live_count(self) -> int:
        return len(self._objects)

    @property
    def in_cycle(self) -> bool:
        return self._in_cycle

    def register_sweep_callback(self, cb: Callable[[], None]) -> None:
        self._sweep_callbacks.append(cb)

    def allocate(self, obj: GCObject) -> GCObject:
        obj.alive = True
        if self._in_cycle:
            # Protect objects allocated mid-cycle until the next cycle.
            obj.color = GCColor.GRAY
            self._gray_stack.append(obj)
        else:
            obj.color = GCColor.WHITE
        self._objects.append(obj)
        self.total_allocated += 1
        return obj

    def _shade_gray(self, obj: GCObject) -> None:
        if obj.alive and obj.color == GCColor.WHITE:
            obj.color = GCColor.GRAY
            self._gray_stack.append(obj)

    def start_cycle(self, roots: Iterable[Any]) -> None:
        self._gray_stack.clear()
        for obj in self._objects:
            obj.color = GCColor.WHITE
        self._in_cycle = True
        for root in roots:
            if isinstance(root, GCObject):
                self._shade_gray(root)

    def write_barrier(self, owner: GCObject, value: Any) -> None:
        """Maintain the strong tri-color invariant: no BLACK object points to a WHITE object."""
        if (
            self._in_cycle
            and owner.color == GCColor.BLACK
            and isinstance(value, GCObject)
            and value.alive
            and value.color == GCColor.WHITE
        ):
            self._shade_gray(value)

    def _sweep(self) -> int:
        kept: list[GCObject] = []
        collected = 0
        for obj in self._objects:
            if obj.color == GCColor.BLACK:
                obj.color = GCColor.WHITE
                kept.append(obj)
            else:
                obj.alive = False
                obj.color = GCColor.WHITE
                obj.clear_refs()
                collected += 1
        self._objects = kept
        self._gray_stack.clear()
        self._in_cycle = False
        self.total_collected += collected
        self.collections += 1
        self.threshold = max(self._initial_threshold, int(len(self._objects) * self.growth_factor))
        for cb in self._sweep_callbacks:
            cb()
        return collected

    def step(self, budget: int) -> bool:
        """Advance marking by up to `budget` gray objects; sweep and return True when complete."""
        if not self._in_cycle:
            return True
        steps = 0
        while self._gray_stack and steps < budget:
            obj = self._gray_stack.pop()
            if obj.color != GCColor.GRAY:
                continue
            for child in obj.iter_children():
                if child.alive and child.color == GCColor.WHITE:
                    self._shade_gray(child)
            obj.color = GCColor.BLACK
            steps += 1
        if not self._gray_stack:
            self._sweep()
            return True
        return False

    def verify_invariants(self) -> None:
        """Assert the strong tri-color invariant during an active marking cycle."""
        if not self._in_cycle:
            return
        for obj in self._objects:
            if obj.color == GCColor.BLACK:
                for child in obj.iter_children():
                    if child.alive and child.color == GCColor.WHITE:
                        raise AssertionError(
                            f"Tri-color invariant violated: BLACK {type(obj).__name__} references WHITE {type(child).__name__}"
                        )

    def collect(self, roots_fn: Callable[[], Iterable[Any]]) -> int:
        before = len(self._objects)
        self.start_cycle(roots_fn())
        while self._gray_stack:
            obj = self._gray_stack.pop()
            if obj.color != GCColor.GRAY:
                continue
            for child in obj.iter_children():
                if child.alive and child.color == GCColor.WHITE:
                    self._shade_gray(child)
            obj.color = GCColor.BLACK
        return self._sweep() if before > 0 or self._in_cycle else 0
EOF

cat <<'EOF' > vmrt/vm.py
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .gc import TriColorGC
from .objects import (
    ArrayObject,
    ClosureObject,
    GCObject,
    StackOverflowError,
    TableObject,
    UpvalueObject,
    VMError,
)
from .opcodes import CodeObject, OpCode


@dataclass
class TryFrame:
    catch_pc: int | None
    finally_pc: int | None
    saved_stack_top: int
    state: str = "try"  # "try" | "catch" | "finally"
    pending_action: tuple[str, Any] | None = None  # ("return", val) | ("raise", exc) | None


@dataclass
class CallFrame:
    closure: ClosureObject
    ip: int
    base: int
    stack_base: int
    try_stack: list[TryFrame] = field(default_factory=list)
    tail_return_to_caller: bool = False


class VM:
    """Stack-based bytecode VM with Lua upvalues, proper tail calls, try/catch/finally, and tri-color GC."""

    def __init__(self, *, gc_threshold: int = 64, max_call_depth: int = 1000, auto_gc: bool = True) -> None:
        self.gc = TriColorGC(threshold=gc_threshold, auto_collect=auto_gc)
        self.gc.register_sweep_callback(self._prune_dead_open_upvalues)
        self.max_call_depth = max_call_depth
        self.stack: list[Any] = []
        self.frames: list[CallFrame] = []
        self.globals: dict[Any, Any] = {}
        # Sorted ascending by stack_index for O(k) closing from the back.
        self.open_upvalues: list[UpvalueObject] = []
        self.max_frame_depth: int = 0
        self.tail_calls_executed: int = 0

    def _prune_dead_open_upvalues(self) -> None:
        if self.open_upvalues:
            self.open_upvalues = [uv for uv in self.open_upvalues if uv.alive and uv.is_open]

    def _roots(self) -> list[Any]:
        roots: list[Any] = []
        for v in self.stack:
            if isinstance(v, GCObject):
                roots.append(v)
        for k, v in self.globals.items():
            if isinstance(k, GCObject):
                roots.append(k)
            if isinstance(v, GCObject):
                roots.append(v)
        for frame in self.frames:
            roots.append(frame.closure)
            for tf in frame.try_stack:
                if tf.pending_action is not None:
                    pval = tf.pending_action[1]
                    if isinstance(pval, GCObject):
                        roots.append(pval)
        return roots

    def collect_garbage(self) -> int:
        return self.gc.collect(self._roots)

    def _maybe_collect(self) -> None:
        if self.gc.auto_collect and not self.gc.paused and not self.gc.in_cycle:
            if self.gc.live_count >= self.gc.threshold:
                self.collect_garbage()

    def _capture_upvalue(self, stack_index: int) -> UpvalueObject:
        # Reuse existing open upvalue at this exact stack slot (sorted ascending).
        pos = len(self.open_upvalues)
        while pos > 0 and self.open_upvalues[pos - 1].stack_index > stack_index:
            pos -= 1
        if pos > 0 and self.open_upvalues[pos - 1].stack_index == stack_index:
            return self.open_upvalues[pos - 1]
        uv = UpvalueObject(stack_index=stack_index)
        self.gc.allocate(uv)
        self.open_upvalues.insert(pos, uv)
        return uv

    def _close_upvalues(self, min_slot: int) -> None:
        while self.open_upvalues and self.open_upvalues[-1].stack_index >= min_slot:
            uv = self.open_upvalues.pop()
            if uv.is_open:
                closed_val = uv.close(self.stack)
                self.gc.write_barrier(uv, closed_val)

    def execute(self, code: CodeObject, args: list[Any] | tuple[Any, ...] = ()) -> Any:
        entry = ClosureObject(code)
        self.gc.allocate(entry)
        return self.call_closure(entry, args)

    def call_closure(self, closure: ClosureObject, args: list[Any] | tuple[Any, ...] = ()) -> Any:
        if len(args) != closure.code.param_count:
            raise VMError(f"Expected {closure.code.param_count} args, got {len(args)}")

        target_depth = len(self.frames)
        base = len(self.stack)
        self.stack.extend(args)
        self.stack.extend([None] * (closure.code.local_count - len(args)))
        self.frames.append(CallFrame(closure=closure, ip=0, base=base, stack_base=len(self.stack)))
        self.max_frame_depth = max(self.max_frame_depth, len(self.frames))

        def begin_return(ret_val: Any) -> tuple[bool, Any]:
            """Unwind active try/finally handlers for a return; return (done, value)."""
            while True:
                frame = self.frames[-1]
                while frame.try_stack:
                    tf = frame.try_stack[-1]
                    if tf.state == "finally":
                        # Return inside finally overrides any pending action in this handler.
                        frame.try_stack.pop()
                        continue
                    if tf.finally_pc is not None:
                        del self.stack[tf.saved_stack_top :]
                        tf.state = "finally"
                        tf.pending_action = ("return", ret_val)
                        frame.ip = tf.finally_pc
                        return False, None
                    # Handler has no finally block; pop and check outer handlers.
                    frame.try_stack.pop()

                # No enclosing finally blocks remain in this frame.
                self._close_upvalues(frame.base)
                popped = self.frames.pop()
                del self.stack[popped.base :]
                if len(self.frames) == target_depth:
                    return True, ret_val
                if popped.tail_return_to_caller:
                    continue
                self.stack.append(ret_val)
                return False, None

        def begin_raise(exc_val: Any) -> None:
            """Unwind active try/catch/finally handlers for an exception."""
            while len(self.frames) > target_depth:
                frame = self.frames[-1]
                while frame.try_stack:
                    tf = frame.try_stack[-1]
                    if tf.state == "finally":
                        # Raise inside finally overrides pending action of this handler.
                        frame.try_stack.pop()
                        continue
                    if tf.state == "try":
                        del self.stack[tf.saved_stack_top :]
                        if tf.catch_pc is not None:
                            tf.state = "catch"
                            tf.pending_action = None
                            self.stack.append(exc_val)
                            frame.ip = tf.catch_pc
                            return
                        if tf.finally_pc is not None:
                            tf.state = "finally"
                            tf.pending_action = ("raise", exc_val)
                            frame.ip = tf.finally_pc
                            return
                        frame.try_stack.pop()
                        continue
                    if tf.state == "catch":
                        del self.stack[tf.saved_stack_top :]
                        if tf.finally_pc is not None:
                            tf.state = "finally"
                            tf.pending_action = ("raise", exc_val)
                            frame.ip = tf.finally_pc
                            return
                        frame.try_stack.pop()
                        continue
                # No handler in current frame: close open upvalues and unwind frame.
                self._close_upvalues(frame.base)
                popped = self.frames.pop()
                del self.stack[popped.base :]
            if isinstance(exc_val, VMError):
                raise exc_val
            raise VMError(exc_val)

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
                uv = frame.closure.upvalues[arg]
                self.stack.append(uv.get(self.stack))
            elif op is OpCode.STORE_UPVAL:
                val = self.stack.pop()
                uv = frame.closure.upvalues[arg]
                uv.set(self.stack, val)
                if not uv.is_open:
                    self.gc.write_barrier(uv, val)
            elif op is OpCode.CLOSE_UPVALS:
                self._close_upvalues(frame.base + arg)
            elif op is OpCode.LOAD_GLOBAL:
                if arg not in self.globals:
                    begin_raise(VMError(f"Undefined global: {arg}"))
                    continue
                self.stack.append(self.globals[arg])
            elif op is OpCode.STORE_GLOBAL:
                self.globals[arg] = self.stack.pop()
            elif op is OpCode.MAKE_CLOSURE:
                child_code = arg if isinstance(arg, CodeObject) else frame.closure.code.constants[arg]
                upvals: list[UpvalueObject] = []
                for is_local, idx in child_code.upvalue_specs:
                    if is_local:
                        upvals.append(self._capture_upvalue(frame.base + idx))
                    else:
                        upvals.append(frame.closure.upvalues[idx])
                cl = ClosureObject(child_code, upvals)
                self.gc.allocate(cl)
                self.stack.append(cl)
                self._maybe_collect()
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
                try:
                    self.stack.append(a / b)
                except ZeroDivisionError as exc:
                    begin_raise(exc)
            elif op is OpCode.IDIV:
                b, a = self.stack.pop(), self.stack.pop()
                try:
                    self.stack.append(a // b)
                except ZeroDivisionError as exc:
                    begin_raise(exc)
            elif op is OpCode.MOD:
                b, a = self.stack.pop(), self.stack.pop()
                try:
                    self.stack.append(a % b)
                except ZeroDivisionError as exc:
                    begin_raise(exc)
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
            elif op is OpCode.CALL:
                call_args = [self.stack.pop() for _ in range(arg)]
                call_args.reverse()
                callee = self.stack.pop()
                if not isinstance(callee, ClosureObject):
                    begin_raise(VMError(f"Attempt to call non-closure: {callee!r}"))
                    continue
                if len(call_args) != callee.code.param_count:
                    begin_raise(VMError(f"Expected {callee.code.param_count} args, got {len(call_args)}"))
                    continue
                if len(self.frames) >= self.max_call_depth:
                    raise StackOverflowError("Call stack overflow")
                new_base = len(self.stack)
                self.stack.extend(call_args)
                self.stack.extend([None] * (callee.code.local_count - len(call_args)))
                self.frames.append(CallFrame(closure=callee, ip=0, base=new_base, stack_base=len(self.stack)))
                self.max_frame_depth = max(self.max_frame_depth, len(self.frames))
            elif op is OpCode.TAIL_CALL:
                call_args = [self.stack.pop() for _ in range(arg)]
                call_args.reverse()
                callee = self.stack.pop()
                if not isinstance(callee, ClosureObject):
                    begin_raise(VMError(f"Attempt to call non-closure: {callee!r}"))
                    continue
                if len(call_args) != callee.code.param_count:
                    begin_raise(VMError(f"Expected {callee.code.param_count} args, got {len(call_args)}"))
                    continue

                if frame.try_stack:
                    # Must preserve active try/catch/finally handlers; degrade to tail-returning call.
                    if len(self.frames) >= self.max_call_depth:
                        raise StackOverflowError("Call stack overflow")
                    new_base = len(self.stack)
                    self.stack.extend(call_args)
                    self.stack.extend([None] * (callee.code.local_count - len(call_args)))
                    self.frames.append(
                        CallFrame(
                            closure=callee,
                            ip=0,
                            base=new_base,
                            stack_base=len(self.stack),
                            tail_return_to_caller=True,
                        )
                    )
                    self.max_frame_depth = max(self.max_frame_depth, len(self.frames))
                    continue

                # True proper tail call: close current frame's open upvalues BEFORE overwriting slots!
                self._close_upvalues(frame.base)
                local_count = callee.code.local_count
                del self.stack[frame.base :]
                self.stack.extend(call_args)
                if local_count > len(call_args):
                    self.stack.extend([None] * (local_count - len(call_args)))
                frame.closure = callee
                frame.ip = 0
                frame.stack_base = frame.base + local_count
                self.tail_calls_executed += 1
            elif op is OpCode.RETURN:
                ret_val = self.stack.pop()
                done, val = begin_return(ret_val)
                if done:
                    return val
            elif op is OpCode.SETUP_TRY:
                catch_pc, finally_pc = arg
                frame.try_stack.append(
                    TryFrame(
                        catch_pc=catch_pc,
                        finally_pc=finally_pc,
                        saved_stack_top=len(self.stack),
                        state="try",
                        pending_action=None,
                    )
                )
            elif op is OpCode.EXIT_TRY:
                tf = frame.try_stack[-1]
                if tf.finally_pc is not None:
                    del self.stack[tf.saved_stack_top :]
                    tf.state = "finally"
                    tf.pending_action = None
                    frame.ip = tf.finally_pc
                else:
                    frame.try_stack.pop()
            elif op is OpCode.EXIT_CATCH:
                tf = frame.try_stack[-1]
                if tf.finally_pc is not None:
                    del self.stack[tf.saved_stack_top :]
                    tf.state = "finally"
                    tf.pending_action = None
                    frame.ip = tf.finally_pc
                else:
                    frame.try_stack.pop()
            elif op is OpCode.END_FINALLY:
                tf = frame.try_stack.pop()
                del self.stack[tf.saved_stack_top :]
                if tf.pending_action is not None:
                    action_kind, action_val = tf.pending_action
                    if action_kind == "return":
                        done, val = begin_return(action_val)
                        if done:
                            return val
                    elif action_kind == "raise":
                        begin_raise(action_val)
            elif op is OpCode.RAISE:
                exc_val = self.stack.pop()
                begin_raise(exc_val)
            elif op is OpCode.HALT:
                val = self.stack.pop() if len(self.stack) > frame.stack_base else None
                self._close_upvalues(frame.base)
                popped = self.frames.pop()
                del self.stack[popped.base :]
                return val
            elif op is OpCode.NEW_ARRAY:
                items = [self.stack.pop() for _ in range(arg)]
                items.reverse()
                arr = ArrayObject(items)
                self.gc.allocate(arr)
                self.stack.append(arr)
                self._maybe_collect()
            elif op is OpCode.ARRAY_GET:
                idx, arr = self.stack.pop(), self.stack.pop()
                self.stack.append(arr.items[idx])
            elif op is OpCode.ARRAY_SET:
                val, idx, arr = self.stack.pop(), self.stack.pop(), self.stack.pop()
                arr.items[idx] = val
                self.gc.write_barrier(arr, val)
            elif op is OpCode.ARRAY_LEN:
                arr = self.stack.pop()
                self.stack.append(len(arr.items))
            elif op is OpCode.NEW_TABLE:
                tbl = TableObject()
                self.gc.allocate(tbl)
                self.stack.append(tbl)
                self._maybe_collect()
            elif op is OpCode.TABLE_GET:
                key, tbl = self.stack.pop(), self.stack.pop()
                self.stack.append(tbl.entries.get(key))
            elif op is OpCode.TABLE_SET:
                val, key, tbl = self.stack.pop(), self.stack.pop(), self.stack.pop()
                tbl.entries[key] = val
                self.gc.write_barrier(tbl, key)
                self.gc.write_barrier(tbl, val)
            elif op is OpCode.TABLE_DELETE:
                key, tbl = self.stack.pop(), self.stack.pop()
                tbl.entries.pop(key, None)
            else:
                raise VMError(f"Unsupported opcode: {op}")
        return None
EOF
