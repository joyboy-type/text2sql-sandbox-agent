from __future__ import annotations

from app.sandbox.docker_runner import DockerPythonSandbox


def test_docker_sandbox_command_enforces_hard_isolation_flags():
    sandbox = DockerPythonSandbox(memory_limit="256m", cpu_limit="0.5", pids_limit=64)
    cmd = sandbox.build_docker_command()
    joined = " ".join(cmd)

    assert "--network none" in joined
    assert "--read-only" in joined
    assert "--memory 256m" in joined
    assert "--cpus 0.5" in joined
    assert "--pids-limit 64" in joined
    assert "--security-opt no-new-privileges:true" in joined
    assert "python -I" in joined


async def test_sandbox_generates_bar_echarts_and_stats():
    sandbox = DockerPythonSandbox(prefer_docker=False)
    rows = [
        {"region_name": "East China", "completed_orders": 3, "total_net_revenue": 17397.0},
        {"region_name": "North China", "completed_orders": 2, "total_net_revenue": 8347.0},
        {"region_name": "South China", "completed_orders": 1, "total_net_revenue": 1700.0},
    ]
    res = await sandbox.analyze_rows(
        question="各大区已完成订单净销售额对比",
        columns=["region_name", "completed_orders", "total_net_revenue"],
        rows=rows,
    )
    assert res.ok is True
    assert res.chart_type == "bar"
    assert res.summary_stats["row_count"] == 3
    assert res.summary_stats["numeric_columns"]["total_net_revenue"]["sum"] == 27444.0
    assert res.echarts_option["xAxis"]["data"] == ["East China", "North China", "South China"]
    assert len(res.echarts_option["series"]) == 2
    assert any("East China" in ins for ins in res.insights)


async def test_sandbox_generates_line_chart_for_time_series():
    sandbox = DockerPythonSandbox(prefer_docker=False)
    rows = [
        {"order_month": "2026-01", "net_revenue": 9397.0},
        {"order_month": "2026-02", "net_revenue": 7499.0},
        {"order_month": "2026-03", "net_revenue": 8597.0},
    ]
    res = await sandbox.analyze_rows(
        question="月度净销售额趋势",
        columns=["order_month", "net_revenue"],
        rows=rows,
    )
    assert res.ok is True
    assert res.chart_type == "line"
    assert res.echarts_option["series"][0]["type"] == "line"
    assert res.echarts_option["series"][0]["smooth"] is True
