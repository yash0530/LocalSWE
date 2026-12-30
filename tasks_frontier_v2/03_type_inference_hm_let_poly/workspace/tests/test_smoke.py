"""Basic smoke tests for the Hindley-Milner type inference engine."""
import pytest

from hm import (
    App,
    BinOp,
    BoolLit,
    If,
    IntLit,
    Lam,
    Let,
    Scheme,
    StrLit,
    TBool,
    TFun,
    TInt,
    TString,
    Tuple,
    TVar,
    UnitLit,
    TUnit,
    UnificationError,
    Var,
    alpha_equiv,
    infer_expr,
    infer_scheme,
    schemes_equiv,
)


def test_literals():
    assert infer_expr(IntLit(42)) == TInt
    assert infer_expr(BoolLit(True)) == TBool
    assert infer_expr(StrLit("hi")) == TString
    assert infer_expr(UnitLit()) == TUnit


def test_identity_lambda():
    expr = Lam("x", Var("x"))
    scheme = infer_scheme(expr)
    a = TVar(999)
    assert schemes_equiv(scheme, Scheme(frozenset({999}), TFun(a, a)))


def test_let_polymorphism_basic():
    # let id = fun x -> x in (id 1, id true)
    expr = Let(
        "id",
        Lam("x", Var("x")),
        Tuple((App(Var("id"), IntLit(1)), App(Var("id"), BoolLit(True)))),
    )
    t = infer_expr(expr)
    assert alpha_equiv(t, infer_expr(Tuple((IntLit(0), BoolLit(False)))))


def test_if_and_binop():
    expr = Lam("x", If(BinOp("==", Var("x"), IntLit(0)), IntLit(1), BinOp("+", Var("x"), IntLit(2))))
    assert infer_expr(expr) == TFun(TInt, TInt)


def test_simple_type_mismatch():
    with pytest.raises(UnificationError):
        infer_expr(BinOp("+", IntLit(1), BoolLit(True)))
