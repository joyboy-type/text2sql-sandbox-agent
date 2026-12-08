from __future__ import annotations

from pathlib import Path

from httpx import ASGITransport, AsyncClient

from app.core.config import Settings
from app.db.session import DatabaseManager
from app.main import create_app
from app.services.semantic_cache import RedisSemanticCache

ROOT = Path(__file__).resolve().parent.parent


async def test_analyze_endpoint_cold_run_and_warm_semantic_cache_hit(tmp_path: Path):
    db_file = tmp_path / "stage4_e2e.sqlite3"
    url = f"sqlite+aiosqlite:///{db_file}"
    settings = Settings(
        _env_file=None,
        ADMIN_DATABASE_URL=url,
        READONLY_DATABASE_URL=url,
    )
    manager = DatabaseManager(settings)
    await manager.seed_from_sql_file(ROOT / "db/init/01_schema_and_seed.sql")
    app = create_app(settings=settings, db_manager=manager)
    # Use deterministic in-memory semantic cache for hermetic local testing
    app.state.semantic_cache = RedisSemanticCache(
        redis_url="", similarity_threshold=0.75, ttl_seconds=300
    )

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        # 1. Cold query: full Text2SQL + Sandbox ECharts pipeline
        r1 = await client.post(
            "/api/v1/query/analyze",
            json={"question": "统计各大区已完成订单的总净销售额和订单数"},
        )
        assert r1.status_code == 200
        b1 = r1.json()
        assert b1["status"] == "succeeded"
        assert b1["cache_hit"] is False
        assert b1["chart_type"] == "bar"
        assert b1["row_count"] >= 4
        assert "series" in b1["echarts_option"]
        assert len(b1["insights"]) >= 2

        # 2. Warm paraphrased query: hits semantic cache immediately
        r2 = await client.post(
            "/api/v1/query/analyze",
            json={"question": "帮我统计一下各大区已完成订单的总净销售额以及订单数"},
        )
        assert r2.status_code == 200
        b2 = r2.json()
        assert b2["status"] == "succeeded"
        assert b2["cache_hit"] is True
        assert b2["cache_similarity"] >= 0.75
        assert b2["chart_type"] == "bar"
        assert b2["total_latency_ms"] < b1["total_latency_ms"]

    await app.state.semantic_cache.close()
    await manager.close()
