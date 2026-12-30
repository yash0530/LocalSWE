#!/usr/bin/env bash
set -euo pipefail

mkdir -p minisql

cat <<'EOF' > minisql/__init__.py
"""minisql: Pure-Python SQL query engine."""

from .engine import Database, SQLError

__all__ = ["Database", "SQLError"]
EOF

cat <<'EOF' > minisql/ast.py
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
class IsOp(Expr):
    left: Expr
    right: Expr
    negated: bool = False


@dataclass(frozen=True)
class Between(Expr):
    expr: Expr
    low: Expr
    high: Expr
    negated: bool = False


@dataclass(frozen=True)
class Like(Expr):
    expr: Expr
    pattern: Expr
    escape: Expr | None = None
    negated: bool = False


@dataclass(frozen=True)
class InList(Expr):
    expr: Expr
    values: tuple[Expr, ...]
    negated: bool = False


@dataclass(frozen=True)
class InSubquery(Expr):
    expr: Expr
    query: QueryExpr
    negated: bool = False


@dataclass(frozen=True)
class Exists(Expr):
    query: QueryExpr
    negated: bool = False


@dataclass(frozen=True)
class SubqueryExpr(Expr):
    query: QueryExpr


@dataclass(frozen=True)
class CaseExpr(Expr):
    operand: Expr | None
    whens: tuple[tuple[Expr, Expr], ...]
    else_expr: Expr | None = None


@dataclass(frozen=True)
class CastExpr(Expr):
    expr: Expr
    target_type: str


@dataclass(frozen=True)
class FuncCall(Expr):
    name: str
    args: tuple[Expr, ...]
    distinct: bool = False
    is_star: bool = False


@dataclass(frozen=True)
class FrameBound:
    kind: str  # "UNBOUNDED_PRECEDING", "PRECEDING", "CURRENT_ROW", "FOLLOWING", "UNBOUNDED_FOLLOWING"
    offset: Expr | None = None


@dataclass(frozen=True)
class WindowFrame:
    mode: str  # "ROWS" or "RANGE"
    start: FrameBound
    end: FrameBound


@dataclass(frozen=True)
class OrderByItem:
    expr: Expr
    desc: bool = False
    nulls_first: bool | None = None


@dataclass(frozen=True)
class WindowExpr(Expr):
    func_name: str
    args: tuple[Expr, ...]
    distinct: bool = False
    is_star: bool = False
    partition_by: tuple[Expr, ...] = field(default_factory=tuple)
    order_by: tuple[OrderByItem, ...] = field(default_factory=tuple)
    frame: WindowFrame | None = None


@dataclass(frozen=True)
class TableSource:
    pass


@dataclass(frozen=True)
class TableRef(TableSource):
    name: str
    alias: str | None = None


@dataclass(frozen=True)
class SubqueryRef(TableSource):
    query: QueryExpr
    alias: str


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
class Statement:
    pass


@dataclass(frozen=True)
class QueryExpr(Statement):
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
class SelectStmt(QueryExpr):
    distinct: bool
    items: tuple[SelectItem | StarItem, ...]
    from_source: TableSource | None
    where: Expr | None = None
    group_by: tuple[Expr, ...] = field(default_factory=tuple)
    having: Expr | None = None
    order_by: tuple[OrderByItem, ...] = field(default_factory=tuple)
    limit: Expr | None = None
    offset: Expr | None = None


@dataclass(frozen=True)
class SetOpStmt(QueryExpr):
    op: str  # "UNION", "UNION ALL", "INTERSECT", "EXCEPT"
    left: QueryExpr
    right: QueryExpr
    order_by: tuple[OrderByItem, ...] = field(default_factory=tuple)
    limit: Expr | None = None
    offset: Expr | None = None


@dataclass(frozen=True)
class CTE:
    name: str
    columns: tuple[str, ...] | None
    query: QueryExpr


@dataclass(frozen=True)
class WithStmt(QueryExpr):
    recursive: bool
    ctes: tuple[CTE, ...]
    body: QueryExpr
EOF

cat <<'EOF' > minisql/lexer.py
"""SQL lexer for minisql."""

from __future__ import annotations

from dataclasses import dataclass

from .ast import SQLError


@dataclass(frozen=True)
class Token:
    kind: str  # "IDENT", "NUMBER", "STRING", "OP", "PUNCT", "EOF"
    value: str
    pos: int
    quoted: bool = False

    @property
    def upper(self) -> str:
        return self.value.upper()


_TWO_CHAR_OPS = {"<=", ">=", "!=", "<>", "||"}
_ONE_CHAR_OPS = {"=", "<", ">", "+", "-", "*", "/", "%"}
_PUNCT = {"(", ")", ",", ".", ";"}


def tokenize(sql: str) -> list[Token]:
    tokens: list[Token] = []
    i = 0
    n = len(sql)
    while i < n:
        ch = sql[i]
        if ch.isspace():
            i += 1
            continue
        if ch == "-" and i + 1 < n and sql[i + 1] == "-":
            i += 2
            while i < n and sql[i] != "\n":
                i += 1
            continue
        if ch == "/" and i + 1 < n and sql[i + 1] == "*":
            end = sql.find("*/", i + 2)
            if end == -1:
                raise SQLError("Unterminated block comment")
            i = end + 2
            continue
        if ch == "'":
            start = i
            i += 1
            buf: list[str] = []
            while i < n:
                if sql[i] == "'":
                    if i + 1 < n and sql[i + 1] == "'":
                        buf.append("'")
                        i += 2
                    else:
                        i += 1
                        break
                else:
                    buf.append(sql[i])
                    i += 1
            else:
                raise SQLError(f"Unterminated string literal at position {start}")
            tokens.append(Token("STRING", "".join(buf), start))
            continue
        if ch in ('"', "`"):
            quote = ch
            start = i
            i += 1
            buf = []
            while i < n:
                if sql[i] == quote:
                    if i + 1 < n and sql[i + 1] == quote:
                        buf.append(quote)
                        i += 2
                    else:
                        i += 1
                        break
                else:
                    buf.append(sql[i])
                    i += 1
            else:
                raise SQLError(f"Unterminated quoted identifier at position {start}")
            tokens.append(Token("IDENT", "".join(buf), start, quoted=True))
            continue
        if ch.isdigit() or (ch == "." and i + 1 < n and sql[i + 1].isdigit()):
            start = i
            while i < n and sql[i].isdigit():
                i += 1
            if i < n and sql[i] == ".":
                i += 1
                while i < n and sql[i].isdigit():
                    i += 1
            if i < n and sql[i] in ("e", "E"):
                i += 1
                if i < n and sql[i] in ("+", "-"):
                    i += 1
                if i >= n or not sql[i].isdigit():
                    raise SQLError(f"Malformed numeric literal at position {start}")
                while i < n and sql[i].isdigit():
                    i += 1
            tokens.append(Token("NUMBER", sql[start:i], start))
            continue
        if ch.isalpha() or ch == "_":
            start = i
            while i < n and (sql[i].isalnum() or sql[i] == "_"):
                i += 1
            tokens.append(Token("IDENT", sql[start:i], start))
            continue
        if i + 1 < n and sql[i : i + 2] in _TWO_CHAR_OPS:
            tokens.append(Token("OP", sql[i : i + 2], i))
            i += 2
            continue
        if ch in _ONE_CHAR_OPS:
            tokens.append(Token("OP", ch, i))
            i += 1
            continue
        if ch in _PUNCT:
            tokens.append(Token("PUNCT", ch, i))
            i += 1
            continue
        raise SQLError(f"Unexpected character {ch!r} at position {i}")
    tokens.append(Token("EOF", "", n))
    return tokens
EOF

cat <<'EOF' > minisql/parser.py
"""Full recursive-descent SQL parser for minisql."""

from __future__ import annotations

from .ast import (
    CTE,
    Between,
    BinaryOp,
    CaseExpr,
    CastExpr,
    ColumnRef,
    CreateTableStmt,
    Exists,
    Expr,
    FrameBound,
    FuncCall,
    InList,
    InsertStmt,
    InSubquery,
    IsNull,
    IsOp,
    JoinRef,
    Like,
    Literal,
    OrderByItem,
    QueryExpr,
    SelectItem,
    SelectStmt,
    SetOpStmt,
    SQLError,
    StarItem,
    Statement,
    SubqueryExpr,
    SubqueryRef,
    TableRef,
    TableSource,
    UnaryOp,
    WindowExpr,
    WindowFrame,
    WithStmt,
)
from .lexer import Token, tokenize

_RESERVED_KEYWORDS = {
    "SELECT", "FROM", "WHERE", "JOIN", "INNER", "LEFT", "RIGHT", "FULL", "OUTER",
    "CROSS", "ON", "AS", "GROUP", "BY", "HAVING", "ORDER", "ASC", "DESC", "LIMIT",
    "OFFSET", "DISTINCT", "ALL", "AND", "OR", "NOT", "IS", "NULL", "TRUE", "FALSE",
    "CREATE", "TABLE", "INSERT", "INTO", "VALUES", "UNION", "INTERSECT", "EXCEPT",
    "WITH", "RECURSIVE", "EXISTS", "IN", "BETWEEN", "CASE", "WHEN", "THEN", "ELSE",
    "END", "OVER", "PARTITION", "ROWS", "RANGE", "PRECEDING", "FOLLOWING", "CURRENT",
    "UNBOUNDED", "LIKE", "ESCAPE", "CAST", "NULLS", "FIRST", "LAST", "NATURAL",
}


