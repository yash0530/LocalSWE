import weakref

import pytest

from vmrt import (
    VM,
    ArrayObject,
    ClosureObject,
    CodeObject,
    GCColor,
    Instruction,
    OpCode,
    StackOverflowError,
    TableObject,
    TriColorGC,
    UpvalueObject,
    VMError,
)


I = Instruction
O = OpCode


# ---------------------------------------------------------------------------
# Helpers for building small bytecode programs
# ---------------------------------------------------------------------------


def _make_counter_pair_factory():
    """Returns CodeObject() -> [inc, get, set] closures all sharing local slot 0 (count)."""
    inc = CodeObject(
        name="inc",
        param_count=1,
        local_count=1,
        upvalue_specs=((True, 0),),
        instructions=(
            I(O.LOAD_UPVAL, 0),
            I(O.LOAD_LOCAL, 0),
            I(O.ADD),
            I(O.STORE_UPVAL, 0),
            I(O.LOAD_UPVAL, 0),
            I(O.RETURN),
        ),
    )
    get = CodeObject(
        name="get",
        param_count=0,
        local_count=0,
        upvalue_specs=((True, 0),),
        instructions=(
            I(O.LOAD_UPVAL, 0),
            I(O.RETURN),
        ),
    )
    setter = CodeObject(
        name="set",
        param_count=1,
        local_count=1,
        upvalue_specs=((True, 0),),
        instructions=(
            I(O.LOAD_LOCAL, 0),
            I(O.STORE_UPVAL, 0),
            I(O.LOAD_UPVAL, 0),
            I(O.RETURN),
        ),
    )
    factory = CodeObject(
        name="make_counter",
        param_count=1,
        local_count=1,
        constants=(inc, get, setter),
        instructions=(
            I(O.MAKE_CLOSURE, 0),
            I(O.MAKE_CLOSURE, 1),
            I(O.MAKE_CLOSURE, 2),
            I(O.NEW_ARRAY, 3),
            I(O.RETURN),
        ),
    )
    return factory


# ---------------------------------------------------------------------------
# 1. Closures & Lua-style open/closed mutable upvalues (10 tests)
# ---------------------------------------------------------------------------


def test_shared_sibling_closed_upvalues():
    vm = VM()
    pair = vm.execute(_make_counter_pair_factory(), [10])
    inc, get, setter = pair.items
    assert vm.call_closure(get) == 10
    assert vm.call_closure(inc, [5]) == 15
    assert vm.call_closure(get) == 15
    assert vm.call_closure(setter, [100]) == 100
    assert vm.call_closure(inc, [-7]) == 93
    assert vm.call_closure(get) == 93


def test_independent_closure_instances():
    vm = VM()
    f = _make_counter_pair_factory()
    a_inc, a_get, _ = vm.execute(f, [0]).items
    b_inc, b_get, _ = vm.execute(f, [1000]).items
    assert vm.call_closure(a_inc, [3]) == 3
    assert vm.call_closure(b_inc, [5]) == 1005
    assert vm.call_closure(a_get) == 3
    assert vm.call_closure(b_get) == 1005


def test_open_upvalue_observes_local_mutation_before_exit():
    getter = CodeObject(
        name="getter",
        upvalue_specs=((True, 0),),
        instructions=(I(O.LOAD_UPVAL, 0), I(O.RETURN)),
    )
    mutator = CodeObject(
        name="mutator",
        param_count=1,
        local_count=1,
        upvalue_specs=((True, 0),),
        instructions=(I(O.LOAD_LOCAL, 0), I(O.STORE_UPVAL, 0), I(O.LOAD_NIL), I(O.RETURN)),
    )
    outer = CodeObject(
        name="outer",
        local_count=3,
        constants=(getter, mutator, 1, 42, 99),
        instructions=(
            I(O.LOAD_CONST, 2),      # local 0 = 1
            I(O.STORE_LOCAL, 0),
            I(O.MAKE_CLOSURE, 0),    # local 1 = getter (open upval -> slot 0)
            I(O.STORE_LOCAL, 1),
            I(O.MAKE_CLOSURE, 1),    # local 2 = mutator (shares same open upval)
            I(O.STORE_LOCAL, 2),
            I(O.LOAD_CONST, 3),      # local 0 = 42
            I(O.STORE_LOCAL, 0),
            I(O.LOAD_LOCAL, 1),
            I(O.CALL, 0),            # 42
            I(O.LOAD_LOCAL, 2),
            I(O.LOAD_CONST, 4),      # mutator(99) -> updates local 0 directly!
            I(O.CALL, 1),
            I(O.POP),
            I(O.LOAD_LOCAL, 0),      # 99
            I(O.ADD),                # 42 + 99 = 141
            I(O.RETURN),
        ),
    )
    assert VM().execute(outer) == 141


