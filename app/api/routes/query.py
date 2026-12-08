from __future__ import annotations

import time
from typing import Any

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field

from app.agents.text2sql_graph import Text2SQLSelfHealingAgent
from app.sandbox.docker_runner import DockerPythonSandbox
from app.services.schema_catalog import SchemaCatalog
from app.services.schema_linker import DynamicSchemaLinker
from app.services.semantic_cache import RedisSemanticCache
from app.services.sql_guard import SQLAstGuard
from app.services.sql_llm import (
    HeuristicFallbackSQLGenerator,
    OpenAICompatibleSQLGenerator,
    SQLGenerator,
)

router = APIRouter(prefix="/api/v1/query", tags=["query"])


class Text2SQLRequest(BaseModel):
    question: str = Field(..., min_length=2, max_length=1000)
    top_k_tables: int = Field(default=4, ge=1, le=12)
    max_retries: int = Field(default=3, ge=0, le=5)


class Text2SQLResponse(BaseModel):
    status: str
    question: str
    linked_tables: list[str]
    token_reduction_pct: float
    safe_sql: str | None
    limit_injected: bool
    retry_count: int
    columns: list[str]
    rows: list[dict[str, Any]]
    row_count: int
    execution_ms: float
    error_category: str | None = None
    error_message: str | None = None
    trace: list[dict[str, Any]]


async def _get_or_build_agent(request: Request) -> Text2SQLSelfHealingAgent:
    agent: Text2SQLSelfHealingAgent | None = getattr(
        request.app.state, "text2sql_agent", None
    )
    if agent is not None:
        return agent

    settings = request.app.state.settings
    db_manager = request.app.state.db_manager

    linker: DynamicSchemaLinker | None = getattr(
        request.app.state, "schema_linker", None
    )
    if linker is None:
        catalog = await SchemaCatalog.build_from_db(db_manager)
        linker = DynamicSchemaLinker(catalog)
        request.app.state.schema_linker = linker

    guard = SQLAstGuard(
        default_limit=settings.sql_default_limit,
        max_limit=settings.sql_max_limit,
        dialect="postgres",
    )

    generator: SQLGenerator | None = getattr(request.app.state, "sql_generator", None)
    if generator is None:
        if settings.llm_api_base_url and settings.llm_api_key:
            generator = OpenAICompatibleSQLGenerator(
                base_url=settings.llm_api_base_url,
                api_key=settings.llm_api_key,
                model=settings.llm_model,
            )
        else:
            generator = HeuristicFallbackSQLGenerator()

    agent = Text2SQLSelfHealingAgent(
        db_manager=db_manager,
        schema_linker=linker,
        sql_guard=guard,
        sql_generator=generator,
    )
    request.app.state.text2sql_agent = agent
    return agent


@router.post("/sql", response_model=Text2SQLResponse)
async def run_text2sql_query(
    payload: Text2SQLRequest, request: Request
) -> Text2SQLResponse:
    agent = await _get_or_build_agent(request)
    res = await agent.run(
        question=payload.question,
        max_retries=payload.max_retries,
        top_k_tables=payload.top_k_tables,
    )
    return Text2SQLResponse(
        status=res.get("status", "failed"),
        question=payload.question,
        linked_tables=res.get("linked_tables", []),
        token_reduction_pct=res.get("token_reduction_pct", 0.0),
        safe_sql=res.get("safe_sql"),
        limit_injected=bool(res.get("limit_injected", False)),
        retry_count=int(res.get("retry_count", 0)),
        columns=res.get("columns", []),
        rows=res.get("rows", []),
        row_count=int(res.get("row_count", 0)),
        execution_ms=float(res.get("execution_ms", 0.0)),
        error_category=res.get("error_category"),
        error_message=res.get("error_message"),
        trace=res.get("trace", []),
    )


class AnalyzeRequest(BaseModel):
    question: str = Field(..., min_length=2, max_length=1000)
    top_k_tables: int = Field(default=4, ge=1, le=12)
    max_retries: int = Field(default=3, ge=0, le=5)
    use_cache: bool = Field(default=True)
    run_sandbox: bool = Field(default=True)


