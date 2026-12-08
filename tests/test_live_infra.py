"""Live Infrastructure Integration Tests (Real PostgreSQL 16 + Real Redis db1 + Real Docker SDK).

Automatically runs when live Postgres (:5432), Redis (:6379/1), and Docker daemon are up;
otherwise skips gracefully with clear instructions so offline CI stays green.
Run explicitly once `docker compose up -d postgres redis` is healthy:
    .venv/bin/pytest -v tests/test_live_infra.py
"""

from __future__ import annotations

import shutil
import time

import pytest
from redis import asyncio as aioredis
from sqlalchemy.exc import DBAPIError

from app.core.config import Settings
from app.db.session import DatabaseManager
from app.sandbox.docker_runner import DockerPythonSandbox
from app.services.semantic_cache import RedisSemanticCache


def _docker_daemon_ready() -> bool:
    try:
        import docker

        client = docker.from_env(timeout=2)
        client.ping()
        return True
    except Exception:
        return False


async def _postgres_ready() -> bool:
    settings = Settings(_env_file=None)
    mgr = DatabaseManager(settings)
    ok = await mgr.ping_readonly()
    await mgr.close()
    return ok


async def _redis_ready() -> bool:
    try:
        r = aioredis.from_url("redis://localhost:6379/1", socket_connect_timeout=1.0)
        await r.ping()
        await r.aclose()
        return True
    except Exception:
        return False


async def test_live_postgres_readonly_role_and_timeout():
    if not await _postgres_ready():
        pytest.skip("Real PostgreSQL 16 (:5432) is not running yet.")

    settings = Settings(_env_file=None)
    mgr = DatabaseManager(settings)
    try:
        tables = await mgr.list_tables()
        assert len(tables) >= 12
        assert "orders" in tables

        # Verify read-only role blocks write operations at PostgreSQL engine layer
        with pytest.raises(DBAPIError):
            await mgr.execute_readonly("DELETE FROM orders WHERE order_id = 1001")

        # Verify real multi-table JOIN works on PostgreSQL 16
        res = await mgr.execute_readonly(
            "SELECT r.region_name, ROUND(SUM(o.net_amount), 2) AS rev "
            "FROM orders o JOIN customers c ON o.customer_id = c.customer_id "
            "JOIN regions r ON c.region_id = r.region_id "
            "WHERE o.order_status = 'Completed' GROUP BY r.region_name ORDER BY rev DESC LIMIT 10"
        )
        assert res.row_count >= 4
        assert res.rows[0]["region_name"] == "East China"
    finally:
        await mgr.close()


async def test_live_docker_sdk_sandbox_blocks_network_and_oom_and_timeout():
    sb = DockerPythonSandbox(
        docker_image="python:3.12-slim",
        timeout_s=3.0,
        memory_limit="192m",
        cpu_limit=0.5,
        pids_limit=64,
        prefer_docker=True,
    )
    if not _docker_daemon_ready() and not sb._linux_netns_available():
        pytest.skip("Neither Docker daemon nor Linux kernel netns sandbox is available.")

    expected_modes = {"docker_sdk", "linux_netns_sandbox"}

    # 1. Real ECharts generation inside isolated no-network sandbox
    chart_res = await sb.analyze_rows(
        question="各大区净销售额",
        columns=["region_name", "net_revenue"],
        rows=[{"region_name": "East China", "net_revenue": 17397.0}],
    )
    assert chart_res.ok is True
    assert chart_res.execution_mode in expected_modes
    assert chart_res.chart_type == "bar"

    # 2. Outbound network escape MUST fail inside isolated network namespace
    net_res = await sb.run_script(
        "import urllib.request\nurllib.request.urlopen('https://example.com', timeout=2)\n"
    )
    assert net_res.execution_mode in expected_modes
    assert net_res.ok is False

    # 3. Infinite loop MUST be killed on timeout
    loop_res = await sb.run_script("while True:\n    pass\n")
    assert loop_res.execution_mode in expected_modes
    assert loop_res.ok is False
    assert loop_res.timed_out is True

    # 4. Memory bomb (>192MB) MUST be rejected/OOM-killed
    oom_res = await sb.run_script("a = bytearray(300 * 1024 * 1024)\nprint(len(a))\n")
    assert oom_res.execution_mode in expected_modes
    assert oom_res.ok is False


async def test_live_redis_db1_semantic_cache_and_slot_guard():
    if not await _redis_ready():
        pytest.skip("Real Redis 7 (db1) is not running yet.")

    cache = RedisSemanticCache(
        redis_url="redis://localhost:6379/1",
        similarity_threshold=0.75,
        ttl_seconds=120,
        use_memory_fallback=False,
    )
    try:
        q_2025 = "统计2025年华东区已完成订单的总净销售额"
        q_2026 = "统计2026年华东区已完成订单的总净销售额"
        q_para = "帮我统计一下2025年华东区已完成订单的总净销售额"

        backend = await cache.set(q_2025, {"year": 2025, "revenue": 17397.0})
        assert backend == "redis"

        # Adversarial 2026 query MUST miss on real Redis db1
        miss = await cache.get(q_2026)
        assert miss.backend == "redis"
        assert miss.hit is False

        # True paraphrase MUST hit on real Redis db1 in milliseconds
        t0 = time.perf_counter()
        hit = await cache.get(q_para)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        assert hit.backend == "redis"
        assert hit.hit is True
        assert hit.payload == {"year": 2025, "revenue": 17397.0}
        assert elapsed_ms < 100.0
    finally:
        await cache.close()