class Parser:
    def __init__(self, tokens: list[Token]) -> None:
        self.tokens = tokens
        self.pos = 0

    def peek(self, offset: int = 0) -> Token:
        idx = self.pos + offset
        if idx >= len(self.tokens):
            return self.tokens[-1]
        return self.tokens[idx]

    def advance(self) -> Token:
        tok = self.peek()
        self.pos += 1
        return tok

    def is_kw(self, kw: str, offset: int = 0) -> bool:
        tok = self.peek(offset)
        return tok.kind == "IDENT" and not tok.quoted and tok.upper == kw

    def match_kw(self, kw: str) -> bool:
        if self.is_kw(kw):
            self.pos += 1
            return True
        return False

    def expect_kw(self, kw: str) -> Token:
        if self.is_kw(kw):
            return self.advance()
        tok = self.peek()
        raise SQLError(f"Expected {kw}, got {tok.value!r} at {tok.pos}")

    def match_val(self, val: str) -> bool:
        tok = self.peek()
        if tok.kind in ("PUNCT", "OP") and tok.value == val:
            self.pos += 1
            return True
        return False

    def expect_val(self, val: str) -> Token:
        tok = self.peek()
        if tok.kind in ("PUNCT", "OP") and tok.value == val:
            self.pos += 1
            return tok
        raise SQLError(f"Expected {val!r}, got {tok.value!r} at {tok.pos}")

    def expect_ident(self) -> str:
        tok = self.peek()
        if tok.kind == "IDENT":
            self.pos += 1
            return tok.value
        raise SQLError(f"Expected identifier, got {tok.value!r} at {tok.pos}")

    def parse(self) -> Statement:
        if self.is_kw("CREATE"):
            stmt: Statement = self.parse_create_table()
        elif self.is_kw("INSERT"):
            stmt = self.parse_insert()
        elif self.is_kw("WITH") or self.is_kw("SELECT") or self.peek().value == "(":
            stmt = self.parse_query()
        else:
            tok = self.peek()
            raise SQLError(f"Unsupported statement starting with {tok.value!r}")
        while self.match_val(";"):
            pass
        if self.peek().kind != "EOF":
            raise SQLError(f"Unexpected trailing token {self.peek().value!r} at {self.peek().pos}")
        return stmt

    def parse_create_table(self) -> CreateTableStmt:
        self.expect_kw("CREATE")
        self.expect_kw("TABLE")
        name = self.expect_ident()
        self.expect_val("(")
        cols: list[str] = []
        while True:
            col = self.expect_ident()
            depth = 0
            while self.peek().kind != "EOF":
                v = self.peek().value
                if v == "(":
                    depth += 1
                elif v == ")":
                    if depth == 0:
                        break
                    depth -= 1
                elif v == "," and depth == 0:
                    break
                self.advance()
            cols.append(col)
            if not self.match_val(","):
                break
        self.expect_val(")")
        return CreateTableStmt(name=name, columns=tuple(cols))

    def parse_insert(self) -> InsertStmt:
        self.expect_kw("INSERT")
        self.expect_kw("INTO")
        table = self.expect_ident()
        cols: tuple[str, ...] | None = None
        if self.match_val("("):
            col_list = [self.expect_ident()]
            while self.match_val(","):
                col_list.append(self.expect_ident())
            self.expect_val(")")
            cols = tuple(col_list)
        self.expect_kw("VALUES")
        rows: list[tuple[Expr, ...]] = []
        while True:
            self.expect_val("(")
            vals = [self.parse_expr()]
            while self.match_val(","):
                vals.append(self.parse_expr())
            self.expect_val(")")
            rows.append(tuple(vals))
            if not self.match_val(","):
                break
        return InsertStmt(table=table, columns=cols, values=tuple(rows))

    def parse_query(self) -> QueryExpr:
        if self.is_kw("WITH"):
            return self.parse_with()
        return self.parse_set_op()

    def parse_with(self) -> WithStmt:
        self.expect_kw("WITH")
        recursive = self.match_kw("RECURSIVE")
        ctes: list[CTE] = []
        while True:
            name = self.expect_ident()
            cols: tuple[str, ...] | None = None
            if self.match_val("("):
                clist = [self.expect_ident()]
                while self.match_val(","):
                    clist.append(self.expect_ident())
                self.expect_val(")")
                cols = tuple(clist)
            self.expect_kw("AS")
            self.expect_val("(")
            query = self.parse_query()
            self.expect_val(")")
            ctes.append(CTE(name=name, columns=cols, query=query))
            if not self.match_val(","):
                break
        body = self.parse_set_op()
        return WithStmt(recursive=recursive, ctes=tuple(ctes), body=body)

    def parse_set_op(self) -> QueryExpr:
        left: QueryExpr = self.parse_select_core()
        has_setop = False
        while True:
            if self.match_kw("UNION"):
                op = "UNION ALL" if self.match_kw("ALL") else "UNION"
            elif self.match_kw("INTERSECT"):
                op = "INTERSECT"
            elif self.match_kw("EXCEPT"):
                op = "EXCEPT"
            else:
                break
            has_setop = True
            right = self.parse_select_core()
            left = SetOpStmt(op=op, left=left, right=right)
        order_by = self._parse_order_by()
        limit, offset = self._parse_limit_offset()
        if order_by or limit is not None or offset is not None:
            if has_setop and isinstance(left, SetOpStmt):
                left = SetOpStmt(
                    op=left.op,
                    left=left.left,
                    right=left.right,
                    order_by=order_by,
                    limit=limit,
                    offset=offset,
                )
            elif isinstance(left, SelectStmt):
                left = SelectStmt(
                    distinct=left.distinct,
                    items=left.items,
                    from_source=left.from_source,
                    where=left.where,
                    group_by=left.group_by,
                    having=left.having,
                    order_by=order_by,
                    limit=limit,
                    offset=offset,
                )
        return left

    def parse_select_core(self) -> QueryExpr:
        if self.match_val("("):
            q = self.parse_query()
            self.expect_val(")")
            return q
        self.expect_kw("SELECT")
        distinct = False
        if self.match_kw("DISTINCT"):
            distinct = True
        else:
            self.match_kw("ALL")
        items: list[SelectItem | StarItem] = []
        while True:
            if self.peek().value == "*":
                self.advance()
                items.append(StarItem(None))
            elif (
                self.peek().kind == "IDENT"
                and self.peek(1).value == "."
                and self.peek(2).value == "*"
            ):
                tbl = self.advance().value
                self.advance()
                self.advance()
                items.append(StarItem(tbl))
            else:
                expr = self.parse_expr()
                alias = self._parse_optional_alias()
                items.append(SelectItem(expr, alias))
            if not self.match_val(","):
                break

        from_source: TableSource | None = None
        if self.match_kw("FROM"):
            from_source = self.parse_table_source()

        where = self.parse_expr() if self.match_kw("WHERE") else None
        group_by: list[Expr] = []
        if self.match_kw("GROUP"):
            self.expect_kw("BY")
            group_by.append(self.parse_expr())
            while self.match_val(","):
                group_by.append(self.parse_expr())
        having = self.parse_expr() if self.match_kw("HAVING") else None
        return SelectStmt(
            distinct=distinct,
            items=tuple(items),
            from_source=from_source,
            where=where,
            group_by=tuple(group_by),
            having=having,
        )

    def _parse_order_by(self) -> tuple[OrderByItem, ...]:
        items: list[OrderByItem] = []
        if not self.match_kw("ORDER"):
            return ()
        self.expect_kw("BY")
        while True:
            oe = self.parse_expr()
            desc = False
            if self.match_kw("DESC"):
                desc = True
            else:
                self.match_kw("ASC")
            nulls_first: bool | None = None
            if self.match_kw("NULLS"):
                if self.match_kw("FIRST"):
                    nulls_first = True
                elif self.match_kw("LAST"):
                    nulls_first = False
                else:
                    raise SQLError("Expected FIRST or LAST after NULLS")
            items.append(OrderByItem(oe, desc=desc, nulls_first=nulls_first))
            if not self.match_val(","):
                break
        return tuple(items)

    def _parse_limit_offset(self) -> tuple[Expr | None, Expr | None]:
        limit: Expr | None = None
        offset: Expr | None = None
        if self.match_kw("LIMIT"):
            first = self.parse_expr()
            if self.match_val(","):
                offset = first
                limit = self.parse_expr()
            else:
                limit = first
                if self.match_kw("OFFSET"):
                    offset = self.parse_expr()
        elif self.match_kw("OFFSET"):
            offset = self.parse_expr()
        return limit, offset

    def _parse_optional_alias(self, require_not_reserved: bool = True) -> str | None:
        if self.match_kw("AS"):
            return self.expect_ident()
        tok = self.peek()
        if tok.kind == "IDENT" and (tok.quoted or not require_not_reserved or tok.upper not in _RESERVED_KEYWORDS):
            self.advance()
            return tok.value
        return None

    def parse_table_source(self) -> TableSource:
        src: TableSource = self.parse_table_primary()
        while True:
            if self.match_kw("JOIN") or (self.match_kw("INNER") and self.expect_kw("JOIN")):
                right = self.parse_table_primary()
                on = self.parse_expr() if self.match_kw("ON") else None
                src = JoinRef(src, right, "INNER", on)
            elif self.match_kw("LEFT"):
                self.match_kw("OUTER")
                self.expect_kw("JOIN")
                right = self.parse_table_primary()
                on = self.parse_expr() if self.match_kw("ON") else None
                if on is None:
                    raise SQLError("LEFT JOIN requires an ON clause")
                src = JoinRef(src, right, "LEFT", on)
            elif self.match_kw("RIGHT"):
                self.match_kw("OUTER")
                self.expect_kw("JOIN")
                right = self.parse_table_primary()
                on = self.parse_expr() if self.match_kw("ON") else None
                if on is None:
                    raise SQLError("RIGHT JOIN requires an ON clause")
                src = JoinRef(src, right, "RIGHT", on)
            elif self.match_kw("FULL"):
                self.match_kw("OUTER")
                self.expect_kw("JOIN")
                right = self.parse_table_primary()
                on = self.parse_expr() if self.match_kw("ON") else None
                if on is None:
                    raise SQLError("FULL JOIN requires an ON clause")
                src = JoinRef(src, right, "FULL", on)
            elif self.match_kw("CROSS"):
                self.expect_kw("JOIN")
                right = self.parse_table_primary()
                src = JoinRef(src, right, "CROSS", None)
            elif self.match_val(","):
                right = self.parse_table_primary()
                src = JoinRef(src, right, "CROSS", None)
            else:
                break
        return src

    def parse_table_primary(self) -> TableSource:
        if self.match_val("("):
            if self.is_kw("SELECT") or self.is_kw("WITH"):
                query = self.parse_query()
                self.expect_val(")")
                alias = self._parse_optional_alias()
                if alias is None:
                    raise SQLError("Subquery in FROM requires an alias")
                return SubqueryRef(query=query, alias=alias)
            inner = self.parse_table_source()
            self.expect_val(")")
            return inner
        name = self.expect_ident()
        alias = self._parse_optional_alias()
        return TableRef(name=name, alias=alias)

    def parse_expr(self) -> Expr:
        return self.parse_or()

    def parse_or(self) -> Expr:
        left = self.parse_and()
        while self.match_kw("OR"):
            left = BinaryOp("OR", left, self.parse_and())
        return left

    def parse_and(self) -> Expr:
        left = self.parse_not()
        while self.match_kw("AND"):
            left = BinaryOp("AND", left, self.parse_not())
        return left

    def parse_not(self) -> Expr:
        if self.match_kw("NOT"):
            if self.is_kw("EXISTS"):
                self.advance()
                self.expect_val("(")
                q = self.parse_query()
                self.expect_val(")")
                return Exists(q, negated=True)
            return UnaryOp("NOT", self.parse_not())
        return self.parse_comparison()

    def parse_comparison(self) -> Expr:
        left = self.parse_concat()
        while True:
            tok = self.peek()
            if tok.kind == "OP" and tok.value in ("=", "!=", "<>", "<", "<=", ">", ">="):
                op = self.advance().value
                left = BinaryOp(op, left, self.parse_concat())
                continue
            if self.match_kw("IS"):
                neg = self.match_kw("NOT")
                if self.match_kw("NULL"):
                    left = IsNull(left, negated=neg)
                else:
                    left = IsOp(left, self.parse_concat(), negated=neg)
                continue
            neg = False
            if self.is_kw("NOT") and (
                self.is_kw("IN", 1) or self.is_kw("BETWEEN", 1) or self.is_kw("LIKE", 1)
            ):
                self.advance()
                neg = True
            if self.match_kw("IN"):
                self.expect_val("(")
                if self.is_kw("SELECT") or self.is_kw("WITH"):
                    q = self.parse_query()
                    self.expect_val(")")
                    left = InSubquery(left, q, negated=neg)
                elif self.match_val(")"):
                    left = InList(left, (), negated=neg)
                else:
                    vals = [self.parse_expr()]
                    while self.match_val(","):
                        vals.append(self.parse_expr())
                    self.expect_val(")")
                    left = InList(left, tuple(vals), negated=neg)
                continue
            if self.match_kw("BETWEEN"):
                lo = self.parse_concat()
                self.expect_kw("AND")
                hi = self.parse_concat()
                left = Between(left, lo, hi, negated=neg)
                continue
            if self.match_kw("LIKE"):
                pat = self.parse_concat()
                esc = self.parse_concat() if self.match_kw("ESCAPE") else None
                left = Like(left, pat, escape=esc, negated=neg)
                continue
            if neg:
                raise SQLError("Unexpected NOT")
            break
        return left

    def parse_concat(self) -> Expr:
        left = self.parse_add()
        while self.peek().kind == "OP" and self.peek().value == "||":
            op = self.advance().value
            left = BinaryOp(op, left, self.parse_add())
        return left

    def parse_add(self) -> Expr:
        left = self.parse_mul()
        while self.peek().kind == "OP" and self.peek().value in ("+", "-"):
            op = self.advance().value
            left = BinaryOp(op, left, self.parse_mul())
        return left

    def parse_mul(self) -> Expr:
        left = self.parse_unary()
        while self.peek().kind == "OP" and self.peek().value in ("*", "/", "%"):
            op = self.advance().value
            left = BinaryOp(op, left, self.parse_unary())
        return left

    def parse_unary(self) -> Expr:
        if self.peek().kind == "OP" and self.peek().value in ("+", "-"):
            op = self.advance().value
            return UnaryOp(op, self.parse_unary())
        return self.parse_primary()

    def parse_primary(self) -> Expr:
        tok = self.peek()
        if tok.kind == "NUMBER":
            self.advance()
            if "." in tok.value or "e" in tok.value or "E" in tok.value:
                return Literal(float(tok.value))
            return Literal(int(tok.value))
        if tok.kind == "STRING":
            self.advance()
            return Literal(tok.value)
        if self.match_kw("NULL"):
            return Literal(None)
        if self.match_kw("TRUE"):
            return Literal(1)
        if self.match_kw("FALSE"):
            return Literal(0)
        if self.match_kw("EXISTS"):
            self.expect_val("(")
            q = self.parse_query()
            self.expect_val(")")
            return Exists(q, negated=False)
        if self.match_kw("CASE"):
            operand: Expr | None = None
            if not self.is_kw("WHEN"):
                operand = self.parse_expr()
            whens: list[tuple[Expr, Expr]] = []
            while self.match_kw("WHEN"):
                cond = self.parse_expr()
                self.expect_kw("THEN")
                res = self.parse_expr()
                whens.append((cond, res))
            if not whens:
                raise SQLError("CASE expression requires at least one WHEN clause")
            else_expr = self.parse_expr() if self.match_kw("ELSE") else None
            self.expect_kw("END")
            return CaseExpr(operand=operand, whens=tuple(whens), else_expr=else_expr)
        if self.match_kw("CAST"):
            self.expect_val("(")
            expr = self.parse_expr()
            self.expect_kw("AS")
            target = self.expect_ident().upper()
            self.expect_val(")")
            return CastExpr(expr=expr, target_type=target)
        if self.match_val("("):
            if self.is_kw("SELECT") or self.is_kw("WITH"):
                q = self.parse_query()
                self.expect_val(")")
                return SubqueryExpr(q)
            expr = self.parse_expr()
            self.expect_val(")")
            return expr
        if tok.kind == "IDENT":
            name = self.advance().value
            if self.match_val("("):
                is_star = False
                distinct = False
                args: list[Expr] = []
                if self.match_val(")"):
                    pass
                elif self.match_val("*"):
                    self.expect_val(")")
                    is_star = True
                else:
                    distinct = self.match_kw("DISTINCT")
                    args.append(self.parse_expr())
                    while self.match_val(","):
                        args.append(self.parse_expr())
                    self.expect_val(")")
                if self.match_kw("OVER"):
                    return self._parse_window_spec(name.upper(), tuple(args), distinct, is_star)
                return FuncCall(name.upper(), tuple(args), distinct=distinct, is_star=is_star)
            if self.match_val("."):
                col = self.expect_ident()
                return ColumnRef(name, col)
            return ColumnRef(None, name)
        raise SQLError(f"Unexpected token {tok.value!r} at {tok.pos}")

    def _parse_window_spec(
        self,
        func_name: str,
        args: tuple[Expr, ...],
        distinct: bool,
        is_star: bool,
    ) -> WindowExpr:
        self.expect_val("(")
        partition_by: list[Expr] = []
        if self.match_kw("PARTITION"):
            self.expect_kw("BY")
            partition_by.append(self.parse_expr())
            while self.match_val(","):
                partition_by.append(self.parse_expr())
        order_by = self._parse_order_by()
        frame: WindowFrame | None = None
        if self.match_kw("ROWS"):
            frame = self._parse_frame("ROWS")
        elif self.match_kw("RANGE"):
            frame = self._parse_frame("RANGE")
        self.expect_val(")")
        return WindowExpr(
            func_name=func_name,
            args=args,
            distinct=distinct,
            is_star=is_star,
            partition_by=tuple(partition_by),
            order_by=order_by,
            frame=frame,
        )

    def _parse_frame(self, mode: str) -> WindowFrame:
        if self.match_kw("BETWEEN"):
            start = self._parse_frame_bound()
            self.expect_kw("AND")
            end = self._parse_frame_bound()
            return WindowFrame(mode=mode, start=start, end=end)
        start = self._parse_frame_bound()
        return WindowFrame(mode=mode, start=start, end=FrameBound("CURRENT_ROW"))

    def _parse_frame_bound(self) -> FrameBound:
        if self.match_kw("UNBOUNDED"):
            if self.match_kw("PRECEDING"):
                return FrameBound("UNBOUNDED_PRECEDING")
            if self.match_kw("FOLLOWING"):
                return FrameBound("UNBOUNDED_FOLLOWING")
            raise SQLError("Expected PRECEDING or FOLLOWING after UNBOUNDED")
        if self.match_kw("CURRENT"):
            self.expect_kw("ROW")
            return FrameBound("CURRENT_ROW")
        offset = self.parse_expr()
        if self.match_kw("PRECEDING"):
            return FrameBound("PRECEDING", offset)
        if self.match_kw("FOLLOWING"):
            return FrameBound("FOLLOWING", offset)
        raise SQLError("Expected PRECEDING or FOLLOWING in window frame bound")


