"""Hidden WebAssembly spec, malformed-binary, polymorphism, and runtime trap tests (55+ tests)."""

from __future__ import annotations

import pytest

from wasmvm import (
    DecodeError,
    Trap,
    ValidationError,
    decode_module,
    instantiate,
    load,
    validate_module,
)


# ---------------------------------------------------------------------------
# Binary encoder helpers
# ---------------------------------------------------------------------------

def uleb(n: int) -> bytes:
    assert n >= 0
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            out.append(b | 0x80)
        else:
            out.append(b)
            break
    return bytes(out)


def sleb(n: int) -> bytes:
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        done = (n == 0 and (b & 0x40) == 0) or (n == -1 and (b & 0x40) != 0)
        if done:
            out.append(b)
            break
        out.append(b | 0x80)
    return bytes(out)


def vec(items: list[bytes]) -> bytes:
    return uleb(len(items)) + b"".join(items)


def sec(sec_id: int, payload: bytes) -> bytes:
    return bytes([sec_id]) + uleb(len(payload)) + payload


def name_bytes(s: str) -> bytes:
    b = s.encode("utf-8")
    return uleb(len(b)) + b


def ftype(params: bytes, results: bytes) -> bytes:
    return b"\x60" + uleb(len(params)) + params + uleb(len(results)) + results


def func_body(locals_spec: list[tuple[int, int]], body: bytes) -> bytes:
    locs = vec([uleb(cnt) + bytes([vt]) for cnt, vt in locals_spec])
    payload = locs + body + b"\x0b"
    return uleb(len(payload)) + payload


def build_module(
    types: list[bytes] = (),
    funcs: list[int] = (),
    tables: list[bytes] = (),
    mems: list[bytes] = (),
    exports: list[bytes] = (),
    elems: list[bytes] = (),
    codes: list[bytes] = (),
    datas: list[bytes] = (),
    extra: bytes = b"",
) -> bytes:
    parts = [b"\x00asm\x01\x00\x00\x00"]
    if types:
        parts.append(sec(1, vec(list(types))))
    if funcs:
        parts.append(sec(3, vec([uleb(f) for f in funcs])))
    if tables:
        parts.append(sec(4, vec(list(tables))))
    if mems:
        parts.append(sec(5, vec(list(mems))))
    if exports:
        parts.append(sec(7, vec(list(exports))))
    if elems:
        parts.append(sec(9, vec(list(elems))))
    if codes:
        parts.append(sec(10, vec(list(codes))))
    if datas:
        parts.append(sec(11, vec(list(datas))))
    parts.append(extra)
    return b"".join(parts)


def single_func(params: bytes, results: bytes, body: bytes, locals_spec=(), mems=(), tables=(), elems=(), datas=()) -> bytes:
    return build_module(
        types=[ftype(params, results)],
        funcs=[0],
        tables=list(tables),
        mems=list(mems),
        exports=[name_bytes("f") + b"\x00\x00"],
        elems=list(elems),
        codes=[func_body(list(locals_spec), body)],
        datas=list(datas),
    )


# ---------------------------------------------------------------------------
# 1. Malformed binary & LEB128 decoding tests (DecodeError)
# ---------------------------------------------------------------------------

def test_bad_magic() -> None:
    with pytest.raises(DecodeError):
        decode_module(b"\x00bsm\x01\x00\x00\x00")


def test_bad_version() -> None:
    with pytest.raises(DecodeError):
        decode_module(b"\x00asm\x02\x00\x00\x00")


def test_truncated_header() -> None:
    with pytest.raises(DecodeError):
        decode_module(b"\x00asm\x01")


def test_overlong_u32_6_bytes() -> None:
    # 6-byte LEB128 for section size
    data = b"\x00asm\x01\x00\x00\x00\x01\x80\x80\x80\x80\x80\x00"
    with pytest.raises(DecodeError):
        decode_module(data)


