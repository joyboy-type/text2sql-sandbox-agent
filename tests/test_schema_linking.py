from __future__ import annotations

from pathlib import Path

import pytest

from app.core.config import Settings
from app.db.session import DatabaseManager
from app.main import create_app
from app.services.schema_catalog import SchemaCatalog
from app.services.schema_linker import DynamicSchemaLinker
from httpx import ASGITransport, AsyncClient

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
async def schema_linker(tmp_path: Path):
    db_file = tmp_path / "stage2_linker.sqlite3"
    url = f"sqlite+aiosqlite:///{db_file}"
    settings = Settings(
        _env_file=None,
        ADMIN_DATABASE_URL=url,
        READONLY_DATABASE_URL=url,
    )
    manager = DatabaseManager(settings)
    await manager.seed_from_sql_file(ROOT / "db/init/01_schema_and_seed.sql")
    catalog = await SchemaCatalog.build_from_db(manager)
    linker = DynamicSchemaLinker(catalog)
    try:
        yield linker
    finally:
        await manager.close()


async def test_catalog_mines_12_tables_and_enum_dictionaries(
    schema_linker: DynamicSchemaLinker,
):
    assert len(schema_linker.catalog.tables) == 12
    assert len(schema_linker.catalog.golden_sqls) >= 10
    orders_profile = schema_linker.catalog.tables["orders"]
    assert "Completed" in orders_profile.enum_values["order_status"]
    assert "App" in orders_profile.enum_values["sales_channel"]


async def test_dynamic_schema_linking_region_revenue_and_enum_grounding(
    schema_linker: DynamicSchemaLinker,
):
    res = schema_linker.link("统计华东区已完成订单的总净销售额和订单数", top_k_tables=3)
    assert {"orders", "customers", "regions"}.issubset(set(res.linked_tables))
    # Bilingual enum grounding
    enum_pairs = {(m.column, m.db_value) for m in res.matched_enums}
    assert ("region_name", "East China") in enum_pairs
    assert ("order_status", "Completed") in enum_pairs
    # Golden SQL retrieved
    assert len(res.golden_sql_examples) >= 1
    assert res.golden_sql_examples[0].id == "gsql-01"
    # Significant Prompt Token reduction compared to full 12-table DDL
    assert res.full_ddl_tokens > res.linked_ddl_tokens
    assert res.token_reduction_pct >= 60.0


async def test_dynamic_schema_linking_marketing_roi(
    schema_linker: DynamicSchemaLinker,
):
    res = schema_linker.link("统计抖音和小红书营销活动的归因收入和ROI", top_k_tables=3)
    assert {"marketing_campaigns", "campaign_attributions"}.issubset(
        set(res.linked_tables)
    )
    enum_vals = {m.db_value for m in res.matched_enums}
    assert {"Douyin", "Xiaohongshu"}.issubset(enum_vals)
    assert res.token_reduction_pct >= 60.0


async def test_fk_bridge_table_auto_expansion(schema_linker: DynamicSchemaLinker):
    # Query mentions orders and products/categories -> bridge table order_items should be linked
    res = schema_linker.link(
        "查询已完成订单中各个商品品类的总销量和销售总额",
        top_k_tables=3,
        enable_fk_bridge=True,
    )
    assert "order_items" in res.linked_tables
    assert "products" in res.linked_tables
    assert "categories" in res.linked_tables


async def test_schema_link_api_endpoint(tmp_path: Path):
    db_file = tmp_path / "stage2_api.sqlite3"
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
        resp = await client.post(
            "/api/v1/schema/link",
            json={"question": "统计支付宝和微信支付的成功交易金额", "top_k_tables": 3},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert "payments" in body["linked_tables"]
        assert body["token_reduction_pct"] >= 65.0
        assert any(m["db_value"] == "Alipay" for m in body["matched_enums"])
    await manager.close()
