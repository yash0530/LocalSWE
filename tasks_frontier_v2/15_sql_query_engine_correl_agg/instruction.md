# Pure-Python SQL Query Engine: Joins, CTEs, Correlated Subqueries & Window Functions

This repository contains a starter pure-Python SQL query engine (`minisql/`). The basic smoke tests pass, but the engine lacks (or has incomplete support for) outer joins, CTEs and recursive CTEs, correlated subqueries, three-valued NULL logic, set operations, and window functions.

Your task is to complete the SQL lexer, parser, AST, and Volcano-style execution engine in `minisql/` so that it accurately executes SQL queries following SQLite-compatible semantics (plus `FULL OUTER JOIN` and `RIGHT OUTER JOIN`).

## Repository Layout

- `minisql/__init__.py` — Public exports (`Database`, `SQLError`).
- `minisql/ast.py` — SQL AST dataclasses.
- `minisql/lexer.py` — Tokenizer for SQL statements, literals, identifiers, operators, and comments.
- `minisql/parser.py` — Recursive-descent SQL parser.
- `minisql/exec.py` — Volcano-style iterator execution operators and expression evaluator.
- `minisql/engine.py` — `Database` facade managing tables, schema, and query execution.
- `tests/test_smoke.py` — Basic smoke tests (**protected** — do not modify).

## Public API

```python
from minisql import Database, SQLError

db = Database()
db.create_table("employees", ["id", "name", "dept", "salary", "manager_id"])
db.insert("employees", [
    (1, "Alice", "eng", 120, None),
    (2, "Bob", "eng", 100, 1),
])
rows = db.execute("SELECT name, salary FROM employees WHERE dept = 'eng' ORDER BY salary DESC")
cols, rows = db.execute_with_columns("SELECT name FROM employees ORDER BY id")
```

- `Database.create_table(name, columns)` registers a table (case-insensitive names).
- `Database.insert(table, rows)` inserts a sequence of tuples or dicts.
- `Database.execute(sql)` executes SQL (`CREATE TABLE`, `INSERT INTO`, `SELECT`, `WITH ... SELECT`, set operations) and returns `list[tuple]`.
- `Database.execute_with_columns(sql)` returns `(list[str], list[tuple])`.
- Invalid SQL or runtime errors (ambiguous column, unknown table/column, multi-row scalar subquery, non-terminating recursion, etc.) raise `SQLError`.

## Required SQL Features & Semantics

1. **Joins**:
   - `[INNER] JOIN`, `LEFT [OUTER] JOIN`, `RIGHT [OUTER] JOIN`, `FULL [OUTER] JOIN`, `CROSS JOIN`, and comma joins.
   - `ON` predicates apply strictly during the join match phase; `WHERE` predicates apply after join NULL-extension.
   - Multi-way chained joins and self-joins with table aliases.

2. **Three-Valued Logic (`TRUE` / `FALSE` / `NULL`)**:
   - `AND`, `OR`, `NOT`, comparisons (`=`, `!=`, `<>`, `<`, `<=`, `>`, `>=`), `IS NULL`, `IS NOT NULL`, null-safe `IS` / `IS NOT` (SQLite semantics), `BETWEEN` / `NOT BETWEEN`, `LIKE` / `NOT LIKE` (including optional `ESCAPE` clause).
   - `IN` / `NOT IN` against value lists and subqueries following strict SQL three-valued NULL logic.
   - Boolean expressions returned in `SELECT` evaluate to `1` (true), `0` (false), or `None` (NULL), matching SQLite.
   - Integer/integer `/` truncates toward zero (SQLite semantics); float operand uses float division; division by zero yields `None`.
   - `ORDER BY` defaults match SQLite (`NULLS FIRST` for `ASC`, `NULLS LAST` for `DESC`); explicit `NULLS FIRST` / `NULLS LAST` supported.
   - `DISTINCT`, `GROUP BY`, `HAVING`, `LIMIT`, `OFFSET` (including `LIMIT count OFFSET skip` and `LIMIT skip, count`).
   - Mixed-type sort order matches SQLite (`NULL` < numbers < text).

3. **Set Operations**:
   - `UNION`, `UNION ALL`, `INTERSECT`, `EXCEPT` with NULL-safe equality semantics, plus outer `ORDER BY` / `LIMIT` / `OFFSET`.

4. **CTEs & Recursive CTEs**:
   - `WITH cte [(cols)] AS (...), ... SELECT ...` (including chained CTE references).
   - `WITH RECURSIVE cte [(cols)] AS (anchor UNION [ALL] recursive_step) SELECT ...` with fixpoint termination and cycle handling for `UNION`, and safety termination (raising `SQLError`) on runaway non-terminating `UNION ALL` recursion.

5. **Correlated Subqueries**:
   - `EXISTS`, `NOT EXISTS`, `IN`, `NOT IN`, and scalar subqueries in `SELECT`, `WHERE`, `HAVING`, `CASE`, and expressions.
   - Lexical scope resolution from innermost `FROM` clause outward through enclosing queries, including nested correlation and shadowing.
   - Subqueries in `FROM` (derived tables).

6. **Aggregates & Expressions**:
   - `COUNT(*)`, `COUNT(expr)`, `COUNT(DISTINCT expr)`, `SUM`, `SUM(DISTINCT expr)`, `AVG`, `AVG(DISTINCT expr)`, `MIN`, `MAX`, `TOTAL` with correct empty-input and all-NULL semantics.
   - `GROUP BY` expressions, aliases, and 1-based column ordinals; `HAVING` filtering on aggregates and correlated subqueries.
   - `CASE [expr] WHEN ... THEN ... [ELSE ...] END`, `CAST(expr AS type)`, `COALESCE`, `IFNULL`, `NULLIF`, `ABS`, `LOWER`, `UPPER`, `LENGTH`, `SUBSTR`, `TRIM`, `ROUND`, `INSTR`, `REPLACE`, `||` string concatenation, `--` and `/* ... */` comments.

7. **Window Functions**:
   - `ROW_NUMBER()`, `RANK()`, `DENSE_RANK()`, `SUM(...)`, `COUNT(...)`, `AVG(...)`, `MIN(...)`, `MAX(...)`, `LAG(...)`, `LEAD(...)`, `FIRST_VALUE(...)`, `LAST_VALUE(...)` with `OVER ([PARTITION BY ...] [ORDER BY ...] [frame])`.
   - Default frame rules match SQL/SQLite (`RANGE BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW` when `ORDER BY` is present; full partition otherwise).
   - Explicit `ROWS` frame clauses: `ROWS BETWEEN start AND end` and `ROWS start`, with `UNBOUNDED PRECEDING`, `k PRECEDING`, `CURRENT ROW`, `k FOLLOWING`, `UNBOUNDED FOLLOWING`.
   - Window functions may appear alongside `GROUP BY` (and wrap aggregates), in arithmetic/`CASE` expressions, and in `ORDER BY`.

## Constraints

- Pure Python >= 3.11 standard library only (plus `pytest` for tests).
- Do not import or delegate queries to `sqlite3` in `minisql/`.
- Do not modify `tests/test_smoke.py`.

## Verification

Run the smoke tests with:

```bash
pytest tests/test_smoke.py
```

Hidden verification runs a large differential SQL test suite comparing exact results and ordering against Python's `sqlite3` (plus ground-truth tests for `FULL OUTER JOIN` / `RIGHT OUTER JOIN`).
