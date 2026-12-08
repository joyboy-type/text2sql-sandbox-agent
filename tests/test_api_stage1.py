from __future__ import annotations

from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient

from app.core.config import Settings
from app.db.session import DatabaseManager
from app.main import create_app

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
async def api_client(tmp_path: Path):
    db_file = tmp_path / "api_stage1.sqlite3"
    url = f"sqlite+aiosqlite:///{db_file}"
    settings = Settings(
        _env_file=None,
        ADMIN_DATABASE_URL=url,
        READONLY_DATABASE_URL=url,
    )
    manager = DatabaseManager(settings)
    await manager.seed_from_sql_file(ROOT / "db/init/01_schema_and_seed.sql")
    app = create_app(settings=settings, db_manager=manager)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        yield client
    await manager.close()


async def test_health_endpoint(api_client: AsyncClient):
    resp = await api_client.get("/health")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"
    assert body["app_port"] == 8002
    assert body["postgres_port"] == 5432
    assert body["redis_url"].endswith("/1")
    assert body["readonly_db_ok"] is True


async def test_schema_tables_endpoints(api_client: AsyncClient):
    resp = await api_client.get("/api/v1/schema/tables")
    assert resp.status_code == 200
    data = resp.json()
    assert data["table_count"] == 12
    assert "orders" in data["tables"]
    assert "marketing_campaigns" in data["tables"]

    detail = await api_client.get("/api/v1/schema/tables/orders")
    assert detail.status_code == 200
    orders_schema = detail.json()
    assert orders_schema["table_name"] == "orders"
    assert orders_schema["primary_key"] == ["order_id"]

    missing = await api_client.get("/api/v1/schema/tables/nonexistent_table")
    assert missing.status_code == 404
