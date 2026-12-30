"""AST dataclasses for minisql."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


class SQLError(Exception):
    """Raised on SQL syntax, semantic, or execution errors."""


@dataclass(frozen=True)
class Expr:
    pass


@dataclass(frozen=True)
class Literal(Expr):
    value: Any


@dataclass(frozen=True)
class ColumnRef(Expr):
    table: str | None
    name: str


@dataclass(frozen=True)
class UnaryOp(Expr):
    op: str
    operand: Expr


@dataclass(frozen=True)
class BinaryOp(Expr):
    op: str
    left: Expr
    right: Expr


@dataclass(frozen=True)
class IsNull(Expr):
    expr: Expr
    negated: bool = False


@dataclass(frozen=True)
class FuncCall(Expr):
    name: str
    args: tuple[Expr, ...]
    distinct: bool = False
    is_star: bool = False


@dataclass(frozen=True)
class TableSource:
    pass


@dataclass(frozen=True)
class TableRef(TableSource):
    name: str
    alias: str | None = None


@dataclass(frozen=True)
class JoinRef(TableSource):
    left: TableSource
    right: TableSource
    join_type: str  # "INNER", "LEFT", "RIGHT", "FULL", "CROSS"
    on: Expr | None = None


@dataclass(frozen=True)
class SelectItem:
    expr: Expr
    alias: str | None = None


@dataclass(frozen=True)
class StarItem:
    table: str | None = None


@dataclass(frozen=True)
class OrderByItem:
    expr: Expr
    desc: bool = False
    nulls_first: bool | None = None


@dataclass(frozen=True)
class Statement:
    pass


@dataclass(frozen=True)
class CreateTableStmt(Statement):
    name: str
    columns: tuple[str, ...]


@dataclass(frozen=True)
class InsertStmt(Statement):
    table: str
    columns: tuple[str, ...] | None
    values: tuple[tuple[Expr, ...], ...]


@dataclass(frozen=True)
class SelectStmt(Statement):
    distinct: bool
    items: tuple[SelectItem | StarItem, ...]
    from_source: TableSource | None
    where: Expr | None = None
    group_by: tuple[Expr, ...] = field(default_factory=tuple)
    having: Expr | None = None
    order_by: tuple[OrderByItem, ...] = field(default_factory=tuple)
    limit: Expr | None = None
    offset: Expr | None = None
