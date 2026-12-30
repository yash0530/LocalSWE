"""Hidden differential & ground-truth test suite for minisql (115+ tests)."""

from __future__ import annotations

import sqlite3
from typing import Any

import pytest

from minisql import Database, SQLError


SCHEMA_AND_DATA = [
    ("departments", ["id", "name", "budget", "parent_id"], [
        (1, "eng", 500, None),
        (2, "sales", 300, None),
        (3, "ops", 200, 1),
        (4, "research", 400, 1),
        (5, "empty_dept", 100, None),
    ]),
    ("employees", ["id", "name", "dept_id", "salary", "bonus", "manager_id", "level"], [
        (1, "Alice", 1, 150, 20, None, "L6"),
        (2, "Bob", 1, 120, None, 1, "L5"),
        (3, "Carol", 1, 120, 10, 1, "L5"),
        (4, "Dave", 2, 100, 5, None, "L4"),
        (5, "Eve", 2, 90, None, 4, "L4"),
        (6, "Frank", 3, 80, 0, 1, "L3"),
        (7, "Grace", 4, 150, 15, 1, "L6"),
        (8, "Heidi", None, 70, None, None, "L3"),
        (9, "Ivan", 1, 110, 10, 2, "L4"),
        (10, "Judy", 2, 100, None, 4, "L5"),
    ]),
    ("projects", ["id", "name", "dept_id", "lead_id", "active"], [
        (10, "Alpha", 1, 1, 1),
        (20, "Beta", 1, 2, 0),
        (30, "Gamma", 2, 4, 1),
        (40, "Delta", 99, None, 1),
        (50, "Epsilon", None, 3, 1),
    ]),
    ("edges", ["src", "dst"], [
        (1, 2), (2, 3), (3, 1), (2, 4), (4, 5), (5, 2), (6, 7),
    ]),
    ("empty_t", ["id", "val"], []),
    ("null_only", ["id", "val"], [(1, None), (2, None), (3, None)]),
    ("t_a", ["k", "v"], [(1, "a1"), (2, "a2"), (2, "a2b"), (3, "a3"), (None, "an")]),
    ("t_b", ["k", "w"], [(2, "b2"), (3, "b3"), (3, "b3b"), (4, "b4"), (None, "bn")]),
]


def _make_dbs() -> tuple[Database, sqlite3.Connection]:
    mdb = Database()
    sdb = sqlite3.connect(":memory:")
    for tname, cols, rows in SCHEMA_AND_DATA:
        mdb.create_table(tname, cols)
        mdb.insert(tname, rows)
        col_defs = ", ".join(cols)
        sdb.execute(f"CREATE TABLE {tname} ({col_defs})")
        if rows:
            placeholders = ", ".join("?" * len(cols))
            sdb.executemany(f"INSERT INTO {tname} VALUES ({placeholders})", rows)
    return mdb, sdb


def _norm_row(row: tuple[Any, ...]) -> tuple[Any, ...]:
    out = []
    for v in row:
        if isinstance(v, float):
            out.append(round(v, 9))
        else:
            out.append(v)
    return tuple(out)


def _assert_diff(sql: str, ordered: bool = True) -> None:
    mdb, sdb = _make_dbs()
    m_rows = [_norm_row(r) for r in mdb.execute(sql)]
    s_rows = [_norm_row(r) for r in sdb.execute(sql).fetchall()]
    if ordered:
        assert m_rows == s_rows, f"SQL mismatch (ordered):\n{sql}\nminisql: {m_rows}\nsqlite3: {s_rows}"
    else:
        assert sorted(m_rows, key=repr) == sorted(s_rows, key=repr), (
            f"SQL mismatch (unordered):\n{sql}\nminisql: {m_rows}\nsqlite3: {s_rows}"
        )


# ---------------------------------------------------------------------------
# Differential test queries (compared verbatim against sqlite3)
# ---------------------------------------------------------------------------

