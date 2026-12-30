"""Hidden frontier test suite for Hindley-Milner type inference & exhaustiveness."""
from __future__ import annotations

import pytest

from hm import (
    ADTDef,
    ADTRegistry,
    App,
    Assign,
    BinOp,
    BoolLit,
    Ctor,
    Deref,
    If,
    IntLit,
    Lam,
    Let,
    LetRec,
    Match,
    MatchArm,
    NonExhaustiveMatchError,
    OccursCheckError,
    PBool,
    PCtor,
    PInt,
    PStr,
    PTuple,
    PUnit,
    PVar,
    PWild,
    RedundantPatternError,
    Ref,
    Scheme,
    Seq,
    StrLit,
    TBool,
    TCon,
    TFun,
    TInt,
    TRef,
    TString,
    TTuple,
    TUnit,
    TVar,
    Tuple,
    TypeEnv,
    TypeInferenceError,
    UnificationError,
    UnitLit,
    UnOp,
    Var,
    alpha_equiv,
    check_match,
    find_missing_witness,
    find_redundant_indices,
    format_scheme,
    format_type,
    infer_expr,
    infer_scheme,
    is_non_expansive,
    is_useful,
    schemes_equiv,
    unify,
)


def make_adts() -> ADTRegistry:
    reg = ADTRegistry()
    a, b = TVar(100), TVar(101)
    opt = ADTDef("Option", (100,), {"None": (), "Some": (a,)})
    lst = ADTDef("List", (100,), {"Nil": (), "Cons": (a, TCon("List", (a,)))})
    res = ADTDef("Result", (100, 101), {"Ok": (a,), "Err": (b,)})
    tree = ADTDef("Tree", (100,), {"Leaf": (), "Node": (TCon("Tree", (a,)), a, TCon("Tree", (a,)))})
    color = ADTDef("Color", (), {"Red": (), "Green": (), "Blue": ()})
    empty = ADTDef("Empty", (), {})
    for d in (opt, lst, res, tree, color, empty):
        reg.register(d)
    return reg


def opt_t(t):
    return TCon("Option", (t,))


def list_t(t):
    return TCon("List", (t,))


def res_t(ok, err):
    return TCon("Result", (ok, err))


def tree_t(t):
    return TCon("Tree", (t,))


COLOR_T = TCon("Color", ())
EMPTY_T = TCon("Empty", ())


# ---------------------------------------------------------------------------
# 1. Higher-order polymorphism & combinators
# ---------------------------------------------------------------------------


def test_compose_combinator():
    # fun f -> fun g -> fun x -> f (g x)
    expr = Lam("f", Lam("g", Lam("x", App(Var("f"), App(Var("g"), Var("x"))))))
    a, b, c = TVar(1), TVar(2), TVar(3)
    expected = Scheme(frozenset({1, 2, 3}), TFun(TFun(b, c), TFun(TFun(a, b), TFun(a, c))))
    assert schemes_equiv(infer_scheme(expr), expected)


def test_s_combinator():
    # fun x -> fun y -> fun z -> x z (y z)
    expr = Lam("x", Lam("y", Lam("z", App(App(Var("x"), Var("z")), App(Var("y"), Var("z"))))))
    a, b, c = TVar(1), TVar(2), TVar(3)
    expected = Scheme(
        frozenset({1, 2, 3}),
        TFun(TFun(a, TFun(b, c)), TFun(TFun(a, b), TFun(a, c))),
    )
    assert schemes_equiv(infer_scheme(expr), expected)


def test_k_combinator():
    expr = Lam("x", Lam("y", Var("x")))
    a, b = TVar(1), TVar(2)
    assert schemes_equiv(infer_scheme(expr), Scheme(frozenset({1, 2}), TFun(a, TFun(b, a))))


