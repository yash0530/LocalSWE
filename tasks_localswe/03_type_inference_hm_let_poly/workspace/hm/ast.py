"""Immutable AST definitions for the mini-ML language."""
from __future__ import annotations

from dataclasses import dataclass


# ---------------------------------------------------------------------------
# Patterns
# ---------------------------------------------------------------------------


class Pattern:
    """Base class for all match patterns."""


@dataclass(frozen=True)
class PWild(Pattern):
    """Wildcard pattern: `_`."""


@dataclass(frozen=True)
class PVar(Pattern):
    """Variable binder pattern: `x`."""
    name: str


@dataclass(frozen=True)
class PInt(Pattern):
    """Integer literal pattern."""
    value: int


@dataclass(frozen=True)
class PBool(Pattern):
    """Boolean literal pattern."""
    value: bool


@dataclass(frozen=True)
class PStr(Pattern):
    """String literal pattern."""
    value: str


@dataclass(frozen=True)
class PUnit(Pattern):
    """Unit literal pattern: `()`."""


@dataclass(frozen=True)
class PTuple(Pattern):
    """Tuple pattern: `(p1, p2, ...)`."""
    elems: tuple[Pattern, ...]


@dataclass(frozen=True)
class PCtor(Pattern):
    """ADT constructor pattern: `Ctor(p1, ...)`."""
    name: str
    args: tuple[Pattern, ...] = ()


# ---------------------------------------------------------------------------
# Expressions
# ---------------------------------------------------------------------------


class Expr:
    """Base class for all expressions."""


@dataclass(frozen=True)
class IntLit(Expr):
    value: int


@dataclass(frozen=True)
class BoolLit(Expr):
    value: bool


@dataclass(frozen=True)
class StrLit(Expr):
    value: str


@dataclass(frozen=True)
class UnitLit(Expr):
    pass


@dataclass(frozen=True)
class Var(Expr):
    name: str


@dataclass(frozen=True)
class Lam(Expr):
    param: str
    body: Expr


@dataclass(frozen=True)
class App(Expr):
    func: Expr
    arg: Expr


@dataclass(frozen=True)
class Let(Expr):
    name: str
    value: Expr
    body: Expr


@dataclass(frozen=True)
class LetRec(Expr):
    name: str
    value: Expr
    body: Expr


@dataclass(frozen=True)
class If(Expr):
    cond: Expr
    then_branch: Expr
    else_branch: Expr


@dataclass(frozen=True)
class Tuple(Expr):
    elems: tuple[Expr, ...]


@dataclass(frozen=True)
class BinOp(Expr):
    op: str
    left: Expr
    right: Expr


@dataclass(frozen=True)
class UnOp(Expr):
    op: str
    operand: Expr


@dataclass(frozen=True)
class Ref(Expr):
    value: Expr


@dataclass(frozen=True)
class Deref(Expr):
    ref: Expr


@dataclass(frozen=True)
class Assign(Expr):
    ref: Expr
    value: Expr


@dataclass(frozen=True)
class Seq(Expr):
    first: Expr
    second: Expr


@dataclass(frozen=True)
class Ctor(Expr):
    name: str
    args: tuple[Expr, ...] = ()


@dataclass(frozen=True)
class MatchArm:
    pattern: Pattern
    body: Expr


@dataclass(frozen=True)
class Match(Expr):
    scrutinee: Expr
    arms: tuple[MatchArm, ...]
