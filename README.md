# High-Reliability Text2SQL & Restricted Sandbox Analytics Agent

> 面向复杂多表业务数据库的高可靠自然语言数据分析后端服务：`Python + FastAPI + LangGraph + SQLGlot + PostgreSQL + Redis + Docker`。

[![Python 3.12](https://img.shields.io/badge/Python-3.12-blue.svg)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-8002-009688.svg)](https://fastapi.tiangolo.com/)
[![PostgreSQL](https://img.shields.io/badge/PostgreSQL-5432%20ReadOnly-336791.svg)](https://www.postgresql.org/)
[![Redis](https://img.shields.io/badge/Redis-db1%20Semantic%20Cache-DC382D.svg)](https://redis.io/)
[![Tests](https://img.shields.io/badge/pytest-74%20passed-brightgreen.svg)](#实测评测指标均可一键复现)

---

## 系统架构图

```mermaid
flowchart LR
    U["User Natural Language Query"] --> API["FastAPI Gateway :8002"]
    API --> CACHE{"Redis db1 Semantic Cache"}
    CACHE -- "Hit (Sim >= 0.80)" --> RESP["JSON Response + ECharts"]
    CACHE -- "Miss" --> LINK["Dynamic Schema Linker (Top-K DDL + Enum + Golden SQL + FK Bridge)"]
    LINK --> GEN["Async LLM SQL Generator"]
    GEN --> GUARD{"SQLGlot AST Security Guard (Block Writes + Inject LIMIT)"}
    GUARD -- "Safe SQL" --> DB[("PostgreSQL :5432 (text2sql_readonly + 10s timeout)")]
    GUARD -- "Blocked" --> PARSE["Error Parser + SHA-256 Hash Circuit Breaker"]
    DB -- "DB Error" --> PARSE
    PARSE -- "Duplicate Hash / Retries >= 3" --> FAIL["Safe Fail + Trace"]
    PARSE -- "Repairable (Max_Retries=3)" --> REPAIR["Targeted SQL Repair Node"]
    REPAIR --> GUARD
    DB -- "Rows" --> SB["No-Network Docker Python Sandbox (--network none / --read-only / 256MB)"]
    SB --> WRITE["Write-Back to Redis db1 Cache"]
    WRITE --> RESP
```

---

## 核心工程特性

1. **动态 Schema Linking 与 Prompt 瘦身**（[app/services/schema_linker.py](app/services/schema_linker.py)）
   - 自动自省 12 张 BI 关联表 DDL 并挖掘低基数枚举值字典（如 `orders.order_status`、`regions.region_name`），内置中英业务同义词对齐（如 `华东 -> East China`、`支付宝 -> Alipay`）。
   - 结合表向量召回、Golden SQL Few-Shot 投票、相关性阈值截断（`min_table_score`）与 **1-Hop 外键桥接扩展（FK Bridge）**，避免多表 JOIN 漏掉中间表。
2. **纵深防御 SQL 安全体系**（[app/services/sql_guard.py](app/services/sql_guard.py) + [db/init/02_readonly_user.sql](db/init/02_readonly_user.sql)）
   - **第一层（静态 AST）**：基于 `SQLGlot` 递归遍历整棵语法树，100% 拦截 `DROP/DELETE/UPDATE/INSERT/ALTER/TRUNCATE/CREATE`、多语句注入（`; DROP ...`）、CTE 隐蔽写操作（`WITH d AS (DELETE ...) SELECT * FROM d`）及系统表访问，并自动注入 `LIMIT 200`（超限 `LIMIT` 夹紧至 `1000`）。
   - **第二层（引擎只读）**：PostgreSQL 独立 `text2sql_readonly` 账号强制 `default_transaction_read_only = on` 与 `statement_timeout = 10s`。
3. **LangGraph 闭环自愈状态机**（[app/agents/text2sql_graph.py](app/agents/text2sql_graph.py)）
   - `Link → Generate → AST Validate → Execute → Error Parse → Targeted Repair → AST Validate`。
   - 对错误类型与归一化错误信息计算 SHA-256 签名：**重复错误立即熔断（`circuit_broken`）**，叠加 **`Max_Retries=3`** 硬上限，杜绝 Agent 死循环空烧 Token。
4. **无网受限分析沙箱 & Redis db1 语义缓存**（[app/sandbox/docker_runner.py](app/sandbox/docker_runner.py) + [app/services/semantic_cache.py](app/services/semantic_cache.py)）
   - 查询结果送入 `--network none --read-only --memory 256m --cpus 0.5 --pids-limit 64 --security-opt no-new-privileges:true` 的隔离 Python 沙箱，确定性生成描述统计与前端可直接渲染的 **ECharts Option JSON**。
   - 高频相似问数命中 `Redis db1` 向量语义缓存毫秒级直出（本地无 Redis/Docker 时支持无缝降级运行全套测试）。

---

## 端口与环境约定

| 服务 | 固定端口 / DB | 说明 |
|---|---|---|
| FastAPI | `8002` | REST API 入口（`/health`, `/api/v1/schema/*`, `/api/v1/query/*`） |
| PostgreSQL 16 | `5432` | 自动初始化 12 张电商 BI 关联表 + `text2sql_readonly` 只读角色 |
| Redis 7 | `6379` (`db1`) | 向量语义缓存专用库，避免与默认 `db0` 服务冲突 |

---

## 快速启动

### 方式一：一键 Docker Compose（生产完整栈）
```bash
cp .env.example .env
docker compose up --build -d
curl http://localhost:8002/health
```

### 方式二：本地虚拟环境开发与测试
```bash
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"
.venv/bin/pytest -v
```

### 核心 API 接口
- `GET /health`：服务健康检查、端口配置与只读数据库探活
- `GET /api/v1/schema/tables` & `GET /api/v1/schema/tables/{table_name}`：只读库表结构自省
- `POST /api/v1/schema/link`：动态 Schema Linking（返回 Top-K 表、枚举映射、Golden SQL 与 Token 降幅）
- `POST /api/v1/query/sql`：执行 Text2SQL + AST 审计 + LangGraph 自愈闭环
- `POST /api/v1/query/analyze`：全链路分析（语义缓存 → 自愈 Text2SQL → 受限沙箱统计与 ECharts JSON）

---

## 真实开源大模型（Qwen3-8B）3 组消融评测（32 条多表查询 × 28 张表）

在远程 RTX 4090 上使用真实开源模型 **`Qwen/Qwen3-8B`**（`bfloat16`，贪心解码，跨 12 张 BI 业务表 + 16 张官方 Spider `sakila_1` 干扰/关联表共 **28 表**，覆盖 2–5 表 JOIN、`GROUP BY + HAVING`、`LEFT JOIN`、窗口函数与子查询），实测结果落盘于 [eval/reports/real_llm_ex_ablation.json](eval/reports/real_llm_ex_ablation.json)：

| 消融实验组（`Qwen/Qwen3-8B`，28 表 / 32 条多表查询） | 平均 Prompt Tokens | Token 降幅 | 执行准确率（EX） | 相对基线提升 |
|---|---:|---:|---:|---:|
| **(a) 基线：全量 28 表 DDL 单次生成** | `2578.3` | — | **46.88%**（15/32） | — |
| **(b) + 动态 Schema Linking（Top-K DDL + 枚举对齐 + Golden SQL + FK 桥接）** | `974.0` | **-62.22%** | **65.62%**（21/32） | **+18.75 pp** |
| **(c) 完整版：+ SQLGlot AST 安全网关 + LangGraph 自愈状态机** | `974.0` | **-62.22%** | **68.75%**（22/32） | **+21.88 pp** |

> 典型真实自愈案例（`sk08`）：`Qwen3-8B` 首轮将 `cty.city` 误写为 `c.city` 导致执行报错 `no such column: c.city`；状态机捕获后归类为 `missing_column` 并计算哈希 `2acf5271b47d78b2`，交由 `repair_sql` 节点 1 轮修正为 `cty.city`，回流 `validate_sql` 自动注入 `LIMIT 200` 后执行通过（`EX = 1`，首次执行报错自动修复率 **100% (1/1)**）。

---

## 实测评测指标（均可一键复现）

| 评测维度 | 评测脚本 / 报告 | 真实环境实测结果 |
|---|---|---|
| **真实 PostgreSQL 16 只读库（28 张表）** | [eval/bench_live_pg_redis.py](eval/bench_live_pg_redis.py) | `PostgreSQL 16.16` 实测：`public` 12 张 BI 表 + `spider_sakila_1` 16 张 Spider 公开表共 **28 表**，`text2sql_readonly` 强制 `default_transaction_read_only = on` + `statement_timeout = 10s` |
| **动态 Schema Linking（纯 DDL Token 降幅）** | [eval/bench_schema_linking.py](eval/bench_schema_linking.py) / [eval/bench_spider_schema_linking.py](eval/bench_spider_schema_linking.py) | 12 表 BI 库：`1911.0 → 524.2 tokens`（**降幅 72.57%**，Recall **100%**）；Spider `sakila_1` 16 表：`1279.0 → 430.8 tokens`（**降幅 66.32%**，Avg Recall **93.33%**） |
| **SQLGlot AST 静态安全拦截率** | [tests/test_redteam_security_and_cache.py](tests/test_redteam_security_and_cache.py) | 22 类攻击（写操作/多语句/注释混淆/CTE 删除/`pg_sleep`/`pg_read_file`/`dblink`/`lo_import`/`COPY TO PROGRAM`）**22/22 (100.0%) 拦截** |
| **真实 Redis db1 语义缓存与防串数据** | [eval/bench_live_pg_redis.py](eval/bench_live_pg_redis.py) | 真库+沙箱冷查询 `29.28 ms` → 真 Redis `db1` 语义命中 **`0.20 ms`**（**148.3× 加速**）；`2025 vs 2026` / `华东 vs 华北` / `销售额 vs 退款额` 等 6 类槽位对抗 **100% 防误命中** |
| **无网受限分析沙箱攻防实测** | [eval/reports/wp_linux_sandbox_verify.json](eval/reports/wp_linux_sandbox_verify.json) | 3 级沙箱架构（Docker SDK → Linux 内核 `unshare --user --net` + `RLIMIT_AS/CPU` → 本地隔离进程）；在 Ubuntu 22.04 服务器实测：**ECharts 正常产出、外网连接拦截、死循环 SIGKILL(-9) 强杀、300MB 内存炸弹触发 MemoryError 100% 通过** |
| **自动化回归测试** | `.venv/bin/pytest -v` | **本机 74 passed + 服务器内核无网沙箱 4 项攻防全绿**（覆盖真 Postgres 16 + 真 Redis `db1` + 33 项红队对抗；在含 Docker daemon 机器上可一键跑满 `75/75`） |

```bash
# 1. 复现 Spider 16 表公开基准 Schema Linking 评测
.venv/bin/python eval/bench_spider_schema_linking.py

# 2. 复现真实 PostgreSQL 16 + 真实 Redis db1 联调与日志采集
.venv/bin/python eval/bench_live_pg_redis.py

# 3. 复现真实 Qwen3-8B 3 组消融评测（需单卡 GPU）
CUDA_VISIBLE_DEVICES=0 python eval/bench_real_llm_ablation.py

# 4. 在含 Docker 守护进程的机器上跑满 75/75（含真实 --network none / OOM 容器联调）
docker pull python:3.12-slim && .venv/bin/pytest -v
```

---

## 项目目录结构

```text
├── app/
│   ├── main.py                    # FastAPI 应用工厂与路由注册 (:8002)
│   ├── core/config.py             # Pydantic Settings（固定端口与超时/限流配置）
│   ├── db/session.py              # 管理员引擎与只读引擎分离封装
│   ├── data/golden_sql.json       # 多表业务 Golden SQL 知识库
│   ├── services/
│   │   ├── schema_catalog.py      # 多表 DDL 自省与低基数枚举字典挖掘
│   │   ├── schema_linker.py       # 向量召回 + 枚举对齐 + 1-Hop FK 桥接 + Token 统计
│   │   ├── sql_guard.py           # SQLGlot AST 静态安全网关 + 自动补/限 LIMIT
│   │   ├── sql_llm.py             # 异步 OpenAI/vLLM SQL 生成与修复适配器
│   │   └── semantic_cache.py      # Redis db1 向量语义缓存
│   ├── agents/text2sql_graph.py   # LangGraph 自愈状态机 + 重复错误哈希熔断
│   ├── sandbox/
│   │   ├── docker_runner.py       # 无网受限 Docker Python 沙箱调度器
│   │   └── analyzer_script.py     # 统计摘要与 ECharts Option JSON 确定性生成器
│   └── api/routes/                # health / schema / query 路由
├── db/init/                       # PostgreSQL 12 表初始化与 text2sql_readonly 只读账号脚本
├── eval/                          # Schema Linking 与 E2E 评测脚本及 JSON 报告
├── docs/
│   ├── 项目理解与面试速通.md        # 逐模块原理、真实日志案例、控坑版简历 STAR 话术
│   └── 核心代码走读清单.md          # 7 个最核心函数/类逐行走读指南（面试前 20 分钟速通）
├── tests/                         # 39 项异步单元与集成测试
├── Dockerfile
└── docker-compose.yml
```