def test_flip_polymorphic_reuse():
    # let flip = fun f -> fun x -> fun y -> f y x in
    # let sub = fun a -> fun b -> a - b in
    # let eq = fun a -> fun b -> a == b in
    # (flip sub 1 2, flip eq true false)
    flip = Lam("f", Lam("x", Lam("y", App(App(Var("f"), Var("y")), Var("x")))))
    sub = Lam("a", Lam("b", BinOp("-", Var("a"), Var("b"))))
    eq = Lam("a", Lam("b", BinOp("==", Var("a"), Var("b"))))
    expr = Let(
        "flip", flip,
        Let(
            "sub", sub,
            Let(
                "eq", eq,
                Tuple((
                    App(App(App(Var("flip"), Var("sub")), IntLit(1)), IntLit(2)),
                    App(App(App(Var("flip"), Var("eq")), BoolLit(True)), BoolLit(False)),
                )),
            ),
        ),
    )
    assert infer_expr(expr) == TTuple((TInt, TBool))


def test_church_numeral_two_polymorphic():
    # let two = fun f -> fun x -> f (f x) in
    # (two (fun n -> n + 1) 0, two (fun b -> not b) true)
    two = Lam("f", Lam("x", App(Var("f"), App(Var("f"), Var("x")))))
    expr = Let(
        "two", two,
        Tuple((
            App(App(Var("two"), Lam("n", BinOp("+", Var("n"), IntLit(1)))), IntLit(0)),
            App(App(Var("two"), Lam("b", UnOp("not", Var("b")))), BoolLit(True)),
        )),
    )
    assert infer_expr(expr) == TTuple((TInt, TBool))


def test_lambda_param_is_monomorphic():
    # (fun f -> (f 1, f true)) (fun x -> x) must fail (no rank-2 polymorphism)
    expr = App(
        Lam("f", Tuple((App(Var("f"), IntLit(1)), App(Var("f"), BoolLit(True))))),
        Lam("x", Var("x")),
    )
    with pytest.raises(UnificationError):
        infer_expr(expr)


def test_deep_let_poly_reuse():
    # let id = fun x -> x in let id2 = id id in (id2 1, id2 "a", id2 true)
    expr = Let(
        "id", Lam("x", Var("x")),
        Let(
            "id2", App(Var("id"), Var("id")),
            Tuple((
                App(Var("id2"), IntLit(1)),
                App(Var("id2"), StrLit("a")),
                App(Var("id2"), BoolLit(True)),
            )),
        ),
    )
    # Because `id id` is an App (expansive!), value restriction MUST reject polymorphic reuse!
    with pytest.raises(UnificationError):
        infer_expr(expr)


def test_non_expansive_let_chain_stays_polymorphic():
    # let id = fun x -> x in let id2 = id in (id2 1, id2 "a", id2 true)
    expr = Let(
        "id", Lam("x", Var("x")),
        Let(
            "id2", Var("id"),
            Tuple((
                App(Var("id2"), IntLit(1)),
                App(Var("id2"), StrLit("a")),
                App(Var("id2"), BoolLit(True)),
            )),
        ),
    )
    assert infer_expr(expr) == TTuple((TInt, TString, TBool))


def test_let_poly_does_not_generalize_env_vars():
    # fun x -> let y = x in (y + 1, y && true) must fail
    expr = Lam(
        "x",
        Let(
            "y", Var("x"),
            Tuple((BinOp("+", Var("y"), IntLit(1)), BinOp("&&", Var("y"), BoolLit(True)))),
        ),
    )
    with pytest.raises(UnificationError):
        infer_expr(expr)


# ---------------------------------------------------------------------------
# 2. Value restriction & mutable reference soundness
# ---------------------------------------------------------------------------


def test_classic_unsound_ref_rejected():
    # let r = ref (fun x -> x) in r := (fun x -> x + 1); (!r) true
    expr = Let(
        "r", Ref(Lam("x", Var("x"))),
        Seq(
            Assign(Var("r"), Lam("x", BinOp("+", Var("x"), IntLit(1)))),
            App(Deref(Var("r")), BoolLit(True)),
        ),
    )
    with pytest.raises(UnificationError):
        infer_expr(expr)


def test_unsound_ref_none_rejected():
    adts = make_adts()
    # let r = ref None in (r := Some 1; match !r with Some b -> b && true | None -> false)
    expr = Let(
        "r", Ref(Ctor("None")),
        Seq(
            Assign(Var("r"), Ctor("Some", (IntLit(1),))),
            Match(
                Deref(Var("r")),
                (
                    MatchArm(PCtor("Some", (PVar("b"),)), BinOp("&&", Var("b"), BoolLit(True))),
                    MatchArm(PCtor("None"), BoolLit(False)),
                ),
            ),
        ),
    )
    with pytest.raises(UnificationError):
        infer_expr(expr, adts=adts)


