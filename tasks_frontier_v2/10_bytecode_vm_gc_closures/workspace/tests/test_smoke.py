from vmrt import VM, CodeObject, Instruction, OpCode


def test_basic_arithmetic():
    code = CodeObject(
        name="arith",
        constants=(10, 20, 3),
        instructions=(
            Instruction(OpCode.LOAD_CONST, 0),
            Instruction(OpCode.LOAD_CONST, 1),
            Instruction(OpCode.ADD),
            Instruction(OpCode.LOAD_CONST, 2),
            Instruction(OpCode.MUL),
            Instruction(OpCode.RETURN),
        ),
    )
    vm = VM()
    assert vm.execute(code) == 90


def test_simple_function_call():
    add_fn = CodeObject(
        name="add",
        param_count=2,
        local_count=2,
        instructions=(
            Instruction(OpCode.LOAD_LOCAL, 0),
            Instruction(OpCode.LOAD_LOCAL, 1),
            Instruction(OpCode.ADD),
            Instruction(OpCode.RETURN),
        ),
    )
    main = CodeObject(
        name="main",
        constants=(add_fn, 17, 25),
        instructions=(
            Instruction(OpCode.MAKE_CLOSURE, 0),
            Instruction(OpCode.LOAD_CONST, 1),
            Instruction(OpCode.LOAD_CONST, 2),
            Instruction(OpCode.CALL, 2),
            Instruction(OpCode.RETURN),
        ),
    )
    vm = VM()
    assert vm.execute(main) == 42


def test_conditional_branch():
    # abs(x)
    abs_fn = CodeObject(
        name="abs",
        param_count=1,
        local_count=1,
        constants=(0,),
        instructions=(
            Instruction(OpCode.LOAD_LOCAL, 0),
            Instruction(OpCode.LOAD_CONST, 0),
            Instruction(OpCode.LT),
            Instruction(OpCode.JUMP_IF_FALSE, 6),
            Instruction(OpCode.LOAD_LOCAL, 0),
            Instruction(OpCode.NEG),
            Instruction(OpCode.RETURN),
            Instruction(OpCode.LOAD_LOCAL, 0),
            Instruction(OpCode.RETURN),
        ),
    )
    vm = VM()
    assert vm.execute(abs_fn, [-7]) == 7
    assert vm.execute(abs_fn, [9]) == 9
