"""Basic smoke tests for wasmvm."""

from wasmvm import load


def _uleb(n: int) -> bytes:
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


def _sec(sec_id: int, payload: bytes) -> bytes:
    return bytes([sec_id]) + _uleb(len(payload)) + payload


def _vec(items: list[bytes]) -> bytes:
    return _uleb(len(items)) + b"".join(items)


def _wasm_add() -> bytes:
    # (func (export "add") (param i32 i32) (result i32) local.get 0 local.get 1 i32.add)
    types = _sec(1, _vec([b"\x60\x02\x7f\x7f\x01\x7f"]))
    funcs = _sec(3, _vec([b"\x00"]))
    exps = _sec(7, _vec([_uleb(3) + b"add\x00\x00"]))
    body = b"\x00\x20\x00\x20\x01\x6a\x0b"
    codes = _sec(10, _vec([_uleb(len(body)) + body]))
    return b"\x00asm\x01\x00\x00\x00" + types + funcs + exps + codes


def _wasm_sum_loop() -> bytes:
    # sum(n): 1 + 2 + ... + n using loop + br_if
    # locals: param 0 = n, local 1 = acc, local 2 = i
    types = _sec(1, _vec([b"\x60\x01\x7f\x01\x7f"]))
    funcs = _sec(3, _vec([b"\x00"]))
    exps = _sec(7, _vec([_uleb(3) + b"sum\x00\x00"]))
    code = (
        b"\x01\x02\x7f"  # 2 i32 locals
        b"\x02\x40"      # block
        b"\x03\x40"      #   loop
        b"\x20\x02\x20\x00\x4c\x04\x40"  # if i <= n
        b"\x20\x01\x20\x02\x6a\x21\x01"  #   acc = acc + i
        b"\x20\x02\x41\x01\x6a\x21\x02"  #   i = i + 1
        b"\x0c\x01"                      #   br 1 (continue loop)
        b"\x0b"                          # end if
        b"\x0b"                          # end loop
        b"\x0b"                          # end block
        b"\x20\x01\x0b"                  # return acc
    )
    codes = _sec(10, _vec([_uleb(len(code)) + code]))
    return b"\x00asm\x01\x00\x00\x00" + types + funcs + exps + codes


def test_smoke_add() -> None:
    inst = load(_wasm_add())
    assert inst.call("add", 19, 23) == 42
    assert inst.call("add", -5, 5) == 0


def test_smoke_loop() -> None:
    inst = load(_wasm_sum_loop())
    assert inst.call("sum", 0) == 0
    assert inst.call("sum", 10) == 55
    assert inst.call("sum", 100) == 5050
