# Stack Bytecode VM with Upvalues, Proper Tail Calls, Structured Exceptions, and Tri-Color GC

Complete the stack-based bytecode virtual machine runtime in `vmrt/`.

## Repository Layout

- `vmrt/__init__.py` — public exports
- `vmrt/opcodes.py` — `OpCode`, `Instruction`, and `CodeObject` definitions (do not break the bytecode schema)
- `vmrt/objects.py` — GC-managed heap objects (`GCColor`, `GCObject`, `UpvalueObject`, `ClosureObject`, `ArrayObject`, `TableObject`) and VM exception types
- `vmrt/gc.py` — tri-color mark-and-sweep garbage collector (`TriColorGC`)
- `vmrt/vm.py` — bytecode VM execution engine (`VM`)

## Smoke Tests

Run:

```bash
pytest tests/test_smoke.py
```

Do not modify `tests/test_smoke.py`.

## Engineering Specification

### 1. Lexical Closures & Lua-Style Open/Closed Upvalues (`vmrt/objects.py`, `vmrt/vm.py`)

- `CodeObject.upvalue_specs` is a tuple of `(is_local: bool, index: int)` descriptors:
  - `(True, local_slot)`: captures the enclosing frame's local variable at `local_slot`.
  - `(False, parent_upval_idx)`: captures the enclosing closure's upvalue at `parent_upval_idx`.
- Open upvalues point directly to the owning frame's live stack slot (`vm.stack[frame.base + local_slot]`). Multiple closures capturing the same live local slot **share the same open `UpvalueObject`**, so mutations through `STORE_UPVAL` or `STORE_LOCAL` are visible to all sharing closures.
- `CLOSE_UPVALS slot` closes all open upvalues in the current frame whose stack index is `>= frame.base + slot`, copying the slot's current value into `uv.closed_value` and detaching from the stack.
- Exiting a frame via `RETURN`, uncaught exception unwinding, or `TAIL_CALL` (before overwriting frame slots!) must close all open upvalues owned by that frame.
- Closed upvalues remain mutable and shared among all closures referencing the same `UpvalueObject`.

### 2. Proper Tail-Call Optimization (`TAIL_CALL`)

- `TAIL_CALL argc` replaces the current frame's locals and operand stack in place so recursive and mutually recursive tail calls execute 100,000+ calls in constant VM frame depth and constant Python call stack depth. Non-tail recursion exceeding `max_call_depth` must still raise `StackOverflowError`.
- All open upvalues belonging to the current frame are closed **before** overwriting the frame slots with the callee's arguments.
- If the current frame has active `try`/`catch`/`finally` handlers on its handler stack, `TAIL_CALL` must preserve exception/finalizer semantics by degrading to a call whose return value is returned through the enclosing handlers rather than discarding the frame.
- `vm.max_frame_depth` and `vm.tail_calls_executed` track peak call-frame depth and optimized tail calls executed.

### 3. Structured `try / catch / finally` Unwinding

- `SETUP_TRY (catch_pc, finally_pc)` pushes a handler frame onto the current call frame (`catch_pc` and/or `finally_pc` may be `None`).
- `EXIT_TRY` and `EXIT_CATCH` complete a `try` or `catch` block normally: if `finally_pc` is present, transition into the `finally` block with no pending action; otherwise pop the handler and fall through.
- `RAISE` pops the exception value and unwinds:
  - In `try`: if `catch_pc` is set, transition to `catch` with the exception value pushed onto the operand stack; else if `finally_pc` is set, save pending `("raise", exc)` and jump to `finally_pc`.
  - In `catch`: if `finally_pc` is set, save pending `("raise", exc)` and jump to `finally_pc`; else pop handler and continue unwinding.
  - In `finally`: raising a new exception overrides any pending return or exception from that handler and continues unwinding outward.
  - Unwinding past a call frame closes that frame's open upvalues and propagates to the caller; unwinding past the top frame raises `VMError(exc)` (exposing `.value == exc`).
  - Python runtime errors raised during opcode execution (such as `ZeroDivisionError` from `DIV` by zero) also unwind through active `try`/`catch`/`finally` handlers as the exception value.
- `RETURN` inside a `try` or `catch` with a `finally_pc` saves pending `("return", value)` and runs `finally_pc` first. A `RETURN` inside `finally` overrides any pending return or exception for that handler (still running outer enclosing `finally` blocks before exiting the frame).
- `END_FINALLY` pops the `finally` handler and resumes its pending action (normal fallthrough, pending `return`, or pending `raise`, including chaining through any outer `try`/`finally` blocks).

### 4. Tri-Color Mark-and-Sweep GC (`vmrt/gc.py`, `vmrt/objects.py`, `vmrt/vm.py`)

- Every heap object (`UpvalueObject`, `ClosureObject`, `ArrayObject`, `TableObject`) inherits from `GCObject` and implements `iter_children()` and `clear_refs()`.
- `TriColorGC` tracks all allocated `GCObject`s using three colors (`WHITE = 0`, `GRAY = 1`, `BLACK = 2`), exposing:
  - `live_count`, `total_allocated`, `total_collected`, `collections`, `threshold`, `auto_collect`, `paused`.
  - `allocate(obj) -> obj` (registers `obj` and sets `alive = True`).
  - `collect(roots_fn) -> int` (runs a complete mark-and-sweep cycle, clears refs on swept objects, sets `alive = False`, updates stats and threshold, returns count collected).
  - Incremental API: `start_cycle(roots)`, `step(budget: int) -> bool` (returns `True` when the cycle completes and sweeps), `write_barrier(owner: GCObject, value: Any)` (maintains the strong tri-color invariant when a `BLACK` object gains a reference to a `WHITE` object), and `verify_invariants()` (raises `AssertionError` if a `BLACK` object directly references a `WHITE` object during an active cycle).
- Object tracing covers `TableObject` (both keys and values), `ArrayObject` (items), `ClosureObject` (upvalues), and `UpvalueObject` (`closed_value`).
- VM root enumeration includes: live stack slots, globals (keys and values), active frame closures, and pending exception/return values inside active `TryFrame`s.
- Unreachable reference cycles (self-referential closures, cyclic arrays, cyclic tables, mutual closure/table cycles) must be collected without leaks while all reachable objects (including objects referenced solely via closed upvalues or pending `finally` actions) remain alive.
- Swept dead open upvalues must be pruned from the VM's open-upvalue list.
- Pure stdlib only (no external dependencies).