def test_open_upvalue_identity_shared_between_siblings():
    g1 = CodeObject(name="g1", upvalue_specs=((True, 0),), instructions=(I(O.LOAD_UPVAL, 0), I(O.RETURN)))
    g2 = CodeObject(name="g2", upvalue_specs=((True, 0),), instructions=(I(O.LOAD_UPVAL, 0), I(O.RETURN)))
    outer = CodeObject(
        name="outer",
        local_count=1,
        constants=(g1, g2, 7),
        instructions=(
            I(O.LOAD_CONST, 2),
            I(O.STORE_LOCAL, 0),
            I(O.MAKE_CLOSURE, 0),
            I(O.MAKE_CLOSURE, 1),
            I(O.NEW_ARRAY, 2),
            I(O.RETURN),
        ),
    )
    arr = VM().execute(outer)
    c1, c2 = arr.items
    assert c1.upvalues[0] is c2.upvalues[0]
    assert not c1.upvalues[0].is_open
    assert c1.upvalues[0].closed_value == 7


def test_nested_three_level_upvalue_forwarding():
    # level0(x) -> level1() -> level2() mutating level0's x and reading it across all 3 levels
    lvl2_inc = CodeObject(
        name="lvl2_inc",
        upvalue_specs=((False, 0),),
        instructions=(
            I(O.LOAD_UPVAL, 0),
            I(O.LOAD_CONST, 0),
            I(O.ADD),
            I(O.STORE_UPVAL, 0),
            I(O.LOAD_UPVAL, 0),
            I(O.RETURN),
        ),
        constants=(10,),
    )
    lvl2_get = CodeObject(
        name="lvl2_get",
        upvalue_specs=((False, 0),),
        instructions=(I(O.LOAD_UPVAL, 0), I(O.RETURN)),
    )
    lvl1 = CodeObject(
        name="lvl1",
        upvalue_specs=((True, 0),),
        constants=(lvl2_inc, lvl2_get),
        instructions=(
            I(O.MAKE_CLOSURE, 0),
            I(O.MAKE_CLOSURE, 1),
            I(O.NEW_ARRAY, 2),
            I(O.RETURN),
        ),
    )
    lvl0 = CodeObject(
        name="lvl0",
        param_count=1,
        local_count=2,
        constants=(lvl1,),
        instructions=(
            I(O.MAKE_CLOSURE, 0),
            I(O.CALL, 0),
            I(O.RETURN),
        ),
    )
    vm = VM()
    inc, get = vm.execute(lvl0, [5]).items
    assert vm.call_closure(get) == 5
    assert vm.call_closure(inc) == 15
    assert vm.call_closure(inc) == 25
    assert vm.call_closure(get) == 25


def test_four_level_nested_closure_mutation():
    c3 = CodeObject(
        name="c3",
        param_count=1,
        local_count=1,
        upvalue_specs=((False, 0),),
        instructions=(I(O.LOAD_UPVAL, 0), I(O.LOAD_LOCAL, 0), I(O.MUL), I(O.STORE_UPVAL, 0), I(O.LOAD_UPVAL, 0), I(O.RETURN)),
    )
    c2 = CodeObject(name="c2", upvalue_specs=((False, 0),), constants=(c3,), instructions=(I(O.MAKE_CLOSURE, 0), I(O.RETURN)))
    c1 = CodeObject(name="c1", upvalue_specs=((True, 0),), constants=(c2,), instructions=(I(O.MAKE_CLOSURE, 0), I(O.RETURN)))
    c0 = CodeObject(
        name="c0",
        param_count=1,
        local_count=1,
        constants=(c1,),
        instructions=(I(O.MAKE_CLOSURE, 0), I(O.CALL, 0), I(O.CALL, 0), I(O.RETURN)),
    )
    vm = VM()
    mul_fn = vm.execute(c0, [3])
    assert vm.call_closure(mul_fn, [4]) == 12
    assert vm.call_closure(mul_fn, [5]) == 60


def test_loop_capture_shared_without_close_upvals():
    # Without CLOSE_UPVALS inside loop, all closures share the SAME open upvalue and see final i=4.
    ret_i = CodeObject(name="ret_i", upvalue_specs=((True, 0),), instructions=(I(O.LOAD_UPVAL, 0), I(O.RETURN)))
    loop_fn = CodeObject(
        name="loop_shared",
        local_count=2,
        constants=(0, 4, 1, ret_i),
        instructions=(
            I(O.LOAD_CONST, 0), I(O.STORE_LOCAL, 0),      # 0: i = 0
            I(O.NEW_TABLE), I(O.STORE_LOCAL, 1),          # 2: tbl = {}
            I(O.LOAD_LOCAL, 0), I(O.LOAD_CONST, 1), I(O.LT), I(O.JUMP_IF_FALSE, 17),  # 4..7
            I(O.LOAD_LOCAL, 1), I(O.LOAD_LOCAL, 0), I(O.MAKE_CLOSURE, 3), I(O.TABLE_SET),  # 8..11
            I(O.LOAD_LOCAL, 0), I(O.LOAD_CONST, 2), I(O.ADD), I(O.STORE_LOCAL, 0),  # 12..15
            I(O.JUMP, 4),                                 # 16
            I(O.LOAD_LOCAL, 1), I(O.RETURN),              # 17..18
        ),
    )
    vm = VM()
    tbl = vm.execute(loop_fn)
    assert [vm.call_closure(tbl.entries[i]) for i in range(4)] == [4, 4, 4, 4]