DIFF_QUERIES_ORDERED = [
    # Basic, arithmetic, comments, strings
    "SELECT 1 + 2 * 3, (1 + 2) * 3, -5 / 2, 5 / 2, 5 / 2.0, 5 / 0, -7 % 3, 7 % 0",
    "SELECT 'a' || 'b', 'a' || NULL, NULL || 'b', 'it''s ok' /* block comment */ -- line comment\n",
    "SELECT 1e2 + 0.5, 2.5e-1, CAST('42' AS INT), CAST(3.9 AS INTEGER), CAST(7 AS REAL), CAST(123 AS TEXT), CAST(NULL AS INT)",
    "SELECT id, name FROM employees ORDER BY id",
    "SELECT id, name FROM employees ORDER BY id DESC LIMIT 3 OFFSET 2",
    "SELECT id, name FROM employees ORDER BY id LIMIT 2, 3",
    "SELECT id, name FROM employees ORDER BY id LIMIT 0",
    "SELECT id, name FROM employees ORDER BY id LIMIT 5 OFFSET 100",

    # 3-valued NULL logic truth tables
    "SELECT (1=1) AND (1=1), (1=1) AND NULL, (1=2) AND NULL, NULL AND (1=2), NULL AND NULL",
    "SELECT (1=1) OR NULL, NULL OR (1=1), (1=2) OR NULL, NULL OR (1=2), NULL OR NULL",
    "SELECT NOT 1, NOT 0, NOT NULL, 1 = NULL, 1 != NULL, NULL = NULL, NULL IS NULL, NULL IS NOT NULL, 1 IS 1, NULL IS 1, 1 IS NOT NULL",
    "SELECT id FROM employees WHERE bonus = NULL ORDER BY id",
    "SELECT id FROM employees WHERE bonus != 10 ORDER BY id",
    "SELECT id FROM employees WHERE NOT (bonus = 10) ORDER BY id",
    "SELECT id FROM employees WHERE bonus = 10 OR bonus IS NULL ORDER BY id",
    "SELECT id FROM employees WHERE bonus > 5 AND dept_id = 1 ORDER BY id",
    "SELECT 5 BETWEEN 1 AND 10, 5 BETWEEN 1 AND NULL, 5 BETWEEN 6 AND NULL, 5 NOT BETWEEN 1 AND NULL, 5 NOT BETWEEN 6 AND NULL",
    "SELECT id FROM employees WHERE name LIKE 'a%' ORDER BY id",
    "SELECT id FROM employees WHERE name LIKE '_____' ORDER BY id",
    "SELECT id FROM employees WHERE name NOT LIKE '%e%' ORDER BY id",
    "SELECT 'a_b' LIKE 'a!_b' ESCAPE '!', 'axb' LIKE 'a!_b' ESCAPE '!', NULL LIKE 'a%'",

    # IN / NOT IN with 3-valued NULL logic
    "SELECT 1 IN (1, 2, NULL), 3 IN (1, 2, NULL), NULL IN (1, 2, NULL), NULL IN (1, 2)",
    "SELECT 1 NOT IN (1, 2, NULL), 3 NOT IN (1, 2, NULL), NULL NOT IN (1, 2, NULL), NULL NOT IN (1, 2)",
    "SELECT id FROM employees WHERE manager_id IN (1, 2, NULL) ORDER BY id",
    "SELECT id FROM employees WHERE manager_id NOT IN (1, 2, NULL) ORDER BY id",
    "SELECT id FROM employees WHERE id IN (SELECT manager_id FROM employees) ORDER BY id",
    "SELECT id FROM employees WHERE id NOT IN (SELECT manager_id FROM employees) ORDER BY id",
    "SELECT id FROM employees WHERE id NOT IN (SELECT manager_id FROM employees WHERE manager_id IS NOT NULL) ORDER BY id",
    "SELECT id FROM employees WHERE id NOT IN (SELECT id FROM empty_t) ORDER BY id",
    "SELECT id FROM employees WHERE manager_id NOT IN (SELECT id FROM empty_t) ORDER BY id",
    "SELECT id FROM employees WHERE id IN (SELECT id FROM empty_t) ORDER BY id",
    "SELECT NULL IN (SELECT id FROM empty_t), NULL NOT IN (SELECT id FROM empty_t)",
    "SELECT 1 IN (SELECT val FROM null_only), 1 NOT IN (SELECT val FROM null_only)",

    # ORDER BY defaults, NULLS FIRST/LAST, DISTINCT, mixed types
    "SELECT id, bonus FROM employees ORDER BY bonus ASC, id ASC",
    "SELECT id, bonus FROM employees ORDER BY bonus DESC, id ASC",
    "SELECT id, bonus FROM employees ORDER BY bonus ASC NULLS LAST, id ASC",
    "SELECT id, bonus FROM employees ORDER BY bonus DESC NULLS FIRST, id ASC",
    "SELECT DISTINCT dept_id FROM employees ORDER BY dept_id",
    "SELECT DISTINCT dept_id, level FROM employees ORDER BY dept_id, level",
    "SELECT DISTINCT bonus FROM employees ORDER BY bonus DESC",
    "SELECT name, salary FROM employees ORDER BY 2 DESC, 1 ASC",
    "SELECT name, salary + COALESCE(bonus, 0) AS total_comp FROM employees ORDER BY total_comp DESC, name ASC",
    "SELECT x FROM (SELECT NULL AS x UNION ALL SELECT 10 UNION ALL SELECT 2 UNION ALL SELECT 'a' UNION ALL SELECT 'B') t ORDER BY x",
    "SELECT x FROM (SELECT NULL AS x UNION ALL SELECT 10 UNION ALL SELECT 2 UNION ALL SELECT 'a' UNION ALL SELECT 'B') t ORDER BY x DESC",

    # Joins: INNER, CROSS, LEFT OUTER, ON vs WHERE traps, chained joins, self-joins
    "SELECT e.id, d.name FROM employees e INNER JOIN departments d ON e.dept_id = d.id ORDER BY e.id",
    "SELECT e.id, d.name FROM employees e LEFT JOIN departments d ON e.dept_id = d.id ORDER BY e.id",
    "SELECT d.id, e.id FROM departments d LEFT OUTER JOIN employees e ON d.id = e.dept_id ORDER BY d.id, e.id",
    # ON vs WHERE traps!
    "SELECT d.id, e.name FROM departments d LEFT JOIN employees e ON d.id = e.dept_id AND e.salary > 110 ORDER BY d.id, e.name",
    "SELECT d.id, e.name FROM departments d LEFT JOIN employees e ON d.id = e.dept_id WHERE e.salary > 110 ORDER BY d.id, e.name",
    "SELECT d.id, e.name FROM departments d LEFT JOIN employees e ON d.id = e.dept_id WHERE e.id IS NULL ORDER BY d.id",
    "SELECT d.id, p.name, e.name FROM departments d LEFT JOIN projects p ON d.id = p.dept_id AND p.active = 1 LEFT JOIN employees e ON p.lead_id = e.id ORDER BY d.id, p.name",
    "SELECT e.name, m.name AS mgr FROM employees e LEFT JOIN employees m ON e.manager_id = m.id ORDER BY e.id",
    "SELECT a.k, b.k, a.v, b.w FROM t_a a LEFT JOIN t_b b ON a.k = b.k ORDER BY a.k, a.v, b.w",
    "SELECT a.k, b.k, a.v, b.w FROM t_a a INNER JOIN t_b b ON a.k = b.k ORDER BY a.k, a.v, b.w",
    "SELECT d.name, p.name FROM departments d, projects p WHERE d.id = p.dept_id ORDER BY d.id, p.id",
    "SELECT d.id, p.id FROM (SELECT id FROM departments WHERE id <= 2) d CROSS JOIN (SELECT id FROM projects WHERE id <= 20) p ORDER BY d.id, p.id",

    # Aggregates, GROUP BY, HAVING, empty inputs, DISTINCT aggregates
    "SELECT COUNT(*), COUNT(bonus), COUNT(DISTINCT bonus), SUM(salary), SUM(DISTINCT salary), AVG(bonus), MIN(bonus), MAX(bonus), TOTAL(bonus) FROM employees",
    "SELECT COUNT(*), COUNT(val), SUM(val), AVG(val), MIN(val), MAX(val), TOTAL(val) FROM empty_t",
    "SELECT COUNT(*), COUNT(val), SUM(val), AVG(val), MIN(val), MAX(val), TOTAL(val) FROM null_only",
    "SELECT dept_id, COUNT(*), SUM(salary), AVG(salary) FROM employees GROUP BY dept_id ORDER BY dept_id",
    "SELECT dept_id, COUNT(*), SUM(salary) FROM employees GROUP BY dept_id HAVING COUNT(*) >= 2 ORDER BY dept_id",
    "SELECT dept_id, COUNT(*) AS cnt FROM employees GROUP BY 1 HAVING cnt > 1 ORDER BY cnt DESC, dept_id ASC",
    "SELECT dept_id, COUNT(DISTINCT level) FROM employees GROUP BY dept_id ORDER BY dept_id",
    "SELECT dept_id, SUM(salary) FROM empty_t LEFT JOIN employees ON 1=0 GROUP BY dept_id",
    "SELECT dept_id, SUM(salary) FROM employees WHERE salary > 9999 GROUP BY dept_id",
    "SELECT CASE WHEN salary >= 120 THEN 'high' ELSE 'low' END AS band, COUNT(*) FROM employees GROUP BY band ORDER BY band",
    "SELECT dept_id, COUNT(*) FROM employees GROUP BY dept_id HAVING AVG(bonus) IS NULL OR AVG(bonus) > 8 ORDER BY dept_id",

    # Set operations
    "SELECT k FROM t_a UNION SELECT k FROM t_b ORDER BY k",
    "SELECT k FROM t_a UNION ALL SELECT k FROM t_b ORDER BY k",
    "SELECT k FROM t_a INTERSECT SELECT k FROM t_b ORDER BY k",
    "SELECT k FROM t_a EXCEPT SELECT k FROM t_b ORDER BY k",
    "SELECT dept_id FROM employees UNION SELECT dept_id FROM projects EXCEPT SELECT id FROM departments WHERE name = 'ops' ORDER BY dept_id",
    "SELECT id FROM employees WHERE dept_id = 1 UNION ALL SELECT id FROM employees WHERE dept_id = 2 ORDER BY id DESC LIMIT 4 OFFSET 1",

    # CASE & scalar functions
    "SELECT id, CASE WHEN bonus IS NULL THEN 'missing' WHEN bonus = 0 THEN 'zero' ELSE 'pos' END FROM employees ORDER BY id",
    "SELECT id, CASE level WHEN 'L6' THEN 6 WHEN 'L5' THEN 5 ELSE 0 END FROM employees ORDER BY id",
    "SELECT COALESCE(NULL, NULL, 3, 4), IFNULL(NULL, 9), IFNULL(2, 9), NULLIF(5, 5), NULLIF(5, 6), NULLIF(NULL, 5)",
    "SELECT ABS(-42), LOWER('AbC'), UPPER('aBc'), LENGTH('hello'), SUBSTR('abcdef', 2, 3), SUBSTR('abcdef', -2), TRIM('  hi  '), ROUND(3.14159, 2), INSTR('hello', 'll'), REPLACE('foo bar', 'o', '0')",

    # CTEs & WITH RECURSIVE
    "WITH high AS (SELECT id, name, dept_id, salary FROM employees WHERE salary >= 110) SELECT name, salary FROM high ORDER BY salary DESC, id ASC",
    "WITH a AS (SELECT id, dept_id, salary FROM employees), b AS (SELECT dept_id, AVG(salary) AS avg_s FROM a GROUP BY dept_id) SELECT d.name, b.avg_s FROM b JOIN departments d ON b.dept_id = d.id ORDER BY d.id",
    "WITH e AS (SELECT id, salary FROM employees WHERE dept_id = 1) SELECT e1.id, e2.id FROM e e1 JOIN e e2 ON e1.salary > e2.salary ORDER BY e1.id, e2.id",
    "WITH employees AS (SELECT 99 AS id, 'shadow' AS name) SELECT id, name FROM employees",
    "WITH RECURSIVE nums(n) AS (SELECT 1 UNION ALL SELECT n + 1 FROM nums WHERE n < 10) SELECT n FROM nums",
    "WITH RECURSIVE fib(a, b, step) AS (SELECT 0, 1, 0 UNION ALL SELECT b, a + b, step + 1 FROM fib WHERE step < 8) SELECT step, a FROM fib",
    "WITH RECURSIVE sub(id, name, depth) AS (SELECT id, name, 0 FROM departments WHERE parent_id IS NULL UNION ALL SELECT d.id, d.name, s.depth + 1 FROM departments d JOIN sub s ON d.parent_id = s.id) SELECT id, name, depth FROM sub ORDER BY depth, id",
    # Cyclic graph reachability with UNION (must terminate!)
    "WITH RECURSIVE reach(node) AS (SELECT 1 UNION SELECT e.dst FROM edges e JOIN reach r ON e.src = r.node) SELECT node FROM reach ORDER BY node",
    "WITH RECURSIVE reach(node) AS (SELECT 6 UNION SELECT e.dst FROM edges e JOIN reach r ON e.src = r.node) SELECT node FROM reach ORDER BY node",
    "WITH RECURSIVE dup(x) AS (SELECT 1 UNION SELECT 1 UNION SELECT x + 1 FROM dup WHERE x < 5) SELECT x FROM dup ORDER BY x",
    "WITH RECURSIVE chain(n) AS (SELECT 1 UNION ALL SELECT n + 1 FROM chain WHERE n < 6) SELECT n, SUM(n) OVER (ORDER BY n) FROM chain",

    # Correlated subqueries (EXISTS, NOT EXISTS, IN, scalar, nested, shadowing)
    "SELECT d.id, d.name FROM departments d WHERE EXISTS (SELECT 1 FROM employees e WHERE e.dept_id = d.id) ORDER BY d.id",
    "SELECT d.id, d.name FROM departments d WHERE NOT EXISTS (SELECT 1 FROM employees e WHERE e.dept_id = d.id) ORDER BY d.id",
    "SELECT d.id FROM departments d WHERE EXISTS (SELECT NULL FROM null_only n WHERE d.id = 5) ORDER BY d.id",
    "SELECT e.id, e.name FROM employees e WHERE e.salary > (SELECT AVG(e2.salary) FROM employees e2 WHERE e2.dept_id = e.dept_id) ORDER BY e.id",
    "SELECT e.id, (SELECT COUNT(*) FROM employees e2 WHERE e2.manager_id = e.id) AS reports FROM employees e ORDER BY e.id",
    "SELECT e.id, (SELECT m.name FROM employees m WHERE m.id = e.manager_id) AS mgr FROM employees e ORDER BY e.id",
    "SELECT d.id, (SELECT MAX(salary) FROM employees e WHERE e.dept_id = d.id) FROM departments d ORDER BY d.id",
    # Nested 3-level correlated subquery
    "SELECT d.id FROM departments d WHERE EXISTS (SELECT 1 FROM employees e WHERE e.dept_id = d.id AND EXISTS (SELECT 1 FROM projects p WHERE p.lead_id = e.id AND p.active = 1)) ORDER BY d.id",
    # Correlated subquery in HAVING
    "SELECT e.dept_id, COUNT(*) FROM employees e WHERE e.dept_id IS NOT NULL GROUP BY e.dept_id HAVING COUNT(*) >= (SELECT COUNT(*) FROM projects p WHERE p.dept_id = e.dept_id) ORDER BY e.dept_id",
    # Correlated IN / NOT IN
    "SELECT e.id FROM employees e WHERE e.dept_id IN (SELECT p.dept_id FROM projects p WHERE p.active = 1) ORDER BY e.id",
    "SELECT e.id FROM employees e WHERE e.dept_id NOT IN (SELECT p.dept_id FROM projects p WHERE p.lead_id = e.id) ORDER BY e.id",
    # Derived table with aggregate joined back
    "SELECT e.id, sub.cnt FROM employees e LEFT JOIN (SELECT dept_id, COUNT(*) AS cnt FROM employees GROUP BY dept_id) sub ON e.dept_id = sub.dept_id ORDER BY e.id",

    # Window functions: ranking, default RANGE frame with ties, ROWS frames, LAG/LEAD, FIRST/LAST, over GROUP BY
    "SELECT id, dept_id, salary, ROW_NUMBER() OVER (PARTITION BY dept_id ORDER BY salary DESC, id ASC) FROM employees ORDER BY id",
    "SELECT id, dept_id, salary, RANK() OVER (PARTITION BY dept_id ORDER BY salary DESC), DENSE_RANK() OVER (PARTITION BY dept_id ORDER BY salary DESC) FROM employees ORDER BY id",
    "SELECT id, salary, SUM(salary) OVER (ORDER BY salary, id) AS running_row, SUM(salary) OVER (ORDER BY salary) AS running_range FROM employees ORDER BY salary, id",
    "SELECT id, dept_id, salary, SUM(salary) OVER (PARTITION BY dept_id), COUNT(*) OVER (PARTITION BY dept_id), AVG(salary) OVER (PARTITION BY dept_id) FROM employees ORDER BY id",
    "SELECT id, salary, COUNT(bonus) OVER (ORDER BY id ROWS BETWEEN 1 PRECEDING AND 1 FOLLOWING), SUM(salary) OVER (ORDER BY id ROWS BETWEEN 1 PRECEDING AND 1 FOLLOWING) FROM employees ORDER BY id",
    "SELECT id, salary, SUM(salary) OVER (ORDER BY id ROWS BETWEEN 3 PRECEDING AND 2 PRECEDING) FROM employees ORDER BY id",
    "SELECT id, salary, SUM(salary) OVER (ORDER BY id ROWS BETWEEN 2 FOLLOWING AND UNBOUNDED FOLLOWING) FROM employees ORDER BY id",
    "SELECT id, salary, SUM(salary) OVER (ORDER BY id ROWS 2 PRECEDING) FROM employees ORDER BY id",
    "SELECT id, salary, MIN(salary) OVER (PARTITION BY dept_id ORDER BY id ROWS BETWEEN CURRENT ROW AND UNBOUNDED FOLLOWING), MAX(salary) OVER (PARTITION BY dept_id ORDER BY id ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW) FROM employees ORDER BY id",
    "SELECT id, salary, LAG(salary, 1, -1) OVER (ORDER BY id), LEAD(salary, 2, 0) OVER (ORDER BY id) FROM employees ORDER BY id",
    "SELECT id, dept_id, salary, FIRST_VALUE(name) OVER (PARTITION BY dept_id ORDER BY salary DESC, id ASC), LAST_VALUE(name) OVER (PARTITION BY dept_id ORDER BY salary DESC, id ASC ROWS BETWEEN UNBOUNDED PRECEDING AND UNBOUNDED FOLLOWING) FROM employees ORDER BY id",
    # Window functions over GROUP BY aggregates & inside expressions/ORDER BY
    "SELECT dept_id, SUM(salary) AS s, SUM(SUM(salary)) OVER (ORDER BY dept_id) AS cum_s, RANK() OVER (ORDER BY SUM(salary) DESC) AS rnk FROM employees WHERE dept_id IS NOT NULL GROUP BY dept_id ORDER BY dept_id",
    "SELECT id, salary, salary - AVG(salary) OVER (PARTITION BY dept_id) AS diff FROM employees ORDER BY id",
    "SELECT id, name, salary FROM employees ORDER BY ROW_NUMBER() OVER (ORDER BY salary DESC, id ASC) LIMIT 4",
]