def parse_sql(sql: str) -> Statement:
    return Parser(tokenize(sql)).parse()
EOF

cat <<'EOF' > minisql/exec.py
"""Volcano-style SQL execution engine with 3-valued logic, CTEs, correlated subqueries, and window functions."""

from __future__ import annotations

import re
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any

from .ast import (
    Between,
    BinaryOp,
    CaseExpr,
    CastExpr,
    ColumnRef,
    Exists,
    Expr,
    FrameBound,
    FuncCall,
    InList,
    InSubquery,
    IsNull,
    IsOp,
    JoinRef,
    Like,
    Literal,
    OrderByItem,
    QueryExpr,
    SelectItem,
    SelectStmt,
    SetOpStmt,
    SQLError,
    StarItem,
    SubqueryExpr,
    SubqueryRef,
    TableRef,
    TableSource,
    UnaryOp,
    WindowExpr,
    WindowFrame,
    WithStmt,
)

TableData = tuple[str, tuple[str, ...], list[tuple[Any, ...]]]

_AGGS = {"COUNT", "SUM", "AVG", "MIN", "MAX", "TOTAL"}
_RANK_FUNCS = {"ROW_NUMBER", "RANK", "DENSE_RANK"}
_MAX_RECURSION_STEPS = 10_000


# ---------------------------------------------------------------------------
# SQLite-compatible value semantics & 3-valued logic
# ---------------------------------------------------------------------------


def _norm_val(v: Any) -> Any:
    if isinstance(v, bool):
        return 1 if v else 0
    if isinstance(v, float) and v == 0.0:
        return 0.0
    return v


def _type_rank(v: Any) -> int:
    if v is None:
        return 0
    if isinstance(v, (int, float)):
        return 1
    if isinstance(v, str):
        return 2
    if isinstance(v, (bytes, bytearray)):
        return 3
    return 4


def sql_cmp(a: Any, b: Any) -> int:
    """Total SQLite storage-class comparison for non-null ordering/comparison."""
    a = _norm_val(a)
    b = _norm_val(b)
    ra = _type_rank(a)
    rb = _type_rank(b)
    if ra != rb:
        return -1 if ra < rb else 1
    if ra == 0:
        return 0
    if a == b:
        return 0
    return -1 if a < b else 1


def sql_key(v: Any) -> tuple[int, Any]:
    """Hashable NULL-safe grouping/dedup key (1 == 1.0, NULL == NULL)."""
    v = _norm_val(v)
    r = _type_rank(v)
    if r == 0:
        return (0, 0)
    if r == 1 and isinstance(v, float) and v == 0.0:
        return (1, 0)
    return (r, v)


def sql_row_key(values: tuple[Any, ...] | list[Any]) -> tuple[tuple[int, Any], ...]:
    return tuple(sql_key(v) for v in values)


def sql_to_bool(v: Any) -> bool | None:
    if v is None:
        return None
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return v != 0
    if isinstance(v, str):
        m = re.match(r"^\s*([+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?)", v)
        if not m:
            return False
        try:
            return float(m.group(1)) != 0.0
        except ValueError:
            return False
    return bool(v)


def sql_and(a: Any, b: Any) -> int | None:
    ba = sql_to_bool(a)
    bb = sql_to_bool(b)
    if ba is False or bb is False:
        return 0
    if ba is None or bb is None:
        return None
    return 1


def sql_or(a: Any, b: Any) -> int | None:
    ba = sql_to_bool(a)
    bb = sql_to_bool(b)
    if ba is True or bb is True:
        return 1
    if ba is None or bb is None:
        return None
    return 0


def sql_not(a: Any) -> int | None:
    ba = sql_to_bool(a)
    if ba is None:
        return None
    return 0 if ba else 1


def _to_number(v: Any) -> int | float:
    if isinstance(v, bool):
        return 1 if v else 0
    if isinstance(v, (int, float)):
        return v
    if isinstance(v, str):
        s = v.strip()
        try:
            return int(s)
        except ValueError:
            pass
        m = re.match(r"^([+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?)", s)
        if m:
            txt = m.group(1)
            return float(txt) if ("." in txt or "e" in txt.lower()) else int(txt)
    return 0


def _sql_div(a: Any, b: Any) -> int | float | None:
    na = _to_number(a)
    nb = _to_number(b)
    if nb == 0:
        return None
    if isinstance(na, int) and isinstance(nb, int):
        q = abs(na) // abs(nb)
        return -q if (na < 0) ^ (nb < 0) else q
    return float(na) / float(nb)


