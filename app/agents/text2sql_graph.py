from __future__ import annotations

import hashlib
import re
from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph

from app.db.session import DatabaseManager
from app.services.schema_linker import DynamicSchemaLinker
from app.services.sql_guard import SQLAstGuard
from app.services.sql_llm import SQLGenerator


def classify_and_hash_error(error_message: str, source: str) -> tuple[str, str]:
    """Classify SQL/DB error into a diagnostic category and compute a stable signature hash.

    Normalization strips volatile details (line numbers, whitespace) so repeating
    the same root mistake trips the duplicate-error circuit breaker immediately.
    """
    lower = error_message.lower()
    if source == "ast_guard":
        category = "ast_security_blocked"
    elif "no such column" in lower or ("column" in lower and "does not exist" in lower):
        category = "missing_column"
    elif "no such table" in lower or ("relation" in lower and "does not exist" in lower):
        category = "missing_table"
    elif "syntax error" in lower or "near" in lower:
        category = "syntax_error"
    elif "timeout" in lower or "canceling statement" in lower:
        category = "statement_timeout"
    elif "readonly" in lower or "read-only" in lower or "permission denied" in lower:
        category = "readonly_violation"
    else:
        category = "runtime_error"

    normalized = re.sub(r"\s+", " ", lower).strip()
    # Remove volatile line/position numbers for stable error deduplication
    normalized = re.sub(r"line \d+|position \d+", "", normalized)
    signature = f"{category}::{normalized}"
    error_hash = hashlib.sha256(signature.encode("utf-8")).hexdigest()[:16]
    return category, error_hash


class Text2SQLState(TypedDict, total=False):
    # Input
    question: str
    max_retries: int
    top_k_tables: int

    # Stage 2: Dynamic Schema Linking outputs
    linked_tables: list[str]
    linked_ddl: str
    golden_examples: list[dict[str, Any]]
    matched_enums: list[dict[str, str]]
    full_ddl_tokens: int
    linked_ddl_tokens: int
    token_reduction_pct: float

    # Stage 3: Generation, AST Validation, Execution & Self-Healing
    candidate_sql: str
    safe_sql: str | None
    limit_injected: bool
    limit_clamped: bool
    columns: list[str]
    rows: list[dict[str, Any]]
    row_count: int
    execution_ms: float

    # Error parsing & circuit breaker state
    error_source: str | None
    error_message: str | None
    error_category: str | None
    error_hash: str | None
    seen_error_hashes: list[str]
    retry_count: int
    status: str  # succeeded | circuit_broken | max_retries_exceeded | running
    trace: list[dict[str, Any]]