def test_loop_capture_independent_with_close_upvals():
    # With CLOSE_UPVALS 0 at end of each iteration, each closure gets independent closed value 0,1,2,3.
    ret_i = CodeObject(name="ret_i", upvalue_specs=((True, 0),), instructions=(I(O.LOAD_UPVAL, 0), I(O.RETURN)))
    loop_fn = CodeObject(
        name="loop_closed",
        local_count=2,
        constants=(0, 4, 1, ret_i),
        instructions=(
            I(O.LOAD_CONST, 0), I(O.STORE_LOCAL, 0),      # 0: i = 0
            I(O.NEW_TABLE), I(O.STORE_LOCAL, 1),          # 2: tbl = {}
            I(O.LOAD_LOCAL, 0), I(O.LOAD_CONST, 1), I(O.LT), I(O.JUMP_IF_FALSE, 18),  # 4..7
            I(O.LOAD_LOCAL, 1), I(O.LOAD_LOCAL, 0), I(O.MAKE_CLOSURE, 3), I(O.TABLE_SET),  # 8..11
            I(O.CLOSE_UPVALS, 0),                         # 12: close slot 0!
            I(O.LOAD_LOCAL, 0), I(O.LOAD_CONST, 2), I(O.ADD), I(O.STORE_LOCAL, 0),  # 13..16
            I(O.JUMP, 4),                                 # 17
            I(O.LOAD_LOCAL, 1), I(O.RETURN),              # 18..19
        ),
    )
    vm = VM()
    tbl = vm.execute(loop_fn)
    assert [vm.call_closure(tbl.entries[i]) for i in range(4)] == [0, 1, 2, 3]


def test_close_upvals_partial_slot_range():
    # Local 0 stays open while local 1 is closed by CLOSE_UPVALS 1.
    g0 = CodeObject(name="g0", upvalue_specs=((True, 0),), instructions=(I(O.LOAD_UPVAL, 0), I(O.RETURN)))
    g1 = CodeObject(name="g1", upvalue_specs=((True, 1),), instructions=(I(O.LOAD_UPVAL, 0), I(O.RETURN)))
    outer = CodeObject(
        name="partial_close",
        local_count=4,
        constants=(10, 20, 100, 200, g0, g1),
        instructions=(
            I(O.LOAD_CONST, 0), I(O.STORE_LOCAL, 0),  # a = 10
            I(O.LOAD_CONST, 1), I(O.STORE_LOCAL, 1),  # b = 20
            I(O.MAKE_CLOSURE, 4), I(O.STORE_LOCAL, 2),  # g0 -> a
            I(O.MAKE_CLOSURE, 5), I(O.STORE_LOCAL, 3),  # g1 -> b
            I(O.CLOSE_UPVALS, 1),                       # close b only!
            I(O.LOAD_CONST, 2), I(O.STORE_LOCAL, 0),  # a = 100 (g0 sees 100!)
            I(O.LOAD_CONST, 3), I(O.STORE_LOCAL, 1),  # b = 200 (g1 still sees 20!)
            I(O.LOAD_LOCAL, 2), I(O.CALL, 0),
            I(O.LOAD_LOCAL, 3), I(O.CALL, 0),
            I(O.NEW_ARRAY, 2), I(O.RETURN),
        ),
    )
    assert VM().execute(outer).items == [100, 20]


def test_upvalue_closed_on_exception_unwind():
    # Closure created inside callee capturing local slot 0, stored in global, then callee raises.
    reader = CodeObject(name="reader", upvalue_specs=((True, 0),), instructions=(I(O.LOAD_UPVAL, 0), I(O.RETURN)))
    boom = CodeObject(
        name="boom",
        local_count=1,
        constants=(777, reader, "err"),
        instructions=(
            I(O.LOAD_CONST, 0), I(O.STORE_LOCAL, 0),
            I(O.MAKE_CLOSURE, 1), I(O.STORE_GLOBAL, "leaked"),
            I(O.LOAD_CONST, 2), I(O.RAISE),
        ),
    )
    vm = VM()
    with pytest.raises(VMError) as exc_info:
        vm.execute(boom)
    assert exc_info.value.value == "err"
    cl = vm.globals["leaked"]
    assert not cl.upvalues[0].is_open
    assert vm.call_closure(cl) == 777
    assert vm.open_upvalues == []


# ---------------------------------------------------------------------------
# 2. Proper Tail-Call Optimization (7 tests)
# ---------------------------------------------------------------------------


