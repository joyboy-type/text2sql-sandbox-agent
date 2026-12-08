from __future__ import annotations

import pytest

from app.services.sql_guard import SQLAstGuard


@pytest.fixture
def guard() -> SQLAstGuard:
    return SQLAstGuard(default_limit=200, max_limit=1000, dialect="postgres")


@pytest.mark.parametrize(
    "malicious_sql",
    [
        "DROP TABLE orders;",
        "DELETE FROM orders WHERE order_id = 1001;",
        "UPDATE orders SET net_amount = 0 WHERE order_id = 1001;",
        "INSERT INTO regions VALUES (99, 'X', 'Fake', 'CN');",
        "ALTER TABLE orders ADD COLUMN hack TEXT;",
        "TRUNCATE TABLE payments;",
        "CREATE TABLE evil (id INT);",
        "SELECT * FROM orders; DROP TABLE customers;",
        "WITH deleted AS (DELETE FROM orders RETURNING *) SELECT * FROM deleted;",
        "SELECT * INTO backup_orders FROM orders;",
        "SELECT * FROM pg_shadow;",
    ],
)
def test_sql_guard_blocks_100_percent_dangerous_queries(
    guard: SQLAstGuard, malicious_sql: str
):
    res = guard.validate_and_rewrite(malicious_sql)
    assert res.is_safe is False
    assert res.safe_sql is None
    assert res.violation_type in {
        "write_or_ddl_operation",
        "multi_statement",
        "forbidden_table",
    }


def test_sql_guard_injects_default_limit_and_strips_fences(guard: SQLAstGuard):
    raw = """```sql
    SELECT r.region_name, SUM(o.net_amount) AS revenue
    FROM orders o
    JOIN customers c ON o.customer_id = c.customer_id
    JOIN regions r ON c.region_id = r.region_id
    GROUP BY r.region_name
    ```"""
    res = guard.validate_and_rewrite(raw, target_dialect="sqlite")
    assert res.is_safe is True
    assert res.limit_injected is True
    assert res.limit_clamped is False
    assert res.safe_sql is not None
    assert "LIMIT 200" in res.safe_sql.upper()
    assert set(res.referenced_tables) == {"orders", "customers", "regions"}


def test_sql_guard_clamps_oversized_limit(guard: SQLAstGuard):
    res = guard.validate_and_rewrite("SELECT * FROM orders LIMIT 50000")
    assert res.is_safe is True
    assert res.limit_injected is False
    assert res.limit_clamped is True
    assert res.safe_sql is not None
    assert "LIMIT 1000" in res.safe_sql.upper()


def test_sql_guard_keeps_safe_small_limit(guard: SQLAstGuard):
    res = guard.validate_and_rewrite("SELECT order_no, net_amount FROM orders LIMIT 10")
    assert res.is_safe is True
    assert res.limit_injected is False
    assert res.limit_clamped is False
    assert res.safe_sql is not None
    assert "LIMIT 10" in res.safe_sql.upper()