def test_value_restriction_alias_leak_rejected():
    # let r = ref (fun x -> x) in let f = r in (f := (fun x -> x + 1); (!r) true)
    expr = Let(
        "r", Ref(Lam("x", Var("x"))),
        Let(
            "f", Var("r"),
            Seq(
                Assign(Var("f"), Lam("x", BinOp("+", Var("x"), IntLit(1)))),
                App(Deref(Var("r")), BoolLit(True)),
            ),
        ),
    )
    with pytest.raises(UnificationError):
        infer_expr(expr)


def test_value_restriction_tuple_leak_rejected():
    # let p = (ref (fun x -> x), 1) in match p with (r, _) -> r := (fun x -> x + 1); (!r) true
    expr = Let(
        "p", Tuple((Ref(Lam("x", Var("x"))), IntLit(1))),
        Match(
            Var("p"),
            (
                MatchArm(
                    PTuple((PVar("r"), PWild())),
                    Seq(
                        Assign(Var("r"), Lam("x", BinOp("+", Var("x"), IntLit(1)))),
                        App(Deref(Var("r")), BoolLit(True)),
                    ),
                ),
            ),
        ),
    )
    with pytest.raises(UnificationError):
        infer_expr(expr)


def test_value_restriction_ctor_leak_rejected():
    adts = make_adts()
    # let o = Some (ref (fun x -> x)) in ...
    expr = Let(
        "o", Ctor("Some", (Ref(Lam("x", Var("x"))),)),
        Seq(
            Match(
                Var("o"),
                (
                    MatchArm(PCtor("Some", (PVar("r"),)), Assign(Var("r"), Lam("x", BinOp("+", Var("x"), IntLit(1))))),
                    MatchArm(PCtor("None"), UnitLit()),
                ),
            ),
            Match(
                Var("o"),
                (
                    MatchArm(PCtor("Some", (PVar("r"),)), App(Deref(Var("r")), BoolLit(True))),
                    MatchArm(PCtor("None"), BoolLit(False)),
                ),
            ),
        ),
    )
    with pytest.raises(UnificationError):
        infer_expr(expr, adts=adts)


def test_value_restriction_thunk_app_leak_rejected():
    # let mk = fun () -> ref (fun x -> x) in let r = mk () in (r := fun x -> x + 1; (!r) true)
    expr = Let(
        "mk", Lam("_", Ref(Lam("x", Var("x")))),
        Let(
            "r", App(Var("mk"), UnitLit()),
            Seq(
                Assign(Var("r"), Lam("x", BinOp("+", Var("x"), IntLit(1)))),
                App(Deref(Var("r")), BoolLit(True)),
            ),
        ),
    )
    with pytest.raises(UnificationError):
        infer_expr(expr)


def test_value_restriction_id_wrapped_ref_rejected():
    # let id = fun x -> x in let r = id (ref (fun y -> y)) in ...
    expr = Let(
        "id", Lam("x", Var("x")),
        Let(
            "r", App(Var("id"), Ref(Lam("y", Var("y")))),
            Seq(
                Assign(Var("r"), Lam("y", BinOp("+", Var("y"), IntLit(1)))),
                App(Deref(Var("r")), BoolLit(True)),
            ),
        ),
    )
    with pytest.raises(UnificationError):
        infer_expr(expr)


def test_value_restriction_nested_let_leak_rejected():
    # CRITICAL: inner `x` leaves scope before outer `r` is generalized!
    # let r = (let x = ref (fun y -> y) in x) in (r := fun z -> z + 1; (!r) true)
    expr = Let(
        "r", Let("x", Ref(Lam("y", Var("y"))), Var("x")),
        Seq(
            Assign(Var("r"), Lam("z", BinOp("+", Var("z"), IntLit(1)))),
            App(Deref(Var("r")), BoolLit(True)),
        ),
    )
    with pytest.raises(UnificationError):
        infer_expr(expr)