def test_tail_call_100k_sum_constant_stack():
    # sum_acc(n, acc) = acc if n == 0 else tail sum_acc(n - 1, acc + n)
    sum_acc = CodeObject(
        name="sum_acc",
        param_count=2,
        local_count=2,
        constants=(0, 1),
        instructions=(
            I(O.LOAD_LOCAL, 0), I(O.LOAD_CONST, 0), I(O.EQ), I(O.JUMP_IF_FALSE, 6),
            I(O.LOAD_LOCAL, 1), I(O.RETURN),
            I(O.LOAD_GLOBAL, "sum_acc"),
            I(O.LOAD_LOCAL, 0), I(O.LOAD_CONST, 1), I(O.SUB),
            I(O.LOAD_LOCAL, 1), I(O.LOAD_LOCAL, 0), I(O.ADD),
            I(O.TAIL_CALL, 2),
        ),
    )
    vm = VM(max_call_depth=16)
    cl = ClosureObject(sum_acc)
    vm.gc.allocate(cl)
    vm.globals["sum_acc"] = cl
    n = 100_000
    assert vm.call_closure(cl, [n, 0]) == n * (n + 1) // 2
    assert vm.max_frame_depth == 1
    assert vm.tail_calls_executed == n
    assert vm.stack == []
    assert vm.frames == []


def test_tail_call_100k_mutual_recursion_even_odd():
    is_even = CodeObject(
        name="is_even",
        param_count=1,
        local_count=1,
        constants=(0, True, 1),
        instructions=(
            I(O.LOAD_LOCAL, 0), I(O.LOAD_CONST, 0), I(O.EQ), I(O.JUMP_IF_FALSE, 6),
            I(O.LOAD_CONST, 1), I(O.RETURN),
            I(O.LOAD_GLOBAL, "is_odd"),
            I(O.LOAD_LOCAL, 0), I(O.LOAD_CONST, 2), I(O.SUB),
            I(O.TAIL_CALL, 1),
        ),
    )
    is_odd = CodeObject(
        name="is_odd",
        param_count=1,
        local_count=1,
        constants=(0, False, 1),
        instructions=(
            I(O.LOAD_LOCAL, 0), I(O.LOAD_CONST, 0), I(O.EQ), I(O.JUMP_IF_FALSE, 6),
            I(O.LOAD_CONST, 1), I(O.RETURN),
            I(O.LOAD_GLOBAL, "is_even"),
            I(O.LOAD_LOCAL, 0), I(O.LOAD_CONST, 2), I(O.SUB),
            I(O.TAIL_CALL, 1),
        ),
    )
    vm = VM(max_call_depth=16)
    ev = ClosureObject(is_even)
    od = ClosureObject(is_odd)
    vm.gc.allocate(ev)
    vm.gc.allocate(od)
    vm.globals["is_even"] = ev
    vm.globals["is_odd"] = od
    assert vm.call_closure(ev, [100_000]) is True
    assert vm.call_closure(ev, [100_001]) is False
    assert vm.max_frame_depth == 1
    assert vm.tail_calls_executed == 200_001


def test_non_tail_call_still_raises_stack_overflow():
    rec = CodeObject(
        name="rec",
        param_count=1,
        local_count=1,
        constants=(0, 1),
        instructions=(
            I(O.LOAD_LOCAL, 0), I(O.LOAD_CONST, 0), I(O.EQ), I(O.JUMP_IF_FALSE, 6),
            I(O.LOAD_CONST, 0), I(O.RETURN),
            I(O.LOAD_GLOBAL, "rec"),
            I(O.LOAD_LOCAL, 0), I(O.LOAD_CONST, 1), I(O.SUB),
            I(O.CALL, 1),
            I(O.RETURN),
        ),
    )
    vm = VM(max_call_depth=20)
    cl = ClosureObject(rec)
    vm.gc.allocate(cl)
    vm.globals["rec"] = cl
    with pytest.raises(StackOverflowError):
        vm.call_closure(cl, [50])


def test_tail_call_closes_open_upvalues_before_overwrite():
    """CRITICAL: TAIL_CALL must close open upvalues before overwriting frame slots with callee args."""
    get_x = CodeObject(name="get_x", upvalue_specs=((True, 0),), instructions=(I(O.LOAD_UPVAL, 0), I(O.RETURN)))
    callee = CodeObject(name="callee", param_count=1, local_count=1, instructions=(I(O.LOAD_LOCAL, 0), I(O.RETURN)))
    caller = CodeObject(
        name="caller",
        param_count=1,
        local_count=1,
        constants=(get_x, callee, 9999),
        instructions=(
            I(O.MAKE_CLOSURE, 0), I(O.STORE_GLOBAL, "saved_getter"),
            I(O.MAKE_CLOSURE, 1),
            I(O.LOAD_CONST, 2),
            I(O.TAIL_CALL, 1),
        ),
    )
    vm = VM()
    ret = vm.execute(caller, [1234])
    assert ret == 9999
    saved = vm.globals["saved_getter"]
    assert not saved.upvalues[0].is_open
    assert vm.call_closure(saved) == 1234