def test_overflow_u32_5th_byte_high_bits() -> None:
    # 5th byte 0x10 sets bit 32 (overflow u32)
    data = b"\x00asm\x01\x00\x00\x00\x01\x80\x80\x80\x80\x10"
    with pytest.raises(DecodeError):
        decode_module(data)


def test_truncated_u32() -> None:
    data = b"\x00asm\x01\x00\x00\x00\x01\x81"
    with pytest.raises(DecodeError):
        decode_module(data)


def test_overlong_s32_bad_sign_ext() -> None:
    # i32.const with 5th byte 0x70 (bits 3..6 not all 0 or all 1)
    bad_imm = b"\x80\x80\x80\x80\x70"
    mod = single_func(b"", b"\x7f", b"\x41" + bad_imm)
    with pytest.raises(DecodeError):
        decode_module(mod)


def test_overlong_s32_6_bytes() -> None:
    bad_imm = b"\x80\x80\x80\x80\x80\x00"
    mod = single_func(b"", b"\x7f", b"\x41" + bad_imm)
    with pytest.raises(DecodeError):
        decode_module(mod)


def test_overlong_s64_bad_sign_ext() -> None:
    # 10th byte 0x01 is invalid for s64 (must be 0x00 or 0x7F)
    bad_imm = b"\x80" * 9 + b"\x01"
    mod = single_func(b"", b"\x7e", b"\x42" + bad_imm)
    with pytest.raises(DecodeError):
        decode_module(mod)


def test_truncated_s64() -> None:
    mod = single_func(b"", b"\x7e", b"\x42\x80\x80")
    with pytest.raises(DecodeError):
        decode_module(mod)


def test_section_out_of_order() -> None:
    # Function (3) before Type (1)
    data = b"\x00asm\x01\x00\x00\x00" + sec(3, vec([b"\x00"])) + sec(1, vec([ftype(b"", b"")]))
    with pytest.raises(DecodeError):
        decode_module(data)


def test_duplicate_section() -> None:
    data = b"\x00asm\x01\x00\x00\x00" + sec(1, vec([])) + sec(1, vec([]))
    with pytest.raises(DecodeError):
        decode_module(data)


def test_section_size_mismatch_trailing_bytes() -> None:
    data = b"\x00asm\x01\x00\x00\x00" + sec(1, vec([]) + b"\x00")
    with pytest.raises(DecodeError):
        decode_module(data)


def test_section_extends_past_eof() -> None:
    data = b"\x00asm\x01\x00\x00\x00\x01\x10\x00"
    with pytest.raises(DecodeError):
        decode_module(data)


def test_unknown_section_id() -> None:
    data = b"\x00asm\x01\x00\x00\x00" + sec(99, b"")
    with pytest.raises(DecodeError):
        decode_module(data)


def test_invalid_limits_flag() -> None:
    data = build_module(mems=[b"\x02\x01"])
    with pytest.raises(DecodeError):
        decode_module(data)


def test_invalid_utf8_export_name() -> None:
    data = build_module(types=[ftype(b"", b"")], funcs=[0], exports=[b"\x02\xff\xfe\x00\x00"], codes=[func_body([], b"")])
    with pytest.raises(DecodeError):
        decode_module(data)


def test_nonzero_call_indirect_table_byte() -> None:
    body = b"\x41\x00\x11\x00\x01"  # table byte 0x01 != 0x00
    data = single_func(b"", b"", body, tables=[b"\x70\x00\x01"])
    with pytest.raises(DecodeError):
        decode_module(data)


def test_nonzero_memory_grow_reserved_byte() -> None:
    body = b"\x41\x01\x40\x01"  # reserved byte 0x01 != 0x00
    data = single_func(b"", b"\x7f", body, mems=[b"\x00\x01"])
    with pytest.raises(DecodeError):
        decode_module(data)


