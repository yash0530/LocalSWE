"""Starter recursive-descent SQL parser for minisql."""

from __future__ import annotations

from .ast import (
    BinaryOp,
    ColumnRef,
    CreateTableStmt,
    Expr,
    FuncCall,
    InsertStmt,
    IsNull,
    JoinRef,
    Literal,
    OrderByItem,
    SelectItem,
    SelectStmt,
    SQLError,
    StarItem,
    Statement,
    TableRef,
    TableSource,
    UnaryOp,
)
from .lexer import Token, tokenize

_KEYWORDS = {
    "SELECT", "FROM", "WHERE", "JOIN", "INNER", "LEFT", "RIGHT", "FULL", "OUTER",
    "CROSS", "ON", "AS", "GROUP", "BY", "HAVING", "ORDER", "ASC", "DESC", "LIMIT",
    "OFFSET", "DISTINCT", "AND", "OR", "NOT", "IS", "NULL", "TRUE", "FALSE",
    "CREATE", "TABLE", "INSERT", "INTO", "VALUES", "UNION", "INTERSECT", "EXCEPT",
    "WITH", "RECURSIVE", "EXISTS", "IN", "BETWEEN", "CASE", "WHEN", "THEN", "ELSE",
    "END", "OVER", "PARTITION", "ROWS", "RANGE", "LIKE", "CAST", "NULLS", "FIRST",
    "LAST",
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

    def match_kw(self, kw: str) -> bool:
        tok = self.peek()
        if tok.kind == "IDENT" and tok.upper == kw:
            self.pos += 1
            return True
        return False

    def expect_kw(self, kw: str) -> Token:
        tok = self.peek()
        if tok.kind == "IDENT" and tok.upper == kw:
            self.pos += 1
            return tok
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
        tok = self.peek()
        if tok.kind == "IDENT" and tok.upper == "CREATE":
            stmt = self.parse_create_table()
        elif tok.kind == "IDENT" and tok.upper == "INSERT":
            stmt = self.parse_insert()
        elif tok.kind == "IDENT" and tok.upper == "SELECT":
            stmt = self.parse_select()
        else:
            raise SQLError(f"Unsupported statement starting with {tok.value!r}")
        while self.match_val(";"):
            pass
        if self.peek().kind != "EOF":
            raise SQLError(f"Unexpected trailing token {self.peek().value!r}")
        return stmt

    def parse_create_table(self) -> CreateTableStmt:
        self.expect_kw("CREATE")
        self.expect_kw("TABLE")
        name = self.expect_ident()
        self.expect_val("(")
        cols: list[str] = []
        while True:
            col = self.expect_ident()
            # Skip optional SQL type tokens until ',' or ')'
            while self.peek().kind not in ("EOF",) and self.peek().value not in (",", ")"):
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

    def parse_select(self) -> SelectStmt:
        self.expect_kw("SELECT")
        distinct = self.match_kw("DISTINCT")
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
        order_by: list[OrderByItem] = []
        if self.match_kw("ORDER"):
            self.expect_kw("BY")
            while True:
                oe = self.parse_expr()
                desc = False
                if self.match_kw("DESC"):
                    desc = True
                else:
                    self.match_kw("ASC")
                order_by.append(OrderByItem(oe, desc=desc))
                if not self.match_val(","):
                    break
        limit = None
        offset = None
        if self.match_kw("LIMIT"):
            limit = self.parse_expr()
            if self.match_kw("OFFSET"):
                offset = self.parse_expr()
        return SelectStmt(
            distinct=distinct,
            items=tuple(items),
            from_source=from_source,
            where=where,
            group_by=tuple(group_by),
            having=having,
            order_by=tuple(order_by),
            limit=limit,
            offset=offset,
        )

    def _parse_optional_alias(self) -> str | None:
        if self.match_kw("AS"):
            return self.expect_ident()
        tok = self.peek()
        if tok.kind == "IDENT" and tok.upper not in _KEYWORDS:
            self.advance()
            return tok.value
        return None

    def parse_table_source(self) -> TableSource:
        src: TableSource = self.parse_table_primary()
        while True:
            if self.match_kw("JOIN"):
                right = self.parse_table_primary()
                on = self.parse_expr() if self.match_kw("ON") else None
                src = JoinRef(src, right, "INNER", on)
            elif self.match_kw("INNER"):
                self.expect_kw("JOIN")
                right = self.parse_table_primary()
                on = self.parse_expr() if self.match_kw("ON") else None
                src = JoinRef(src, right, "INNER", on)
            else:
                break
        return src

    def parse_table_primary(self) -> TableSource:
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
            return UnaryOp("NOT", self.parse_not())
        return self.parse_comparison()

    def parse_comparison(self) -> Expr:
        left = self.parse_add()
        tok = self.peek()
        if tok.kind == "OP" and tok.value in ("=", "!=", "<>", "<", "<=", ">", ">="):
            op = self.advance().value
            return BinaryOp(op, left, self.parse_add())
        if self.match_kw("IS"):
            neg = self.match_kw("NOT")
            self.expect_kw("NULL")
            return IsNull(left, negated=neg)
        return left

    def parse_add(self) -> Expr:
        left = self.parse_mul()
        while self.peek().kind == "OP" and self.peek().value in ("+", "-", "||"):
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
            return Literal(float(tok.value) if "." in tok.value else int(tok.value))
        if tok.kind == "STRING":
            self.advance()
            return Literal(tok.value)
        if self.match_kw("NULL"):
            return Literal(None)
        if self.match_kw("TRUE"):
            return Literal(1)
        if self.match_kw("FALSE"):
            return Literal(0)
        if self.match_val("("):
            expr = self.parse_expr()
            self.expect_val(")")
            return expr
        if tok.kind == "IDENT":
            name = self.advance().value
            if self.match_val("("):
                if self.match_val(")"):
                    return FuncCall(name.upper(), ())
                if self.match_val("*"):
                    self.expect_val(")")
                    return FuncCall(name.upper(), (), is_star=True)
                distinct = self.match_kw("DISTINCT")
                args = [self.parse_expr()]
                while self.match_val(","):
                    args.append(self.parse_expr())
                self.expect_val(")")
                return FuncCall(name.upper(), tuple(args), distinct=distinct)
            if self.match_val("."):
                col = self.expect_ident()
                return ColumnRef(name, col)
            return ColumnRef(None, name)
        raise SQLError(f"Unexpected token {tok.value!r} at {tok.pos}")


def parse_sql(sql: str) -> Statement:
    return Parser(tokenize(sql)).parse()