class AnalyzeResponse(BaseModel):
    status: str
    question: str
    cache_hit: bool
    cache_similarity: float
    cache_backend: str
    total_latency_ms: float
    linked_tables: list[str]
    token_reduction_pct: float
    safe_sql: str | None
    retry_count: int
    columns: list[str]
    rows: list[dict[str, Any]]
    row_count: int
    sandbox_mode: str | None = None
    summary_stats: dict[str, Any] = Field(default_factory=dict)
    chart_type: str = "none"
    echarts_option: dict[str, Any] = Field(default_factory=dict)
    insights: list[str] = Field(default_factory=list)
    error_category: str | None = None
    error_message: str | None = None


def _get_or_build_cache(request: Request) -> RedisSemanticCache:
    cache: RedisSemanticCache | None = getattr(
        request.app.state, "semantic_cache", None
    )
    if cache is None:
        settings = request.app.state.settings
        cache = RedisSemanticCache(
            redis_url=settings.redis_url,
            similarity_threshold=0.80,
            ttl_seconds=3600,
        )
        request.app.state.semantic_cache = cache
    return cache


def _get_or_build_sandbox(request: Request) -> DockerPythonSandbox:
    sandbox: DockerPythonSandbox | None = getattr(request.app.state, "sandbox", None)
    if sandbox is None:
        sandbox = DockerPythonSandbox()
        request.app.state.sandbox = sandbox
    return sandbox


@router.post("/analyze", response_model=AnalyzeResponse)
async def analyze_natural_language_query(
    payload: AnalyzeRequest, request: Request
) -> AnalyzeResponse:
    """Full pipeline: Semantic Cache -> Schema Linking -> Self-Healing SQL -> Sandbox ECharts."""
    t0 = time.perf_counter()
    cache = _get_or_build_cache(request)

    # 1. Semantic cache lookup
    if payload.use_cache:
        lookup = await cache.get(payload.question)
        if lookup.hit and lookup.payload is not None:
            total_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            cached = dict(lookup.payload)
            cached.update(
                {
                    "question": payload.question,
                    "cache_hit": True,
                    "cache_similarity": lookup.similarity,
                    "cache_backend": lookup.backend,
                    "total_latency_ms": total_ms,
                }
            )
            return AnalyzeResponse(**cached)

    # 2. Run LangGraph Text2SQL self-healing pipeline
    agent = await _get_or_build_agent(request)
    res = await agent.run(
        question=payload.question,
        max_retries=payload.max_retries,
        top_k_tables=payload.top_k_tables,
    )

    # 3. Run restricted Python/Docker analytics sandbox for stats & ECharts JSON
    sandbox_mode: str | None = None
    summary_stats: dict[str, Any] = {}
    chart_type = "none"
    echarts_option: dict[str, Any] = {}
    insights: list[str] = []

    if res.get("status") == "succeeded" and payload.run_sandbox:
        sandbox = _get_or_build_sandbox(request)
        sb_res = await sandbox.analyze_rows(
            question=payload.question,
            columns=res.get("columns", []),
            rows=res.get("rows", []),
        )
        sandbox_mode = sb_res.execution_mode
        if sb_res.ok:
            summary_stats = sb_res.summary_stats
            chart_type = sb_res.chart_type
            echarts_option = sb_res.echarts_option
            insights = sb_res.insights

    total_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    response_body = AnalyzeResponse(
        status=res.get("status", "failed"),
        question=payload.question,
        cache_hit=False,
        cache_similarity=0.0,
        cache_backend=cache._backend,
        total_latency_ms=total_ms,
        linked_tables=res.get("linked_tables", []),
        token_reduction_pct=res.get("token_reduction_pct", 0.0),
        safe_sql=res.get("safe_sql"),
        retry_count=int(res.get("retry_count", 0)),
        columns=res.get("columns", []),
        rows=res.get("rows", []),
        row_count=int(res.get("row_count", 0)),
        sandbox_mode=sandbox_mode,
        summary_stats=summary_stats,
        chart_type=chart_type,
        echarts_option=echarts_option,
        insights=insights,
        error_category=res.get("error_category"),
        error_message=res.get("error_message"),
    )

    # 4. Write succeeded result back to semantic cache
    if payload.use_cache and response_body.status == "succeeded":
        backend = await cache.set(payload.question, response_body.model_dump())
        response_body.cache_backend = backend

    return response_body