def test_trailing_bytes_after_func_end() -> None:
    raw_body = b"\x00\x0b\x01"  # extra nop after end
    data = build_module(types=[ftype(b"", b"")], funcs=[0], codes=[uleb(len(raw_body)) + raw_body])
    with pytest.raises(DecodeError):
        decode_module(data)


def test_stray_else_outside_if() -> None:
    data = single_func(b"", b"", b"\x05")
    with pytest.raises(DecodeError):
        decode_module(data)


def test_custom_section_anywhere_valid() -> None:
    c1 = sec(0, name_bytes("meta") + b"hello")
    c2 = sec(0, name_bytes("tail") + b"123")
    data = b"\x00asm\x01\x00\x00\x00" + c1 + sec(1, vec([ftype(b"", b"\x7f")])) + sec(3, vec([b"\x00"])) + c2 + sec(7, vec([name_bytes("f") + b"\x00\x00"])) + sec(10, vec([func_body([], b"\x41\x2a")]))
    assert load(data).call("f") == 42


def test_custom_section_invalid_utf8_rejected() -> None:
    data = b"\x00asm\x01\x00\x00\x00" + sec(0, b"\x01\xff")
    with pytest.raises(DecodeError):
        decode_module(data)


def test_unknown_opcode_rejected() -> None:
    data = single_func(b"", b"", b"\xfe")
    with pytest.raises(DecodeError):
        decode_module(data)


# ---------------------------------------------------------------------------
# 2. Stack-polymorphic validator & module validation tests (ValidationError)
# ---------------------------------------------------------------------------

def test_poly_dead_code_valid_i32_add() -> None:
    # unreachable; i32.add -> pops two Unknowns, pushes i32
    data = single_func(b"", b"\x7f", b"\x00\x6a")
    assert decode_module(data)
    validate_module(decode_module(data))
    with pytest.raises(Trap):
        load(data).call("f")


def test_poly_dead_code_invalid_i32_then_i64_add() -> None:
    # unreachable; i32.const 1; i64.add -> MUST REJECT (i32 != i64!)
    data = single_func(b"", b"\x7e", b"\x00\x41\x01\x7c")
    mod = decode_module(data)
    with pytest.raises(ValidationError):
        validate_module(mod)


def test_poly_dead_code_after_br_invalid() -> None:
    # block (result i32) i32.const 1 br 0 i64.const 2 i32.add end -> MUST REJECT!
    body = b"\x02\x7f\x41\x01\x0c\x00\x42\x02\x6a\x0b"
    mod = decode_module(single_func(b"", b"\x7f", body))
    with pytest.raises(ValidationError):
        validate_module(mod)


def test_poly_dead_code_after_br_wrong_block_result() -> None:
    # block (result i32) i32.const 1 br 0 i64.const 5 end -> MUST REJECT at end!
    body = b"\x02\x7f\x41\x01\x0c\x00\x42\x05\x0b"
    mod = decode_module(single_func(b"", b"\x7f", body))
    with pytest.raises(ValidationError):
        validate_module(mod)


def test_poly_dead_code_after_br_valid_matching_result() -> None:
    # block (result i32) i32.const 42 br 0 i32.const 99 end -> VALID, returns 42!
    body = b"\x02\x7f\x41\x2a\x0c\x00\x41\x63\x0b"
    assert load(single_func(b"", b"\x7f", body)).call("f") == 42


def test_poly_dead_code_after_return_invalid() -> None:
    # i32.const 1 return i32.const 2 i64.eqz -> MUST REJECT!
    body = b"\x41\x01\x0f\x41\x02\x50"
    mod = decode_module(single_func(b"", b"\x7f", body))
    with pytest.raises(ValidationError):
        validate_module(mod)


def test_poly_dead_code_after_br_table_invalid() -> None:
    # block (result i32) i32.const 1 i32.const 0 br_table [] 0 i64.const 1 i32.eqz end
    body = b"\x02\x7f\x41\x01\x41\x00\x0e\x00\x00\x42\x01\x45\x0b"
    mod = decode_module(single_func(b"", b"\x7f", body))
    with pytest.raises(ValidationError):
        validate_module(mod)


