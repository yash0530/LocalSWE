"""Type representation, substitutions, unification, ADTs, and errors."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, FrozenSet, List, Optional, Set, Tuple as PyTuple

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
# Unification
# ---------------------------------------------------------------------------


def unify(t1: Type, t2: Type) -> Subst:
    t1 = t1
    t2 = t2
    if isinstance(t1, TVar):
        if isinstance(t2, TVar) and t1.id == t2.id:
            return {}
        return {t1.id: t2}
    if isinstance(t2, TVar):
        return {t2.id: t1}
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


def _match_alpha(t1: Type, t2: Type, mapping: Dict[int, int]) -> bool:
    if isinstance(t1, TVar) and isinstance(t2, TVar):
        if t1.id in mapping:
            return mapping[t1.id] == t2.id
        mapping[t1.id] = t2.id
        return True
    if isinstance(t1, TCon) and isinstance(t2, TCon):
        return t1.name == t2.name and len(t1.args) == len(t2.args) and all(
            _match_alpha(a, b, mapping) for a, b in zip(t1.args, t2.args)
        )
    if isinstance(t1, TFun) and isinstance(t2, TFun):
        return _match_alpha(t1.arg, t2.arg, mapping) and _match_alpha(t1.ret, t2.ret, mapping)
    if isinstance(t1, TRef) and isinstance(t2, TRef):
        return _match_alpha(t1.elem, t2.elem, mapping)
    if isinstance(t1, TTuple) and isinstance(t2, TTuple):
        return len(t1.elems) == len(t2.elems) and all(
            _match_alpha(a, b, mapping) for a, b in zip(t1.elems, t2.elems)
        )
    return False


def alpha_equiv(t1: Type, t2: Type) -> bool:
    return _match_alpha(t1, t2, {})


def schemes_equiv(s1: Scheme, s2: Scheme) -> bool:
    if len(s1.vars) != len(s2.vars):
        return False
    return alpha_equiv(s1.body, s2.body)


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