def _sql_mod(a: Any, b: Any) -> int | float | None:
    na = _to_number(a)
    nb = _to_number(b)
    if nb == 0:
        return None
    ia = int(na)
    ib = int(nb)
    if ib == 0:
        return None
    r = abs(ia) % abs(ib)
    return -r if ia < 0 else r


def _sql_like(text: str, pattern: str, escape: str | None = None) -> bool:
    parts: list[str] = ["^"]
    i = 0
    n = len(pattern)
    while i < n:
        ch = pattern[i]
        if escape is not None and len(escape) == 1 and ch == escape:
            i += 1
            if i >= n:
                raise SQLError("Invalid ESCAPE pattern")
            parts.append(re.escape(pattern[i]))
        elif ch == "%":
            parts.append(".*")
        elif ch == "_":
            parts.append(".")
        else:
            parts.append(re.escape(ch))
        i += 1
    parts.append("$")
    regex = "".join(parts)
    return re.match(regex, text, re.DOTALL | re.IGNORECASE) is not None


class _OrderVal:
    """Wrapper implementing SQLite ORDER BY comparison including NULLS FIRST/LAST."""

    __slots__ = ("val", "desc", "nulls_first")

    def __init__(self, val: Any, desc: bool, nulls_first: bool) -> None:
        self.val = _norm_val(val)
        self.desc = desc
        self.nulls_first = nulls_first

    def _cmp(self, other: _OrderVal) -> int:
        a_null = self.val is None
        b_null = other.val is None
        if a_null and b_null:
            return 0
        if a_null:
            return -1 if self.nulls_first else 1
        if b_null:
            return 1 if self.nulls_first else -1
        c = sql_cmp(self.val, other.val)
        return -c if self.desc else c

    def __lt__(self, other: _OrderVal) -> bool:
        return self._cmp(other) < 0

    def __eq__(self, other: object) -> bool:
        return isinstance(other, _OrderVal) and self._cmp(other) == 0


# ---------------------------------------------------------------------------
# Row & lexical scope context
# ---------------------------------------------------------------------------


class Row:
    """Represents a tuple of values with optional (table_alias, col_name) qualifiers."""

    __slots__ = ("columns", "values")

    def __init__(self, columns: list[tuple[str | None, str]], values: tuple[Any, ...]) -> None:
        self.columns = columns
        self.values = values

    def resolve_opt(self, table: str | None, name: str) -> tuple[bool, Any]:
        tl = table.lower() if table is not None else None
        nl = name.lower()
        found = False
        val: Any = None
        for (ct, cn), v in zip(self.columns, self.values):
            if cn.lower() == nl and (tl is None or (ct is not None and ct.lower() == tl)):
                if found:
                    raise SQLError(f"Ambiguous column: {f'{table}.{name}' if table else name}")
                found = True
                val = v
        return found, val


@dataclass
class ScopeCtx:
    row: Row
    group_rows: list[Row] | None = None
    window_cache: dict[WindowExpr, Any] | None = None
    aliases: dict[str, Expr] | None = None


# ---------------------------------------------------------------------------
# Volcano Operators
# ---------------------------------------------------------------------------


class Operator(ABC):
    @abstractmethod
    def output_columns(self) -> list[tuple[str | None, str]]:
        pass

    @abstractmethod
    def open(self) -> None:
        pass

    @abstractmethod
    def next(self) -> Row | None:
        pass

    @abstractmethod
    def close(self) -> None:
        pass

    def iter_rows(self) -> list[Row]:
        self.open()
        try:
            out: list[Row] = []
            while True:
                r = self.next()
                if r is None:
                    break
                out.append(r)
            return out
        finally:
            self.close()


class TableScanOp(Operator):
    def __init__(self, alias: str, cols: tuple[str, ...], rows: list[tuple[Any, ...]]) -> None:
        self._cols = [(alias, c) for c in cols]
        self._rows = rows
        self._idx = 0

    def output_columns(self) -> list[tuple[str | None, str]]:
        return self._cols

    def open(self) -> None:
        self._idx = 0

    def next(self) -> Row | None:
        if self._idx >= len(self._rows):
            return None
        r = Row(self._cols, self._rows[self._idx])
        self._idx += 1
        return r

    def close(self) -> None:
        pass


class EmptyRowOp(Operator):
    def __init__(self) -> None:
        self._emitted = False

    def output_columns(self) -> list[tuple[str | None, str]]:
        return []

    def open(self) -> None:
        self._emitted = False

    def next(self) -> Row | None:
        if self._emitted:
            return None
        self._emitted = True
        return Row([], ())

    def close(self) -> None:
        pass


class FilterOp(Operator):
    def __init__(
        self,
        child: Operator,
        predicate: Expr,
        executor: QueryExecutor,
        outer_scopes: tuple[ScopeCtx, ...],
    ) -> None:
        self.child = child
        self.predicate = predicate
        self.executor = executor
        self.outer_scopes = outer_scopes

    def output_columns(self) -> list[tuple[str | None, str]]:
        return self.child.output_columns()

    def open(self) -> None:
        self.child.open()

    def next(self) -> Row | None:
        while True:
            r = self.child.next()
            if r is None:
                return None
            ctx = (ScopeCtx(r),) + self.outer_scopes
            if sql_to_bool(self.executor.eval_expr(self.predicate, ctx)) is True:
                return r

    def close(self) -> None:
        self.child.close()


class JoinOp(Operator):
    def __init__(
        self,
        left: Operator,
        right: Operator,
        join_type: str,
        on: Expr | None,
        executor: QueryExecutor,
        outer_scopes: tuple[ScopeCtx, ...],
    ) -> None:
        self.left = left
        self.right = right
        self.join_type = join_type
        self.on = on
        self.executor = executor
        self.outer_scopes = outer_scopes
        self._cols = left.output_columns() + right.output_columns()
        self._results: list[Row] = []
        self._idx = 0

    def output_columns(self) -> list[tuple[str | None, str]]:
        return self._cols

    def open(self) -> None:
        left_rows = self.left.iter_rows()
        right_rows = self.right.iter_rows()
        left_nulls = (None,) * len(self.left.output_columns())
        right_nulls = (None,) * len(self.right.output_columns())
        jt = self.join_type
        results: list[Row] = []

        if jt == "CROSS":
            for lr in left_rows:
                for rr in right_rows:
                    results.append(Row(self._cols, lr.values + rr.values))
        elif jt == "INNER":
            for lr in left_rows:
                for rr in right_rows:
                    combined = Row(self._cols, lr.values + rr.values)
                    if self.on is None or sql_to_bool(self.executor.eval_expr(self.on, (ScopeCtx(combined),) + self.outer_scopes)) is True:
                        results.append(combined)
        elif jt == "LEFT":
            for lr in left_rows:
                matched = False
                for rr in right_rows:
                    combined = Row(self._cols, lr.values + rr.values)
                    if sql_to_bool(self.executor.eval_expr(self.on, (ScopeCtx(combined),) + self.outer_scopes)) is True:
                        results.append(combined)
                        matched = True
                if not matched:
                    results.append(Row(self._cols, lr.values + right_nulls))
        elif jt == "RIGHT":
            for rr in right_rows:
                matched = False
                for lr in left_rows:
                    combined = Row(self._cols, lr.values + rr.values)
                    if sql_to_bool(self.executor.eval_expr(self.on, (ScopeCtx(combined),) + self.outer_scopes)) is True:
                        results.append(combined)
                        matched = True
                if not matched:
                    results.append(Row(self._cols, left_nulls + rr.values))
        elif jt == "FULL":
            right_matched = [False] * len(right_rows)
            for lr in left_rows:
                matched = False
                for rj, rr in enumerate(right_rows):
                    combined = Row(self._cols, lr.values + rr.values)
                    if sql_to_bool(self.executor.eval_expr(self.on, (ScopeCtx(combined),) + self.outer_scopes)) is True:
                        results.append(combined)
                        matched = True
                        right_matched[rj] = True
                if not matched:
                    results.append(Row(self._cols, lr.values + right_nulls))
            for rj, rr in enumerate(right_rows):
                if not right_matched[rj]:
                    results.append(Row(self._cols, left_nulls + rr.values))
        else:
            raise SQLError(f"Unsupported join type: {jt}")

        self._results = results
        self._idx = 0

    def next(self) -> Row | None:
        if self._idx >= len(self._results):
            return None
        r = self._results[self._idx]
        self._idx += 1
        return r

    def close(self) -> None:
        self._results = []


class DistinctOp(Operator):
    def __init__(self, child: Operator) -> None:
        self.child = child
        self._seen: set[tuple[tuple[int, Any], ...]] = set()

    def output_columns(self) -> list[tuple[str | None, str]]:
        return self.child.output_columns()

    def open(self) -> None:
        self._seen = set()
        self.child.open()

    def next(self) -> Row | None:
        while True:
            r = self.child.next()
            if r is None:
                return None
            k = sql_row_key(r.values)
            if k not in self._seen:
                self._seen.add(k)
                return r

    def close(self) -> None:
        self._seen = set()
        self.child.close()


class LimitOp(Operator):
    def __init__(self, child: Operator, limit: int | None, offset: int) -> None:
        self.child = child
        self.limit = limit
        self.offset = max(0, offset)
        self._skipped = 0
        self._emitted = 0

    def output_columns(self) -> list[tuple[str | None, str]]:
        return self.child.output_columns()

    def open(self) -> None:
        self._skipped = 0
        self._emitted = 0
        self.child.open()

    def next(self) -> Row | None:
        if self.limit is not None and self.limit == 0:
            return None
        while self._skipped < self.offset:
            if self.child.next() is None:
                return None
            self._skipped += 1
        if self.limit is not None and self.limit >= 0 and self._emitted >= self.limit:
            return None
        r = self.child.next()
        if r is not None:
            self._emitted += 1
        return r

    def close(self) -> None:
        self.child.close()


class MaterializedOp(Operator):
    def __init__(self, cols: list[tuple[str | None, str]], rows: list[Row]) -> None:
        self._cols = cols
        self._rows = rows
        self._idx = 0

    def output_columns(self) -> list[tuple[str | None, str]]:
        return self._cols

    def open(self) -> None:
        self._idx = 0

    def next(self) -> Row | None:
        if self._idx >= len(self._rows):
            return None
        r = self._rows[self._idx]
        self._idx += 1
        return r

    def close(self) -> None:
        pass


# ---------------------------------------------------------------------------
# AST analysis helpers (do NOT descend into nested subqueries)
# ---------------------------------------------------------------------------


def _iter_direct_children(expr: Expr):
    if isinstance(expr, UnaryOp):
        yield expr.operand
    elif isinstance(expr, BinaryOp):
        yield expr.left
        yield expr.right
    elif isinstance(expr, IsNull):
        yield expr.expr
    elif isinstance(expr, IsOp):
        yield expr.left
        yield expr.right
    elif isinstance(expr, Between):
        yield expr.expr
        yield expr.low
        yield expr.high
    elif isinstance(expr, Like):
        yield expr.expr
        yield expr.pattern
        if expr.escape is not None:
            yield expr.escape
    elif isinstance(expr, InList):
        yield expr.expr
        yield from expr.values
    elif isinstance(expr, InSubquery):
        yield expr.expr
    elif isinstance(expr, CaseExpr):
        if expr.operand is not None:
            yield expr.operand
        for w, t in expr.whens:
            yield w
            yield t
        if expr.else_expr is not None:
            yield expr.else_expr
    elif isinstance(expr, CastExpr):
        yield expr.expr
    elif isinstance(expr, FuncCall):
        yield from expr.args
    elif isinstance(expr, WindowExpr):
        yield from expr.args
        yield from expr.partition_by
        for ob in expr.order_by:
            yield ob.expr


