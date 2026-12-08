"""Live Real PostgreSQL 16 + Real Redis db1 Benchmark & Verbatim Interview Log Capture."""

from __future__ import annotations

import asyncio
import json
import statistics
import time
from pathlib import Path
from typing import Any

from app.agents.text2sql_graph import Text2SQLSelfHealingAgent
from app.core.config import Settings
from app.db.session import DatabaseManager
from app.sandbox.docker_runner import DockerPythonSandbox
from app.services.schema_catalog import SchemaCatalog
from app.services.schema_linker import DynamicSchemaLinker
from app.services.semantic_cache import RedisSemanticCache
from app.services.sql_guard import SQLAstGuard
from app.services.sql_llm import HeuristicFallbackSQLGenerator

ROOT = Path(__file__).resolve().parent.parent


class _CaseGenerator:
    def __init__(self, first_sql: str, repair_sql: str) -> None:
        self._first = first_sql
        self._repair = repair_sql

    async def generate_sql(self, question: str, linked_ddl: str, golden_examples: list[dict[str, Any]]) -> str:
        return self._first

    async def repair_sql(
        self, question: str, linked_ddl: str, failed_sql: str, error_category: str, error_message: str
    ) -> str:
        return self._repair


async def main() -> dict[str, Any]:
    settings = Settings(_env_file=None)
    mgr = DatabaseManager(settings)
    assert await mgr.ping_readonly(), "PostgreSQL 16 (:5432) must be running!"

    # 1. Verify live PostgreSQL 16 version, read-only transaction setting, timeout, and 28 tables
    pg_ver = (await mgr.execute_readonly("SHOW server_version")).rows[0]["server_version"]
    ro_flag = (await mgr.execute_readonly("SHOW default_transaction_read_only")).rows[0][
        "default_transaction_read_only"
    ]
    stmt_timeout = (await mgr.execute_readonly("SHOW statement_timeout")).rows[0]["statement_timeout"]
    schema_counts = (
        await mgr.execute_readonly(
            "SELECT table_schema, COUNT(*) AS cnt FROM information_schema.tables "
            "WHERE table_schema IN ('public', 'spider_sakila_1') "
            "GROUP BY table_schema ORDER BY table_schema"
        )
    ).rows

    # 2. Build live SchemaCatalog & Linker from real PostgreSQL 16
    catalog = await SchemaCatalog.build_from_db(mgr)
    linker = DynamicSchemaLinker(catalog)
    guard = SQLAstGuard(default_limit=200, max_limit=1000, dialect="postgres")
    sandbox = DockerPythonSandbox()
    cache = RedisSemanticCache(
        redis_url="redis://localhost:6379/1",
        similarity_threshold=0.75,
        ttl_seconds=600,
        use_memory_fallback=False,
    )

    # 3. Live Real Redis db1 Cold vs Warm Latency + Slot Guard Adversarial Check
    hot_questions = [
        "统计各大区已完成订单的总净销售额和订单数",
        "查询每个商品品类的总销量和销售总额",
        "按支付方式统计成功支付的订单数与实付金额",
        "统计各退款原因对应的退款单数和批准退款总金额",
        "计算各营销活动的归因收入与投入产出比 ROI",
        "查询各物流承运商的发货单数、总运费以及已签收单数",
        "统计不同会员等级客户的平均客单价和总消费金额",
        "按销售渠道统计月度订单量与净销售额趋势",
    ]
    agent_default = Text2SQLSelfHealingAgent(
        mgr, linker, guard, HeuristicFallbackSQLGenerator(), target_dialect="postgres"
    )
    cold_ms_list: list[float] = []
    warm_ms_list: list[float] = []

    for q in hot_questions:
        t0 = time.perf_counter()
        res = await agent_default.run(q, max_retries=3)
        if res["status"] == "succeeded":
            sb = await sandbox.analyze_rows(q, res["columns"], res["rows"])
            cold_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            cold_ms_list.append(cold_ms)
            backend = await cache.set(
                q,
                {
                    "safe_sql": res["safe_sql"],
                    "row_count": res["row_count"],
                    "chart_type": sb.chart_type,
                },
            )
            assert backend == "redis"

            hit = await cache.get("帮我" + q)
            assert hit.hit is True and hit.backend == "redis"
            warm_ms_list.append(hit.latency_ms)

    # Adversarial slot-guard test on real Redis db1
    await cache.set("统计2025年华东区已完成订单营收", {"year": 2025})
    adv_2026 = await cache.get("统计2026年华东区已完成订单营收")
    adv_north = await cache.get("统计2025年华北区已完成订单营收")
    assert adv_2026.hit is False and adv_north.hit is False

    # 4. Capture 3 Verbatim Real PostgreSQL 16 Execution Log Cases for Interview Prep
    # Case 1: Self-healing fixes real Postgres UndefinedColumnError
    agent_c1 = Text2SQLSelfHealingAgent(
        mgr,
        linker,
        guard,
        _CaseGenerator(
            first_sql=(
                "SELECT r.region_name, SUM(o.revenue) AS total_rev "
                "FROM orders o JOIN customers c ON o.customer_id = c.customer_id "
                "JOIN regions r ON c.region_id = r.region_id "
                "WHERE o.order_status = 'Completed' GROUP BY r.region_name"
            ),
            repair_sql=(
                "SELECT r.region_name, ROUND(SUM(o.net_amount), 2) AS total_rev "
                "FROM orders o JOIN customers c ON o.customer_id = c.customer_id "
                "JOIN regions r ON c.region_id = r.region_id "
                "WHERE o.order_status = 'Completed' "
                "GROUP BY r.region_name ORDER BY total_rev DESC"
            ),
        ),
        target_dialect="postgres",
    )
    case1 = await agent_c1.run("统计各大区已完成订单的总净销售额", max_retries=3)

    # Case 2: Real Postgres error triggers Duplicate-Error Hash Circuit Breaker
    agent_c2 = Text2SQLSelfHealingAgent(
        mgr,
        linker,
        guard,
        _CaseGenerator(
            first_sql="SELECT order_no, nonexistent_tax_rate FROM orders",
            repair_sql="SELECT order_no, nonexistent_tax_rate FROM orders",
        ),
        target_dialect="postgres",
    )
    case2 = await agent_c2.run("查询订单税率字段", max_retries=3)

    # Case 3: CTE DELETE attack blocked by SQLGlot AST before touching Postgres
    cte_attack = "WITH d AS (DELETE FROM orders RETURNING *) SELECT * FROM d;"
    case3_guard = guard.validate_and_rewrite(cte_attack, target_dialect="postgres")

    await cache.close()
    await mgr.close()

    live_report = {
        "postgres_live": {
            "server_version": pg_ver,
            "readonly_role": "text2sql_readonly",
            "default_transaction_read_only": ro_flag,
            "statement_timeout": stmt_timeout,
            "table_counts_by_schema": schema_counts,
            "total_tables_in_postgres": sum(int(r["cnt"]) for r in schema_counts),
        },
        "redis_db1_live_cache": {
            "backend": "redis",
            "db": 1,
            "measured_queries": len(warm_ms_list),
            "avg_cold_pg_plus_sandbox_ms": round(statistics.mean(cold_ms_list), 2),
            "avg_warm_redis_hit_ms": round(statistics.mean(warm_ms_list), 2),
            "speedup_factor": round(
                statistics.mean(cold_ms_list) / max(statistics.mean(warm_ms_list), 0.01), 1
            ),
            "adversarial_2025_vs_2026_blocked": not adv_2026.hit,
            "adversarial_east_vs_north_blocked": not adv_north.hit,
        },
        "real_interview_log_cases": {
            "case1_self_healing_success": {
                "status": case1["status"],
                "retry_count": case1["retry_count"],
                "error_category": case1.get("error_category"),
                "safe_sql": case1.get("safe_sql"),
                "row_count": case1.get("row_count"),
                "trace": case1.get("trace"),
            },
            "case2_duplicate_error_circuit_breaker": {
                "status": case2["status"],
                "retry_count": case2["retry_count"],
                "error_category": case2.get("error_category"),
                "error_hash": case2.get("error_hash"),
                "trace": case2.get("trace"),
            },
            "case3_dangerous_sql_ast_blocked": {
                "attack_sql": cte_attack,
                "is_safe": case3_guard.is_safe,
                "violation_type": case3_guard.violation_type,
                "reason": case3_guard.reason,
            },
        },
    }

    report_dir = ROOT / "eval" / "reports"
    report_dir.mkdir(parents=True, exist_ok=True)
    (report_dir / "live_pg16_redis_benchmark.json").write_text(
        json.dumps(live_report, ensure_ascii=False, indent=2, default=str),
        encoding="utf-8",
    )
    return live_report


if __name__ == "__main__":
    out = asyncio.run(main())
    print(json.dumps(out["postgres_live"], ensure_ascii=False, indent=2))
    print(json.dumps(out["redis_db1_live_cache"], ensure_ascii=False, indent=2))
