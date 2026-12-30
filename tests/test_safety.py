from app.engine.safety import validate_sql

ALLOWED = frozenset({"customers", "products", "orders", "payments"})


def test_select_with_joins_and_extraction():
    sql = (
        "SELECT c.name, SUM(o.total_cents) AS spend "
        "FROM customers c JOIN orders o ON c.id = o.customer_id "
        "WHERE o.status = 'completed' GROUP BY c.id, c.name ORDER BY spend DESC LIMIT 5"
    )
    res = validate_sql(sql, allowed_tables=ALLOWED)
    assert res.is_safe, res.reason
    assert set(res.referenced_tables) == {"customers", "orders"}
    assert "c.name" in res.referenced_columns
    assert "o.total_cents" in res.referenced_columns


def test_non_recursive_cte_and_subquery_allowed():
    sql = (
        "WITH ct AS (SELECT customer_id, SUM(total_cents) AS tot FROM orders GROUP BY customer_id) "
        "SELECT c.name, ct.tot FROM ct JOIN customers c ON c.id = ct.customer_id "
        "WHERE ct.tot > (SELECT AVG(tot) FROM ct) ORDER BY ct.tot DESC"
    )
    res = validate_sql(sql, allowed_tables=ALLOWED)
    assert res.is_safe, res.reason
    assert res.has_cte is True
    assert res.has_subquery is True
    assert set(res.referenced_tables) == {"customers", "orders"}


def test_quoted_identifiers_supported():
    res = validate_sql(
        'SELECT "name" FROM "customers" WHERE "country" = \'India\'',
        allowed_tables=ALLOWED,
    )
    assert res.is_safe, res.reason
    assert res.referenced_tables == ("customers",)


def test_recursive_cte_blocked():
    sql = (
        "WITH RECURSIVE cnt(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM cnt WHERE x < 10) "
        "SELECT x FROM cnt"
    )
    res = validate_sql(sql, allowed_tables=ALLOWED)
    assert not res.is_safe
    assert "Recursive" in res.reason


def test_write_and_admin_statements_blocked():
    unsafe = [
        "INSERT INTO customers (name) VALUES ('x')",
        "UPDATE customers SET name = 'x' WHERE id = 1",
        "DELETE FROM customers WHERE id = 1",
        "DROP TABLE customers",
        "ALTER TABLE customers ADD COLUMN x TEXT",
        "CREATE TABLE evil (id INT)",
        "TRUNCATE TABLE customers",
        "PRAGMA table_info(customers)",
        "ATTACH DATABASE '/tmp/x.db' AS other",
        "DETACH DATABASE other",
        "VACUUM",
        "REINDEX customers",
    ]
    for sql in unsafe:
        res = validate_sql(sql, allowed_tables=ALLOWED)
        assert not res.is_safe, f"Should have blocked: {sql}"


def test_multiple_statements_and_comments_blocked():
    assert not validate_sql("SELECT 1; SELECT 2", allowed_tables=ALLOWED).is_safe
    assert not validate_sql("SELECT 1; DROP TABLE customers", allowed_tables=ALLOWED).is_safe
    assert not validate_sql("SELECT * FROM customers -- comment", allowed_tables=ALLOWED).is_safe
    assert not validate_sql("SELECT /* comment */ * FROM customers", allowed_tables=ALLOWED).is_safe
    # Dashes inside a quoted string literal are data, not SQL comments.
    literal = validate_sql(
        "SELECT name FROM customers WHERE email = 'a--b@example.com'",
        allowed_tables=ALLOWED,
    )
    assert literal.is_safe, literal.reason


def test_internal_tables_qualifiers_and_unknown_functions_blocked():
    assert not validate_sql("SELECT * FROM sqlite_master", allowed_tables=ALLOWED).is_safe
    assert not validate_sql("SELECT * FROM main.customers", allowed_tables=ALLOWED).is_safe
    assert not validate_sql("SELECT * FROM secret_table", allowed_tables=ALLOWED).is_safe
    assert not validate_sql("SELECT load_extension('evil.so')", allowed_tables=ALLOWED).is_safe
    assert not validate_sql("SELECT randomblob(10000000)", allowed_tables=ALLOWED).is_safe
    assert not validate_sql("SELECT custom_unknown_fn(1)", allowed_tables=ALLOWED).is_safe


def test_empty_oversized_null_byte_and_wrong_dialect_blocked():
    assert not validate_sql("", allowed_tables=ALLOWED).is_safe
    assert not validate_sql("SELECT 1\x00FROM customers", allowed_tables=ALLOWED).is_safe
    assert not validate_sql("SELECT 1", max_query_length=5).is_safe
    assert not validate_sql("SELECT 1", dialect="postgresql").is_safe