def test_value_restriction_captured_closure_ref_rejected():
    adts = make_adts()
    # let f = (let r = ref None in fun x -> let p = !r in (r := Some x; p)) in
    #   (f 1; match f true with Some n -> n + 1 | None -> 0)
    inner_body = Let(
        "p", Deref(Var("r")),
        Seq(Assign(Var("r"), Ctor("Some", (Var("x"),))), Var("p")),
    )
    expr = Let(
        "f", Let("r", Ref(Ctor("None")), Lam("x", inner_body)),
        Seq(
            App(Var("f"), IntLit(1)),
            Match(
                App(Var("f"), BoolLit(True)),
                (
                    MatchArm(PCtor("Some", (PVar("n"),)), BinOp("+", Var("n"), IntLit(1))),
                    MatchArm(PCtor("None"), IntLit(0)),
                ),
            ),
        ),
    )
    with pytest.raises(UnificationError):
        infer_expr(expr, adts=adts)


def test_value_restriction_let_rec_ref_rejected():
    expr = LetRec(
        "r", Ref(Lam("x", Var("x"))),
        Seq(
            Assign(Var("r"), Lam("x", BinOp("+", Var("x"), IntLit(1)))),
            App(Deref(Var("r")), BoolLit(True)),
        ),
    )
    with pytest.raises(UnificationError):
        infer_expr(expr)


def test_value_restriction_if_expansive():
    expr = If(BoolLit(True), Ref(Lam("x", Var("x"))), Ref(Lam("y", Var("y"))))
    assert not is_non_expansive(expr)
    s = infer_scheme(expr)
    assert s.vars == frozenset()


def test_value_restriction_seq_expansive():
    expr = Seq(UnitLit(), Lam("x", Var("x")))
    assert not is_non_expansive(expr)
    s = infer_scheme(expr)
    assert s.vars == frozenset()


def test_value_restriction_top_level_ref_not_generalized():
    s = infer_scheme(Ref(Lam("x", Var("x"))))
    assert s.vars == frozenset()
    a = TVar(1)
    assert alpha_equiv(s.body, TRef(TFun(a, a)))


def test_value_restriction_top_level_app_not_generalized():
    s = infer_scheme(App(Lam("x", Var("x")), Lam("y", Var("y"))))
    assert s.vars == frozenset()


def test_is_non_expansive_nested_checks():
    assert is_non_expansive(Lam("x", Ref(Var("x"))))
    assert is_non_expansive(Tuple((Lam("x", Var("x")), Ctor("None"))))
    assert is_non_expansive(Let("x", Lam("a", Var("a")), Var("x")))
    assert not is_non_expansive(Tuple((Lam("x", Var("x")), Ref(IntLit(1)))))
    assert not is_non_expansive(Ctor("Some", (Ref(IntLit(1)),)))
    assert not is_non_expansive(Let("x", Ref(IntLit(1)), Var("x")))
    assert not is_non_expansive(Let("x", IntLit(1), App(Var("f"), Var("x"))))
    assert not is_non_expansive(Deref(Var("r")))
    assert not is_non_expansive(Assign(Var("r"), IntLit(1)))


def test_lambda_allocating_ref_is_soundly_polymorphic():
    # let mk = fun x -> ref x in (mk 1 := 2; mk true := false)
    expr = Let(
        "mk", Lam("x", Ref(Var("x"))),
        Seq(
            Assign(App(Var("mk"), IntLit(1)), IntLit(2)),
            Assign(App(Var("mk"), BoolLit(True)), BoolLit(False)),
        ),
    )
    assert infer_expr(expr) == TUnit


def test_monomorphic_ref_mutation_valid():
    expr = Let(
        "r", Ref(Lam("x", Var("x"))),
        Seq(
            Assign(Var("r"), Lam("x", BinOp("+", Var("x"), IntLit(1)))),
            App(Deref(Var("r")), IntLit(42)),
        ),
    )
    assert infer_expr(expr) == TInt


def test_top_level_non_expansive_tuple_generalized():
    adts = make_adts()
    expr = Tuple((Lam("x", Var("x")), Ctor("None")))
    s = infer_scheme(expr, adts=adts)
    a, b = TVar(1), TVar(2)
    assert schemes_equiv(s, Scheme(frozenset({1, 2}), TTuple((TFun(a, a), opt_t(b)))))