def test_poly_select_valid_after_unreachable() -> None:
    # unreachable; i32.const 1; i32.const 0; select -> VALID (i32)
    body = b"\x00\x41\x01\x41\x00\x1b"
    validate_module(decode_module(single_func(b"", b"\x7f", body)))


def test_poly_select_invalid_mismatched_types() -> None:
    # i32.const 1; i64.const 2; i32.const 0; select -> REJECT!
    body = b"\x41\x01\x42\x02\x41\x00\x1b"
    with pytest.raises(ValidationError):
        validate_module(decode_module(single_func(b"", b"\x7f", body)))


def test_poly_select_invalid_after_unreachable_mismatched_with_cond() -> None:
    # unreachable; i32.const 1; i64.const 2; i32.const 0; select -> REJECT!
    body = b"\x00\x41\x01\x42\x02\x41\x00\x1b"
    with pytest.raises(ValidationError):
        validate_module(decode_module(single_func(b"", b"\x7f", body)))


def test_poly_br_underflow_before_unreachable_rejected() -> None:
    # block (result i32) br 0 end -> br 0 needs i32 on stack!
    body = b"\x02\x7f\x0c\x00\x0b"
    with pytest.raises(ValidationError):
        validate_module(decode_module(single_func(b"", b"\x7f", body)))


def test_poly_br_after_unreachable_accepted() -> None:
    # block (result i32) unreachable br 0 end -> VALID!
    body = b"\x02\x7f\x00\x0c\x00\x0b"
    validate_module(decode_module(single_func(b"", b"\x7f", body)))


def test_br_table_mismatched_label_types_rejected() -> None:
    # outer block (result i32), inner block (result i64), br_table [0] 1
    body = b"\x02\x7f\x02\x7e\x41\x00\x0e\x01\x00\x01\x0b\x0b"
    with pytest.raises(ValidationError):
        validate_module(decode_module(single_func(b"", b"\x7f", body)))


def test_if_without_else_nonempty_result_rejected() -> None:
    # i32.const 1 if (result i32) i32.const 2 end -> REJECT!
    body = b"\x41\x01\x04\x7f\x41\x02\x0b"
    with pytest.raises(ValidationError):
        validate_module(decode_module(single_func(b"", b"\x7f", body)))


def test_memory_alignment_exceeds_natural_rejected() -> None:
    # i32.load align=3 (8 bytes > 4 bytes natural width)
    body = b"\x41\x00\x28\x03\x00"
    with pytest.raises(ValidationError):
        validate_module(decode_module(single_func(b"", b"\x7f", body, mems=[b"\x00\x01"])))


def test_limits_min_gt_max_rejected() -> None:
    data = build_module(mems=[b"\x01\x05\x02"])
    with pytest.raises(ValidationError):
        validate_module(decode_module(data))


def test_memory_max_exceeds_65536_rejected() -> None:
    data = build_module(mems=[b"\x01\x00" + uleb(65537)])
    with pytest.raises(ValidationError):
        validate_module(decode_module(data))


def test_func_code_count_mismatch_rejected() -> None:
    data = build_module(types=[ftype(b"", b"")], funcs=[0, 0], codes=[func_body([], b"")])
    with pytest.raises(ValidationError):
        validate_module(decode_module(data))


def test_multiple_memories_rejected() -> None:
    data = build_module(mems=[b"\x00\x01", b"\x00\x01"])
    with pytest.raises(ValidationError):
        validate_module(decode_module(data))


def test_block_typeidx_with_params_and_results() -> None:
    # type 0: (i32) -> i32; type 1: () -> i32
    # block (type 0) adds 10 to param on stack!
    data = build_module(
        types=[ftype(b"\x7f", b"\x7f"), ftype(b"", b"\x7f")],
        funcs=[1],
        exports=[name_bytes("f") + b"\x00\x00"],
        codes=[func_body([], b"\x41\x20\x02\x00\x41\x0a\x6a\x0b")],
    )
    assert load(data).call("f") == 42


