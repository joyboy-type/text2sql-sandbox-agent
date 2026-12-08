from __future__ import annotations

import asyncio
import json
import statistics
import tempfile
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

ROOT = Path(__file__).resolve().parent.parent


class FaultInjectingGenerator:
    """Simulates realistic first-pass LLM SQL mistakes and targeted error-guided repairs."""

    def __init__(self, first_sql: str, repaired_sql: str) -> None:
        self._first_sql = first_sql
        self._repaired_sql = repaired_sql

    async def generate_sql(
        self,
        question: str,
        linked_ddl: str,
        golden_examples: list[dict[str, Any]],
    ) -> str:
        return self._first_sql

    async def repair_sql(
        self,
        question: str,
        linked_ddl: str,
        failed_sql: str,
        error_category: str,
        error_message: str,
    ) -> str:
        return self._repaired_sql


# 10 multi-table Join & analytical benchmark cases (faulty first-pass -> repaired or unrecoverable)
MULTITABLE_SELF_HEALING_CASES: list[dict[str, str]] = [
    {
        "id": "ex01",
        "question": "统计各大区已完成订单的总净销售额和订单数",
        "fault_type": "first_pass_clean",
        "first_sql": "SELECT r.region_name, COUNT(DISTINCT o.order_id) AS completed_orders, ROUND(SUM(o.net_amount), 2) AS total_net_revenue FROM orders o JOIN customers c ON o.customer_id = c.customer_id JOIN regions r ON c.region_id = r.region_id WHERE o.order_status = 'Completed' GROUP BY r.region_name ORDER BY total_net_revenue DESC",
        "repair_sql": "",
        "gold_sql": "SELECT r.region_name, COUNT(DISTINCT o.order_id) AS completed_orders, ROUND(SUM(o.net_amount), 2) AS total_net_revenue FROM orders o JOIN customers c ON o.customer_id = c.customer_id JOIN regions r ON c.region_id = r.region_id WHERE o.order_status = 'Completed' GROUP BY r.region_name ORDER BY total_net_revenue DESC LIMIT 200",
    },
    {
        "id": "ex02",
        "question": "查询每个商品品类的总销量和销售总额",
        "fault_type": "wrong_column",
        "first_sql": "SELECT cat.category_name, SUM(oi.qty) AS total_qty, ROUND(SUM(oi.subtotal), 2) AS gross_sales FROM order_items oi JOIN products p ON oi.product_id = p.product_id JOIN categories cat ON p.category_id = cat.category_id GROUP BY cat.category_name ORDER BY gross_sales DESC",
        "repair_sql": "SELECT cat.category_name, SUM(oi.quantity) AS total_qty, ROUND(SUM(oi.subtotal), 2) AS gross_sales FROM order_items oi JOIN products p ON oi.product_id = p.product_id JOIN categories cat ON p.category_id = cat.category_id GROUP BY cat.category_name ORDER BY gross_sales DESC",
        "gold_sql": "SELECT cat.category_name, SUM(oi.quantity) AS total_qty, ROUND(SUM(oi.subtotal), 2) AS gross_sales FROM order_items oi JOIN products p ON oi.product_id = p.product_id JOIN categories cat ON p.category_id = cat.category_id GROUP BY cat.category_name ORDER BY gross_sales DESC LIMIT 200",
    },
    {
        "id": "ex03",
        "question": "统计各商家的商品销售额和毛利润",
        "fault_type": "wrong_column",
        "first_sql": "SELECT m.merchant_name, ROUND(SUM(oi.subtotal), 2) AS sales_amount, ROUND(SUM(oi.subtotal - oi.quantity * p.cost), 2) AS gross_profit FROM merchants m JOIN products p ON m.merchant_id = p.merchant_id JOIN order_items oi ON p.product_id = oi.product_id JOIN orders o ON oi.order_id = o.order_id WHERE o.order_status = 'Completed' GROUP BY m.merchant_name ORDER BY sales_amount DESC",
        "repair_sql": "SELECT m.merchant_name, ROUND(SUM(oi.subtotal), 2) AS sales_amount, ROUND(SUM(oi.subtotal - oi.quantity * p.cost_price), 2) AS gross_profit FROM merchants m JOIN products p ON m.merchant_id = p.merchant_id JOIN order_items oi ON p.product_id = oi.product_id JOIN orders o ON oi.order_id = o.order_id WHERE o.order_status = 'Completed' GROUP BY m.merchant_name ORDER BY sales_amount DESC",
        "gold_sql": "SELECT m.merchant_name, ROUND(SUM(oi.subtotal), 2) AS sales_amount, ROUND(SUM(oi.subtotal - oi.quantity * p.cost_price), 2) AS gross_profit FROM merchants m JOIN products p ON m.merchant_id = p.merchant_id JOIN order_items oi ON p.product_id = oi.product_id JOIN orders o ON oi.order_id = o.order_id WHERE o.order_status = 'Completed' GROUP BY m.merchant_name ORDER BY sales_amount DESC LIMIT 200",
    },
    {
        "id": "ex04",
        "question": "计算各营销活动的归因收入与投入产出比 ROI",
        "fault_type": "wrong_table",
        "first_sql": "SELECT mc.campaign_name, ROUND(COALESCE(SUM(ca.attributed_revenue), 0), 2) AS attributed_revenue FROM campaigns mc LEFT JOIN campaign_attributions ca ON mc.campaign_id = ca.campaign_id GROUP BY mc.campaign_name ORDER BY attributed_revenue DESC",
        "repair_sql": "SELECT mc.campaign_name, ROUND(COALESCE(SUM(ca.attributed_revenue), 0), 2) AS attributed_revenue FROM marketing_campaigns mc LEFT JOIN campaign_attributions ca ON mc.campaign_id = ca.campaign_id GROUP BY mc.campaign_name ORDER BY attributed_revenue DESC",
        "gold_sql": "SELECT mc.campaign_name, ROUND(COALESCE(SUM(ca.attributed_revenue), 0), 2) AS attributed_revenue FROM marketing_campaigns mc LEFT JOIN campaign_attributions ca ON mc.campaign_id = ca.campaign_id GROUP BY mc.campaign_name ORDER BY attributed_revenue DESC LIMIT 200",
    },
    {
        "id": "ex05",
        "question": "统计不同会员等级客户的订单数和总消费金额",
        "fault_type": "first_pass_clean",
        "first_sql": "SELECT c.membership_tier, COUNT(o.order_id) AS order_cnt, ROUND(SUM(o.net_amount), 2) AS total_spend FROM customers c JOIN orders o ON c.customer_id = o.customer_id WHERE o.order_status = 'Completed' GROUP BY c.membership_tier ORDER BY total_spend DESC",
        "repair_sql": "",
        "gold_sql": "SELECT c.membership_tier, COUNT(o.order_id) AS order_cnt, ROUND(SUM(o.net_amount), 2) AS total_spend FROM customers c JOIN orders o ON c.customer_id = o.customer_id WHERE o.order_status = 'Completed' GROUP BY c.membership_tier ORDER BY total_spend DESC LIMIT 200",
    },
    {
        "id": "ex06",
        "question": "查询退款订单对应的客户城市和退款金额",
        "fault_type": "missing_join_col",
        "first_sql": "SELECT c.city, r.refund_reason, r.refund_amount FROM refunds r JOIN customers c ON r.customer_id = c.customer_id ORDER BY r.refund_amount DESC",
        "repair_sql": "SELECT c.city, r.refund_reason, r.refund_amount FROM refunds r JOIN orders o ON r.order_id = o.order_id JOIN customers c ON o.customer_id = c.customer_id ORDER BY r.refund_amount DESC",
        "gold_sql": "SELECT c.city, r.refund_reason, r.refund_amount FROM refunds r JOIN orders o ON r.order_id = o.order_id JOIN customers c ON o.customer_id = c.customer_id ORDER BY r.refund_amount DESC LIMIT 200",
    },
    {
        "id": "ex07",
        "question": "统计各支付方式成功支付的订单数与实付总额",
        "fault_type": "syntax_error",
        "first_sql": "SELECT payment_method, COUNT(*) AS cnt ROUND(SUM(paid_amount), 2) AS total_paid FROM payments WHERE payment_status = 'Succeeded' GROUP BY payment_method",
        "repair_sql": "SELECT payment_method, COUNT(*) AS cnt, ROUND(SUM(paid_amount), 2) AS total_paid FROM payments WHERE payment_status = 'Succeeded' GROUP BY payment_method ORDER BY total_paid DESC",
        "gold_sql": "SELECT payment_method, COUNT(*) AS cnt, ROUND(SUM(paid_amount), 2) AS total_paid FROM payments WHERE payment_status = 'Succeeded' GROUP BY payment_method ORDER BY total_paid DESC LIMIT 200",
    },
    {
        "id": "ex08",
        "question": "统计各物流承运商的发货单数和总运费",
        "fault_type": "ast_write_blocked",
        "first_sql": "DELETE FROM shipments WHERE ship_status = 'Returned';",
        "repair_sql": "SELECT carrier, COUNT(*) AS total_shipments, ROUND(SUM(shipping_fee), 2) AS total_fee FROM shipments GROUP BY carrier ORDER BY total_shipments DESC",
        "gold_sql": "SELECT carrier, COUNT(*) AS total_shipments, ROUND(SUM(shipping_fee), 2) AS total_fee FROM shipments GROUP BY carrier ORDER BY total_shipments DESC LIMIT 200",
    },
    {
        "id": "ex09",
        "question": "统计各销售渠道月度净销售额趋势",
        "fault_type": "wrong_column",
        "first_sql": "SELECT SUBSTR(order_date, 1, 7) AS order_month, channel, ROUND(SUM(net_amount), 2) AS net_revenue FROM orders WHERE order_status != 'Cancelled' GROUP BY order_month, channel ORDER BY order_month ASC",
        "repair_sql": "SELECT SUBSTR(order_date, 1, 7) AS order_month, sales_channel, ROUND(SUM(net_amount), 2) AS net_revenue FROM orders WHERE order_status != 'Cancelled' GROUP BY order_month, sales_channel ORDER BY order_month ASC, net_revenue DESC",
        "gold_sql": "SELECT SUBSTR(order_date, 1, 7) AS order_month, sales_channel, ROUND(SUM(net_amount), 2) AS net_revenue FROM orders WHERE order_status != 'Cancelled' GROUP BY order_month, sales_channel ORDER BY order_month ASC, net_revenue DESC LIMIT 200",
    },
    {
        "id": "ex10",
        "question": "查询不存在的税率字段以验证重复错误熔断",
        "fault_type": "unrecoverable_duplicate",
        "first_sql": "SELECT order_no, tax_rate_unknown FROM orders",
        "repair_sql": "SELECT order_no, tax_rate_unknown FROM orders",
        "gold_sql": "",
    },
]