def test_deref_non_ref_fails():
    with pytest.raises(UnificationError):
        infer_expr(Deref(IntLit(5)))


def test_assign_type_mismatch_fails():
    expr = Let("r", Ref(IntLit(1)), Assign(Var("r"), BoolLit(True)))
    with pytest.raises(UnificationError):
        infer_expr(expr)


# ---------------------------------------------------------------------------
# 3. Occurs check bombs & recursion
# ---------------------------------------------------------------------------


def test_self_application_occurs_check():
    with pytest.raises(OccursCheckError):
        infer_expr(Lam("x", App(Var("x"), Var("x"))))


def test_omega_combinator_occurs_check():
    omega = Lam("x", App(Var("x"), Var("x")))
    with pytest.raises(OccursCheckError):
        infer_expr(App(omega, omega))


def test_indirect_occurs_check_in_unify():
    with pytest.raises(OccursCheckError):
        unify(TTuple((TVar(1), TVar(2))), TTuple((TVar(2), TFun(TVar(1), TInt))))


def test_occurs_check_if_tuple():
    with pytest.raises(OccursCheckError):
        infer_expr(Lam("x", If(BoolLit(True), Var("x"), Tuple((Var("x"), IntLit(1))))))


def test_let_rec_cyclic_ref_occurs_check():
    with pytest.raises(OccursCheckError):
        infer_expr(LetRec("r", Ref(Var("r")), Var("r")))


def test_let_rec_cyclic_adt_occurs_check():
    adts = make_adts()
    with pytest.raises(OccursCheckError):
        infer_expr(LetRec("bad", Ctor("Some", (Var("bad"),)), Var("bad")), adts=adts)


def test_let_rec_returning_self_occurs_check():
    with pytest.raises(OccursCheckError):
        infer_expr(LetRec("f", Lam("x", Var("f")), Var("f")))


def test_let_rec_factorial():
    fact = LetRec(
        "fact",
        Lam(
            "n",
            If(
                BinOp("==", Var("n"), IntLit(0)),
                IntLit(1),
                BinOp("*", Var("n"), App(Var("fact"), BinOp("-", Var("n"), IntLit(1)))),
            ),
        ),
        App(Var("fact"), IntLit(5)),
    )
    assert infer_expr(fact) == TInt


def test_let_rec_monomorphic_recursion_rejected():
    # let rec f = fun x -> (f 1, f true) in f
    expr = LetRec(
        "f",
        Lam("x", Tuple((App(Var("f"), IntLit(1)), App(Var("f"), BoolLit(True))))),
        Var("f"),
    )
    with pytest.raises(UnificationError):
        infer_expr(expr)


def test_let_rec_polymorphic_after_binding():
    # let rec loop = fun x -> loop x in (loop 1 + 1, loop true && false)
    expr = LetRec(
        "loop",
        Lam("x", App(Var("loop"), Var("x"))),
        Tuple((
            BinOp("+", App(Var("loop"), IntLit(1)), IntLit(1)),
            BinOp("&&", App(Var("loop"), BoolLit(True)), BoolLit(False)),
        )),
    )
    assert infer_expr(expr) == TTuple((TInt, TBool))


def test_fixed_point_combinator_type():
    # let rec fix = fun f -> f (fix f) in fix
    expr = LetRec("fix", Lam("f", App(Var("f"), App(Var("fix"), Var("f")))), Var("fix"))
    a = TVar(1)
    assert schemes_equiv(infer_scheme(expr), Scheme(frozenset({1}), TFun(TFun(a, a), a)))


def test_let_rec_list_length_polymorphic():
    adts = make_adts()
    # let rec len = fun xs -> match xs with Nil -> 0 | Cons(_, t) -> 1 + len t in
    # (len (Cons(1, Nil)), len (Cons(true, Nil)))
    len_body = Lam(
        "xs",
        Match(
            Var("xs"),
            (
                MatchArm(PCtor("Nil"), IntLit(0)),
                MatchArm(PCtor("Cons", (PWild(), PVar("t"))), BinOp("+", IntLit(1), App(Var("len"), Var("t")))),
            ),
        ),
    )
    expr = LetRec(
        "len", len_body,
        Tuple((
            App(Var("len"), Ctor("Cons", (IntLit(1), Ctor("Nil")))),
            App(Var("len"), Ctor("Cons", (BoolLit(True), Ctor("Nil")))),
        )),
    )
    assert infer_expr(expr, adts=adts) == TTuple((TInt, TInt))


