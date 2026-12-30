"""Algorithm W type inference for mini-ML (starter implementation)."""
from __future__ import annotations

from typing import Dict, Optional, Set, Tuple as PyTuple

from .ast import (
    App,
    Assign,
    BinOp,
    BoolLit,
    Ctor,
    Deref,
    Expr,
    If,
    IntLit,
    Lam,
    Let,
    LetRec,
    Match,
    PBool,
    PCtor,
    PInt,
    PStr,
    PTuple,
    PUnit,
    PVar,
    PWild,
    Pattern,
    Ref,
    Seq,
    StrLit,
    Tuple,
    UnitLit,
    UnOp,
    Var,
)
from .exhaustiveness import check_match
from .types import (
    ADTRegistry,
    NonExhaustiveMatchError,
    Scheme,
    Subst,
    TBool,
    TCon,
    TFun,
    TInt,
    TRef,
    TString,
    TTuple,
    TUnit,
    TVar,
    Type,
    TypeEnv,
    TypeInferenceError,
    UnificationError,
    apply_subst,
    apply_subst_env,
    compose_subst,
    ftv_env,
    ftv_type,
    unify,
)


def is_non_expansive(expr: Expr) -> bool:
    """Return True if expr is syntactically non-expansive (a value)."""
    if isinstance(expr, (IntLit, BoolLit, StrLit, UnitLit, Var, Lam, Tuple, Ctor)):
        return True
    return False


