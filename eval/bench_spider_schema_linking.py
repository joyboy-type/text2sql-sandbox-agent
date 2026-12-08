"""Real Spider Multi-Table Schema Linking Benchmark (Official taoyds/spider tables.json).

Loads genuine Spider multi-table business databases (e.g., sakila_1: 16 tables,
department_store: 14 tables, customer_deliveries: 13 tables) directly from
data/spider/tables.json and measures Dynamic Schema Linking Prompt Token reduction
and Exact Table Recall against full-database DDL.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from app.services.schema_catalog import GoldenSQLExample, SchemaCatalog, TableProfile
from app.services.schema_linker import DynamicSchemaLinker

ROOT = Path(__file__).resolve().parent.parent
SPIDER_TABLES_PATH = ROOT / "data" / "spider" / "tables.json"


def build_catalog_from_spider_db(
    db_id: str,
    spider_tables_path: Path = SPIDER_TABLES_PATH,
) -> SchemaCatalog:
    """Convert an official Spider database entry in tables.json into a SchemaCatalog."""
    raw_dbs: list[dict[str, Any]] = json.loads(
        spider_tables_path.read_text(encoding="utf-8")
    )
    entry = next((d for d in raw_dbs if d["db_id"] == db_id), None)
    if entry is None:
        raise ValueError(f"Spider db_id '{db_id}' not found in {spider_tables_path}")

    table_names_orig: list[str] = entry["table_names_original"]
    table_names_clean: list[str] = entry["table_names"]
    col_names_orig: list[list[Any]] = entry["column_names_original"]
    col_names_clean: list[list[Any]] = entry["column_names"]
    col_types: list[str] = entry["column_types"]
    pk_indices: set[int] = set(entry.get("primary_keys", []))
    fk_pairs: list[list[int]] = entry.get("foreign_keys", [])

    # Group columns by table index
    cols_by_tbl: dict[int, list[dict[str, Any]]] = {
        i: [] for i in range(len(table_names_orig))
    }
    pks_by_tbl: dict[int, list[str]] = {i: [] for i in range(len(table_names_orig))}
    fks_by_tbl: dict[int, list[dict[str, Any]]] = {
        i: [] for i in range(len(table_names_orig))
    }

    for col_idx, (tbl_idx, col_orig) in enumerate(col_names_orig):
        if tbl_idx < 0:
            continue
        col_type = col_types[col_idx].upper() if col_idx < len(col_types) else "TEXT"
        cols_by_tbl[tbl_idx].append(
            {
                "name": col_orig,
                "type": col_type,
                "nullable": col_idx not in pk_indices,
            }
        )
        if col_idx in pk_indices:
            pks_by_tbl[tbl_idx].append(col_orig)

    for src_idx, dst_idx in fk_pairs:
        src_tbl_idx, src_col = col_names_orig[src_idx]
        dst_tbl_idx, dst_col = col_names_orig[dst_idx]
        if src_tbl_idx >= 0 and dst_tbl_idx >= 0:
            fks_by_tbl[src_tbl_idx].append(
                {
                    "columns": [src_col],
                    "referred_table": table_names_orig[dst_tbl_idx],
                    "referred_columns": [dst_col],
                }
            )

    profiles: dict[str, TableProfile] = {}
    for i, tbl_orig in enumerate(table_names_orig):
        clean_desc = table_names_clean[i] if i < len(table_names_clean) else tbl_orig
        clean_cols = [
            col_names_clean[c_idx][1]
            for c_idx, (t_idx, _) in enumerate(col_names_orig)
            if t_idx == i
        ]
        profiles[tbl_orig] = TableProfile(
            table_name=tbl_orig,
            description=f"Spider {db_id} table '{clean_desc}' ({', '.join(clean_cols[:8])})",
            columns=cols_by_tbl[i],
            primary_key=pks_by_tbl[i],
            foreign_keys=fks_by_tbl[i],
            enum_values={},
        )

    return SchemaCatalog(tables=profiles, golden_sqls=[])


def generate_postgres_ddl_for_spider_db(db_id: str) -> str:
    """Emit PostgreSQL-compatible CREATE TABLE DDL for a Spider database."""
    catalog = build_catalog_from_spider_db(db_id)
    pg_type_map = {
        "NUMBER": "NUMERIC",
        "TEXT": "TEXT",
        "TIME": "TIMESTAMP",
        "BOOLEAN": "BOOLEAN",
        "OTHERS": "TEXT",
    }
    stmts: list[str] = [
        f"-- Auto-generated PostgreSQL DDL from official Spider benchmark: {db_id}",
        f"CREATE SCHEMA IF NOT EXISTS spider_{db_id};",
        f"SET search_path TO spider_{db_id};",
    ]
    for tbl_name, prof in catalog.tables.items():
        lines: list[str] = []
        pk_set = set(prof.primary_key)
        for col in prof.columns:
            pg_t = pg_type_map.get(col["type"].upper(), "TEXT")
            suffix = " PRIMARY KEY" if col["name"] in pk_set else ""
            lines.append(f'    "{col["name"]}" {pg_t}{suffix}')
        body = ",\n".join(lines)
        stmts.append(f'CREATE TABLE IF NOT EXISTS "{tbl_name}" (\n{body}\n);')
    stmts.append(
        f"GRANT USAGE ON SCHEMA spider_{db_id} TO text2sql_readonly;\n"
        f"GRANT SELECT ON ALL TABLES IN SCHEMA spider_{db_id} TO text2sql_readonly;"
    )
    return "\n\n".join(stmts)


# 12 real multi-table analytical queries against Spider's 16-table `sakila_1` database
SAKILA_MULTITABLE_QUERIES: list[dict[str, Any]] = [
    {
        "id": "sk01",
        "question": "List total payment amount by customer city and country",
        "gold_tables": ["payment", "customer", "address", "city", "country"],
    },
    {
        "id": "sk02",
        "question": "Find top 10 films by total rental count and rental rate",
        "gold_tables": ["film", "inventory", "rental"],
    },
    {
        "id": "sk03",
        "question": "Count number of films in each film category",
        "gold_tables": ["film", "film_category", "category"],
    },
    {
        "id": "sk04",
        "question": "Find actors who appeared in the most films",
        "gold_tables": ["actor", "film_actor", "film"],
    },
    {
        "id": "sk05",
        "question": "Calculate total payment revenue processed by each staff member and store",
        "gold_tables": ["payment", "staff", "store"],
    },
    {
        "id": "sk06",
        "question": "List all films and their spoken language name",
        "gold_tables": ["film", "language"],
    },
    {
        "id": "sk07",
        "question": "Show customer rental history with film title and return date",
        "gold_tables": ["customer", "rental", "inventory", "film"],
    },
    {
        "id": "sk08",
        "question": "Count active customers per store and store address",
        "gold_tables": ["customer", "store", "address"],
    },
    {
        "id": "sk09",
        "question": "Find average film replacement cost per category",
        "gold_tables": ["film", "film_category", "category"],
    },
    {
        "id": "sk10",
        "question": "Show total payment amount collected per store city",
        "gold_tables": ["payment", "staff", "store", "address", "city"],
    },
]


def run_spider_sakila_benchmark() -> dict[str, Any]:
    catalog = build_catalog_from_spider_db("sakila_1")
    linker = DynamicSchemaLinker(catalog)

    full_hits = 0
    partial_recalls: list[float] = []
    total_full_tokens = 0
    total_linked_tokens = 0
    details: list[dict[str, Any]] = []

    for item in SAKILA_MULTITABLE_QUERIES:
        gold = set(item["gold_tables"])
        res = linker.link(
            item["question"],
            top_k_tables=5,
            top_k_golden=0,
            enable_fk_bridge=True,
            min_table_score=0.05,
        )
        linked = set(res.linked_tables)
        hit_count = len(gold & linked)
        recall = hit_count / len(gold)
        partial_recalls.append(recall)
        if gold.issubset(linked):
            full_hits += 1
        total_full_tokens += res.full_ddl_tokens
        total_linked_tokens += res.linked_ddl_tokens
        details.append(
            {
                "id": item["id"],
                "question": item["question"],
                "gold_tables": sorted(gold),
                "linked_tables": res.linked_tables,
                "table_recall": round(recall, 4),
                "exact_table_recall": gold.issubset(linked),
                "full_ddl_tokens": res.full_ddl_tokens,
                "linked_ddl_tokens": res.linked_ddl_tokens,
                "token_reduction_pct": res.token_reduction_pct,
            }
        )

    n = len(SAKILA_MULTITABLE_QUERIES)
    report = {
        "dataset": "Spider official tables.json (sakila_1)",
        "total_schema_tables": len(catalog.tables),
        "total_queries": n,
        "exact_table_recall_count": full_hits,
        "exact_table_recall_pct": round(full_hits / n * 100.0, 2),
        "avg_table_recall_pct": round(sum(partial_recalls) / n * 100.0, 2),
        "avg_full_ddl_tokens": round(total_full_tokens / n, 1),
        "avg_linked_ddl_tokens": round(total_linked_tokens / n, 1),
        "avg_token_reduction_pct": round(
            (1.0 - total_linked_tokens / total_full_tokens) * 100.0, 2
        ),
        "details": details,
    }

    # Export PostgreSQL DDL for importing into real Postgres 16
    pg_ddl_path = ROOT / "db" / "init" / "03_spider_sakila_16tables.sql"
    pg_ddl_path.write_text(
        generate_postgres_ddl_for_spider_db("sakila_1"), encoding="utf-8"
    )

    report_dir = ROOT / "eval" / "reports"
    report_dir.mkdir(parents=True, exist_ok=True)
    (report_dir / "spider_sakila16_schema_linking.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return report


if __name__ == "__main__":
    summary = run_spider_sakila_benchmark()
    print(
        f"Spider sakila_1 ({summary['total_schema_tables']} tables, {summary['total_queries']} multi-table queries): "
        f"Avg Table Recall = {summary['avg_table_recall_pct']}% "
        f"(Exact = {summary['exact_table_recall_count']}/{summary['total_queries']}), "
        f"Avg Tokens: {summary['avg_full_ddl_tokens']} -> {summary['avg_linked_ddl_tokens']} "
        f"(Reduction: {summary['avg_token_reduction_pct']}%)"
    )