def _contains_agg(expr: Expr) -> bool:
    if isinstance(expr, WindowExpr):
        # Inner aggregates inside a window function still force grouping
        return any(_contains_agg(a) for a in expr.args) or any(_contains_agg(p) for p in expr.partition_by) or any(_contains_agg(o.expr) for o in expr.order_by)
    if isinstance(expr, FuncCall) and expr.name in _AGGS:
        return True
    if isinstance(expr, (Exists, SubqueryExpr)):
        return False
    return any(_contains_agg(c) for c in _iter_direct_children(expr))


def _collect_windows(expr: Expr, out: list[WindowExpr], seen: set[WindowExpr]) -> None:
    if isinstance(expr, WindowExpr):
        if expr not in seen:
            seen.add(expr)
            out.append(expr)
        return
    if isinstance(expr, (Exists, SubqueryExpr)):
        return
    for c in _iter_direct_children(expr):
        _collect_windows(c, out, seen)


def _references_cte(query: QueryExpr, target_lower: str) -> bool:
    if isinstance(query, SelectStmt):
        return _source_references_cte(query.from_source, target_lower)
    if isinstance(query, SetOpStmt):
        return _references_cte(query.left, target_lower) or _references_cte(query.right, target_lower)
    if isinstance(query, WithStmt):
        if any(c.name.lower() == target_lower for c in query.ctes):
            return False
        return any(_references_cte(c.query, target_lower) for c in query.ctes) or _references_cte(query.body, target_lower)
    return False


def _source_references_cte(src: TableSource | None, target_lower: str) -> bool:
    if src is None:
        return False
    if isinstance(src, TableRef):
        return src.name.lower() == target_lower
    if isinstance(src, SubqueryRef):
        return _references_cte(src.query, target_lower)
    if isinstance(src, JoinRef):
        return _source_references_cte(src.left, target_lower) or _source_references_cte(src.right, target_lower)
    return False


def _expr_display_name(expr: Expr, idx: int) -> str:
    if isinstance(expr, ColumnRef):
        return expr.name
    if isinstance(expr, FuncCall):
        if expr.is_star:
            return f"{expr.name}(*)"
        return f"{expr.name}(...)"
    if isinstance(expr, WindowExpr):
        return f"{expr.func_name}()"
    return f"col{idx}"


# ---------------------------------------------------------------------------
# Query Executor
# ---------------------------------------------------------------------------