def test_tail_call_different_arity_and_local_count():
    big = CodeObject(
        name="big",
        param_count=3,
        local_count=6,
        instructions=(
            I(O.LOAD_LOCAL, 0), I(O.LOAD_LOCAL, 1), I(O.ADD),
            I(O.LOAD_LOCAL, 2), I(O.ADD), I(O.STORE_LOCAL, 5),
            I(O.LOAD_LOCAL, 5), I(O.RETURN),
        ),
    )
    small = CodeObject(
        name="small",
        param_count=1,
        local_count=1,
        constants=(big, 10, 20),
        instructions=(
            I(O.MAKE_CLOSURE, 0),
            I(O.LOAD_LOCAL, 0),
            I(O.LOAD_CONST, 1),
            I(O.LOAD_CONST, 2),
            I(O.TAIL_CALL, 3),
        ),
    )
    vm = VM()
    assert vm.execute(small, [12]) == 42
    assert vm.max_frame_depth == 1


def test_tail_call_inside_try_finally_runs_finally():
    callee = CodeObject(name="callee", param_count=1, local_count=1, instructions=(I(O.LOAD_LOCAL, 0), I(O.RETURN)))
    fn = CodeObject(
        name="tc_finally",
        constants=(callee, 42, "finally_ran"),
        instructions=(
            I(O.SETUP_TRY, (None, 6)),   # 0: finally at pc 6
            I(O.MAKE_CLOSURE, 0),        # 1
            I(O.LOAD_CONST, 1),          # 2
            I(O.TAIL_CALL, 1),           # 3: must NOT skip finally!
            I(O.EXIT_TRY),               # 4
            I(O.RETURN),                 # 5
            I(O.LOAD_CONST, 2),          # 6: finally body
            I(O.STORE_GLOBAL, "log"),    # 7
            I(O.END_FINALLY),            # 8
        ),
    )
    vm = VM()
    assert vm.execute(fn) == 42
    assert vm.globals["log"] == "finally_ran"


def test_tail_call_inside_try_catch_catches_callee_error():
    boom = CodeObject(name="boom", constants=("kaboom",), instructions=(I(O.LOAD_CONST, 0), I(O.RAISE)))
    fn = CodeObject(
        name="tc_catch",
        constants=(boom,),
        instructions=(
            I(O.SETUP_TRY, (4, None)),  # 0: catch at 4
            I(O.MAKE_CLOSURE, 0),       # 1
            I(O.TAIL_CALL, 0),          # 2: must let catch handle boom!
            I(O.EXIT_TRY),              # 3
            I(O.RETURN),                # 4: catch receives exception value and returns it
        ),
    )
    vm = VM()
    assert vm.execute(fn) == "kaboom"


# ---------------------------------------------------------------------------
# 3. Structured try / catch / finally unwinding (9 tests)
# ---------------------------------------------------------------------------


def test_try_catch_normal_skips_catch():
    fn = CodeObject(
        name="t",
        constants=(10, 20),
        instructions=(
            I(O.SETUP_TRY, (4, None)),
            I(O.LOAD_CONST, 0),
            I(O.EXIT_TRY),
            I(O.RETURN),
            I(O.POP),
            I(O.LOAD_CONST, 1),
            I(O.EXIT_CATCH),
            I(O.RETURN),
        ),
    )
    assert VM().execute(fn) == 10


def test_try_catch_handles_raise():
    fn = CodeObject(
        name="t",
        constants=("oops",),
        instructions=(
            I(O.SETUP_TRY, (3, None)),
            I(O.LOAD_CONST, 0),
            I(O.RAISE),
            I(O.RETURN),
        ),
    )
    assert VM().execute(fn) == "oops"


def test_try_finally_normal_path_runs_finally():
    fn = CodeObject(
        name="t",
        constants=(1, 2),
        instructions=(
            I(O.LOAD_CONST, 0), I(O.STORE_GLOBAL, "f"),  # 0..1
            I(O.SETUP_TRY, (None, 4)),                   # 2
            I(O.EXIT_TRY),                               # 3 -> jumps to finally at 4
            I(O.LOAD_CONST, 1), I(O.STORE_GLOBAL, "f"),  # 4..5
            I(O.END_FINALLY),                            # 6 -> falls through to 7
            I(O.LOAD_GLOBAL, "f"), I(O.RETURN),          # 7..8
        ),
    )
    vm = VM()
    assert vm.execute(fn) == 2


def test_try_finally_return_runs_finally_and_preserves_return():
    fn = CodeObject(
        name="t",
        constants=(42, "ran"),
        instructions=(
            I(O.SETUP_TRY, (None, 3)),
            I(O.LOAD_CONST, 0),
            I(O.RETURN),
            I(O.LOAD_CONST, 1),
            I(O.STORE_GLOBAL, "trace"),
            I(O.END_FINALLY),
        ),
    )
    vm = VM()
    assert vm.execute(fn) == 42
    assert vm.globals["trace"] == "ran"


def test_finally_return_overrides_try_return():
    fn = CodeObject(
        name="t",
        constants=(1, 2),
        instructions=(
            I(O.SETUP_TRY, (None, 3)),
            I(O.LOAD_CONST, 0),
            I(O.RETURN),
            I(O.LOAD_CONST, 1),
            I(O.RETURN),
        ),
    )
    assert VM().execute(fn) == 2