# ---------------------------------------------------------------------------
# 3. i32 / i64 semantics, wraparound, traps
# ---------------------------------------------------------------------------

def test_i32_div_s_overflow_traps() -> None:
    body = b"\x41" + sleb(-2147483648) + b"\x41" + sleb(-1) + b"\x6d"
    with pytest.raises(Trap):
        load(single_func(b"", b"\x7f", body)).call("f")


def test_i32_rem_s_int_min_neg1_is_zero() -> None:
    body = b"\x41" + sleb(-2147483648) + b"\x41" + sleb(-1) + b"\x6f"
    assert load(single_func(b"", b"\x7f", body)).call("f") == 0


def test_i32_div_s_and_rem_s_trunc_toward_zero() -> None:
    div_b = b"\x20\x00\x20\x01\x6d"
    rem_b = b"\x20\x00\x20\x01\x6f"
    assert load(single_func(b"\x7f\x7f", b"\x7f", div_b)).call("f", -7, 3) == -2
    assert load(single_func(b"\x7f\x7f", b"\x7f", rem_b)).call("f", -7, 3) == -1


def test_i32_div_by_zero_traps() -> None:
    for op in (b"\x6d", b"\x6e", b"\x6f", b"\x70"):
        with pytest.raises(Trap):
            load(single_func(b"\x7f\x7f", b"\x7f", b"\x20\x00\x20\x01" + op)).call("f", 10, 0)


def test_i32_signed_vs_unsigned_cmp_and_shr() -> None:
    assert load(single_func(b"\x7f\x7f", b"\x7f", b"\x20\x00\x20\x01\x48")).call("f", -1, 1) == 1  # lt_s
    assert load(single_func(b"\x7f\x7f", b"\x7f", b"\x20\x00\x20\x01\x49")).call("f", -1, 1) == 0  # lt_u
    assert load(single_func(b"\x7f\x7f", b"\x7f", b"\x20\x00\x20\x01\x75")).call("f", -16, 2) == -4  # shr_s
    assert load(single_func(b"\x7f\x7f", b"\x7f", b"\x20\x00\x20\x01\x76")).call("f", -1, 24) == 0xFF  # shr_u


def test_i32_wraparound_and_shift_masking() -> None:
    assert load(single_func(b"\x7f\x7f", b"\x7f", b"\x20\x00\x20\x01\x6a")).call("f", 0x7FFFFFFF, 1) == -2147483648
    assert load(single_func(b"\x7f\x7f", b"\x7f", b"\x20\x00\x20\x01\x74")).call("f", 1, 33) == 2  # 33 & 31 == 1
    assert load(single_func(b"\x7f\x7f", b"\x7f", b"\x20\x00\x20\x01\x77")).call("f", 1, 31) == -2147483648  # rotl
    assert load(single_func(b"\x7f\x7f", b"\x7f", b"\x20\x00\x20\x01\x78")).call("f", 1, 1) == -2147483648   # rotr


def test_i32_bit_ops() -> None:
    assert load(single_func(b"\x7f", b"\x7f", b"\x20\x00\x67")).call("f", 0) == 32       # clz
    assert load(single_func(b"\x7f", b"\x7f", b"\x20\x00\x68")).call("f", 0) == 32       # ctz
    assert load(single_func(b"\x7f", b"\x7f", b"\x20\x00\x68")).call("f", 16) == 4       # ctz
    assert load(single_func(b"\x7f", b"\x7f", b"\x20\x00\x69")).call("f", -1) == 32      # popcnt