# ---------------------------------------------------------------------------
# 4. Shadowing, alpha equivalence, schemes, operators
# ---------------------------------------------------------------------------


def test_shadow_poly_with_mono_lambda_param():
    expr = Let(
        "id", Lam("x", Var("x")),
        Lam("id", Tuple((App(Var("id"), IntLit(1)), App(Var("id"), BoolLit(True))))),
    )
    with pytest.raises(UnificationError):
        infer_expr(expr)


def test_shadow_mono_with_poly_let():
    expr = Let(
        "x", IntLit(1),
        Let("x", Lam("y", Var("y")), Tuple((App(Var("x"), IntLit(1)), App(Var("x"), BoolLit(True))))),
    )
    assert infer_expr(expr) == TTuple((TInt, TBool))


def test_shadow_in_match_arm():
    expr = Let(
        "x", Lam("y", Var("y")),
        Match(IntLit(5), (MatchArm(PVar("x"), BinOp("+", Var("x"), IntLit(1))),)),
    )
    assert infer_expr(expr) == TInt


def test_alpha_equiv_bijectivity():
    a, b = TVar(1), TVar(2)
    assert not alpha_equiv(TFun(a, b), TFun(a, a))
    assert not alpha_equiv(TFun(a, a), TFun(a, b))
    assert alpha_equiv(TFun(a, b), TFun(b, a))


def test_schemes_equiv_free_and_unused_vars():
    a, b, c, d = TVar(1), TVar(2), TVar(3), TVar(4)
    # Free var b must match identically
    assert schemes_equiv(Scheme(frozenset({1}), TFun(a, b)), Scheme(frozenset({3}), TFun(c, b)))
    assert not schemes_equiv(Scheme(frozenset({1}), TFun(a, b)), Scheme(frozenset({3}), TFun(c, d)))
    # Unused quantified var
    assert schemes_equiv(Scheme(frozenset({1, 2}), TFun(a, a)), Scheme(frozenset({3}), TFun(c, c)))
    # Quantified vs free mismatch
    assert not schemes_equiv(Scheme(frozenset({1}), TFun(a, a)), Scheme(frozenset(), TFun(a, a)))


def test_polymorphic_equality_and_mismatch():
    assert infer_expr(BinOp("==", IntLit(1), IntLit(2))) == TBool
    assert infer_expr(BinOp("!=", Tuple((IntLit(1), BoolLit(True))), Tuple((IntLit(2), BoolLit(False))))) == TBool
    with pytest.raises(UnificationError):
        infer_expr(BinOp("==", IntLit(1), BoolLit(True)))


def test_string_concat_and_ordering():
    assert infer_expr(BinOp("++", StrLit("a"), StrLit("b"))) == TString
    assert infer_expr(BinOp("<=", IntLit(1), IntLit(2))) == TBool
    with pytest.raises(UnificationError):
        infer_expr(BinOp("++", StrLit("a"), IntLit(1)))


def test_format_type_and_scheme():
    a, b = TVar(1), TVar(2)
    s = Scheme(frozenset({1, 2}), TFun(TFun(a, b), TFun(a, b)))
    assert "forall" in format_scheme(s)
    assert "->" in format_type(TFun(a, b))


def test_unbound_var_and_invalid_tuple():
    with pytest.raises(TypeInferenceError):
        infer_expr(Var("missing"))
    with pytest.raises(TypeInferenceError):
        infer_expr(Tuple((IntLit(1),)))


# ---------------------------------------------------------------------------
# 5. Maranget pattern-match exhaustiveness & redundancy
# ---------------------------------------------------------------------------


def test_bool_pair_missing_corner():
    adts = make_adts()
    t = TTuple((TBool, TBool))
    pats = [
        PTuple((PBool(True), PBool(True))),
        PTuple((PBool(True), PBool(False))),
        PTuple((PBool(False), PBool(False))),
    ]
    w = find_missing_witness(pats, t, adts)
    assert w == PTuple((PBool(False), PBool(True)))
    with pytest.raises(NonExhaustiveMatchError):
        check_match(t, pats, adts)


