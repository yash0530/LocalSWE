"""Basic smoke tests for minisql."""

from minisql import Database


def _sample_db() -> Database:
    db = Database()
    db.create_table("departments", ["id", "name"])
    db.insert("departments", [(1, "eng"), (2, "sales"), (3, "ops")])
    db.create_table("employees", ["id", "name", "dept_id", "salary"])
    db.insert(
        "employees",
        [
            (1, "Alice", 1, 120),
            (2, "Bob", 1, 100),
            (3, "Carol", 2, 90),
            (4, "Dave", 2, 110),
        ],
    )
    return db


def test_basic_select_where_order():
    db = _sample_db()
    rows = db.execute("SELECT name, salary FROM employees WHERE dept_id = 1 ORDER BY salary DESC")
    assert rows == [("Alice", 120), ("Bob", 100)]


def test_basic_inner_join():
    db = _sample_db()
    rows = db.execute(
        "SELECT e.name, d.name FROM employees e INNER JOIN departments d ON e.dept_id = d.id ORDER BY e.id"
    )
    assert rows == [("Alice", "eng"), ("Bob", "eng"), ("Carol", "sales"), ("Dave", "sales")]


def test_basic_group_by():
    db = _sample_db()
    rows = db.execute(
        "SELECT dept_id, COUNT(*), SUM(salary) FROM employees GROUP BY dept_id ORDER BY dept_id"
    )
    assert rows == [(1, 2, 220), (2, 2, 200)]


def test_limit_offset():
    db = _sample_db()
    rows = db.execute("SELECT name FROM employees ORDER BY id LIMIT 2 OFFSET 1")
    assert rows == [("Bob",), ("Carol",)]


def test_sql_create_insert():
    db = Database()
    db.execute("CREATE TABLE items (id INT, label TEXT)")
    db.execute("INSERT INTO items VALUES (1, 'a'), (2, 'b')")
    cols, rows = db.execute_with_columns("SELECT * FROM items ORDER BY id")
    assert cols == ["id", "label"]
    assert rows == [(1, "a"), (2, "b")]