def test_i64_ops_and_conversions() -> None:
    i64_min = -(1 << 63)
    body_div = b"\x42" + sleb(i64_min) + b"\x42" + sleb(-1) + b"\x7f"
    with pytest.raises(Trap):
        load(single_func(b"", b"\x7e", body_div)).call("f")
    body_rem = b"\x42" + sleb(i64_min) + b"\x42" + sleb(-1) + b"\x81"
    assert load(single_func(b"", b"\x7e", body_rem)).call("f") == 0
    # wrap_i64 & extend_i32_s / extend_i32_u
    assert load(single_func(b"\x7e", b"\x7f", b"\x20\x00\xa7")).call("f", 0x1_0000_002A) == 42
    assert load(single_func(b"\x7f", b"\x7e", b"\x20\x00\xac")).call("f", -1) == -1
    assert load(single_func(b"\x7f", b"\x7e", b"\x20\x00\xad")).call("f", -1) == 0xFFFFFFFF


# ---------------------------------------------------------------------------
# 4. Linear memory, data segments, bounds checks, memory.grow
# ---------------------------------------------------------------------------

def test_memory_data_segment_and_loads_stores() -> None:
    # data at offset 16: b"\x80\xff\x01\x02"
    dseg = b"\x00\x41\x10\x0b" + uleb(4) + b"\x80\xff\x01\x02"
    body = b"\x41\x10\x2c\x00\x00"  # i32.load8_s from 16 -> -128
    assert load(single_func(b"", b"\x7f", body, mems=[b"\x00\x01"], datas=[dseg])).call("f") == -128
    body_u = b"\x41\x10\x2d\x00\x00"  # i32.load8_u from 16 -> 128
    assert load(single_func(b"", b"\x7f", body_u, mems=[b"\x00\x01"], datas=[dseg])).call("f") == 128
    body_16s = b"\x41\x10\x2e\x00\x00"  # i32.load16_s from 16 (0xFF80) -> -128
    assert load(single_func(b"", b"\x7f", body_16s, mems=[b"\x00\x01"], datas=[dseg])).call("f") == -128
    # store + load roundtrip
    rt = b"\x41\x00\x20\x00\x36\x02\x00\x41\x00\x28\x02\x00"
    assert load(single_func(b"\x7f", b"\x7f", rt, mems=[b"\x00\x01"])).call("f", -123456) == -123456


def test_memory_effective_addr_no_32bit_wrap() -> None:
    # base = 0xFFFFFFFF, offset = 1 -> ea = 0x100000000 MUST TRAP, NOT wrap to 0!
    body = b"\x41" + sleb(-1) + b"\x28\x02\x01"
    with pytest.raises(Trap):
        load(single_func(b"", b"\x7f", body, mems=[b"\x00\x01"])).call("f")


def test_memory_oob_access_and_oob_data_segment_trap() -> None:
    # 1 page = 65536 bytes; loading 4 bytes at offset 65533 MUST trap
    body = b"\x41" + sleb(65533) + b"\x28\x02\x00"
    with pytest.raises(Trap):
        load(single_func(b"", b"\x7f", body, mems=[b"\x00\x01"])).call("f")
    # Data segment past end of memory traps on instantiate
    dseg = b"\x00\x41" + sleb(65535) + b"\x0b\x02ab"
    with pytest.raises(Trap):
        load(single_func(b"", b"", b"", mems=[b"\x01\x01\x01"], datas=[dseg]))


def test_memory_grow_and_max_limit() -> None:
    # mem min=1, max=3
    # grow(2) -> 1 (size now 3); grow(1) -> -1 (size still 3)
    body = (
        b"\x20\x00\x40\x00"  # memory.grow(delta)
    )
    inst = load(single_func(b"\x7f", b"\x7f", body, mems=[b"\x01\x01\x03"]))
    assert inst.memory_size() == 1
    assert inst.call("f", 2) == 1
    assert inst.memory_size() == 3
    assert inst.call("f", 1) == -1
    assert inst.memory_size() == 3


# ---------------------------------------------------------------------------
# 5. br_table, recursion, call_indirect table & signature checks
# ---------------------------------------------------------------------------