@pytest.mark.parametrize("sql", DIFF_QUERIES_ORDERED)
def test_differential_sqlite(sql: str) -> None:
    _assert_diff(sql, ordered=True)


# ---------------------------------------------------------------------------
# Ground-truth tests for FULL OUTER JOIN & RIGHT OUTER JOIN
# ---------------------------------------------------------------------------


def test_right_outer_join_exact() -> None:
    mdb, _ = _make_dbs()
    rows = mdb.execute(
        "SELECT a.k, a.v, b.k, b.w FROM t_a a RIGHT OUTER JOIN t_b b ON a.k = b.k ORDER BY b.k, b.w, a.v"
    )
    assert rows == [
        (None, None, None, "bn"),
        (2, "a2", 2, "b2"),
        (2, "a2b", 2, "b2"),
        (3, "a3", 3, "b3"),
        (3, "a3", 3, "b3b"),
        (None, None, 4, "b4"),
    ]


def test_full_outer_join_exact() -> None:
    mdb, _ = _make_dbs()
    rows = mdb.execute(
        "SELECT a.k, a.v, b.k, b.w FROM t_a a FULL OUTER JOIN t_b b ON a.k = b.k ORDER BY a.k, a.v, b.k, b.w"
    )
    assert rows == [
        (None, None, None, "bn"),
        (None, None, 4, "b4"),
        (None, "an", None, None),
        (1, "a1", None, None),
        (2, "a2", 2, "b2"),
        (2, "a2b", 2, "b2"),
        (3, "a3", 3, "b3"),
        (3, "a3", 3, "b3b"),
    ]