class _Inferencer:
    def __init__(self, adts: ADTRegistry, check_exhaustiveness: bool, check_redundancy: bool) -> None:
        self.adts = adts
        self.check_exhaustiveness = check_exhaustiveness
        self.check_redundancy = check_redundancy
        self._next_id = 0

    def fresh(self) -> TVar:
        tid = self._next_id
        self._next_id += 1
        return TVar(tid)

    def instantiate(self, scheme: Scheme) -> Type:
        mapping: Subst = {v: self.fresh() for v in scheme.vars}
        return apply_subst(mapping, scheme.body)

    def generalize(self, env: TypeEnv, t: Type) -> Scheme:
        vars_to_gen = frozenset(ftv_type(t) - ftv_env(env))
        return Scheme(vars_to_gen, t)

    def infer_pattern(self, pat: Pattern, seen: Set[str]) -> PyTuple[Subst, Type, Dict[str, Scheme]]:
        if isinstance(pat, PWild):
            return {}, self.fresh(), {}
        if isinstance(pat, PVar):
            if pat.name in seen:
                raise TypeInferenceError(f"Duplicate pattern variable '{pat.name}'")
            seen.add(pat.name)
            tv = self.fresh()
            return {}, tv, {pat.name: Scheme(frozenset(), tv)}
        if isinstance(pat, PInt):
            return {}, TInt, {}
        if isinstance(pat, PBool):
            return {}, TBool, {}
        if isinstance(pat, PStr):
            return {}, TString, {}
        if isinstance(pat, PUnit):
            return {}, TUnit, {}
        if isinstance(pat, PTuple):
            if len(pat.elems) < 2:
                raise TypeInferenceError("Tuple pattern must have at least 2 elements")
            s: Subst = {}
            elem_types = []
            bindings: Dict[str, Scheme] = {}
            for e in pat.elems:
                se, te, be = self.infer_pattern(e, seen)
                s = compose_subst(se, s)
                elem_types.append(te)
                bindings.update(be)
            return s, TTuple(tuple(apply_subst(s, et) for et in elem_types)), bindings
        if isinstance(pat, PCtor):
            sig = self.adts.lookup_ctor(pat.name)
            if sig is None:
                raise TypeInferenceError(f"Unknown constructor '{pat.name}'")
            if len(pat.args) != len(sig.arg_types):
                raise TypeInferenceError(
                    f"Constructor '{pat.name}' expects {len(sig.arg_types)} args, got {len(pat.args)}"
                )
            inst_map: Subst = {p: self.fresh() for p in sig.type_params}
            expected_args = [apply_subst(inst_map, at) for at in sig.arg_types]
            ret_type = TCon(sig.type_name, tuple(inst_map[p] for p in sig.type_params))
            s = {}
            bindings = {}
            for arg_pat, exp_t in zip(pat.args, expected_args):
                sp, tp, bp = self.infer_pattern(arg_pat, seen)
                s = compose_subst(sp, s)
                su = unify(apply_subst(s, tp), apply_subst(s, exp_t))
                s = compose_subst(su, s)
                bindings.update(bp)
            return s, apply_subst(s, ret_type), bindings
        raise TypeInferenceError(f"Unknown pattern node: {pat!r}")

    def infer(self, env: TypeEnv, expr: Expr) -> PyTuple[Subst, Type]:
        if isinstance(expr, IntLit):
            return {}, TInt
        if isinstance(expr, BoolLit):
            return {}, TBool
        if isinstance(expr, StrLit):
            return {}, TString
        if isinstance(expr, UnitLit):
            return {}, TUnit
        if isinstance(expr, Var):
            scheme = env.lookup(expr.name)
            if scheme is None:
                raise TypeInferenceError(f"Unbound variable '{expr.name}'")
            return {}, self.instantiate(scheme)
        if isinstance(expr, Lam):
            tv = self.fresh()
            new_env = env.extend(expr.param, Scheme(frozenset(), tv))
            s1, t1 = self.infer(new_env, expr.body)
            return s1, TFun(apply_subst(s1, tv), t1)
        if isinstance(expr, App):
            tv = self.fresh()
            s1, t1 = self.infer(env, expr.func)
            s2, t2 = self.infer(apply_subst_env(s1, env), expr.arg)
            s3 = unify(apply_subst(s2, t1), TFun(t2, tv))
            return compose_subst(s3, compose_subst(s2, s1)), apply_subst(s3, tv)
        if isinstance(expr, Let):
            s1, t1 = self.infer(env, expr.value)
            env1 = apply_subst_env(s1, env)
            scheme = self.generalize(env1, t1)
            s2, t2 = self.infer(env1.extend(expr.name, scheme), expr.body)
            return compose_subst(s2, s1), t2
        if isinstance(expr, LetRec):
            tv = self.fresh()
            rec_env = env.extend(expr.name, Scheme(frozenset(), tv))
            s1, t1 = self.infer(rec_env, expr.value)
            s2 = unify(apply_subst(s1, tv), t1)
            s12 = compose_subst(s2, s1)
            env1 = apply_subst_env(s12, env)
            t_final = apply_subst(s12, t1)
            scheme = self.generalize(env1, t_final)
            s3, t3 = self.infer(env1.extend(expr.name, scheme), expr.body)
            return compose_subst(s3, s12), t3
        if isinstance(expr, If):
            s1, tc = self.infer(env, expr.cond)
            s2 = unify(tc, TBool)
            s12 = compose_subst(s2, s1)
            env1 = apply_subst_env(s12, env)
            s3, tt = self.infer(env1, expr.then_branch)
            s4, te = self.infer(apply_subst_env(s3, env1), expr.else_branch)
            s5 = unify(apply_subst(s4, tt), te)
            return compose_subst(s5, compose_subst(s4, compose_subst(s3, s12))), apply_subst(s5, te)
        if isinstance(expr, Tuple):
            if len(expr.elems) < 2:
                raise TypeInferenceError("Tuple expression must have at least 2 elements")
            s: Subst = {}
            elem_types = []
            cur_env = env
            for elem in expr.elems:
                se, te = self.infer(cur_env, elem)
                s = compose_subst(se, s)
                cur_env = apply_subst_env(se, cur_env)
                elem_types.append(te)
            return s, TTuple(tuple(apply_subst(s, t) for t in elem_types))
        if isinstance(expr, BinOp):
            s1, tl = self.infer(env, expr.left)
            s2, tr = self.infer(apply_subst_env(s1, env), expr.right)
            s = compose_subst(s2, s1)
            tl = apply_subst(s2, tl)
            if expr.op in ("+", "-", "*", "/"):
                s = compose_subst(unify(tl, TInt), s)
                s = compose_subst(unify(apply_subst(s, tr), TInt), s)
                return s, TInt
            if expr.op == "++":
                s = compose_subst(unify(tl, TString), s)
                s = compose_subst(unify(apply_subst(s, tr), TString), s)
                return s, TString
            if expr.op in ("<", "<=", ">", ">="):
                s = compose_subst(unify(tl, TInt), s)
                s = compose_subst(unify(apply_subst(s, tr), TInt), s)
                return s, TBool
            if expr.op in ("==", "!="):
                s = compose_subst(unify(tl, tr), s)
                return s, TBool
            if expr.op in ("&&", "||"):
                s = compose_subst(unify(tl, TBool), s)
                s = compose_subst(unify(apply_subst(s, tr), TBool), s)
                return s, TBool
            raise TypeInferenceError(f"Unknown binary operator '{expr.op}'")
        if isinstance(expr, UnOp):
            s1, t1 = self.infer(env, expr.operand)
            if expr.op == "neg":
                s2 = unify(t1, TInt)
                return compose_subst(s2, s1), TInt
            if expr.op == "not":
                s2 = unify(t1, TBool)
                return compose_subst(s2, s1), TBool
            raise TypeInferenceError(f"Unknown unary operator '{expr.op}'")
        if isinstance(expr, Ref):
            s1, t1 = self.infer(env, expr.value)
            return s1, TRef(t1)
        if isinstance(expr, Deref):
            tv = self.fresh()
            s1, t1 = self.infer(env, expr.ref)
            s2 = unify(t1, TRef(tv))
            return compose_subst(s2, s1), apply_subst(s2, tv)
        if isinstance(expr, Assign):
            s1, tr = self.infer(env, expr.ref)
            s2, tv = self.infer(apply_subst_env(s1, env), expr.value)
            s3 = unify(apply_subst(s2, tr), TRef(tv))
            return compose_subst(s3, compose_subst(s2, s1)), TUnit
        if isinstance(expr, Seq):
            s1, _ = self.infer(env, expr.first)
            s2, t2 = self.infer(apply_subst_env(s1, env), expr.second)
            return compose_subst(s2, s1), t2
        if isinstance(expr, Ctor):
            sig = self.adts.lookup_ctor(expr.name)
            if sig is None:
                raise TypeInferenceError(f"Unknown constructor '{expr.name}'")
            if len(expr.args) != len(sig.arg_types):
                raise TypeInferenceError(
                    f"Constructor '{expr.name}' expects {len(sig.arg_types)} args, got {len(expr.args)}"
                )
            inst_map: Subst = {p: self.fresh() for p in sig.type_params}
            expected_args = [apply_subst(inst_map, at) for at in sig.arg_types]
            ret_type = TCon(sig.type_name, tuple(inst_map[p] for p in sig.type_params))
            s = {}
            cur_env = env
            for arg_expr, exp_t in zip(expr.args, expected_args):
                sa, ta = self.infer(cur_env, arg_expr)
                s = compose_subst(sa, s)
                su = unify(apply_subst(s, ta), apply_subst(s, exp_t))
                s = compose_subst(su, s)
                cur_env = apply_subst_env(compose_subst(su, sa), cur_env)
            return s, apply_subst(s, ret_type)
        if isinstance(expr, Match):
            if not expr.arms:
                raise NonExhaustiveMatchError("Match expression has no arms", witness=PWild())
            s, t_scrut = self.infer(env, expr.scrutinee)
            t_res = self.fresh()
            cur_env = apply_subst_env(s, env)
            for arm in expr.arms:
                sp, tp, bindings = self.infer_pattern(arm.pattern, set())
                s = compose_subst(sp, s)
                su = unify(apply_subst(s, t_scrut), apply_subst(s, tp))
                s = compose_subst(su, s)
                arm_env = apply_subst_env(s, cur_env)
                for bname, bscheme in bindings.items():
                    arm_env = arm_env.extend(bname, Scheme(bscheme.vars, apply_subst(s, bscheme.body)))
                sb, tb = self.infer(arm_env, arm.body)
                s = compose_subst(sb, s)
                sr = unify(apply_subst(s, t_res), apply_subst(s, tb))
                s = compose_subst(sr, s)
                cur_env = apply_subst_env(s, env)
            final_scrut = apply_subst(s, t_scrut)
            if self.check_exhaustiveness or self.check_redundancy:
                check_match(final_scrut, [a.pattern for a in expr.arms], self.adts)
            return s, apply_subst(s, t_res)
        raise TypeInferenceError(f"Unknown expression node: {expr!r}")


def infer_expr(
    expr: Expr,
    env: Optional[TypeEnv] = None,
    adts: Optional[ADTRegistry] = None,
    *,
    check_exhaustiveness: bool = True,
    check_redundancy: bool = True,
) -> Type:
    env = env if env is not None else TypeEnv()
    adts = adts if adts is not None else ADTRegistry()
    inf = _Inferencer(adts, check_exhaustiveness, check_redundancy)
    s, t = inf.infer(env, expr)
    return apply_subst(s, t)


def infer_scheme(
    expr: Expr,
    env: Optional[TypeEnv] = None,
    adts: Optional[ADTRegistry] = None,
    *,
    check_exhaustiveness: bool = True,
    check_redundancy: bool = True,
) -> Scheme:
    env = env if env is not None else TypeEnv()
    adts = adts if adts is not None else ADTRegistry()
    inf = _Inferencer(adts, check_exhaustiveness, check_redundancy)
    s, t = inf.infer(env, expr)
    final_t = apply_subst(s, t)
    final_env = apply_subst_env(s, env)
    if is_non_expansive(expr):
        return inf.generalize(final_env, final_t)
    return Scheme(frozenset(), final_t)
