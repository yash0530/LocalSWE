"""Database facade for minisql."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from .ast import CreateTableStmt, InsertStmt, SelectStmt, SQLError
from .exec import ExprEvaluator, QueryExecutor, Row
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
            _, cols, _ = self._tables[key]
            ev = ExprEvaluator()
            empty = Row([], ())
            rows_to_add: list[tuple[Any, ...] | dict[str, Any]] = []
            for tup in stmt.values:
                vals = tuple(ev.eval(e, empty) for e in tup)
                if stmt.columns is not None:
                    if len(stmt.columns) != len(vals):
                        raise SQLError("INSERT column count mismatch")
                    rows_to_add.append(dict(zip(stmt.columns, vals)))
                else:
                    rows_to_add.append(vals)
            self.insert(stmt.table, rows_to_add)
            return [], []
        if isinstance(stmt, SelectStmt):
            return QueryExecutor(self._tables).execute_select(stmt)
        raise SQLError(f"Unsupported statement: {stmt}")

    def execute(self, sql: str) -> list[tuple[Any, ...]]:
        _, rows = self.execute_with_columns(sql)
        return rows


__all__ = ["Database", "SQLError"]
