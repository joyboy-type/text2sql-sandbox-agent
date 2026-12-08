from __future__ import annotations

import asyncio
import json
import tempfile
from pathlib import Path

from app.core.config import Settings
from app.db.session import DatabaseManager
from app.services.schema_catalog import SchemaCatalog
from app.services.schema_linker import DynamicSchemaLinker

ROOT = Path(__file__).resolve().parent.parent

BENCHMARK_QUERIES: list[dict[str, object]] = [
    {
        "id": "q01",
        "question": "统计华东区和华北区已完成订单的总净销售额",
        "gold_tables": ["orders", "customers", "regions"],
    },
    {
        "id": "q02",
        "question": "按支付方式统计支付宝和微信支付的成功交易总额",
        "gold_tables": ["payments"],
    },
    {
        "id": "q03",
        "question": "查询顺丰和京东物流的发货单数与总运费",
        "gold_tables": ["shipments"],
    },
    {
        "id": "q04",
        "question": "统计各退款原因的退款单数和批准退款金额",
        "gold_tables": ["refunds"],
    },
    {
        "id": "q05",
        "question": "计算抖音和小红书营销活动的归因收入与ROI",
        "gold_tables": ["marketing_campaigns", "campaign_attributions"],
    },
    {
        "id": "q06",
        "question": "查询每个商品品类的总销量和销售总额",
        "gold_tables": ["order_items", "products", "categories"],
    },
    {
        "id": "q07",
        "question": "统计VIP和黄金会员客户的平均客单价与总消费额",
        "gold_tables": ["customers", "orders"],
    },
    {
        "id": "q08",
        "question": "统计各销售渠道（App和小程序）的月度订单量与净销售额",
        "gold_tables": ["orders"],
    },
    {
        "id": "q09",
        "question": "统计各商家的商品成本、销售额和毛利润",
        "gold_tables": ["merchants", "products", "order_items"],
    },
    {
        "id": "q10",
        "question": "查询所有已取消订单对应的支付失败记录",
        "gold_tables": ["orders", "payments"],
    },
    {
        "id": "q11",
        "question": "统计上海仓发出的已签收物流单数和平均运费",
        "gold_tables": ["shipments"],
    },
    {
        "id": "q12",
        "question": "查询各客户城市在直播渠道产生的订单金额",
        "gold_tables": ["customers", "orders"],
    },
]


async def run_benchmark() -> dict[str, object]:
    with tempfile.TemporaryDirectory() as tmpdir:
        db_file = Path(tmpdir) / "bench_stage2.sqlite3"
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

        results: list[dict[str, object]] = []
        full_hits = 0
        total_full_tokens = 0
        total_linked_tokens = 0

        for item in BENCHMARK_QUERIES:
            question = str(item["question"])
            gold = set(item["gold_tables"])  # type: ignore[arg-type]
            res = linker.link(question, top_k_tables=4, top_k_golden=2, enable_fk_bridge=True)
            linked_set = set(res.linked_tables)
            hit = gold.issubset(linked_set)
            if hit:
                full_hits += 1
            total_full_tokens += res.full_ddl_tokens
            total_linked_tokens += res.linked_ddl_tokens
            results.append(
                {
                    "id": item["id"],
                    "question": question,
                    "gold_tables": sorted(gold),
                    "linked_tables": res.linked_tables,
                    "exact_table_recall": hit,
                    "full_ddl_tokens": res.full_ddl_tokens,
                    "linked_ddl_tokens": res.linked_ddl_tokens,
                    "token_reduction_pct": res.token_reduction_pct,
                }
            )

        await manager.close()

    n = len(BENCHMARK_QUERIES)
    avg_full = round(total_full_tokens / n, 1)
    avg_linked = round(total_linked_tokens / n, 1)
    avg_reduction = round((1.0 - total_linked_tokens / total_full_tokens) * 100.0, 2)
    recall_pct = round(full_hits / n * 100.0, 2)

    report = {
        "total_queries": n,
        "total_schema_tables": 12,
        "exact_table_recall_count": full_hits,
        "exact_table_recall_pct": recall_pct,
        "avg_full_ddl_tokens": avg_full,
        "avg_linked_ddl_tokens": avg_linked,
        "avg_token_reduction_pct": avg_reduction,
        "details": results,
    }

    report_dir = ROOT / "eval" / "reports"
    report_dir.mkdir(parents=True, exist_ok=True)
    report_path = report_dir / "stage2_schema_linking_report.json"
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return report


if __name__ == "__main__":
    summary = asyncio.run(run_benchmark())
    print(
        f"Stage 2 Benchmark ({summary['total_queries']} queries, 12 tables): "
        f"Exact Table Recall = {summary['exact_table_recall_count']}/{summary['total_queries']} ({summary['exact_table_recall_pct']}%), "
        f"Avg Tokens: {summary['avg_full_ddl_tokens']} -> {summary['avg_linked_ddl_tokens']} "
        f"(Reduction: {summary['avg_token_reduction_pct']}%)"
    )
