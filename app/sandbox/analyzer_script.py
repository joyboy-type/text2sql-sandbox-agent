"""Isolated analytics worker script executed inside the no-network sandbox.

Reads JSON payload from stdin:
  {"question": str, "columns": list[str], "rows": list[dict]}
Outputs JSON to stdout:
  {"summary_stats": dict, "chart_type": str, "echarts_option": dict, "insights": list[str]}
"""

from __future__ import annotations

import json
import math
import sys
from typing import Any


def _is_number(val: Any) -> bool:
    return isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(val)


def _looks_like_time_column(col_name: str, sample_values: list[Any]) -> bool:
    lower = col_name.lower()
    if any(k in lower for k in ("date", "month", "day", "year", "time", "week")):
        return True
    str_vals = [str(v) for v in sample_values if v is not None]
    return bool(str_vals) and all(len(s) >= 7 and s[:4].isdigit() and "-" in s for s in str_vals[:5])


def analyze(payload: dict[str, Any]) -> dict[str, Any]:
    question = str(payload.get("question", "Query Analysis"))
    columns: list[str] = list(payload.get("columns", []))
    rows: list[dict[str, Any]] = list(payload.get("rows", []))

    if not rows or not columns:
        return {
            "summary_stats": {"row_count": 0, "numeric_columns": {}},
            "chart_type": "none",
            "echarts_option": {},
            "insights": ["查询返回空结果集，无法生成统计图表。"],
        }

    # Separate dimension (categorical/time) columns from numeric metric columns
    numeric_cols: list[str] = []
    dimension_cols: list[str] = []
    for col in columns:
        vals = [r.get(col) for r in rows if r.get(col) is not None]
        if vals and all(_is_number(v) for v in vals):
            numeric_cols.append(col)
        else:
            dimension_cols.append(col)

    # Compute descriptive statistics for every numeric column
    numeric_stats: dict[str, dict[str, float]] = {}
    for col in numeric_cols:
        nums = [float(r[col]) for r in rows if _is_number(r.get(col))]
        if not nums:
            continue
        numeric_stats[col] = {
            "count": float(len(nums)),
            "sum": round(sum(nums), 2),
            "mean": round(sum(nums) / len(nums), 2),
            "min": round(min(nums), 2),
            "max": round(max(nums), 2),
        }

    # Build ECharts configuration deterministically
    x_col = dimension_cols[0] if dimension_cols else columns[0]
    y_cols = numeric_cols[:2] if numeric_cols else []
    x_values = [str(r.get(x_col, "")) for r in rows]

    insights: list[str] = [f"共分析 {len(rows)} 条聚合结果记录。"]
    chart_type = "none"
    echarts_option: dict[str, Any] = {}

    if y_cols:
        is_time = _looks_like_time_column(x_col, [r.get(x_col) for r in rows])
        chart_type = "line" if is_time else "bar"

        series = [
            {
                "name": y_col,
                "type": chart_type,
                "smooth": is_time,
                "data": [
                    round(float(r[y_col]), 2) if _is_number(r.get(y_col)) else 0.0
                    for r in rows
                ],
            }
            for y_col in y_cols
        ]
        echarts_option = {
            "title": {"text": question[:40], "left": "center"},
            "tooltip": {"trigger": "axis"},
            "legend": {"top": "bottom", "data": y_cols},
            "xAxis": {"type": "category", "data": x_values},
            "yAxis": {"type": "value"},
            "series": series,
        }

        primary_y = y_cols[0]
        ranked = sorted(
            rows,
            key=lambda r: float(r[primary_y]) if _is_number(r.get(primary_y)) else -1e18,
            reverse=True,
        )
        top_row = ranked[0]
        stats = numeric_stats[primary_y]
        insights.append(
            f"核心指标 `{primary_y}` 合计 {stats['sum']}，均值 {stats['mean']}，"
            f"最高项为 `{top_row.get(x_col)}`（{top_row.get(primary_y)}）。"
        )

    return {
        "summary_stats": {
            "row_count": len(rows),
            "numeric_columns": numeric_stats,
        },
        "chart_type": chart_type,
        "echarts_option": echarts_option,
        "insights": insights,
    }


def main() -> None:
    raw = sys.stdin.read()
    payload = json.loads(raw) if raw.strip() else {}
    output = analyze(payload)
    sys.stdout.write(json.dumps(output, ensure_ascii=False))


if __name__ == "__main__":
    main()