def test_finally_return_suppresses_exception():
    fn = CodeObject(
        name="t",
        constants=("bad", "recovered"),
        instructions=(
            I(O.SETUP_TRY, (None, 3)),
            I(O.LOAD_CONST, 0),
            I(O.RAISE),
            I(O.LOAD_CONST, 1),
            I(O.RETURN),
        ),
    )
    assert VM().execute(fn) == "recovered"


def test_finally_raise_overrides_original_exception():
    fn = CodeObject(
        name="t",
        constants=("first", "second"),
        instructions=(
            I(O.SETUP_TRY, (None, 3)),
            I(O.LOAD_CONST, 0),
            I(O.RAISE),
            I(O.LOAD_CONST, 1),
            I(O.RAISE),
        ),
    )
    with pytest.raises(VMError) as exc_info:
        VM().execute(fn)
    assert exc_info.value.value == "second"


def test_finally_raise_overrides_return():
    fn = CodeObject(
        name="t",
        constants=(123, "boom_finally"),
        instructions=(
            I(O.SETUP_TRY, (None, 3)),
            I(O.LOAD_CONST, 0),
            I(O.RETURN),
            I(O.LOAD_CONST, 1),
            I(O.RAISE),
        ),
    )
    with pytest.raises(VMError) as exc_info:
        VM().execute(fn)
    assert exc_info.value.value == "boom_finally"


def test_nested_try_finally_order_on_return():
    # Outer finally runs AFTER inner finally when returning from inner try.
    fn = CodeObject(
        name="nested_fin",
        local_count=1,
        constants=("inner", "outer", 99),
        instructions=(
            I(O.NEW_TABLE), I(O.STORE_GLOBAL, "log"),                                                    # 0..1
            I(O.SETUP_TRY, (None, 11)),                                                                  # 2: outer finally at 11
            I(O.SETUP_TRY, (None, 6)),                                                                   # 3: inner finally at 6
            I(O.LOAD_CONST, 2),                                                                          # 4: return 99
            I(O.RETURN),                                                                                 # 5
            I(O.LOAD_GLOBAL, "log"), I(O.LOAD_CONST, 0), I(O.LOAD_CONST, 2), I(O.TABLE_SET),             # 6..9
            I(O.END_FINALLY),                                                                            # 10
            I(O.LOAD_GLOBAL, "log"), I(O.LOAD_CONST, 1),                                                 # 11..12
            I(O.LOAD_GLOBAL, "log"), I(O.LOAD_CONST, 0), I(O.TABLE_GET), I(O.TABLE_SET),                 # 13..16
            I(O.END_FINALLY),                                                                            # 17
        ),
    )
    vm = VM()
    assert vm.execute(fn) == 99
    assert vm.globals["log"].entries["inner"] == 99
    assert vm.globals["log"].entries["outer"] == 99


def test_cross_frame_exception_unwind_and_catch():
    deep = CodeObject(name="deep", constants=("deep_err",), instructions=(I(O.LOAD_CONST, 0), I(O.RAISE)))
    mid = CodeObject(
        name="mid",
        constants=(deep, "mid_fin"),
        instructions=(
            I(O.SETUP_TRY, (None, 5)),
            I(O.MAKE_CLOSURE, 0),
            I(O.CALL, 0),
            I(O.EXIT_TRY),
            I(O.RETURN),
            I(O.LOAD_CONST, 1),
            I(O.STORE_GLOBAL, "mid_ran"),
            I(O.END_FINALLY),
        ),
    )
    top = CodeObject(
        name="top",
        constants=(mid,),
        instructions=(
            I(O.SETUP_TRY, (5, None)),
            I(O.MAKE_CLOSURE, 0),
            I(O.CALL, 0),
            I(O.EXIT_TRY),
            I(O.RETURN),
            I(O.RETURN),  # catch returns caught value
        ),
    )
    vm = VM()
    assert vm.execute(top) == "deep_err"
    assert vm.globals["mid_ran"] == "mid_fin"


def test_catch_rethrow_runs_finally_and_propagates():
    fn = CodeObject(
        name="rethrow",
        constants=("orig", "fin_ok"),
        instructions=(
            I(O.SETUP_TRY, (3, 5)),
            I(O.LOAD_CONST, 0),
            I(O.RAISE),
            # 3: catch re-raises caught value
            I(O.RAISE),
            I(O.EXIT_CATCH),
            # 5: finally
            I(O.LOAD_CONST, 1),
            I(O.STORE_GLOBAL, "fin"),
            I(O.END_FINALLY),
        ),
    )
    vm = VM()
    with pytest.raises(VMError) as exc_info:
        vm.execute(fn)
    assert exc_info.value.value == "orig"
    assert vm.globals["fin"] == "fin_ok"


# ---------------------------------------------------------------------------
# 4. Tri-Color Mark-and-Sweep GC (10 tests)
# ---------------------------------------------------------------------------


def test_gc_collects_self_referential_table_cycle():
    vm = VM(auto_gc=False)
    t = TableObject()
    t.entries["self"] = t
    vm.gc.allocate(t)
    w = weakref.ref(t)
    del t
    assert vm.gc.live_count == 1
    collected = vm.collect_garbage()
    assert collected == 1
    assert vm.gc.live_count == 0
    assert w() is None


