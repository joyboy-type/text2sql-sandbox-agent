from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy.exc import OperationalError

from app.core.config import Settings
from app.db.session import DatabaseManager

ROOT = Path(__file__).resolve().parent.parent


def test_default_settings_ports_and_roles():
    settings = Settings(_env_file=None)
    assert settings.app_port == 8002
    assert settings.postgres_port == 5432
    assert settings.redis_url.endswith("/1")
    assert settings.postgres_ro_user == "text2sql_readonly"
    assert "text2sql_readonly" in settings.readonly_database_url
    assert "analytics_admin" in settings.admin_database_url
    assert settings.admin_database_url != settings.readonly_database_url


@pytest.fixture
async def seeded_db_manager(tmp_path: Path):
    db_file = tmp_path / "analytics_bi_test.sqlite3"
    url = f"sqlite+aiosqlite:///{db_file}"
    settings = Settings(
        _env_file=None,
        ADMIN_DATABASE_URL=url,
        READONLY_DATABASE_URL=url,
    )
    manager = DatabaseManager(settings)
    await manager.seed_from_sql_file(ROOT / "db/init/01_schema_and_seed.sql")
    try:
        yield manager
    finally:
        await manager.close()


async def test_multitable_schema_and_join_query(seeded_db_manager: DatabaseManager):
    assert await seeded_db_manager.ping_readonly() is True

    tables = await seeded_db_manager.list_tables()
    assert len(tables) == 12
    assert "orders" in tables
    assert "campaign_attributions" in tables

    schema = await seeded_db_manager.get_table_schema("orders")
    col_names = [c["name"] for c in schema["columns"]]
    assert {"order_id", "customer_id", "order_status", "net_amount"}.issubset(col_names)
    assert schema["primary_key"] == ["order_id"]
    assert any(fk["referred_table"] == "customers" for fk in schema["foreign_keys"])

    # Multi-table analytical JOIN query
    res = await seeded_db_manager.execute_readonly(
        """
        SELECT r.region_name,
               COUNT(DISTINCT o.order_id) AS completed_orders,
               ROUND(SUM(o.net_amount), 2) AS total_net_revenue
        FROM orders o
        JOIN customers c ON o.customer_id = c.customer_id
        JOIN regions r ON c.region_id = r.region_id
        WHERE o.order_status = 'Completed'
        GROUP BY r.region_name
        ORDER BY total_net_revenue DESC
        """
    )
    assert res.row_count >= 4
    assert res.columns == ["region_name", "completed_orders", "total_net_revenue"]
    assert res.rows[0]["region_name"] == "East China"
    assert res.rows[0]["total_net_revenue"] == 17397.0


@pytest.mark.parametrize(
    "dangerous_sql",
    [
        "DELETE FROM orders WHERE order_id = 1001",
        "UPDATE orders SET order_status = 'Cancelled' WHERE order_id = 1001",
        "INSERT INTO regions (region_id, region_code, region_name, country) VALUES (99, 'X', 'Test', 'CN')",
        "DROP TABLE refunds",
    ],
)
async def test_readonly_engine_blocks_all_write_operations(
    seeded_db_manager: DatabaseManager,
    dangerous_sql: str,
):
    with pytest.raises(OperationalError):
        await seeded_db_manager.execute_readonly(dangerous_sql)

    # Confirm data remains completely untouched
    check = await seeded_db_manager.execute_readonly("SELECT COUNT(*) AS cnt FROM orders")
    assert check.rows[0]["cnt"] == 10
