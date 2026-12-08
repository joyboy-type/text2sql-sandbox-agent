from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from app.agents.text2sql_graph import Text2SQLSelfHealingAgent
from app.core.config import Settings
from app.db.session import DatabaseManager
from app.main import create_app
from app.services.schema_catalog import SchemaCatalog
from app.services.schema_linker import DynamicSchemaLinker
from app.services.sql_guard import SQLAstGuard
from httpx import ASGITransport, AsyncClient

ROOT = Path(__file__).resolve().parent.parent


class ScriptedSQLGenerator:
    """Deterministic scripted LLM mock for verifying self-healing and circuit breaking."""

    def __init__(self, initial_sql: str, repair_sequence: list[str] | None = None) -> None:
        self.initial_sql = initial_sql
        self.repair_sequence = list(repair_sequence or [])
        self.repair_calls = 0

    async def generate_sql(
        self,
        question: str,
        linked_ddl: str,
        golden_examples: list[dict[str, Any]],
    ) -> str:
        return self.initial_sql

    async def repair_sql(
        self,
        question: str,
        linked_ddl: str,
        failed_sql: str,
        error_category: str,
        error_message: str,
    ) -> str:
        idx = min(self.repair_calls, len(self.repair_sequence) - 1)
        self.repair_calls += 1
        return self.repair_sequence[idx]


@pytest.fixture
async def graph_deps(tmp_path: Path):
    db_file = tmp_path / "stage3_graph.sqlite3"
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
    guard = SQLAstGuard(default_limit=200, max_limit=1000, dialect="postgres")
    try:
        yield manager, linker, guard
    finally:
        await manager.close()


async def test_self_healing_fixes_wrong_column_on_retry_1(graph_deps):
    manager, linker, guard = graph_deps
    gen = ScriptedSQLGenerator(
        # Wrong column name: o.revenue instead of o.net_amount
        initial_sql=(
            "SELECT r.region_name, SUM(o.revenue) AS total_rev "
            "FROM orders o JOIN customers c ON o.customer_id = c.customer_id "
            "JOIN regions r ON c.region_id = r.region_id GROUP BY r.region_name"
        ),
        repair_sequence=[
            (
                "SELECT r.region_name, ROUND(SUM(o.net_amount), 2) AS total_rev "
                "FROM orders o JOIN customers c ON o.customer_id = c.customer_id "
                "JOIN regions r ON c.region_id = r.region_id "
                "WHERE o.order_status = 'Completed' "
                "GROUP BY r.region_name ORDER BY total_rev DESC"
            )
        ],
    )
    agent = Text2SQLSelfHealingAgent(manager, linker, guard, gen)
    res = await agent.run("统计各大区已完成订单的总净销售额", max_retries=3)

    assert res["status"] == "succeeded"
    assert res["retry_count"] == 1
    assert res["limit_injected"] is True
    assert res["row_count"] >= 4
    assert res["rows"][0]["region_name"] == "East China"
    assert res["error_category"] == "missing_column"


async def test_self_healing_recovers_after_ast_security_block(graph_deps):
    manager, linker, guard = graph_deps
    gen = ScriptedSQLGenerator(
        initial_sql="DELETE FROM orders WHERE order_status = 'Cancelled';",
        repair_sequence=[
            "SELECT order_status, COUNT(*) AS cnt FROM orders GROUP BY order_status"
        ],
    )
    agent = Text2SQLSelfHealingAgent(manager, linker, guard, gen)
    res = await agent.run("统计各状态订单数", max_retries=3)

    assert res["status"] == "succeeded"
    assert res["retry_count"] == 1
    assert res["error_category"] == "ast_security_blocked"
    assert res["row_count"] >= 3


async def test_duplicate_error_hash_circuit_breaker_stops_infinite_loop(graph_deps):
    manager, linker, guard = graph_deps
    same_broken_sql = "SELECT nonexistent_col FROM orders"
    gen = ScriptedSQLGenerator(
        initial_sql=same_broken_sql,
        repair_sequence=[same_broken_sql, same_broken_sql, same_broken_sql],
    )
    agent = Text2SQLSelfHealingAgent(manager, linker, guard, gen)
    res = await agent.run("查询订单错误字段", max_retries=3)

    assert res["status"] == "circuit_broken"
    # Stops immediately after retry 1 produces the identical error hash (does NOT waste retries 2 & 3!)
    assert res["retry_count"] == 1
    assert gen.repair_calls == 1


async def test_max_retries_3_hard_cap_with_distinct_errors(graph_deps):
    manager, linker, guard = graph_deps
    gen = ScriptedSQLGenerator(
        initial_sql="SELECT bad_col_0 FROM orders",
        repair_sequence=[
            "SELECT bad_col_1 FROM orders",
            "SELECT bad_col_2 FROM orders",
            "SELECT bad_col_3 FROM orders",
        ],
    )
    agent = Text2SQLSelfHealingAgent(manager, linker, guard, gen)
    res = await agent.run("查询不存在的列", max_retries=3)

    assert res["status"] == "max_retries_exceeded"
    assert res["retry_count"] == 3
    assert gen.repair_calls == 3
    assert len(res["seen_error_hashes"]) == 4


async def test_query_sql_api_endpoint_end_to_end(tmp_path: Path):
    db_file = tmp_path / "stage3_api.sqlite3"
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
            "/api/v1/query/sql",
            json={"question": "统计各大区已完成订单的总净销售额和订单数", "max_retries": 3},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["status"] == "succeeded"
        assert body["retry_count"] == 0
        assert body["row_count"] >= 4
        assert body["rows"][0]["region_name"] == "East China"
        assert body["token_reduction_pct"] >= 60.0
    await manager.close()
