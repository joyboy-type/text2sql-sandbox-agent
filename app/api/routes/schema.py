from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from app.services.schema_catalog import SchemaCatalog
from app.services.schema_linker import DynamicSchemaLinker

router = APIRouter(prefix="/api/v1/schema", tags=["schema"])


class TableListResponse(BaseModel):
    table_count: int
    tables: list[str]


class TableSchemaResponse(BaseModel):
    table_name: str
    columns: list[dict[str, Any]]
    primary_key: list[str]
    foreign_keys: list[dict[str, Any]]


class SchemaLinkRequest(BaseModel):
    question: str = Field(..., min_length=2, max_length=1000)
    top_k_tables: int = Field(default=4, ge=1, le=12)
    top_k_golden: int = Field(default=2, ge=0, le=5)
    enable_fk_bridge: bool = Field(default=True)


class SchemaLinkResponse(BaseModel):
    question: str
    linked_tables: list[str]
    table_scores: dict[str, float]
    bridge_tables_added: list[str]
    matched_enums: list[dict[str, str]]
    golden_sql_examples: list[dict[str, Any]]
    full_ddl_tokens: int
    linked_ddl_tokens: int
    token_reduction_pct: float
    linked_ddl_context: str


async def _get_or_build_linker(request: Request) -> DynamicSchemaLinker:
    linker: DynamicSchemaLinker | None = getattr(
        request.app.state, "schema_linker", None
    )
    if linker is None:
        catalog = await SchemaCatalog.build_from_db(request.app.state.db_manager)
        linker = DynamicSchemaLinker(catalog)
        request.app.state.schema_linker = linker
    return linker


@router.get("/tables", response_model=TableListResponse)
async def list_database_tables(request: Request) -> TableListResponse:
    db_manager = request.app.state.db_manager
    tables = await db_manager.list_tables()
    return TableListResponse(table_count=len(tables), tables=tables)


@router.get("/tables/{table_name}", response_model=TableSchemaResponse)
async def get_database_table_schema(
    table_name: str, request: Request
) -> TableSchemaResponse:
    db_manager = request.app.state.db_manager
    tables = await db_manager.list_tables()
    if table_name not in tables:
        raise HTTPException(status_code=404, detail=f"Table '{table_name}' not found")
    schema = await db_manager.get_table_schema(table_name)
    return TableSchemaResponse(**schema)


@router.post("/link", response_model=SchemaLinkResponse)
async def link_schema_for_question(
    payload: SchemaLinkRequest, request: Request
) -> SchemaLinkResponse:
    linker = await _get_or_build_linker(request)
    res = linker.link(
        question=payload.question,
        top_k_tables=payload.top_k_tables,
        top_k_golden=payload.top_k_golden,
        enable_fk_bridge=payload.enable_fk_bridge,
    )
    return SchemaLinkResponse(
        question=res.question,
        linked_tables=res.linked_tables,
        table_scores=res.table_scores,
        bridge_tables_added=res.bridge_tables_added,
        matched_enums=[
            {
                "table": m.table,
                "column": m.column,
                "matched_term": m.matched_term,
                "db_value": m.db_value,
            }
            for m in res.matched_enums
        ],
        golden_sql_examples=[
            {
                "id": g.id,
                "question": g.question,
                "tables": g.tables,
                "sql": g.sql,
                "score": g.score,
            }
            for g in res.golden_sql_examples
        ],
        full_ddl_tokens=res.full_ddl_tokens,
        linked_ddl_tokens=res.linked_ddl_tokens,
        token_reduction_pct=res.token_reduction_pct,
        linked_ddl_context=res.linked_ddl_context,
    )