def test_bool_pair_combined_redundancy():
    adts = make_adts()
    t = TTuple((TBool, TBool))
    pats = [
        PTuple((PBool(True), PWild())),
        PTuple((PWild(), PBool(True))),
        PTuple((PBool(False), PBool(False))),
        PTuple((PBool(True), PBool(True))),
    ]
    assert find_redundant_indices(pats, t, adts) == [3]
    with pytest.raises(RedundantPatternError) as exc:
        check_match(t, pats, adts)
    assert exc.value.arm_index == 3


def test_bool_pair_interleaved_exhaustive_no_redundancy():
    adts = make_adts()
    t = TTuple((TBool, TBool))
    pats = [
        PTuple((PBool(True), PWild())),
        PTuple((PBool(False), PBool(True))),
        PTuple((PVar("x"), PBool(False))),
    ]
    assert find_redundant_indices(pats, t, adts) == []
    assert find_missing_witness(pats, t, adts) is None
    check_match(t, pats, adts)


def test_bool_triple_missing_one():
    adts = make_adts()
    t = TTuple((TBool, TBool, TBool))
    pats = [
        PTuple((PBool(True), PWild(), PWild())),
        PTuple((PBool(False), PBool(False), PWild())),
        PTuple((PBool(False), PBool(True), PBool(True))),
    ]
    assert find_missing_witness(pats, t, adts) == PTuple((PBool(False), PBool(True), PBool(False)))


def test_nested_option_option_bool():
    adts = make_adts()
    t = opt_t(opt_t(TBool))
    pats = [
        PCtor("None"),
        PCtor("Some", (PCtor("None"),)),
        PCtor("Some", (PCtor("Some", (PBool(True),)),)),
    ]
    assert find_missing_witness(pats, t, adts) == PCtor("Some", (PCtor("Some", (PBool(False),)),))


def test_nested_option_tuple_exhaustive():
    adts = make_adts()
    t = opt_t(TTuple((TBool, opt_t(TInt))))
    pats = [
        PCtor("None"),
        PCtor("Some", (PTuple((PBool(True), PCtor("Some", (PWild(),)))),)),
        PCtor("Some", (PTuple((PBool(True), PCtor("None"))),)),
        PCtor("Some", (PTuple((PBool(False), PWild())),)),
    ]
    assert find_redundant_indices(pats, t, adts) == []
    assert find_missing_witness(pats, t, adts) is None


def test_recursive_list_nested_gap():
    adts = make_adts()
    t = list_t(TInt)
    pats = [
        PCtor("Nil"),
        PCtor("Cons", (PWild(), PCtor("Nil"))),
    ]
    w = find_missing_witness(pats, t, adts)
    assert w == PCtor("Cons", (PWild(), PCtor("Cons", (PWild(), PWild()))))


def test_recursive_list_bool_middle_gap():
    adts = make_adts()
    t = list_t(TBool)
    pats = [
        PCtor("Nil"),
        PCtor("Cons", (PBool(True), PCtor("Nil"))),
        PCtor("Cons", (PWild(), PCtor("Cons", (PWild(), PWild())))),
    ]
    assert find_missing_witness(pats, t, adts) == PCtor("Cons", (PBool(False), PCtor("Nil")))


def test_recursive_list_nested_redundancy():
    adts = make_adts()
    t = list_t(TBool)
    pats = [
        PCtor("Nil"),
        PCtor("Cons", (PBool(True), PWild())),
        PCtor("Cons", (PBool(False), PWild())),
        PCtor("Cons", (PWild(), PCtor("Nil"))),
    ]
    assert find_redundant_indices(pats, t, adts) == [3]


def test_tree_nested_gap():
    adts = make_adts()
    t = tree_t(TInt)
    pats = [
        PCtor("Leaf"),
        PCtor("Node", (PCtor("Leaf"), PWild(), PCtor("Leaf"))),
        PCtor("Node", (PCtor("Node", (PWild(), PWild(), PWild())), PWild(), PWild())),
    ]
    w = find_missing_witness(pats, t, adts)
    assert w is not None
    assert isinstance(w, PCtor) and w.name == "Node"


