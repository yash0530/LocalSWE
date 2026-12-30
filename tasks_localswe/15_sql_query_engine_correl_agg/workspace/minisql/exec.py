"""Starter Volcano-style execution engine for minisql."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

from .ast import (
    BinaryOp,
    ColumnRef,
    Expr,
    FuncCall,
    IsNull,
    JoinRef,
    Literal,
    SelectItem,
    SelectStmt,
    SQLError,
    StarItem,
    TableRef,
    TableSource,
    UnaryOp,
)


class Row:
    """Represents a row with optional table qualifiers for each column."""

    def __init__(self, columns: list[tuple[str | None, str]], values: tuple[Any, ...]) -> None:
        self.columns = columns
        self.values = values

    def resolve(self, table: str | None, name: str) -> Any:
        tl = table.lower() if table is not None else None
        nl = name.lower()
        matches: list[Any] = []
        for (ct, cn), val in zip(self.columns, self.values):
            if cn.lower() == nl and (tl is None or (ct is not None and ct.lower() == tl)):
                matches.append(val)
        if not matches:
            raise SQLError(f"Unknown column: {f'{table}.{name}' if table else name}")
        if len(matches) > 1:
            raise SQLError(f"Ambiguous column: {f'{table}.{name}' if table else name}")
        return matches[0]


class Operator(ABC):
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
    def __init__(self, table_name: str, cols: tuple[str, ...], rows: list[tuple[Any, ...]]) -> None:
        self.table_name = table_name
        self.cols = [(table_name, c) for c in cols]
        self.rows = rows
        self.idx = 0

    def open(self) -> None:
        self.idx = 0

    def next(self) -> Row | None:
        if self.idx >= len(self.rows):
            return None
        vals = self.rows[self.idx]
        self.idx += 1
        return Row(self.cols, vals)

    def close(self) -> None:
        pass


class EmptyRowOp(Operator):
    def __init__(self) -> None:
        self.emitted = False

    def open(self) -> None:
        self.emitted = False

    def next(self) -> Row | None:
        if self.emitted:
            return None
        self.emitted = True
        return Row([], ())

    def close(self) -> None:
        pass


class InnerJoinOp(Operator):
    def __init__(self, left: Operator, right: Operator, on: Expr | None, evaluator: ExprEvaluator) -> None:
        self.left = left
        self.right = right
        self.on = on
        self.ev = evaluator
        self.results: list[Row] = []
        self.idx = 0

    def open(self) -> None:
        left_rows = self.left.iter_rows()
        right_rows = self.right.iter_rows()
        self.results = []
        for lr in left_rows:
            for rr in right_rows:
                combined = Row(lr.columns + rr.columns, lr.values + rr.values)
                if self.on is None or bool(self.ev.eval(self.on, combined)):
                    self.results.append(combined)
        self.idx = 0

    def next(self) -> Row | None:
        if self.idx >= len(self.results):
            return None
        r = self.results[self.idx]
        self.idx += 1
        return r

    def close(self) -> None:
        self.results = []


class FilterOp(Operator):
    def __init__(self, child: Operator, predicate: Expr, evaluator: ExprEvaluator) -> None:
        self.child = child
        self.predicate = predicate
        self.ev = evaluator

    def open(self) -> None:
        self.child.open()

    def next(self) -> Row | None:
        while True:
            r = self.child.next()
            if r is None:
                return None
            if self.ev.eval(self.predicate, r) == 1:
                return r

    def close(self) -> None:
        self.child.close()


class ExprEvaluator:
    def eval(self, expr: Expr, row: Row) -> Any:
        if isinstance(expr, Literal):
            return expr.value
        if isinstance(expr, ColumnRef):
            return row.resolve(expr.table, expr.name)
        if isinstance(expr, IsNull):
            v = self.eval(expr.expr, row)
            res = v is None
            return int(not res if expr.negated else res)
        if isinstance(expr, UnaryOp):
            v = self.eval(expr.operand, row)
            if expr.op == "NOT":
                return 0 if v else 1
            if v is None:
                return None
            if expr.op == "-":
                return -v
            if expr.op == "+":
                return +v
        if isinstance(expr, BinaryOp):
            op = expr.op
            lv = self.eval(expr.left, row)
            rv = self.eval(expr.right, row)
            if op == "AND":
                return 1 if (lv and rv) else 0
            if op == "OR":
                return 1 if (lv or rv) else 0
            if lv is None or rv is None:
                return 0
            if op == "=":
                return int(lv == rv)
            if op in ("!=", "<>"):
                return int(lv != rv)
            if op == "<":
                return int(lv < rv)
            if op == "<=":
                return int(lv <= rv)
            if op == ">":
                return int(lv > rv)
            if op == ">=":
                return int(lv >= rv)
            if op == "+":
                return lv + rv
            if op == "-":
                return lv - rv
            if op == "*":
                return lv * rv
            if op == "/":
                return lv / rv
            if op == "%":
                return lv % rv
            if op == "||":
                return str(lv) + str(rv)
        if isinstance(expr, FuncCall):
            args = [self.eval(a, row) for a in expr.args]
            name = expr.name
            if name == "COALESCE":
                for a in args:
                    if a is not None:
                        return a
                return None
            if name == "LOWER":
                return None if args[0] is None else str(args[0]).lower()
            if name == "UPPER":
                return None if args[0] is None else str(args[0]).upper()
            if name == "ABS":
                return None if args[0] is None else abs(args[0])
            raise SQLError(f"Unsupported function: {name}")
        raise SQLError(f"Unsupported expression: {expr}")


_AGGS = {"COUNT", "SUM", "AVG", "MIN", "MAX"}


def _contains_agg(expr: Expr) -> bool:
    if isinstance(expr, FuncCall) and expr.name in _AGGS:
        return True
    if isinstance(expr, UnaryOp):
        return _contains_agg(expr.operand)
    if isinstance(expr, BinaryOp):
        return _contains_agg(expr.left) or _contains_agg(expr.right)
    if isinstance(expr, IsNull):
        return _contains_agg(expr.expr)
    if isinstance(expr, FuncCall):
        return any(_contains_agg(a) for a in expr.args)
    return False


class QueryExecutor:
    def __init__(self, tables: dict[str, tuple[str, tuple[str, ...], list[tuple[Any, ...]]]]) -> None:
        self.tables = tables
        self.ev = ExprEvaluator()

    def build_from(self, src: TableSource | None) -> Operator:
        if src is None:
            return EmptyRowOp()
        if isinstance(src, TableRef):
            key = src.name.lower()
            if key not in self.tables:
                raise SQLError(f"Unknown table: {src.name}")
            _, cols, rows = self.tables[key]
            alias = src.alias or src.name
            return TableScanOp(alias, cols, rows)
        if isinstance(src, JoinRef):
            if src.join_type != "INNER":
                raise SQLError(f"Unsupported join type: {src.join_type}")
            return InnerJoinOp(self.build_from(src.left), self.build_from(src.right), src.on, self.ev)
        raise SQLError(f"Unsupported FROM source: {src}")

    def execute_select(self, stmt: SelectStmt) -> tuple[list[str], list[tuple[Any, ...]]]:
        op = self.build_from(stmt.from_source)
        if stmt.where is not None:
            op = FilterOp(op, stmt.where, self.ev)
        rows = op.iter_rows()

        has_agg = bool(stmt.group_by) or any(
            isinstance(it, SelectItem) and _contains_agg(it.expr) for it in stmt.items
        )
        if has_agg:
            groups: dict[tuple[Any, ...], list[Row]] = {}
            if stmt.group_by:
                for r in rows:
                    key = tuple(self.ev.eval(e, r) for e in stmt.group_by)
                    groups.setdefault(key, []).append(r)
            else:
                groups[()] = rows
            out_cols: list[str] = []
            out_rows: list[tuple[Any, ...]] = []
            for idx_g, g_rows in enumerate(groups.values()):
                vals: list[Any] = []
                for it in stmt.items:
                    assert isinstance(it, SelectItem)
                    if idx_g == 0:
                        out_cols.append(it.alias or str(it.expr))
                    vals.append(self._eval_agg(it.expr, g_rows))
                out_rows.append(tuple(vals))
            if not groups:
                out_cols = [it.alias or str(it.expr) for it in stmt.items if isinstance(it, SelectItem)]
        else:
            out_cols = []
            out_rows = []
            if rows:
                sample = rows[0]
                for it in stmt.items:
                    if isinstance(it, StarItem):
                        for ct, cn in sample.columns:
                            if it.table is None or (ct and ct.lower() == it.table.lower()):
                                out_cols.append(cn)
                    else:
                        out_cols.append(it.alias or (it.expr.name if isinstance(it.expr, ColumnRef) else f"col{len(out_cols)}"))
            for r in rows:
                vals = []
                for it in stmt.items:
                    if isinstance(it, StarItem):
                        for (ct, _), v in zip(r.columns, r.values):
                            if it.table is None or (ct and ct.lower() == it.table.lower()):
                                vals.append(v)
                    else:
                        vals.append(self.ev.eval(it.expr, r))
                out_rows.append(tuple(vals))

        if stmt.order_by:
            for item in reversed(stmt.order_by):
                if isinstance(item.expr, ColumnRef):
                    cnames = [c.lower() for c in out_cols]
                    if item.expr.table is None and item.expr.name.lower() in cnames:
                        cidx = cnames.index(item.expr.name.lower())
                        out_rows.sort(
                            key=lambda r, i=cidx: (r[i] is None, r[i] if r[i] is not None else 0),
                            reverse=item.desc,
                        )
                    elif not has_agg and rows:
                        pairs = list(zip(rows, out_rows))
                        pairs.sort(
                            key=lambda p, e=item.expr: (
                                self.ev.eval(e, p[0]) is None,
                                self.ev.eval(e, p[0]) if self.ev.eval(e, p[0]) is not None else 0,
                            ),
                            reverse=item.desc,
                        )
                        rows = [p[0] for p in pairs]
                        out_rows = [p[1] for p in pairs]
        if stmt.offset is not None:
            off = int(self.ev.eval(stmt.offset, Row([], ())))
            out_rows = out_rows[off:]
        if stmt.limit is not None:
            lim = int(self.ev.eval(stmt.limit, Row([], ())))
            out_rows = out_rows[:lim]
        return out_cols, out_rows

    def _eval_agg(self, expr: Expr, group_rows: list[Row]) -> Any:
        if isinstance(expr, FuncCall) and expr.name in _AGGS:
            if expr.name == "COUNT":
                if expr.is_star:
                    return len(group_rows)
                vals = [self.ev.eval(expr.args[0], r) for r in group_rows]
                return sum(1 for v in vals if v is not None)
            vals = [self.ev.eval(expr.args[0], r) for r in group_rows]
            non_null = [v for v in vals if v is not None]
            if not non_null:
                return None
            if expr.name == "SUM":
                return sum(non_null)
            if expr.name == "AVG":
                return sum(non_null) / len(non_null)
            if expr.name == "MIN":
                return min(non_null)
            if expr.name == "MAX":
                return max(non_null)
        return self.ev.eval(expr, group_rows[0])