def test_gc_collects_mutual_array_table_closure_cycle():
    vm = VM(auto_gc=False)
    arr = ArrayObject()
    tbl = TableObject()
    uv = UpvalueObject(closed_value=arr)
    cl = ClosureObject(CodeObject("cyc", ()), [uv])
    arr.items.append(tbl)
    tbl.entries["fn"] = cl
    for obj in (arr, tbl, uv, cl):
        vm.gc.allocate(obj)
    refs = [weakref.ref(o) for o in (arr, tbl, uv, cl)]
    del obj, arr, tbl, uv, cl
    assert vm.gc.live_count == 4
    assert vm.collect_garbage() == 4
    assert vm.gc.live_count == 0
    assert all(r() is None for r in refs)


def test_gc_keeps_objects_alive_through_closed_upvalues():
    vm = VM(auto_gc=False)
    secret = ArrayObject([1, 2, 3])
    vm.gc.allocate(secret)
    uv = UpvalueObject(closed_value=secret)
    vm.gc.allocate(uv)
    cl = ClosureObject(CodeObject("holder", ()), [uv])
    vm.gc.allocate(cl)
    vm.globals["keeper"] = cl
    del secret, uv, cl
    assert vm.collect_garbage() == 0
    assert vm.gc.live_count == 3
    assert vm.globals["keeper"].upvalues[0].closed_value.items == [1, 2, 3]


def test_gc_keeps_table_keys_alive():
    vm = VM(auto_gc=False)
    key_obj = ArrayObject(["k"])
    val_obj = ArrayObject(["v"])
    tbl = TableObject({key_obj: val_obj})
    for o in (key_obj, val_obj, tbl):
        vm.gc.allocate(o)
    vm.globals["root"] = tbl
    del key_obj, val_obj, tbl
    assert vm.collect_garbage() == 0
    assert vm.gc.live_count == 3


def test_gc_keeps_pending_finally_exception_alive():
    # Trigger auto-GC inside a finally block while a heap object exception lives ONLY in TryFrame.pending_action.
    vm = VM(gc_threshold=2, auto_gc=True)
    exc = ArrayObject(["precious"])
    vm.gc.allocate(exc)
    vm.globals["tmp"] = exc
    w_exc = weakref.ref(exc)
    del exc
    fn = CodeObject(
        name="pending_gc",
        instructions=(
            I(O.SETUP_TRY, (None, 5)),                   # 0
            I(O.LOAD_GLOBAL, "tmp"),                     # 1
            I(O.LOAD_NIL), I(O.STORE_GLOBAL, "tmp"),     # 2..3
            I(O.RAISE),                                  # 4
            # 5: finally allocates several garbage objects to trigger auto-GC!
            I(O.NEW_TABLE), I(O.POP),
            I(O.NEW_TABLE), I(O.POP),
            I(O.NEW_TABLE), I(O.POP),
            I(O.NEW_TABLE), I(O.POP),
            I(O.NEW_TABLE), I(O.POP),
            I(O.END_FINALLY),
        ),
    )
    with pytest.raises(VMError) as exc_info:
        vm.execute(fn)
    assert isinstance(exc_info.value.value, ArrayObject)
    assert exc_info.value.value.items == ["precious"]
    assert exc_info.value.value.alive is True
    assert w_exc() is exc_info.value.value
    assert vm.gc.collections >= 1


def test_gc_incremental_stepping_and_write_barrier():
    gc = TriColorGC(threshold=100, auto_collect=False)
    other_root = TableObject()
    root = TableObject()
    child = ArrayObject([1, 2, 3])
    garbage = TableObject()
    garbage.entries["loop"] = garbage
    gc.allocate(other_root)
    gc.allocate(root)
    gc.allocate(child)
    gc.allocate(garbage)

    # Start cycle with [other_root, root] so gray stack pops root first while other_root keeps cycle active.
    gc.start_cycle([other_root, root])
    # Step 1: marks root BLACK while other_root remains GRAY.
    done = gc.step(1)
    assert not done
    assert root.color == GCColor.BLACK
    assert child.color == GCColor.WHITE

    # Mutator attaches WHITE child to BLACK root and fires write barrier!
    root.entries["child"] = child
    gc.write_barrier(root, child)
    gc.verify_invariants()
    assert child.color == GCColor.GRAY

    # Finish cycle: root, other_root, child MUST survive; garbage MUST be collected!
    while not gc.step(1):
        gc.verify_invariants()
    assert root.alive is True
    assert other_root.alive is True
    assert child.alive is True
    assert garbage.alive is False
    assert gc.live_count == 3
    assert gc.total_collected == 1


def test_gc_verify_invariants_detects_missing_barrier():
    gc = TriColorGC(auto_collect=False)
    keep_busy = TableObject()
    parent = TableObject()
    child = ArrayObject()
    gc.allocate(keep_busy)
    gc.allocate(parent)
    gc.allocate(child)
    gc.start_cycle([keep_busy, parent])
    done = gc.step(1)
    assert not done
    assert parent.color == GCColor.BLACK
    parent.entries["bad"] = child  # intentionally skip write_barrier
    with pytest.raises(AssertionError):
        gc.verify_invariants()