def test_full_outer_join_on_vs_where_trap() -> None:
    mdb, _ = _make_dbs()
    on_rows = mdb.execute(
        "SELECT a.k, b.k FROM t_a a FULL OUTER JOIN t_b b ON a.k = b.k AND b.w = 'b2' ORDER BY a.k, b.k"
    )
    assert on_rows == [
        (None, None),
        (None, None),
        (None, 3),
        (None, 3),
        (None, 4),
        (1, None),
        (2, 2),
        (2, 2),
        (3, None),
    ]
    where_rows = mdb.execute(
        "SELECT a.k, b.k FROM t_a a FULL OUTER JOIN t_b b ON a.k = b.k WHERE b.w = 'b2' ORDER BY a.k, b.k"
    )
    assert where_rows == [(2, 2), (2, 2)]


def test_right_join_on_vs_where_trap() -> None:
    mdb, _ = _make_dbs()
    rows = mdb.execute(
        "SELECT d.id, e.id FROM employees e RIGHT JOIN departments d ON e.dept_id = d.id AND e.salary > 130 ORDER BY d.id, e.id"
    )
    assert rows == [
        (1, 1),
        (2, None),
        (3, None),
        (4, 7),
        (5, None),
    ]


# ---------------------------------------------------------------------------
# Error handling & safety tests
# ---------------------------------------------------------------------------


def test_scalar_subquery_multiple_rows_raises() -> None:
    mdb, _ = _make_dbs()
    with pytest.raises(SQLError):
        mdb.execute("SELECT (SELECT id FROM employees)")


def test_runaway_recursive_cte_raises() -> None:
    mdb, _ = _make_dbs()
    with pytest.raises(SQLError):
        mdb.execute(
            "WITH RECURSIVE inf(n) AS (SELECT 1 UNION ALL SELECT n + 1 FROM inf) SELECT n FROM inf"
        )


def test_set_op_column_mismatch_raises() -> None:
    mdb, _ = _make_dbs()
    with pytest.raises(SQLError):
        mdb.execute("SELECT id FROM employees UNION SELECT id, name FROM departments")


def test_ambiguous_column_raises() -> None:
    mdb, _ = _make_dbs()
    with pytest.raises(SQLError):
        mdb.execute("SELECT id FROM employees JOIN departments ON employees.dept_id = departments.id")


def test_empty_star_preserves_columns() -> None:
    mdb, _ = _make_dbs()
    cols, rows = mdb.execute_with_columns("SELECT * FROM empty_t")
    assert cols == ["id", "val"]
    assert rows == []