class Text2SQLSelfHealingAgent:
    """LangGraph state machine: Link -> Generate -> AST Validate -> Execute -> Error Parse -> Repair.

    Guardrails:
    - SQLGlot AST static validation before every DB execution
    - Max_Retries=3 hard cap
    - Duplicate error signature hash circuit breaker (stops infinite identical repair loops)
    """

    def __init__(
        self,
        db_manager: DatabaseManager,
        schema_linker: DynamicSchemaLinker,
        sql_guard: SQLAstGuard,
        sql_generator: SQLGenerator,
        target_dialect: str | None = None,
    ) -> None:
        self.db_manager = db_manager
        self.schema_linker = schema_linker
        self.sql_guard = sql_guard
        self.sql_generator = sql_generator
        if target_dialect is not None:
            self.target_dialect = target_dialect
        else:
            url = db_manager.settings.readonly_database_url
            self.target_dialect = "sqlite" if url.startswith("sqlite") else "postgres"
        self.graph = self._compile_graph()

    def _compile_graph(self) -> Any:
        builder: StateGraph = StateGraph(Text2SQLState)

        builder.add_node("link_schema", self._node_link_schema)
        builder.add_node("generate_sql", self._node_generate_sql)
        builder.add_node("validate_sql", self._node_validate_sql)
        builder.add_node("execute_sql", self._node_execute_sql)
        builder.add_node("parse_error", self._node_parse_error)
        builder.add_node("repair_sql", self._node_repair_sql)

        builder.add_edge(START, "link_schema")
        builder.add_edge("link_schema", "generate_sql")
        builder.add_edge("generate_sql", "validate_sql")

        builder.add_conditional_edges(
            "validate_sql",
            self._route_after_validate,
            {"execute_sql": "execute_sql", "parse_error": "parse_error"},
        )
        builder.add_conditional_edges(
            "execute_sql",
            self._route_after_execute,
            {"done": END, "parse_error": "parse_error"},
        )
        builder.add_conditional_edges(
            "parse_error",
            self._route_after_parse_error,
            {"repair_sql": "repair_sql", "stop": END},
        )
        builder.add_edge("repair_sql", "validate_sql")

        return builder.compile()

    async def _node_link_schema(self, state: Text2SQLState) -> dict[str, Any]:
        link_res = self.schema_linker.link(
            question=state["question"],
            top_k_tables=state.get("top_k_tables", 4),
            top_k_golden=2,
            enable_fk_bridge=True,
        )
        trace = list(state.get("trace", []))
        trace.append(
            {
                "node": "link_schema",
                "linked_tables": link_res.linked_tables,
                "token_reduction_pct": link_res.token_reduction_pct,
            }
        )
        return {
            "linked_tables": link_res.linked_tables,
            "linked_ddl": link_res.linked_ddl_context,
            "golden_examples": [
                {
                    "id": g.id,
                    "question": g.question,
                    "tables": g.tables,
                    "sql": g.sql,
                    "score": g.score,
                }
                for g in link_res.golden_sql_examples
            ],
            "matched_enums": [
                {
                    "table": m.table,
                    "column": m.column,
                    "matched_term": m.matched_term,
                    "db_value": m.db_value,
                }
                for m in link_res.matched_enums
            ],
            "full_ddl_tokens": link_res.full_ddl_tokens,
            "linked_ddl_tokens": link_res.linked_ddl_tokens,
            "token_reduction_pct": link_res.token_reduction_pct,
            "trace": trace,
        }

    async def _node_generate_sql(self, state: Text2SQLState) -> dict[str, Any]:
        sql = await self.sql_generator.generate_sql(
            question=state["question"],
            linked_ddl=state["linked_ddl"],
            golden_examples=state.get("golden_examples", []),
        )
        trace = list(state.get("trace", []))
        trace.append({"node": "generate_sql", "attempt": 0, "sql": sql})
        return {"candidate_sql": sql, "trace": trace}

    async def _node_validate_sql(self, state: Text2SQLState) -> dict[str, Any]:
        guard_res = self.sql_guard.validate_and_rewrite(
            state["candidate_sql"],
            target_dialect=self.target_dialect,
        )
        trace = list(state.get("trace", []))
        if guard_res.is_safe and guard_res.safe_sql is not None:
            trace.append(
                {
                    "node": "validate_sql",
                    "ok": True,
                    "limit_injected": guard_res.limit_injected,
                    "limit_clamped": guard_res.limit_clamped,
                }
            )
            return {
                "safe_sql": guard_res.safe_sql,
                "limit_injected": guard_res.limit_injected,
                "limit_clamped": guard_res.limit_clamped,
                "error_source": None,
                "error_message": None,
                "trace": trace,
            }

        trace.append(
            {
                "node": "validate_sql",
                "ok": False,
                "violation_type": guard_res.violation_type,
                "reason": guard_res.reason,
            }
        )
        return {
            "safe_sql": None,
            "error_source": "ast_guard",
            "error_message": guard_res.reason or "AST validation failed",
            "trace": trace,
        }

    async def _node_execute_sql(self, state: Text2SQLState) -> dict[str, Any]:
        safe_sql = state["safe_sql"]
        assert safe_sql is not None
        trace = list(state.get("trace", []))
        try:
            exec_res = await self.db_manager.execute_readonly(safe_sql)
        except Exception as exc:
            err_msg = str(exc)
            trace.append({"node": "execute_sql", "ok": False, "error": err_msg})
            return {
                "error_source": "db_execution",
                "error_message": err_msg,
                "trace": trace,
            }

        trace.append(
            {
                "node": "execute_sql",
                "ok": True,
                "row_count": exec_res.row_count,
                "elapsed_ms": exec_res.elapsed_ms,
            }
        )
        return {
            "columns": exec_res.columns,
            "rows": exec_res.rows,
            "row_count": exec_res.row_count,
            "execution_ms": exec_res.elapsed_ms,
            "error_source": None,
            "error_message": None,
            "status": "succeeded",
            "trace": trace,
        }

    async def _node_parse_error(self, state: Text2SQLState) -> dict[str, Any]:
        err_msg = state.get("error_message") or "Unknown SQL error"
        err_src = state.get("error_source") or "db_execution"
        category, err_hash = classify_and_hash_error(err_msg, err_src)

        seen = list(state.get("seen_error_hashes", []))
        retry_count = state.get("retry_count", 0)
        max_retries = state.get("max_retries", 3)
        trace = list(state.get("trace", []))

        # 1. Duplicate error hash circuit breaker: stop immediately if same root error repeats
        if err_hash in seen:
            trace.append(
                {
                    "node": "parse_error",
                    "category": category,
                    "error_hash": err_hash,
                    "action": "circuit_broken",
                }
            )
            return {
                "error_category": category,
                "error_hash": err_hash,
                "status": "circuit_broken",
                "trace": trace,
            }

        seen.append(err_hash)

        # 2. Max retries cap check
        if retry_count >= max_retries:
            trace.append(
                {
                    "node": "parse_error",
                    "category": category,
                    "error_hash": err_hash,
                    "action": "max_retries_exceeded",
                }
            )
            return {
                "error_category": category,
                "error_hash": err_hash,
                "seen_error_hashes": seen,
                "status": "max_retries_exceeded",
                "trace": trace,
            }

        trace.append(
            {
                "node": "parse_error",
                "category": category,
                "error_hash": err_hash,
                "action": "route_to_repair",
            }
        )
        return {
            "error_category": category,
            "error_hash": err_hash,
            "seen_error_hashes": seen,
            "status": "running",
            "trace": trace,
        }

    async def _node_repair_sql(self, state: Text2SQLState) -> dict[str, Any]:
        next_retry = state.get("retry_count", 0) + 1
        repaired_sql = await self.sql_generator.repair_sql(
            question=state["question"],
            linked_ddl=state["linked_ddl"],
            failed_sql=state["candidate_sql"],
            error_category=state.get("error_category") or "runtime_error",
            error_message=state.get("error_message") or "",
        )
        trace = list(state.get("trace", []))
        trace.append(
            {
                "node": "repair_sql",
                "retry_count": next_retry,
                "repaired_sql": repaired_sql,
            }
        )
        return {
            "retry_count": next_retry,
            "candidate_sql": repaired_sql,
            "trace": trace,
        }

    @staticmethod
    def _route_after_validate(state: Text2SQLState) -> str:
        return "execute_sql" if state.get("safe_sql") else "parse_error"

    @staticmethod
    def _route_after_execute(state: Text2SQLState) -> str:
        return "done" if state.get("status") == "succeeded" else "parse_error"

    @staticmethod
    def _route_after_parse_error(state: Text2SQLState) -> str:
        if state.get("status") in {"circuit_broken", "max_retries_exceeded"}:
            return "stop"
        return "repair_sql"

    async def run(
        self,
        question: str,
        max_retries: int = 3,
        top_k_tables: int = 4,
    ) -> Text2SQLState:
        initial_state: Text2SQLState = {
            "question": question,
            "max_retries": max_retries,
            "top_k_tables": top_k_tables,
            "retry_count": 0,
            "seen_error_hashes": [],
            "status": "running",
            "trace": [],
        }
        return await self.graph.ainvoke(initial_state)