class QueryExecutor:
    def __init__(self, tables: dict[str, TableData]) -> None:
        self.tables = tables

    def execute_query(
        self,
        query: QueryExpr,
        ctes: dict[str, TableData] | None = None,
        outer_scopes: tuple[ScopeCtx, ...] = (),
    ) -> tuple[list[str], list[tuple[Any, ...]]]:
        cte_env = dict(ctes) if ctes else {}
        if isinstance(query, WithStmt):
            for cte in query.ctes:
                name_l = cte.name.lower()
                if query.recursive and isinstance(cte.query, SetOpStmt) and cte.query.op in ("UNION", "UNION ALL") and _references_cte(cte.query.right, name_l):
                    cte_env[name_l] = self._eval_recursive_cte(cte.name, cte.columns, cte.query, cte_env, outer_scopes)
                elif query.recursive and _references_cte(cte.query, name_l):
                    raise SQLError(f"Recursive CTE {cte.name} must use anchor UNION [ALL] recursive_term")
                else:
                    cols, rows = self.execute_query(cte.query, cte_env, outer_scopes)
                    if cte.columns is not None:
                        if len(cte.columns) != len(cols):
                            raise SQLError(f"CTE {cte.name} column count mismatch: expected {len(cte.columns)}, got {len(cols)}")
                        cols = list(cte.columns)
                    cte_env[name_l] = (cte.name, tuple(cols), rows)
            return self.execute_query(query.body, cte_env, outer_scopes)
        if isinstance(query, SetOpStmt):
            return self._eval_set_op(query, cte_env, outer_scopes)
        if isinstance(query, SelectStmt):
            return self._eval_select(query, cte_env, outer_scopes)
        raise SQLError(f"Unsupported query node: {query}")

    def _eval_recursive_cte(
        self,
        name: str,
        explicit_cols: tuple[str, ...] | None,
        query: SetOpStmt,
        cte_env: dict[str, TableData],
        outer_scopes: tuple[ScopeCtx, ...],
    ) -> TableData:
        name_l = name.lower()
        is_union_all = query.op == "UNION ALL"
        anchor_cols, anchor_rows = self.execute_query(query.left, cte_env, outer_scopes)
        if explicit_cols is not None:
            if len(explicit_cols) != len(anchor_cols):
                raise SQLError(f"Recursive CTE {name} column count mismatch")
            cols = tuple(explicit_cols)
        else:
            cols = tuple(anchor_cols)

        seen: set[tuple[tuple[int, Any], ...]] = set()
        all_rows: list[tuple[Any, ...]] = []
        working: list[tuple[Any, ...]] = []
        if is_union_all:
            all_rows.extend(anchor_rows)
            working.extend(anchor_rows)
        else:
            for r in anchor_rows:
                k = sql_row_key(r)
                if k not in seen:
                    seen.add(k)
                    all_rows.append(r)
                    working.append(r)

        steps = 0
        while working:
            steps += 1
            if steps > _MAX_RECURSION_STEPS:
                raise SQLError(f"Recursive CTE {name!r} exceeded maximum iteration limit ({_MAX_RECURSION_STEPS})")
            step_env = dict(cte_env)
            step_env[name_l] = (name, cols, working)
            rec_cols, rec_rows = self.execute_query(query.right, step_env, outer_scopes)
            if len(rec_cols) != len(cols):
                raise SQLError(f"Recursive CTE {name} branch column count mismatch")
            if is_union_all:
                all_rows.extend(rec_rows)
                working = rec_rows
            else:
                next_working: list[tuple[Any, ...]] = []
                for r in rec_rows:
                    k = sql_row_key(r)
                    if k not in seen:
                        seen.add(k)
                        all_rows.append(r)
                        next_working.append(r)
                working = next_working

        return (name, cols, all_rows)

    def _eval_set_op(
        self,
        stmt: SetOpStmt,
        cte_env: dict[str, TableData],
        outer_scopes: tuple[ScopeCtx, ...],
    ) -> tuple[list[str], list[tuple[Any, ...]]]:
        l_cols, l_rows = self.execute_query(stmt.left, cte_env, outer_scopes)
        r_cols, r_rows = self.execute_query(stmt.right, cte_env, outer_scopes)
        if len(l_cols) != len(r_cols):
            raise SQLError(f"{stmt.op} operand column counts differ ({len(l_cols)} vs {len(r_cols)})")
        if stmt.op == "UNION ALL":
            rows = l_rows + r_rows
        elif stmt.op == "UNION":
            seen: set[tuple[tuple[int, Any], ...]] = set()
            rows = []
            for r in l_rows + r_rows:
                k = sql_row_key(r)
                if k not in seen:
                    seen.add(k)
                    rows.append(r)
        elif stmt.op == "INTERSECT":
            r_keys = {sql_row_key(r) for r in r_rows}
            seen = set()
            rows = []
            for r in l_rows:
                k = sql_row_key(r)
                if k in r_keys and k not in seen:
                    seen.add(k)
                    rows.append(r)
        elif stmt.op == "EXCEPT":
            r_keys = {sql_row_key(r) for r in r_rows}
            seen = set()
            rows = []
            for r in l_rows:
                k = sql_row_key(r)
                if k not in r_keys and k not in seen:
                    seen.add(k)
                    rows.append(r)
        else:
            raise SQLError(f"Unsupported set operation: {stmt.op}")

        if stmt.order_by:
            col_lower = [c.lower() for c in l_cols]
            for item in reversed(stmt.order_by):
                nf = (not item.desc) if item.nulls_first is None else item.nulls_first
                if isinstance(item.expr, Literal) and isinstance(item.expr.value, int) and not isinstance(item.expr.value, bool):
                    idx = item.expr.value - 1
                    if idx < 0 or idx >= len(l_cols):
                        raise SQLError(f"ORDER BY ordinal {item.expr.value} out of range")
                    rows.sort(key=lambda r, i=idx, d=item.desc, n=nf: _OrderVal(r[i], d, n))
                elif isinstance(item.expr, ColumnRef) and item.expr.table is None and item.expr.name.lower() in col_lower:
                    idx = col_lower.index(item.expr.name.lower())
                    rows.sort(key=lambda r, i=idx, d=item.desc, n=nf: _OrderVal(r[i], d, n))
                else:
                    temp_cols = [(None, c) for c in l_cols]
                    rows.sort(
                        key=lambda r, e=item.expr, d=item.desc, n=nf: _OrderVal(
                            self.eval_expr(e, (ScopeCtx(Row(temp_cols, r)),) + outer_scopes, cte_env),
                            d,
                            n,
                        )
                    )
        rows = self._apply_limit_offset(rows, stmt.limit, stmt.offset, cte_env, outer_scopes)
        return l_cols, rows

    def _build_from(
        self,
        src: TableSource | None,
        cte_env: dict[str, TableData],
        outer_scopes: tuple[ScopeCtx, ...],
    ) -> Operator:
        if src is None:
            return EmptyRowOp()
        if isinstance(src, TableRef):
            key = src.name.lower()
            if key in cte_env:
                _, cols, rows = cte_env[key]
            elif key in self.tables:
                _, cols, rows = self.tables[key]
            else:
                raise SQLError(f"Unknown table: {src.name}")
            return TableScanOp(src.alias or src.name, cols, rows)
        if isinstance(src, SubqueryRef):
            cols, rows = self.execute_query(src.query, cte_env, outer_scopes)
            return TableScanOp(src.alias, tuple(cols), rows)
        if isinstance(src, JoinRef):
            left = self._build_from(src.left, cte_env, outer_scopes)
            right = self._build_from(src.right, cte_env, outer_scopes)
            return JoinOp(left, right, src.join_type, src.on, _BoundExecutor(self, cte_env), outer_scopes)
        raise SQLError(f"Unsupported FROM source: {src}")

    def _eval_select(
        self,
        stmt: SelectStmt,
        cte_env: dict[str, TableData],
        outer_scopes: tuple[ScopeCtx, ...],
    ) -> tuple[list[str], list[tuple[Any, ...]]]:
        bound = _BoundExecutor(self, cte_env)
        op = self._build_from(stmt.from_source, cte_env, outer_scopes)
        from_cols = op.output_columns()
        if stmt.where is not None:
            op = FilterOp(op, stmt.where, bound, outer_scopes)
        rows = op.iter_rows()

        # Expand star items in SELECT list
        expanded_items: list[tuple[Expr, str | None]] = []
        alias_map: dict[str, Expr] = {}
        for it in stmt.items:
            if isinstance(it, StarItem):
                matched = False
                for ct, cn in from_cols:
                    if it.table is None or (ct is not None and ct.lower() == it.table.lower()):
                        expanded_items.append((ColumnRef(ct, cn), cn))
                        matched = True
                if not matched and it.table is not None:
                    raise SQLError(f"Unknown table alias in star selection: {it.table}")
            else:
                expanded_items.append((it.expr, it.alias))
                if it.alias is not None:
                    alias_map[it.alias.lower()] = it.expr

        out_cols = [
            alias if alias is not None else _expr_display_name(expr, idx)
            for idx, (expr, alias) in enumerate(expanded_items)
        ]

        # Determine if grouping/aggregation is active
        has_agg = (
            bool(stmt.group_by)
            or (stmt.having is not None and _contains_agg(stmt.having))
            or any(_contains_agg(expr) for expr, _ in expanded_items)
        )

        # Build list of (representative_row, group_rows_or_None)
        entries: list[tuple[Row, list[Row] | None]]
        if has_agg:
            if stmt.group_by:
                groups: dict[tuple[tuple[int, Any], ...], list[Row]] = {}
                for r in rows:
                    gvals = []
                    for gexpr in stmt.group_by:
                        ge = gexpr
                        if isinstance(ge, Literal) and isinstance(ge.value, int) and not isinstance(ge.value, bool):
                            ord_idx = ge.value - 1
                            if ord_idx < 0 or ord_idx >= len(expanded_items):
                                raise SQLError(f"GROUP BY ordinal {ge.value} out of range")
                            ge = expanded_items[ord_idx][0]
                        elif isinstance(ge, ColumnRef) and ge.table is None:
                            found, _ = r.resolve_opt(None, ge.name)
                            if not found and ge.name.lower() in alias_map:
                                ge = alias_map[ge.name.lower()]
                        gvals.append(self.eval_expr(ge, (ScopeCtx(r),) + outer_scopes, cte_env))
                    gk = sql_row_key(gvals)
                    groups.setdefault(gk, []).append(r)
                entries = [(grows[0], grows) for grows in groups.values()]
            else:
                empty_rep = Row(from_cols, (None,) * len(from_cols))
                rep = rows[0] if rows else empty_rep
                entries = [(rep, rows)]

            if stmt.having is not None:
                filtered_entries: list[tuple[Row, list[Row] | None]] = []
                for rep, grows in entries:
                    ctx = (ScopeCtx(rep, group_rows=grows, aliases=alias_map),) + outer_scopes
                    if sql_to_bool(self.eval_expr(stmt.having, ctx, cte_env)) is True:
                        filtered_entries.append((rep, grows))
                entries = filtered_entries
        else:
            entries = [(r, None) for r in rows]

        # Collect window expressions in SELECT and ORDER BY
        win_exprs: list[WindowExpr] = []
        win_seen: set[WindowExpr] = set()
        for expr, _ in expanded_items:
            _collect_windows(expr, win_exprs, win_seen)
        for ob in stmt.order_by:
            _collect_windows(ob.expr, win_exprs, win_seen)

        # Evaluate windows across all surviving entries
        win_caches: list[dict[WindowExpr, Any]] = [{} for _ in entries]
        for wexpr in win_exprs:
            vals = self._eval_window(wexpr, entries, cte_env, outer_scopes)
            for idx, val in enumerate(vals):
                win_caches[idx][wexpr] = val

        # Project SELECT items
        projected: list[tuple[Any, ...]] = []
        for idx, (rep, grows) in enumerate(entries):
            ctx = (ScopeCtx(rep, group_rows=grows, window_cache=win_caches[idx]),) + outer_scopes
            tup = tuple(_norm_val(self.eval_expr(expr, ctx, cte_env)) for expr, _ in expanded_items)
            projected.append(tup)

        # Apply DISTINCT vs ORDER BY:
        # When DISTINCT is set, deduplicate projected rows before sorting
        # (matching SQL: ORDER BY on a DISTINCT query sorts the distinct result).
        if stmt.distinct:
            seen_rows: set[tuple[tuple[int, Any], ...]] = set()
            dedup_indices: list[int] = []
            for idx, tup in enumerate(projected):
                k = sql_row_key(tup)
                if k not in seen_rows:
                    seen_rows.add(k)
                    dedup_indices.append(idx)
            if stmt.order_by:
                col_lower = [c.lower() for c in out_cols]
                for item in reversed(stmt.order_by):
                    nf = (not item.desc) if item.nulls_first is None else item.nulls_first
                    if isinstance(item.expr, Literal) and isinstance(item.expr.value, int) and not isinstance(item.expr.value, bool):
                        cidx = item.expr.value - 1
                        if cidx < 0 or cidx >= len(out_cols):
                            raise SQLError(f"ORDER BY ordinal {item.expr.value} out of range")
                        dedup_indices.sort(key=lambda i, ci=cidx, d=item.desc, n=nf: _OrderVal(projected[i][ci], d, n))
                    elif isinstance(item.expr, ColumnRef) and item.expr.table is None and item.expr.name.lower() in col_lower:
                        cidx = col_lower.index(item.expr.name.lower())
                        dedup_indices.sort(key=lambda i, ci=cidx, d=item.desc, n=nf: _OrderVal(projected[i][ci], d, n))
                    else:
                        dedup_indices.sort(
                            key=lambda i, e=item.expr, d=item.desc, n=nf: _OrderVal(
                                self.eval_expr(
                                    e,
                                    (ScopeCtx(entries[i][0], group_rows=entries[i][1], window_cache=win_caches[i]),) + outer_scopes,
                                    cte_env,
                                ),
                                d,
                                n,
                            )
                        )
            out_rows = [projected[i] for i in dedup_indices]
        else:
            order_indices = list(range(len(projected)))
            if stmt.order_by:
                col_lower = [c.lower() for c in out_cols]
                for item in reversed(stmt.order_by):
                    nf = (not item.desc) if item.nulls_first is None else item.nulls_first
                    if isinstance(item.expr, Literal) and isinstance(item.expr.value, int) and not isinstance(item.expr.value, bool):
                        cidx = item.expr.value - 1
                        if cidx < 0 or cidx >= len(out_cols):
                            raise SQLError(f"ORDER BY ordinal {item.expr.value} out of range")
                        order_indices.sort(key=lambda i, ci=cidx, d=item.desc, n=nf: _OrderVal(projected[i][ci], d, n))
                    elif isinstance(item.expr, ColumnRef) and item.expr.table is None and item.expr.name.lower() in alias_map:
                        cidx = col_lower.index(item.expr.name.lower())
                        order_indices.sort(key=lambda i, ci=cidx, d=item.desc, n=nf: _OrderVal(projected[i][ci], d, n))
                    else:
                        def _ob_key(i: int, e: Expr = item.expr, d: bool = item.desc, n: bool = nf) -> _OrderVal:
                            ctx = (ScopeCtx(entries[i][0], group_rows=entries[i][1], window_cache=win_caches[i]),) + outer_scopes
                            return _OrderVal(self.eval_expr(e, ctx, cte_env), d, n)
                        order_indices.sort(key=_ob_key)
            out_rows = [projected[i] for i in order_indices]

        out_rows = self._apply_limit_offset(out_rows, stmt.limit, stmt.offset, cte_env, outer_scopes)
        return out_cols, out_rows

    def _apply_limit_offset(
        self,
        rows: list[tuple[Any, ...]],
        limit_expr: Expr | None,
        offset_expr: Expr | None,
        cte_env: dict[str, TableData],
        outer_scopes: tuple[ScopeCtx, ...],
    ) -> list[tuple[Any, ...]]:
        empty_ctx = (ScopeCtx(Row([], ())),) + outer_scopes
        off = 0
        if offset_expr is not None:
            ov = self.eval_expr(offset_expr, empty_ctx, cte_env)
            off = 0 if ov is None else max(0, int(_to_number(ov)))
        if off:
            rows = rows[off:]
        if limit_expr is not None:
            lv = self.eval_expr(limit_expr, empty_ctx, cte_env)
            if lv is not None:
                lim = int(_to_number(lv))
                if lim >= 0:
                    rows = rows[:lim]
        return rows

    def _eval_window(
        self,
        wexpr: WindowExpr,
        entries: list[tuple[Row, list[Row] | None]],
        cte_env: dict[str, TableData],
        outer_scopes: tuple[ScopeCtx, ...],
    ) -> list[Any]:
        n_total = len(entries)
        results: list[Any] = [None] * n_total
        if n_total == 0:
            return results

        # Partition entry indices
        partitions: dict[tuple[tuple[int, Any], ...], list[int]] = {}
        for idx, (rep, grows) in enumerate(entries):
            ctx = (ScopeCtx(rep, group_rows=grows),) + outer_scopes
            pkey = sql_row_key([self.eval_expr(pe, ctx, cte_env) for pe in wexpr.partition_by])
            partitions.setdefault(pkey, []).append(idx)

        fname = wexpr.func_name
        frame = wexpr.frame
        if frame is None:
            if wexpr.order_by:
                frame = WindowFrame("RANGE", FrameBound("UNBOUNDED_PRECEDING"), FrameBound("CURRENT_ROW"))
            else:
                frame = WindowFrame("RANGE", FrameBound("UNBOUNDED_PRECEDING"), FrameBound("UNBOUNDED_FOLLOWING"))

        for pidxs in partitions.values():
            # Sort within partition by ORDER BY
            order_keys: dict[int, tuple[tuple[int, Any], ...]] = {}
            for idx in pidxs:
                rep, grows = entries[idx]
                ctx = (ScopeCtx(rep, group_rows=grows),) + outer_scopes
                order_keys[idx] = sql_row_key([self.eval_expr(ob.expr, ctx, cte_env) for ob in wexpr.order_by])

            if wexpr.order_by:
                for ob in reversed(wexpr.order_by):
                    nf = (not ob.desc) if ob.nulls_first is None else ob.nulls_first
                    pidxs.sort(
                        key=lambda i, e=ob.expr, d=ob.desc, n=nf: _OrderVal(
                            self.eval_expr(e, (ScopeCtx(entries[i][0], group_rows=entries[i][1]),) + outer_scopes, cte_env),
                            d,
                            n,
                        )
                    )

            plen = len(pidxs)

            # Peer group boundaries (start and end inclusive index in pidxs)
            peer_start = [0] * plen
            peer_end = [plen - 1] * plen
            if wexpr.order_by:
                s = 0
                while s < plen:
                    e = s
                    k = order_keys[pidxs[s]]
                    while e + 1 < plen and order_keys[pidxs[e + 1]] == k:
                        e += 1
                    for j in range(s, e + 1):
                        peer_start[j] = s
                        peer_end[j] = e
                    s = e + 1

            if fname == "ROW_NUMBER":
                for pos, idx in enumerate(pidxs):
                    results[idx] = pos + 1
                continue

            if fname == "RANK":
                for pos, idx in enumerate(pidxs):
                    results[idx] = peer_start[pos] + 1
                continue

            if fname == "DENSE_RANK":
                dr = 0
                prev_k = None
                for pos, idx in enumerate(pidxs):
                    cur_k = order_keys[idx]
                    if pos == 0 or cur_k != prev_k:
                        dr += 1
                        prev_k = cur_k
                    results[idx] = dr
                continue

            # Pre-evaluate argument expressions for each position
            arg_vals: list[list[Any]] = []
            for idx in pidxs:
                rep, grows = entries[idx]
                ctx = (ScopeCtx(rep, group_rows=grows),) + outer_scopes
                arg_vals.append([self.eval_expr(a, ctx, cte_env) for a in wexpr.args])

            if fname in ("LAG", "LEAD"):
                if not wexpr.args:
                    raise SQLError(f"{fname} requires at least 1 argument")
                for pos, idx in enumerate(pidxs):
                    av = arg_vals[pos]
                    off = 1 if len(av) < 2 else int(_to_number(av[1])) if av[1] is not None else 1
                    if off < 0:
                        raise SQLError(f"{fname} offset must be non-negative")
                    default = None if len(av) < 3 else av[2]
                    target = pos - off if fname == "LAG" else pos + off
                    if 0 <= target < plen:
                        results[idx] = arg_vals[target][0]
                    else:
                        results[idx] = default
                continue

            # Frame-based functions
            empty_ctx = (ScopeCtx(Row([], ())),) + outer_scopes
            for pos, idx in enumerate(pidxs):
                lo, hi = self._resolve_frame(frame, pos, plen, peer_start[pos], peer_end[pos], pidxs, wexpr, entries, empty_ctx, cte_env, outer_scopes)
                if lo > hi or lo >= plen or hi < 0:
                    slice_vals: list[list[Any]] = []
                else:
                    slice_vals = arg_vals[max(0, lo) : min(plen - 1, hi) + 1]

                if fname == "COUNT":
                    if wexpr.is_star:
                        results[idx] = len(slice_vals)
                    else:
                        col = [av[0] for av in slice_vals if av[0] is not None]
                        if wexpr.distinct:
                            results[idx] = len({sql_key(v) for v in col})
                        else:
                            results[idx] = len(col)
                elif fname == "SUM":
                    col = [av[0] for av in slice_vals if av[0] is not None]
                    if wexpr.distinct:
                        col = _dedup_vals(col)
                    results[idx] = _sql_sum(col)
                elif fname == "TOTAL":
                    col = [av[0] for av in slice_vals if av[0] is not None]
                    results[idx] = float(sum(_to_number(v) for v in col)) if col else 0.0
                elif fname == "AVG":
                    col = [av[0] for av in slice_vals if av[0] is not None]
                    if wexpr.distinct:
                        col = _dedup_vals(col)
                    results[idx] = (sum(_to_number(v) for v in col) / len(col)) if col else None
                elif fname == "MIN":
                    col = [av[0] for av in slice_vals if av[0] is not None]
                    results[idx] = _sql_min(col)
                elif fname == "MAX":
                    col = [av[0] for av in slice_vals if av[0] is not None]
                    results[idx] = _sql_max(col)
                elif fname == "FIRST_VALUE":
                    results[idx] = slice_vals[0][0] if slice_vals else None
                elif fname == "LAST_VALUE":
                    results[idx] = slice_vals[-1][0] if slice_vals else None
                else:
                    raise SQLError(f"Unsupported window function: {fname}")

        return results

    def _resolve_frame(
        self,
        frame: WindowFrame,
        pos: int,
        plen: int,
        p_start: int,
        p_end: int,
        pidxs: list[int],
        wexpr: WindowExpr,
        entries: list[tuple[Row, list[Row] | None]],
        empty_ctx: tuple[ScopeCtx, ...],
        cte_env: dict[str, TableData],
        outer_scopes: tuple[ScopeCtx, ...],
    ) -> tuple[int, int]:
        def bound_idx(b: FrameBound, is_start: bool) -> int:
            if b.kind == "UNBOUNDED_PRECEDING":
                return 0
            if b.kind == "UNBOUNDED_FOLLOWING":
                return plen - 1
            if b.kind == "CURRENT_ROW":
                if frame.mode == "RANGE":
                    return p_start if is_start else p_end
                return pos
            assert b.offset is not None
            raw = self.eval_expr(b.offset, empty_ctx, cte_env)
            if raw is None:
                raise SQLError("Window frame offset must not be NULL")
            off = _to_number(raw)
            if off < 0:
                raise SQLError("Window frame offset must be non-negative")
            if frame.mode == "ROWS":
                ioff = int(off)
                return (pos - ioff) if b.kind == "PRECEDING" else (pos + ioff)
            # RANGE numeric offset
            if len(wexpr.order_by) != 1:
                raise SQLError("RANGE offset requires exactly one ORDER BY expression")
            ob_expr = wexpr.order_by[0].expr
            desc = wexpr.order_by[0].desc
            cur_val = self.eval_expr(ob_expr, (ScopeCtx(entries[pidxs[pos]][0], group_rows=entries[pidxs[pos]][1]),) + outer_scopes, cte_env)
            if cur_val is None:
                return p_start if is_start else p_end
            cur_num = _to_number(cur_val)
            if b.kind == "PRECEDING":
                lo_num, hi_num = (cur_num, cur_num + off) if desc else (cur_num - off, cur_num)
            else:
                lo_num, hi_num = (cur_num - off, cur_num) if desc else (cur_num, cur_num + off)
            matched: list[int] = []
            for j, idx in enumerate(pidxs):
                v = self.eval_expr(ob_expr, (ScopeCtx(entries[idx][0], group_rows=entries[idx][1]),) + outer_scopes, cte_env)
                if v is not None and isinstance(v, (int, float)) and lo_num <= v <= hi_num:
                    matched.append(j)
            if not matched:
                return plen if is_start else -1
            return matched[0] if is_start else matched[-1]

        lo = bound_idx(frame.start, True)
        hi = bound_idx(frame.end, False)
        return lo, hi

    def eval_expr(
        self,
        expr: Expr,
        scopes: tuple[ScopeCtx, ...],
        cte_env: dict[str, TableData],
    ) -> Any:
        if isinstance(expr, Literal):
            return expr.value
        if isinstance(expr, WindowExpr):
            if scopes and scopes[0].window_cache is not None and expr in scopes[0].window_cache:
                return scopes[0].window_cache[expr]
            raise SQLError(f"Window expression {expr.func_name}() not allowed in this context")
        if isinstance(expr, ColumnRef):
            for idx_sc, sc in enumerate(scopes):
                found, val = sc.row.resolve_opt(expr.table, expr.name)
                if found:
                    return val
                if expr.table is None and sc.aliases is not None:
                    al = sc.aliases.get(expr.name.lower())
                    if al is not None:
                        return self.eval_expr(al, (ScopeCtx(sc.row, group_rows=sc.group_rows, window_cache=sc.window_cache),) + scopes[idx_sc + 1 :], cte_env)
            raise SQLError(f"Unknown column: {f'{expr.table}.{expr.name}' if expr.table else expr.name}")
        if isinstance(expr, IsNull):
            v = self.eval_expr(expr.expr, scopes, cte_env)
            res = v is None
            return int(not res if expr.negated else res)
        if isinstance(expr, IsOp):
            lv = _norm_val(self.eval_expr(expr.left, scopes, cte_env))
            rv = _norm_val(self.eval_expr(expr.right, scopes, cte_env))
            eq = sql_cmp(lv, rv) == 0
            return int(not eq if expr.negated else eq)
        if isinstance(expr, UnaryOp):
            v = self.eval_expr(expr.operand, scopes, cte_env)
            if expr.op == "NOT":
                return sql_not(v)
            if v is None:
                return None
            nv = _to_number(v)
            return -nv if expr.op == "-" else +nv
        if isinstance(expr, BinaryOp):
            op = expr.op
            if op == "AND":
                lv = self.eval_expr(expr.left, scopes, cte_env)
                if sql_to_bool(lv) is False:
                    return 0
                rv = self.eval_expr(expr.right, scopes, cte_env)
                return sql_and(lv, rv)
            if op == "OR":
                lv = self.eval_expr(expr.left, scopes, cte_env)
                if sql_to_bool(lv) is True:
                    return 1
                rv = self.eval_expr(expr.right, scopes, cte_env)
                return sql_or(lv, rv)
            lv = _norm_val(self.eval_expr(expr.left, scopes, cte_env))
            rv = _norm_val(self.eval_expr(expr.right, scopes, cte_env))
            if lv is None or rv is None:
                return None
            if op == "=":
                return 1 if sql_cmp(lv, rv) == 0 else 0
            if op in ("!=", "<>"):
                return 1 if sql_cmp(lv, rv) != 0 else 0
            if op == "<":
                return 1 if sql_cmp(lv, rv) < 0 else 0
            if op == "<=":
                return 1 if sql_cmp(lv, rv) <= 0 else 0
            if op == ">":
                return 1 if sql_cmp(lv, rv) > 0 else 0
            if op == ">=":
                return 1 if sql_cmp(lv, rv) >= 0 else 0
            if op == "+":
                return _to_number(lv) + _to_number(rv)
            if op == "-":
                return _to_number(lv) - _to_number(rv)
            if op == "*":
                return _to_number(lv) * _to_number(rv)
            if op == "/":
                return _sql_div(lv, rv)
            if op == "%":
                return _sql_mod(lv, rv)
            if op == "||":
                return str(lv) + str(rv)
            raise SQLError(f"Unsupported binary operator: {op}")
        if isinstance(expr, Between):
            x = self.eval_expr(expr.expr, scopes, cte_env)
            lo = self.eval_expr(expr.low, scopes, cte_env)
            hi = self.eval_expr(expr.high, scopes, cte_env)
            ge = None if (x is None or lo is None) else (1 if sql_cmp(x, lo) >= 0 else 0)
            le = None if (x is None or hi is None) else (1 if sql_cmp(x, hi) <= 0 else 0)
            res = sql_and(ge, le)
            return sql_not(res) if expr.negated else res
        if isinstance(expr, Like):
            lv = self.eval_expr(expr.expr, scopes, cte_env)
            pv = self.eval_expr(expr.pattern, scopes, cte_env)
            ev = self.eval_expr(expr.escape, scopes, cte_env) if expr.escape is not None else None
            if lv is None or pv is None or (expr.escape is not None and ev is None):
                return None
            matched = _sql_like(str(lv), str(pv), None if ev is None else str(ev))
            return int(not matched if expr.negated else matched)
        if isinstance(expr, InList):
            lv = _norm_val(self.eval_expr(expr.expr, scopes, cte_env))
            if not expr.values:
                return 1 if expr.negated else 0
            saw_null = False
            matched = False
            for ve in expr.values:
                v = _norm_val(self.eval_expr(ve, scopes, cte_env))
                if lv is None or v is None:
                    saw_null = True
                elif sql_cmp(lv, v) == 0:
                    matched = True
                    break
            if matched:
                res: int | None = 1
            elif saw_null:
                res = None
            else:
                res = 0
            return sql_not(res) if expr.negated else res
        if isinstance(expr, InSubquery):
            lv = _norm_val(self.eval_expr(expr.expr, scopes, cte_env))
            cols, sub_rows = self.execute_query(expr.query, cte_env, scopes)
            if len(cols) != 1:
                raise SQLError(f"IN subquery must return 1 column, got {len(cols)}")
            if not sub_rows:
                return 1 if expr.negated else 0
            saw_null = False
            matched = False
            for sr in sub_rows:
                v = _norm_val(sr[0])
                if lv is None or v is None:
                    saw_null = True
                elif sql_cmp(lv, v) == 0:
                    matched = True
                    break
            if matched:
                res = 1
            elif saw_null:
                res = None
            else:
                res = 0
            return sql_not(res) if expr.negated else res
        if isinstance(expr, Exists):
            _, sub_rows = self.execute_query(expr.query, cte_env, scopes)
            has = len(sub_rows) > 0
            return int(not has if expr.negated else has)
        if isinstance(expr, SubqueryExpr):
            cols, sub_rows = self.execute_query(expr.query, cte_env, scopes)
            if len(cols) != 1:
                raise SQLError(f"Scalar subquery must return 1 column, got {len(cols)}")
            if len(sub_rows) == 0:
                return None
            if len(sub_rows) > 1:
                raise SQLError("Scalar subquery returned more than one row")
            return _norm_val(sub_rows[0][0])
        if isinstance(expr, CaseExpr):
            if expr.operand is not None:
                ov = _norm_val(self.eval_expr(expr.operand, scopes, cte_env))
                for w, t in expr.whens:
                    wv = _norm_val(self.eval_expr(w, scopes, cte_env))
                    if ov is not None and wv is not None and sql_cmp(ov, wv) == 0:
                        return self.eval_expr(t, scopes, cte_env)
            else:
                for w, t in expr.whens:
                    if sql_to_bool(self.eval_expr(w, scopes, cte_env)) is True:
                        return self.eval_expr(t, scopes, cte_env)
            if expr.else_expr is not None:
                return self.eval_expr(expr.else_expr, scopes, cte_env)
            return None
        if isinstance(expr, CastExpr):
            v = self.eval_expr(expr.expr, scopes, cte_env)
            if v is None:
                return None
            t = expr.target_type.upper()
            if t in ("INT", "INTEGER", "BIGINT", "SMALLINT"):
                if isinstance(v, float):
                    return int(v)
                return int(_to_number(v))
            if t in ("REAL", "FLOAT", "DOUBLE", "NUMERIC"):
                return float(_to_number(v))
            if t in ("TEXT", "VARCHAR", "CHAR", "STRING"):
                return str(v)
            raise SQLError(f"Unsupported CAST type: {expr.target_type}")
        if isinstance(expr, FuncCall):
            if expr.name in _AGGS:
                return self._eval_agg(expr, scopes, cte_env)
            return self._eval_scalar_func(expr, scopes, cte_env)
        raise SQLError(f"Unsupported expression: {expr}")

    def _eval_agg(
        self,
        expr: FuncCall,
        scopes: tuple[ScopeCtx, ...],
        cte_env: dict[str, TableData],
    ) -> Any:
        if not scopes or scopes[0].group_rows is None:
            raise SQLError(f"Aggregate function {expr.name} used outside aggregate context")
        grows = scopes[0].group_rows
        outer = scopes[1:]
        name = expr.name
        if name == "COUNT":
            if expr.is_star:
                return len(grows)
            if len(expr.args) != 1:
                raise SQLError("COUNT expects 1 argument")
            vals = [self.eval_expr(expr.args[0], (ScopeCtx(r),) + outer, cte_env) for r in grows]
            non_null = [v for v in vals if v is not None]
            if expr.distinct:
                return len({sql_key(v) for v in non_null})
            return len(non_null)
        if len(expr.args) != 1:
            raise SQLError(f"{name} expects 1 argument")
        vals = [self.eval_expr(expr.args[0], (ScopeCtx(r),) + outer, cte_env) for r in grows]
        non_null = [_norm_val(v) for v in vals if v is not None]
        if expr.distinct:
            non_null = _dedup_vals(non_null)
        if name == "SUM":
            return _sql_sum(non_null)
        if name == "TOTAL":
            return float(sum(_to_number(v) for v in non_null)) if non_null else 0.0
        if name == "AVG":
            return (sum(_to_number(v) for v in non_null) / len(non_null)) if non_null else None
        if name == "MIN":
            return _sql_min(non_null)
        if name == "MAX":
            return _sql_max(non_null)
        raise SQLError(f"Unsupported aggregate: {name}")

    def _eval_scalar_func(
        self,
        expr: FuncCall,
        scopes: tuple[ScopeCtx, ...],
        cte_env: dict[str, TableData],
    ) -> Any:
        args = [self.eval_expr(a, scopes, cte_env) for a in expr.args]
        name = expr.name
        if name == "COALESCE":
            for a in args:
                if a is not None:
                    return a
            return None
        if name == "IFNULL":
            if len(args) != 2:
                raise SQLError("IFNULL expects 2 arguments")
            return args[0] if args[0] is not None else args[1]
        if name == "NULLIF":
            if len(args) != 2:
                raise SQLError("NULLIF expects 2 arguments")
            if args[0] is None or args[1] is None:
                return args[0]
            return None if sql_cmp(args[0], args[1]) == 0 else args[0]
        if name == "ABS":
            return None if args[0] is None else abs(_to_number(args[0]))
        if name == "LOWER":
            return None if args[0] is None else str(args[0]).lower()
        if name == "UPPER":
            return None if args[0] is None else str(args[0]).upper()
        if name == "LENGTH":
            return None if args[0] is None else len(str(args[0]))
        if name == "TRIM":
            if args[0] is None:
                return None
            chars = None if len(args) < 2 or args[1] is None else str(args[1])
            return str(args[0]).strip(chars)
        if name in ("SUBSTR", "SUBSTRING"):
            if args[0] is None or args[1] is None:
                return None
            s = str(args[0])
            start = int(_to_number(args[1]))
            idx = start - 1 if start > 0 else (len(s) + start if start < 0 else 0)
            if len(args) >= 3:
                if args[2] is None:
                    return None
                length = int(_to_number(args[2]))
                if length <= 0:
                    return ""
                if idx < 0:
                    length += idx
                    idx = 0
                if length <= 0:
                    return ""
                return s[idx : idx + length]
            if idx < 0:
                idx = 0
            return s[idx:]
        if name == "ROUND":
            if args[0] is None:
                return None
            ndigits = 0 if len(args) < 2 else (0 if args[1] is None else int(_to_number(args[1])))
            return float(round(_to_number(args[0]), ndigits))
        if name == "INSTR":
            if args[0] is None or args[1] is None:
                return None
            pos = str(args[0]).find(str(args[1]))
            return pos + 1 if pos >= 0 else 0
        if name == "REPLACE":
            if any(a is None for a in args[:3]):
                return None
            return str(args[0]).replace(str(args[1]), str(args[2]))
        raise SQLError(f"Unsupported function: {name}")


