# WebAssembly Subset Binary Decoder, Stack-Polymorphic Validator & Interpreter

This repository contains a starter pure-Python WebAssembly 1.0 binary decoder, type validator, and interpreter (`wasmvm/`). Basic `add` and `loop` smoke tests pass, but the decoder lacks strict binary/LEB128/section checks, the validator does not implement exact stack-polymorphic validation (including dead code after unconditional transfers of control), and the interpreter is missing full i32/i64 semantics, memory bounds checks, `memory.grow`, tables, data/element segments, and `call_indirect`.

Your task is to complete `wasmvm/` so that it strictly conforms to the WebAssembly 1.0 Core Specification for the subset defined below.

## Repository Layout

- `wasmvm/__init__.py` — Public API exports.
- `wasmvm/types.py` — Value types, opcode constants, AST/module dataclasses, exceptions, and integer helpers.
- `wasmvm/decoder.py` — WebAssembly binary format decoder (`decode_module(data: bytes) -> Module`).
- `wasmvm/validator.py` — Static module & stack-polymorphic bytecode validator (`validate_module(module: Module) -> None`).
- `wasmvm/interp.py` — Linear-memory bounds-checked interpreter (`Instance`, `instantiate(module: Module) -> Instance`, `load(data: bytes) -> Instance`).
- `tests/test_smoke.py` — Basic smoke tests (**protected** — do not modify).

## Public API

```python
from wasmvm import (
    decode_module, validate_module, instantiate, load,
    DecodeError, ValidationError, Trap, WasmError,
)

mod = decode_module(wasm_bytes)   # raises DecodeError on malformed binary
validate_module(mod)              # raises ValidationError on ill-typed/invalid module
inst = instantiate(mod)           # raises Trap on out-of-bounds data/element init
result = inst.call("export_name", arg1, arg2)
```

- `Instance.call(name, *args)` returns `None` (0 results), signed two's-complement `int` (1 result), or `tuple[int, ...]` (>1 results). Raises `Trap` on runtime traps.
- `Instance.read_memory(offset, length) -> bytes`, `Instance.write_memory(offset, data: bytes) -> None`, `Instance.memory_size() -> int`.
- `load(data: bytes) -> Instance` runs `decode_module` -> `validate_module` -> `instantiate`.

## Required Specification Coverage

1. **Binary Decoding (`DecodeError`)**:
   - Magic (`\x00asm`) and version (`\x01\x00\x00\x00`).
   - Strict LEB128 varints (`u32`, `s32`, `s33` blocktype, `s64`): reject truncated encodings, overlong encodings (`> ceil(bits/7)` bytes), and non-zero/non-sign-extended unused high bits in the final byte.
   - Sections: Custom (0, skipped anywhere), Type (1), Function (3), Table (4), Memory (5), Export (7), Element (9), Code (10), Data (11). Reject unknown section IDs, out-of-order/duplicate known sections, and section payload length mismatches.
   - Strict decoding of limits flags (`0x00` or `0x01`), valid UTF-8 custom section and export names, reserved zero byte on `call_indirect`/`memory.size`/`memory.grow`, exact code body byte lengths, matching `block`/`loop`/`if`/`else`/`end` structure, and unknown opcodes.

2. **Validation (`ValidationError`)**:
   - Module checks: matching Function/Code counts, at most 1 table and 1 memory, valid `limits` (`min <= max`, memory pages `<= 65536`), valid type/function/local/table/memory indices, unique export names, valid constant offset expressions (`i32.const ... end`) for element/data segments, and memory instruction natural alignment (`2^align <= width`).
   - **Exact WebAssembly 1.0 Appendix A stack-polymorphic validation**:
     - Track control frames (`start_types`, `end_types`, `height`, `unreachable`) and value stack containing concrete types (`i32`, `i64`) or polymorphic `Unknown`.
     - After `unreachable`, `br`, `br_table`, and `return`, dead code within the same block MUST continue to be type-checked and rejected if ill-typed (even though the stack is polymorphic).
     - `block`, `loop`, `if`/`else`/`end` (supporting empty `0x40`, single value type `0x7F`/`0x7E`, and type-index `s33 >= 0` signatures including params and results).
     - `br`, `br_if`, `br_table` (all branch targets in `br_table` must have identical label types), `return`, `call`, `call_indirect`, `drop`, `select` (polymorphic with matching concrete operand types).

3. **Execution (`Trap`)**:
   - Structured control flow: `unreachable`, `nop`, `block`, `loop`, `if`/`else`/`end`, `br`, `br_if`, `br_table`, `return`, `call`, `call_indirect` (checking table bounds, uninitialized element, and exact callee type signature).
   - Parametric & locals: `drop`, `select`, `local.get`, `local.set`, `local.tee`.
   - `i32` and `i64` constants, comparisons (`eqz`, `eq`, `ne`, `lt_s`, `lt_u`, `gt_s`, `gt_u`, `le_s`, `le_u`, `ge_s`, `ge_u`), numeric ops (`clz`, `ctz`, `popcnt`, `add`, `sub`, `mul`, `div_s`, `div_u`, `rem_s`, `rem_u`, `and`, `or`, `xor`, `shl`, `shr_s`, `shr_u`, `rotl`, `rotr`), and conversions (`i32.wrap_i64`, `i64.extend_i32_s`, `i64.extend_i32_u`).
   - Exact two's-complement wraparound, truncating signed division toward zero, dividend-signed remainder, masked shift/rotate amounts (`& 31` / `& 63`), div/rem by zero traps, `div_s(INT_MIN, -1)` overflow traps, and `rem_s(INT_MIN, -1) == 0`.
   - Linear memory: all `i32`/`i64` loads (including `8_s/u`, `16_s/u`, `32_s/u`) and stores (`8`, `16`, `32`, full width), little-endian, unbounded effective address `u32(base) + u32(offset)` bounds checking (no 32-bit wraparound!), `memory.size`, and `memory.grow` (returning previous page count or `-1` on failure).
   - Element and Data segment initialization during instantiation (trapping on out-of-bounds).

## Constraints

- Pure Python >= 3.11 standard library only (plus `pytest` for tests).
- Do not shell out to external wasm runtimes or install third-party packages.
- Do not modify `tests/test_smoke.py`.

## Verification

Run the smoke tests with:

```bash
pytest tests/test_smoke.py
```

Hidden verification tests binary-encoded WebAssembly modules directly across valid spec programs, malformed binary encodings, ill-typed modules (including dead-code polymorphism traps), arithmetic edge cases, memory bounds/grow, and indirect call traps.