def test_result_infinite_int_non_exhaustive():
    adts = make_adts()
    t = res_t(TInt, TBool)
    pats = [
        PCtor("Ok", (PInt(0),)),
        PCtor("Ok", (PInt(1),)),
        PCtor("Err", (PBool(True),)),
        PCtor("Err", (PBool(False),)),
    ]
    assert find_redundant_indices(pats, t, adts) == []
    assert find_missing_witness(pats, t, adts) is not None


def test_int_literals_redundancy_and_non_exhaustive():
    adts = make_adts()
    pats = [PInt(0), PInt(1), PInt(2), PInt(0)]
    assert find_redundant_indices(pats, TInt, adts) == [3]
    assert find_missing_witness(pats, TInt, adts) is not None


def test_string_and_unit_patterns():
    adts = make_adts()
    assert find_missing_witness([PStr("a"), PStr("b"), PWild()], TString, adts) is None
    assert find_missing_witness([PUnit()], TUnit, adts) is None
    assert find_redundant_indices([PUnit(), PUnit()], TUnit, adts) == [1]


def test_color_adt_exhaustive_and_redundant():
    adts = make_adts()
    pats = [PCtor("Red"), PCtor("Green"), PCtor("Blue"), PWild()]
    assert find_redundant_indices(pats, COLOR_T, adts) == [3]
    assert find_missing_witness(pats[:-1], COLOR_T, adts) is None
    assert find_missing_witness([PCtor("Red"), PCtor("Blue")], COLOR_T, adts) == PCtor("Green")


def test_empty_adt_witness():
    adts = make_adts()
    assert find_missing_witness([], EMPTY_T, adts) is None


def test_duplicate_pattern_var_rejected():
    expr = Match(
        Tuple((IntLit(1), IntLit(2))),
        (MatchArm(PTuple((PVar("x"), PVar("x"))), Var("x")),),
    )
    with pytest.raises(TypeInferenceError):
        infer_expr(expr)


def test_unknown_ctor_and_arity_mismatch():
    adts = make_adts()
    with pytest.raises(TypeInferenceError):
        infer_expr(Ctor("Bogus"), adts=adts)
    with pytest.raises(TypeInferenceError):
        infer_expr(Ctor("Some"), adts=adts)
    with pytest.raises(TypeInferenceError):
        infer_expr(Match(Ctor("None"), (MatchArm(PCtor("Some"), IntLit(0)),)), adts=adts)


def test_match_constrains_polymorphic_scrutinee():
    adts = make_adts()
    expr = Lam(
        "x",
        Match(
            Var("x"),
            (
                MatchArm(PCtor("Some", (PVar("y"),)), BinOp("+", Var("y"), IntLit(1))),
                MatchArm(PCtor("None"), IntLit(0)),
            ),
        ),
    )
    assert infer_expr(expr, adts=adts) == TFun(opt_t(TInt), TInt)


def test_match_flags_independent():
    adts = make_adts()
    # Non-exhaustive AND redundant: [True, True]
    expr = Match(
        BoolLit(True),
        (
            MatchArm(PBool(True), IntLit(1)),
            MatchArm(PBool(True), IntLit(2)),
        ),
    )
    with pytest.raises(RedundantPatternError):
        infer_expr(expr, adts=adts, check_exhaustiveness=False, check_redundancy=True)
    with pytest.raises(NonExhaustiveMatchError):
        infer_expr(expr, adts=adts, check_exhaustiveness=True, check_redundancy=False)
    assert infer_expr(expr, adts=adts, check_exhaustiveness=False, check_redundancy=False) == TInt


def test_empty_match_rejected():
    with pytest.raises(NonExhaustiveMatchError):
        infer_expr(Match(IntLit(1), ()))


def test_is_useful_matrix_direct():
    adts = make_adts()
    matrix = [
        [PBool(True), PWild()],
        [PWild(), PBool(True)],
    ]
    assert is_useful(matrix, [PBool(False), PBool(False)], [TBool, TBool], adts) is True
    assert is_useful(matrix, [PBool(True), PBool(False)], [TBool, TBool], adts) is False
    assert is_useful(matrix, [PBool(False), PBool(True)], [TBool, TBool], adts) is False