class _BoundExecutor:
    def __init__(self, executor: QueryExecutor, cte_env: dict[str, TableData]) -> None:
        self._executor = executor
        self._cte_env = cte_env

    def eval_expr(self, expr: Expr, scopes: tuple[ScopeCtx, ...]) -> Any:
        return self._executor.eval_expr(expr, scopes, self._cte_env)


def _dedup_vals(vals: list[Any]) -> list[Any]:
    seen: set[tuple[int, Any]] = set()
    out: list[Any] = []
    for v in vals:
        k = sql_key(v)
        if k not in seen:
            seen.add(k)
            out.append(v)
    return out


def _sql_sum(vals: list[Any]) -> int | float | None:
    if not vals:
        return None
    total: int | float = 0
    for v in vals:
        total += _to_number(v)
    return total


def _sql_min(vals: list[Any]) -> Any:
    if not vals:
        return None
    best = vals[0]
    for v in vals[1:]:
        if sql_cmp(v, best) < 0:
            best = v
    return best


def _sql_max(vals: list[Any]) -> Any:
    if not vals:
        return None
    best = vals[0]
    for v in vals[1:]:
        if sql_cmp(v, best) > 0:
            best = v
    return best
EOF

cat <<'EOF' > minisql/engine.py
"""Database facade for minisql."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from .ast import CreateTableStmt, InsertStmt, QueryExpr, SQLError
from .exec import QueryExecutor, Row, ScopeCtx
from .parser import parse_sql


class Database:
    """In-memory SQL database backed by the minisql Volcano engine."""

    def __init__(self) -> None:
        self._tables: dict[str, tuple[str, tuple[str, ...], list[tuple[Any, ...]]]] = {}

    def create_table(self, name: str, columns: Sequence[str]) -> None:
        key = name.lower()
        if key in self._tables:
            raise SQLError(f"Table already exists: {name}")
        if not columns:
            raise SQLError(f"Table {name} must have at least one column")
        self._tables[key] = (name, tuple(columns), [])

    def insert(self, table: str, rows: Sequence[tuple[Any, ...] | dict[str, Any]]) -> None:
        key = table.lower()
        if key not in self._tables:
            raise SQLError(f"Unknown table: {table}")
        _, cols, store = self._tables[key]
        col_lower = [c.lower() for c in cols]
        for row in rows:
            if isinstance(row, dict):
                row_l = {k.lower(): v for k, v in row.items()}
                store.append(tuple(row_l.get(c) for c in col_lower))
            else:
                if len(row) != len(cols):
                    raise SQLError(f"Expected {len(cols)} values for table {table}, got {len(row)}")
                store.append(tuple(row))

    def execute_with_columns(self, sql: str) -> tuple[list[str], list[tuple[Any, ...]]]:
        stmt = parse_sql(sql)
        if isinstance(stmt, CreateTableStmt):
            self.create_table(stmt.name, stmt.columns)
            return [], []
        if isinstance(stmt, InsertStmt):
            key = stmt.table.lower()
            if key not in self._tables:
                raise SQLError(f"Unknown table: {stmt.table}")
            executor = QueryExecutor(self._tables)
            empty_ctx = (ScopeCtx(Row([], ())),)
            rows_to_add: list[tuple[Any, ...] | dict[str, Any]] = []
            for tup in stmt.values:
                vals = tuple(executor.eval_expr(e, empty_ctx, {}) for e in tup)
                if stmt.columns is not None:
                    if len(stmt.columns) != len(vals):
                        raise SQLError("INSERT column count mismatch")
                    rows_to_add.append(dict(zip(stmt.columns, vals)))
                else:
                    rows_to_add.append(vals)
            self.insert(stmt.table, rows_to_add)
            return [], []
        if isinstance(stmt, QueryExpr):
            return QueryExecutor(self._tables).execute_query(stmt)
        raise SQLError(f"Unsupported statement: {stmt}")

    def execute(self, sql: str) -> list[tuple[Any, ...]]:
        _, rows = self.execute_with_columns(sql)
        return rows


__all__ = ["Database", "SQLError"]
EOF