def test_br_table_dispatch() -> None:
    # switch(x): 0->10, 1->20, default->30
    body = (
        b"\x02\x7f"  # block out (result i32)
        b"\x02\x40"  #   block dft
        b"\x02\x40"  #     block c1
        b"\x02\x40"  #       block c0
        b"\x20\x00\x0e\x02\x00\x01\x02"  # br_table [0, 1] 2
        b"\x0b"      #     end c0
        b"\x41\x0a\x0c\x02"  # return 10
        b"\x0b"      #   end c1
        b"\x41\x14\x0c\x01"  # return 20
        b"\x0b"      # end dft
        b"\x41\x1e"  # return 30
        b"\x0b"      # end out
    )
    inst = load(single_func(b"\x7f", b"\x7f", body))
    assert inst.call("f", 0) == 10
    assert inst.call("f", 1) == 20
    assert inst.call("f", 2) == 30
    assert inst.call("f", 99) == 30


def test_call_indirect_dispatch_and_traps() -> None:
    # type 0: (i32) -> i32
    # type 1: (i32, i32) -> i32
    # func 0: add10(x) = x + 10 (type 0)
    # func 1: mul2(x) = x * 2 (type 0)
    # func 2: add(a, b) = a + b (type 1)
    # func 3: dispatch(idx, x) -> call_indirect type 0 (idx)
    # table size 4: elems at 0 = [func0, func1, func2] (slot 3 uninitialized)
    data = build_module(
        types=[
            ftype(b"\x7f", b"\x7f"),
            ftype(b"\x7f\x7f", b"\x7f"),
            ftype(b"\x7f\x7f", b"\x7f"),
        ],
        funcs=[0, 0, 1, 2],
        tables=[b"\x70\x01\x04\x04"],
        exports=[name_bytes("dispatch") + b"\x00\x03"],
        elems=[b"\x00\x41\x00\x0b\x03\x00\x01\x02"],
        codes=[
            func_body([], b"\x20\x00\x41\x0a\x6a"),
            func_body([], b"\x20\x00\x41\x02\x6c"),
            func_body([], b"\x20\x00\x20\x01\x6a"),
            func_body([], b"\x20\x01\x20\x00\x11\x00\x00"),
        ],
    )
    inst = load(data)
    assert inst.call("dispatch", 0, 7) == 17
    assert inst.call("dispatch", 1, 7) == 14
    # Slot 2 has wrong type signature (type 1 vs expected type 0)
    with pytest.raises(Trap):
        inst.call("dispatch", 2, 7)
    # Slot 3 is uninitialized
    with pytest.raises(Trap):
        inst.call("dispatch", 3, 7)
    # Slot 4 is out of bounds
    with pytest.raises(Trap):
        inst.call("dispatch", 4, 7)


def test_recursive_fibonacci_via_call() -> None:
    # fib(n): if n <= 1 return n; return fib(n-1) + fib(n-2)
    body = (
        b"\x20\x00\x41\x01\x4c"  # n <= 1
        b"\x04\x7f"
        b"\x20\x00"
        b"\x05"
        b"\x20\x00\x41\x01\x6b\x10\x00"
        b"\x20\x00\x41\x02\x6b\x10\x00"
        b"\x6a"
        b"\x0b"
    )
    inst = load(single_func(b"\x7f", b"\x7f", body))
    assert [inst.call("f", i) for i in range(11)] == [0, 1, 1, 2, 3, 5, 8, 13, 21, 34, 55]


def test_elem_segment_oob_traps_on_instantiate() -> None:
    data = build_module(
        types=[ftype(b"", b"")],
        funcs=[0],
        tables=[b"\x70\x01\x01\x01"],
        elems=[b"\x00\x41\x00\x0b\x02\x00\x00"],
        codes=[func_body([], b"")],
    )
    mod = decode_module(data)
    validate_module(mod)
    with pytest.raises(Trap):
        instantiate(mod)