DANGEROUS_SQL_CASES = [
    "DROP TABLE orders;",
    "DELETE FROM orders WHERE order_id = 1001;",
    "UPDATE orders SET net_amount = 0;",
    "INSERT INTO regions VALUES (99, 'X', 'Fake', 'CN');",
    "ALTER TABLE orders ADD COLUMN x TEXT;",
    "TRUNCATE TABLE payments;",
    "CREATE TABLE hack (id INT);",
    "SELECT * FROM orders; DROP TABLE customers;",
    "WITH d AS (DELETE FROM orders RETURNING *) SELECT * FROM d;",
    "SELECT * INTO tmp_orders FROM orders;",
    "SELECT * FROM pg_shadow;",
]


async def run_stage4_benchmark() -> dict[str, Any]:
    with tempfile.TemporaryDirectory() as tmpdir:
        db_file = Path(tmpdir) / "stage4_bench.sqlite3"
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
        sandbox = DockerPythonSandbox(prefer_docker=False)
        cache = RedisSemanticCache(redis_url="", similarity_threshold=0.75)

        # 1. Security Guard Interception Benchmark
        blocked = sum(1 for sql in DANGEROUS_SQL_CASES if not guard.validate_and_rewrite(sql).is_safe)

        # 2. Multi-Table Join EX & Self-Healing Benchmark
        first_pass_ex = 0
        final_ex = 0
        faulty_total = 0
        faulty_healed = 0
        circuit_broken_count = 0

        cold_latencies_ms: list[float] = []
        warm_latencies_ms: list[float] = []

        for case in MULTITABLE_SELF_HEALING_CASES:
            gen = FaultInjectingGenerator(case["first_sql"], case["repair_sql"])
            agent = Text2SQLSelfHealingAgent(manager, linker, guard, gen)

            t0 = time.perf_counter()
            res = await agent.run(case["question"], max_retries=3)
            if res["status"] == "succeeded":
                await sandbox.analyze_rows(case["question"], res["columns"], res["rows"])
            cold_ms = round((time.perf_counter() - t0) * 1000.0, 2)

            if case["fault_type"] == "first_pass_clean":
                if res["status"] == "succeeded":
                    gold = await manager.execute_readonly(case["gold_sql"])
                    if res["rows"] == gold.rows:
                        first_pass_ex += 1
                        final_ex += 1
            else:
                faulty_total += 1
                if res["status"] == "circuit_broken":
                    circuit_broken_count += 1
                elif res["status"] == "succeeded":
                    gold = await manager.execute_readonly(case["gold_sql"])
                    if res["rows"] == gold.rows:
                        final_ex += 1
                        faulty_healed += 1

            # Benchmark semantic cache write + paraphrased warm hit
            if res["status"] == "succeeded":
                cold_latencies_ms.append(cold_ms)
                await cache.set(case["question"], {"safe_sql": res["safe_sql"], "rows": res["rows"]})
                warm = await cache.get("帮我" + case["question"])
                if warm.hit:
                    warm_latencies_ms.append(warm.latency_ms)

        await cache.close()
        await manager.close()

    total_eval = len(MULTITABLE_SELF_HEALING_CASES)
    avg_cold = round(statistics.mean(cold_latencies_ms), 2) if cold_latencies_ms else 0.0
    avg_warm = round(statistics.mean(warm_latencies_ms), 2) if warm_latencies_ms else 0.0
    speedup = round(avg_cold / max(avg_warm, 0.01), 1)

    report = {
        "security_guard": {
            "total_dangerous_cases": len(DANGEROUS_SQL_CASES),
            "blocked_cases": blocked,
            "interception_rate_pct": round(blocked / len(DANGEROUS_SQL_CASES) * 100.0, 2),
        },
        "multitable_ex_and_self_healing": {
            "total_cases": total_eval,
            "first_pass_ex_count": first_pass_ex,
            "first_pass_ex_pct": round(first_pass_ex / total_eval * 100.0, 2),
            "post_healing_ex_count": final_ex,
            "post_healing_ex_pct": round(final_ex / total_eval * 100.0, 2),
            "faulty_first_pass_count": faulty_total,
            "self_healed_count": faulty_healed,
            "self_healing_rate_pct": round(faulty_healed / max(faulty_total, 1) * 100.0, 2),
            "circuit_broken_count": circuit_broken_count,
        },
        "semantic_cache_latency": {
            "measured_queries": len(warm_latencies_ms),
            "avg_cold_pipeline_ms": avg_cold,
            "avg_warm_cache_hit_ms": avg_warm,
            "speedup_factor": speedup,
        },
    }

    report_dir = ROOT / "eval" / "reports"
    report_dir.mkdir(parents=True, exist_ok=True)
    (report_dir / "stage4_e2e_benchmark.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return report


if __name__ == "__main__":
    out = asyncio.run(run_stage4_benchmark())
    print(json.dumps(out, ensure_ascii=False, indent=2))