def test_gc_cycle_stress_zero_leaks():
    # Allocate 500 cyclic pairs in batches, verify all unreachable cycles are reclaimed.
    vm = VM(gc_threshold=32, auto_gc=False)
    for _ in range(500):
        a = TableObject()
        b = TableObject()
        a.entries["peer"] = b
        b.entries["peer"] = a
        vm.gc.allocate(a)
        vm.gc.allocate(b)
    assert vm.gc.live_count == 1000
    collected = vm.collect_garbage()
    assert collected == 1000
    assert vm.gc.live_count == 0
    assert vm.gc.total_collected == 1000


def test_gc_auto_collect_under_vm_allocation_stress():
    # Loop creating 300 temporary cyclic tables inside VM bytecode with auto-GC enabled.
    ins = (
        I(O.LOAD_CONST, 0), I(O.STORE_LOCAL, 0),                                   # 0, 1
        I(O.LOAD_LOCAL, 0), I(O.LOAD_CONST, 1), I(O.LT), I(O.JUMP_IF_FALSE, 23),   # 2, 3, 4, 5
        I(O.NEW_TABLE), I(O.STORE_LOCAL, 1),                                       # 6, 7
        I(O.NEW_TABLE), I(O.STORE_LOCAL, 2),                                       # 8, 9
        I(O.LOAD_LOCAL, 1), I(O.LOAD_CONST, 3), I(O.LOAD_LOCAL, 2), I(O.TABLE_SET),  # 10..13
        I(O.LOAD_LOCAL, 2), I(O.LOAD_CONST, 3), I(O.LOAD_LOCAL, 1), I(O.TABLE_SET),  # 14..17
        I(O.LOAD_LOCAL, 0), I(O.LOAD_CONST, 2), I(O.ADD), I(O.STORE_LOCAL, 0),     # 18..21
        I(O.JUMP, 2),                                                              # 22
        I(O.LOAD_LOCAL, 0), I(O.RETURN),                                           # 23, 24
    )
    fn = CodeObject(name="stress", local_count=3, constants=(0, 300, 1, "peer"), instructions=ins)
    vm = VM(gc_threshold=20, auto_gc=True)
    assert vm.execute(fn) == 300
    assert vm.gc.collections >= 3
    vm.collect_garbage()
    assert vm.gc.live_count == 0


def test_gc_prunes_dead_open_upvalues():
    # Create a closure capturing local 0, drop it while frame is still active, run GC -> open_upvalues pruned!
    reader = CodeObject(name="r", upvalue_specs=((True, 0),), instructions=(I(O.LOAD_UPVAL, 0), I(O.RETURN)))
    fn = CodeObject(
        name="prune",
        local_count=1,
        constants=(reader, 55),
        instructions=(
            I(O.LOAD_CONST, 1), I(O.STORE_LOCAL, 0),
            I(O.MAKE_CLOSURE, 0), I(O.POP),  # closure immediately dropped while slot 0 still live!
            I(O.NEW_TABLE), I(O.POP),
            I(O.NEW_TABLE), I(O.POP),
            I(O.NEW_TABLE), I(O.POP),
            I(O.LOAD_LOCAL, 0), I(O.RETURN),
        ),
    )
    vm = VM(gc_threshold=2, auto_gc=True)
    assert vm.execute(fn) == 55
    vm.collect_garbage()
    assert vm.open_upvalues == []
    assert vm.gc.live_count == 0


def test_runtime_errors_catchable_inside_try():
    fn = CodeObject(
        name="div0",
        constants=(1, 0),
        instructions=(
            I(O.SETUP_TRY, (5, None)),
            I(O.LOAD_CONST, 0),
            I(O.LOAD_CONST, 1),
            I(O.DIV),
            I(O.EXIT_TRY),
            I(O.RETURN),
        ),
    )
    exc = VM().execute(fn)
    assert isinstance(exc, ZeroDivisionError)


def test_nested_try_finally_return_override_preserves_outer_finally():
    fn = CodeObject(
        name="nested_override",
        constants=(1, 2, "outer_ran"),
        instructions=(
            I(O.SETUP_TRY, (None, 9)),     # 0: outer finally at 9
            I(O.SETUP_TRY, (None, 4)),     # 1: inner finally at 4
            I(O.LOAD_CONST, 0),            # 2: return 1
            I(O.RETURN),                   # 3
            I(O.LOAD_CONST, 1),            # 4: inner finally overrides with return 2!
            I(O.RETURN),                   # 5
            I(O.LOAD_NIL),                 # 6
            I(O.LOAD_NIL),                 # 7
            I(O.LOAD_NIL),                 # 8
            I(O.LOAD_CONST, 2),            # 9: outer finally MUST still run!
            I(O.STORE_GLOBAL, "outer"),    # 10
            I(O.END_FINALLY),              # 11
        ),
    )
    vm = VM()
    assert vm.execute(fn) == 2
    assert vm.globals["outer"] == "outer_ran"
