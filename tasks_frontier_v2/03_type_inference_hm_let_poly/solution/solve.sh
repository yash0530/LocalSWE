#!/usr/bin/env bash
set -euo pipefail

cat > hm/types.py <<'EOF'
"""Type representation, substitutions, unification, ADTs, and errors."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, FrozenSet, Optional, Set, Tuple as PyTuple

from .ast import Pattern


# ---------------------------------------------------------------------------
# Exceptions
# ---------------------------------------------------------------------------


class HMError(Exception):
    """Base error for the Hindley-Milner type checker."""


class TypeInferenceError(HMError):
    """General type inference error."""


class UnificationError(TypeInferenceError):
    """Raised when two types cannot be unified."""


class OccursCheckError(UnificationError):
    """Raised when unification would produce an infinite (cyclic) type."""


class PatternMatchError(TypeInferenceError):
    """Base error for pattern matching diagnostics."""


class NonExhaustiveMatchError(PatternMatchError):
    """Raised when a match expression does not cover all possible values."""

    def __init__(self, message: str, witness: Optional[Pattern] = None) -> None:
        super().__init__(message)
        self.witness = witness


class RedundantPatternError(PatternMatchError):
    """Raised when a match arm is unreachable."""

    def __init__(self, message: str, arm_index: int) -> None:
        super().__init__(message)
        self.arm_index = arm_index


# ---------------------------------------------------------------------------
# Types
# ---------------------------------------------------------------------------


class Type:
    """Base class for all monotypes."""


@dataclass(frozen=True)
class TVar(Type):
    id: int


@dataclass(frozen=True)
class TCon(Type):
    name: str
    args: PyTuple[Type, ...] = ()


@dataclass(frozen=True)
class TFun(Type):
    arg: Type
    ret: Type


@dataclass(frozen=True)
class TRef(Type):
    elem: Type


@dataclass(frozen=True)
class TTuple(Type):
    elems: PyTuple[Type, ...]


TInt = TCon("int")
TBool = TCon("bool")
TString = TCon("string")
TUnit = TCon("unit")


@dataclass(frozen=True)
class Scheme:
    vars: FrozenSet[int]
    body: Type


Subst = Dict[int, Type]


# ---------------------------------------------------------------------------
# Environments & ADTs
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class CtorSig:
    type_name: str
    type_params: PyTuple[int, ...]
    arg_types: PyTuple[Type, ...]


@dataclass(frozen=True)
class ADTDef:
    name: str
    type_params: PyTuple[int, ...]
    ctors: Dict[str, PyTuple[Type, ...]]


@dataclass
class ADTRegistry:
    types: Dict[str, ADTDef] = field(default_factory=dict)
    ctors: Dict[str, CtorSig] = field(default_factory=dict)

    def register(self, adt_def: ADTDef) -> "ADTRegistry":
        if adt_def.name in self.types:
            raise TypeInferenceError(f"ADT '{adt_def.name}' is already registered")
        if len(set(adt_def.type_params)) != len(adt_def.type_params):
            raise TypeInferenceError(f"Duplicate type parameter in ADT '{adt_def.name}'")
        self.types[adt_def.name] = adt_def
        for ctor_name, arg_types in adt_def.ctors.items():
            if ctor_name in self.ctors:
                raise TypeInferenceError(f"Constructor '{ctor_name}' is already registered")
            self.ctors[ctor_name] = CtorSig(
                type_name=adt_def.name,
                type_params=adt_def.type_params,
                arg_types=tuple(arg_types),
            )
        return self

    def lookup_ctor(self, name: str) -> Optional[CtorSig]:
        return self.ctors.get(name)

    def lookup_type(self, name: str) -> Optional[ADTDef]:
        return self.types.get(name)


@dataclass(frozen=True)
class TypeEnv:
    bindings: Dict[str, Scheme] = field(default_factory=dict)

    def extend(self, name: str, scheme: Scheme) -> "TypeEnv":
        new_bindings = dict(self.bindings)
        new_bindings[name] = scheme
        return TypeEnv(new_bindings)

    def lookup(self, name: str) -> Optional[Scheme]:
        return self.bindings.get(name)


# ---------------------------------------------------------------------------
# Free type variables & substitution
# ---------------------------------------------------------------------------


def ftv_type(t: Type) -> Set[int]:
    if isinstance(t, TVar):
        return {t.id}
    if isinstance(t, TCon):
        out: Set[int] = set()
        for a in t.args:
            out |= ftv_type(a)
        return out
    if isinstance(t, TFun):
        return ftv_type(t.arg) | ftv_type(t.ret)
    if isinstance(t, TRef):
        return ftv_type(t.elem)
    if isinstance(t, TTuple):
        out = set()
        for e in t.elems:
            out |= ftv_type(e)
        return out
    raise TypeInferenceError(f"Unknown type node: {t!r}")


def ftv_scheme(s: Scheme) -> Set[int]:
    return ftv_type(s.body) - s.vars


def ftv_env(env: TypeEnv) -> Set[int]:
    out: Set[int] = set()
    for s in env.bindings.values():
        out |= ftv_scheme(s)
    return out


def apply_subst(subst: Subst, t: Type) -> Type:
    if not subst:
        return t
    if isinstance(t, TVar):
        if t.id in subst:
            return apply_subst(subst, subst[t.id])
        return t
    if isinstance(t, TCon):
        return TCon(t.name, tuple(apply_subst(subst, a) for a in t.args))
    if isinstance(t, TFun):
        return TFun(apply_subst(subst, t.arg), apply_subst(subst, t.ret))
    if isinstance(t, TRef):
        return TRef(apply_subst(subst, t.elem))
    if isinstance(t, TTuple):
        return TTuple(tuple(apply_subst(subst, e) for e in t.elems))
    raise TypeInferenceError(f"Unknown type node: {t!r}")


def apply_subst_scheme(subst: Subst, s: Scheme) -> Scheme:
    filtered = {k: v for k, v in subst.items() if k not in s.vars}
    return Scheme(s.vars, apply_subst(filtered, s.body))


def apply_subst_env(subst: Subst, env: TypeEnv) -> TypeEnv:
    return TypeEnv({k: apply_subst_scheme(subst, v) for k, v in env.bindings.items()})


def compose_subst(s2: Subst, s1: Subst) -> Subst:
    merged = {k: apply_subst(s2, v) for k, v in s1.items()}
    for k, v in s2.items():
        if k not in merged:
            merged[k] = v
    return merged


# ---------------------------------------------------------------------------
# Unification with occurs check
# ---------------------------------------------------------------------------


def _bind_var(var_id: int, t: Type) -> Subst:
    if isinstance(t, TVar) and t.id == var_id:
        return {}
    if var_id in ftv_type(t):
        raise OccursCheckError(
            f"Occurs check failed: type variable '{var_id} occurs in {format_type(t)}"
        )
    return {var_id: t}


def unify(t1: Type, t2: Type) -> Subst:
    if isinstance(t1, TVar):
        return _bind_var(t1.id, t2)
    if isinstance(t2, TVar):
        return _bind_var(t2.id, t1)
    if isinstance(t1, TCon) and isinstance(t2, TCon):
        if t1.name != t2.name or len(t1.args) != len(t2.args):
            raise UnificationError(f"Cannot unify {format_type(t1)} with {format_type(t2)}")
        s: Subst = {}
        for a, b in zip(t1.args, t2.args):
            s = compose_subst(unify(apply_subst(s, a), apply_subst(s, b)), s)
        return s
    if isinstance(t1, TFun) and isinstance(t2, TFun):
        s1 = unify(t1.arg, t2.arg)
        s2 = unify(apply_subst(s1, t1.ret), apply_subst(s1, t2.ret))
        return compose_subst(s2, s1)
    if isinstance(t1, TRef) and isinstance(t2, TRef):
        return unify(t1.elem, t2.elem)
    if isinstance(t1, TTuple) and isinstance(t2, TTuple):
        if len(t1.elems) != len(t2.elems):
            raise UnificationError(f"Cannot unify {format_type(t1)} with {format_type(t2)}")
        s = {}
        for a, b in zip(t1.elems, t2.elems):
            s = compose_subst(unify(apply_subst(s, a), apply_subst(s, b)), s)
        return s
    raise UnificationError(f"Cannot unify {format_type(t1)} with {format_type(t2)}")


# ---------------------------------------------------------------------------
# Alpha equivalence & formatting
# ---------------------------------------------------------------------------


def _match_alpha(
    t1: Type,
    t2: Type,
    fwd: Dict[int, int],
    rev: Dict[int, int],
    q1: Optional[FrozenSet[int]],
    q2: Optional[FrozenSet[int]],
) -> bool:
    if isinstance(t1, TVar) and isinstance(t2, TVar):
        if q1 is not None and q2 is not None:
            in1 = t1.id in q1
            in2 = t2.id in q2
            if in1 != in2:
                return False
            if not in1:
                return t1.id == t2.id
        if t1.id in fwd:
            return fwd[t1.id] == t2.id
        if t2.id in rev:
            return False
        fwd[t1.id] = t2.id
        rev[t2.id] = t1.id
        return True
    if isinstance(t1, TCon) and isinstance(t2, TCon):
        return (
            t1.name == t2.name
            and len(t1.args) == len(t2.args)
            and all(_match_alpha(a, b, fwd, rev, q1, q2) for a, b in zip(t1.args, t2.args))
        )
    if isinstance(t1, TFun) and isinstance(t2, TFun):
        return (
            _match_alpha(t1.arg, t2.arg, fwd, rev, q1, q2)
            and _match_alpha(t1.ret, t2.ret, fwd, rev, q1, q2)
        )
    if isinstance(t1, TRef) and isinstance(t2, TRef):
        return _match_alpha(t1.elem, t2.elem, fwd, rev, q1, q2)
    if isinstance(t1, TTuple) and isinstance(t2, TTuple):
        return (
            len(t1.elems) == len(t2.elems)
            and all(_match_alpha(a, b, fwd, rev, q1, q2) for a, b in zip(t1.elems, t2.elems))
        )
    return False


def alpha_equiv(t1: Type, t2: Type) -> bool:
    return _match_alpha(t1, t2, {}, {}, None, None)


def schemes_equiv(s1: Scheme, s2: Scheme) -> bool:
    used1 = s1.vars & ftv_type(s1.body)
    used2 = s2.vars & ftv_type(s2.body)
    if len(used1) != len(used2):
        return False
    return _match_alpha(s1.body, s2.body, {}, {}, used1, used2)


def _var_name(index: int) -> str:
    letters = "abcdefghijklmnopqrstuvwxyz"
    if index < 26:
        return "'" + letters[index]
    return f"'t{index}"


def format_type(t: Type, names: Optional[Dict[int, str]] = None) -> str:
    if names is None:
        names = {}

    def name_for(vid: int) -> str:
        if vid not in names:
            names[vid] = _var_name(len(names))
        return names[vid]

    if isinstance(t, TVar):
        return name_for(t.id)
    if isinstance(t, TCon):
        if not t.args:
            return t.name
        if len(t.args) == 1:
            arg_s = format_type(t.args[0], names)
            if isinstance(t.args[0], (TFun, TTuple)):
                arg_s = f"({arg_s})"
            return f"{arg_s} {t.name}"
        args_s = ", ".join(format_type(a, names) for a in t.args)
        return f"({args_s}) {t.name}"
    if isinstance(t, TFun):
        lhs = format_type(t.arg, names)
        if isinstance(t.arg, TFun):
            lhs = f"({lhs})"
        rhs = format_type(t.ret, names)
        return f"{lhs} -> {rhs}"
    if isinstance(t, TRef):
        inner = format_type(t.elem, names)
        if isinstance(t.elem, (TFun, TTuple)):
            inner = f"({inner})"
        return f"{inner} ref"
    if isinstance(t, TTuple):
        parts = []
        for e in t.elems:
            s = format_type(e, names)
            if isinstance(e, (TFun, TTuple)):
                s = f"({s})"
            parts.append(s)
        return " * ".join(parts)
    return repr(t)


def format_scheme(s: Scheme) -> str:
    names: Dict[int, str] = {}
    body_s = format_type(s.body, names)
    q = [names[v] for v in s.vars if v in names]
    if not q:
        return body_s
    return f"forall {' '.join(q)}. {body_s}"
EOF

cat > hm/infer.py <<'EOF'
"""Algorithm W type inference for mini-ML with value restriction and ADTs."""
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
from .exhaustiveness import (
    find_missing_witness,
    find_redundant_indices,
)
from .types import (
    ADTRegistry,
    NonExhaustiveMatchError,
    RedundantPatternError,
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
    apply_subst,
    apply_subst_env,
    compose_subst,
    ftv_env,
    ftv_type,
    unify,
)


def is_non_expansive(expr: Expr) -> bool:
    """Return True iff expr is syntactically non-expansive (Wright's value restriction)."""
    if isinstance(expr, (IntLit, BoolLit, StrLit, UnitLit, Var, Lam)):
        return True
    if isinstance(expr, Tuple):
        return all(is_non_expansive(e) for e in expr.elems)
    if isinstance(expr, Ctor):
        return all(is_non_expansive(a) for a in expr.args)
    if isinstance(expr, (Let, LetRec)):
        return is_non_expansive(expr.value) and is_non_expansive(expr.body)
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
            return s1, TFun(apply_subst(s1, tv), apply_subst(s1, t1))
        if isinstance(expr, App):
            tv = self.fresh()
            s1, t1 = self.infer(env, expr.func)
            s2, t2 = self.infer(apply_subst_env(s1, env), expr.arg)
            s3 = unify(apply_subst(s2, t1), TFun(apply_subst(s2, t2), tv))
            s = compose_subst(s3, compose_subst(s2, s1))
            return s, apply_subst(s3, tv)
        if isinstance(expr, Let):
            s1, t1 = self.infer(env, expr.value)
            env1 = apply_subst_env(s1, env)
            t1_norm = apply_subst(s1, t1)
            if is_non_expansive(expr.value):
                scheme = self.generalize(env1, t1_norm)
            else:
                scheme = Scheme(frozenset(), t1_norm)
            s2, t2 = self.infer(env1.extend(expr.name, scheme), expr.body)
            s = compose_subst(s2, s1)
            return s, apply_subst(s2, t2)
        if isinstance(expr, LetRec):
            tv = self.fresh()
            rec_env = env.extend(expr.name, Scheme(frozenset(), tv))
            s1, t1 = self.infer(rec_env, expr.value)
            s2 = unify(apply_subst(s1, tv), apply_subst(s1, t1))
            s12 = compose_subst(s2, s1)
            env1 = apply_subst_env(s12, env)
            t_final = apply_subst(s12, t1)
            if is_non_expansive(expr.value):
                scheme = self.generalize(env1, t_final)
            else:
                scheme = Scheme(frozenset(), t_final)
            s3, t3 = self.infer(env1.extend(expr.name, scheme), expr.body)
            s = compose_subst(s3, s12)
            return s, apply_subst(s3, t3)
        if isinstance(expr, If):
            s1, tc = self.infer(env, expr.cond)
            s2 = unify(apply_subst(s1, tc), TBool)
            s12 = compose_subst(s2, s1)
            env1 = apply_subst_env(s12, env)
            s3, tt = self.infer(env1, expr.then_branch)
            s4, te = self.infer(apply_subst_env(s3, env1), expr.else_branch)
            s5 = unify(apply_subst(s4, tt), apply_subst(s4, te))
            s = compose_subst(s5, compose_subst(s4, compose_subst(s3, s12)))
            return s, apply_subst(s5, te)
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
            tr = apply_subst(s2, tr)
            if expr.op in ("+", "-", "*", "/"):
                su1 = unify(tl, TInt)
                s = compose_subst(su1, s)
                su2 = unify(apply_subst(su1, tr), TInt)
                s = compose_subst(su2, s)
                return s, TInt
            if expr.op == "++":
                su1 = unify(tl, TString)
                s = compose_subst(su1, s)
                su2 = unify(apply_subst(su1, tr), TString)
                s = compose_subst(su2, s)
                return s, TString
            if expr.op in ("<", "<=", ">", ">="):
                su1 = unify(tl, TInt)
                s = compose_subst(su1, s)
                su2 = unify(apply_subst(su1, tr), TInt)
                s = compose_subst(su2, s)
                return s, TBool
            if expr.op in ("==", "!="):
                su = unify(tl, tr)
                s = compose_subst(su, s)
                return s, TBool
            if expr.op in ("&&", "||"):
                su1 = unify(tl, TBool)
                s = compose_subst(su1, s)
                su2 = unify(apply_subst(su1, tr), TBool)
                s = compose_subst(su2, s)
                return s, TBool
            raise TypeInferenceError(f"Unknown binary operator '{expr.op}'")
        if isinstance(expr, UnOp):
            s1, t1 = self.infer(env, expr.operand)
            if expr.op == "neg":
                s2 = unify(apply_subst(s1, t1), TInt)
                return compose_subst(s2, s1), TInt
            if expr.op == "not":
                s2 = unify(apply_subst(s1, t1), TBool)
                return compose_subst(s2, s1), TBool
            raise TypeInferenceError(f"Unknown unary operator '{expr.op}'")
        if isinstance(expr, Ref):
            s1, t1 = self.infer(env, expr.value)
            return s1, TRef(apply_subst(s1, t1))
        if isinstance(expr, Deref):
            tv = self.fresh()
            s1, t1 = self.infer(env, expr.ref)
            s2 = unify(apply_subst(s1, t1), TRef(tv))
            return compose_subst(s2, s1), apply_subst(s2, tv)
        if isinstance(expr, Assign):
            s1, tr = self.infer(env, expr.ref)
            s2, tv = self.infer(apply_subst_env(s1, env), expr.value)
            s3 = unify(apply_subst(s2, tr), TRef(apply_subst(s2, tv)))
            return compose_subst(s3, compose_subst(s2, s1)), TUnit
        if isinstance(expr, Seq):
            s1, _ = self.infer(env, expr.first)
            s2, t2 = self.infer(apply_subst_env(s1, env), expr.second)
            return compose_subst(s2, s1), apply_subst(s2, t2)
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
                cur_env = apply_subst_env(s, env)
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
                    arm_env = arm_env.extend(
                        bname, Scheme(bscheme.vars, apply_subst(s, bscheme.body))
                    )
                sb, tb = self.infer(arm_env, arm.body)
                s = compose_subst(sb, s)
                sr = unify(apply_subst(s, t_res), apply_subst(s, tb))
                s = compose_subst(sr, s)
                cur_env = apply_subst_env(s, env)
            final_scrut = apply_subst(s, t_scrut)
            pats = [a.pattern for a in expr.arms]
            if self.check_redundancy:
                redundant = find_redundant_indices(pats, final_scrut, self.adts)
                if redundant:
                    raise RedundantPatternError(
                        f"Redundant pattern at arm {redundant[0]}", arm_index=redundant[0]
                    )
            if self.check_exhaustiveness:
                witness = find_missing_witness(pats, final_scrut, self.adts)
                if witness is not None:
                    raise NonExhaustiveMatchError(
                        "Non-exhaustive pattern match", witness=witness
                    )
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
EOF

cat > hm/exhaustiveness.py <<'EOF'
"""Maranget-style pattern-match exhaustiveness and redundancy checking."""
from __future__ import annotations

from typing import Dict, List, Optional, Set, Tuple as PyTuple

from .ast import PBool, PCtor, PInt, PStr, PTuple, PUnit, PVar, PWild, Pattern
from .types import (
    ADTRegistry,
    NonExhaustiveMatchError,
    RedundantPatternError,
    TBool,
    TCon,
    TInt,
    TString,
    TTuple,
    TUnit,
    Type,
    apply_subst,
)

CtorKey = PyTuple[str, object]


def _is_wild(pat: Pattern) -> bool:
    return isinstance(pat, (PWild, PVar))


def _ctor_key(pat: Pattern) -> Optional[CtorKey]:
    if isinstance(pat, PBool):
        return ("bool", pat.value)
    if isinstance(pat, PUnit):
        return ("unit", ())
    if isinstance(pat, PInt):
        return ("int", pat.value)
    if isinstance(pat, PStr):
        return ("str", pat.value)
    if isinstance(pat, PTuple):
        return ("tuple", len(pat.elems))
    if isinstance(pat, PCtor):
        return ("adt", pat.name)
    return None


def _ctor_args(pat: Pattern) -> List[Pattern]:
    if isinstance(pat, PTuple):
        return list(pat.elems)
    if isinstance(pat, PCtor):
        return list(pat.args)
    return []


def _build_ctor_pat(key: CtorKey, args: List[Pattern]) -> Pattern:
    kind, val = key
    if kind == "bool":
        return PBool(bool(val))
    if kind == "unit":
        return PUnit()
    if kind == "int":
        return PInt(int(val))  # type: ignore[arg-type]
    if kind == "str":
        return PStr(str(val))
    if kind == "tuple":
        return PTuple(tuple(args))
    if kind == "adt":
        return PCtor(str(val), tuple(args))
    raise ValueError(f"Unknown constructor key: {key!r}")


def _complete_signature(t: Type, adts: ADTRegistry) -> Optional[List[PyTuple[CtorKey, List[Type]]]]:
    """Return all constructors + instantiated arg types if type has a finite signature."""
    if t == TBool:
        return [(("bool", True), []), (("bool", False), [])]
    if t == TUnit:
        return [(("unit", ()), [])]
    if isinstance(t, TTuple):
        return [(("tuple", len(t.elems)), list(t.elems))]
    if isinstance(t, TCon) and t not in (TInt, TString):
        adt = adts.lookup_type(t.name)
        if adt is not None:
            param_map = {p: arg for p, arg in zip(adt.type_params, t.args)}
            out: List[PyTuple[CtorKey, List[Type]]] = []
            for cname, raw_args in adt.ctors.items():
                inst_args = [apply_subst(param_map, at) for at in raw_args]
                out.append((("adt", cname), inst_args))
            return out
    return None


def _ctor_arg_types(key: CtorKey, t: Type, adts: ADTRegistry) -> List[Type]:
    kind, val = key
    if kind in ("bool", "unit", "int", "str"):
        return []
    if kind == "tuple" and isinstance(t, TTuple):
        return list(t.elems)
    if kind == "adt" and isinstance(t, TCon):
        adt = adts.lookup_type(t.name)
        if adt is not None and str(val) in adt.ctors:
            param_map = {p: arg for p, arg in zip(adt.type_params, t.args)}
            return [apply_subst(param_map, at) for at in adt.ctors[str(val)]]
    return []


def _specialize_matrix(
    matrix: List[List[Pattern]],
    key: CtorKey,
    arity: int,
) -> List[List[Pattern]]:
    out: List[List[Pattern]] = []
    for row in matrix:
        head = row[0]
        tail = row[1:]
        if _is_wild(head):
            out.append([PWild()] * arity + tail)
        else:
            hk = _ctor_key(head)
            if hk == key:
                out.append(_ctor_args(head) + tail)
    return out


def _default_matrix(matrix: List[List[Pattern]]) -> List[List[Pattern]]:
    return [row[1:] for row in matrix if _is_wild(row[0])]


def _head_ctors(matrix: List[List[Pattern]]) -> Set[CtorKey]:
    seen: Set[CtorKey] = set()
    for row in matrix:
        if not _is_wild(row[0]):
            k = _ctor_key(row[0])
            if k is not None:
                seen.add(k)
    return seen


def is_useful(
    matrix: List[List[Pattern]],
    vector: List[Pattern],
    types: List[Type],
    adts: ADTRegistry,
) -> bool:
    """Maranget usefulness predicate U(P, q)."""
    if not matrix:
        return True
    if not vector:
        return False

    q0 = vector[0]
    q_rest = vector[1:]
    t0 = types[0]
    t_rest = types[1:]

    if not _is_wild(q0):
        key = _ctor_key(q0)
        assert key is not None
        args = _ctor_args(q0)
        arg_types = _ctor_arg_types(key, t0, adts)
        if not arg_types and args:
            arg_types = [t0] * len(args)
        spec = _specialize_matrix(matrix, key, len(args))
        return is_useful(spec, args + q_rest, arg_types + t_rest, adts)

    # q0 is wildcard / variable
    sig = _head_ctors(matrix)
    complete = _complete_signature(t0, adts)
    if complete is not None:
        complete_keys = {k for k, _ in complete}
        if sig == complete_keys:
            for key, arg_types in complete:
                spec = _specialize_matrix(matrix, key, len(arg_types))
                new_vec = [PWild()] * len(arg_types) + q_rest
                if is_useful(spec, new_vec, arg_types + t_rest, adts):
                    return True
            return False

    default = _default_matrix(matrix)
    return is_useful(default, q_rest, t_rest, adts)


def _missing_vector(
    matrix: List[List[Pattern]],
    types: List[Type],
    adts: ADTRegistry,
) -> Optional[List[Pattern]]:
    if not types:
        return [] if not matrix else None

    t0 = types[0]
    t_rest = types[1:]
    sig = _head_ctors(matrix)
    complete = _complete_signature(t0, adts)

    if complete is not None:
        complete_keys = {k for k, _ in complete}
        if sig == complete_keys:
            for key, arg_types in complete:
                arity = len(arg_types)
                spec = _specialize_matrix(matrix, key, arity)
                w = _missing_vector(spec, arg_types + t_rest, adts)
                if w is not None:
                    head = _build_ctor_pat(key, w[:arity])
                    return [head] + w[arity:]
            return None

    default = _default_matrix(matrix)
    w = _missing_vector(default, t_rest, adts)
    if w is None:
        return None
    if sig and complete is not None:
        for key, arg_types in complete:
            if key not in sig:
                head = _build_ctor_pat(key, [PWild()] * len(arg_types))
                return [head] + w
    return [PWild()] + w


def find_missing_witness(
    patterns: List[Pattern],
    scrutinee_type: Type,
    adts: ADTRegistry,
) -> Optional[Pattern]:
    matrix = [[p] for p in patterns]
    w = _missing_vector(matrix, [scrutinee_type], adts)
    return w[0] if w is not None else None


def find_redundant_indices(
    patterns: List[Pattern],
    scrutinee_type: Type,
    adts: ADTRegistry,
) -> List[int]:
    redundant: List[int] = []
    seen: List[List[Pattern]] = []
    for idx, p in enumerate(patterns):
        if not is_useful(seen, [p], [scrutinee_type], adts):
            redundant.append(idx)
        seen.append([p])
    return redundant


def check_match(
    scrutinee_type: Type,
    patterns: List[Pattern],
    adts: ADTRegistry,
) -> None:
    redundant = find_redundant_indices(patterns, scrutinee_type, adts)
    if redundant:
        raise RedundantPatternError(
            f"Redundant pattern at arm {redundant[0]}", arm_index=redundant[0]
        )
    witness = find_missing_witness(patterns, scrutinee_type, adts)
    if witness is not None:
        raise NonExhaustiveMatchError(
            "Non-exhaustive pattern match", witness=witness
        )
EOF
