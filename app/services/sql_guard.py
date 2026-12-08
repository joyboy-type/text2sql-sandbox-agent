from __future__ import annotations

import re
from dataclasses import dataclass, field

import sqlglot
from sqlglot import exp
from sqlglot.errors import ParseError

# Disallowed AST node types anywhere in the query tree (including inside CTEs/subqueries)
FORBIDDEN_AST_NODES: tuple[type[exp.Expression], ...] = (
    exp.Insert,
    exp.Update,
    exp.Delete,
    exp.Drop,
    exp.Alter,
    exp.Create,
    exp.TruncateTable,
    exp.Command,
    exp.Transaction,
    exp.Commit,
    exp.Rollback,
    exp.Merge,
    exp.Set,
    exp.Into,
    exp.Copy,
)

# Extra node types that exist in newer/specific sqlglot versions
for _optional_node in ("Grant", "Revoke", "LoadData", "Pragma"):
    _cls = getattr(exp, _optional_node, None)
    if _cls is not None:
        FORBIDDEN_AST_NODES = (*FORBIDDEN_AST_NODES, _cls)

ALLOWED_ROOT_NODES: tuple[type[exp.Expression], ...] = (
    exp.Select,
    exp.Union,
    exp.Intersect,
    exp.Except,
)

DEFAULT_BLOCKED_TABLES: frozenset[str] = frozenset(
    {
        "pg_shadow",
        "pg_authid",
        "pg_roles",
        "pg_user",
        "pg_stat_activity",
        "pg_hba_file_rules",
        "pg_file_settings",
    }
)

# Dangerous DB functions (DoS sleep, file read/write, remote SSRF/dblink, session kill)
DEFAULT_BLOCKED_FUNCTIONS: frozenset[str] = frozenset(
    {
        "pg_sleep",
        "pg_read_file",
        "pg_read_binary_file",
        "pg_ls_dir",
        "pg_stat_file",
        "pg_terminate_backend",
        "pg_cancel_backend",
        "lo_import",
        "lo_export",
        "dblink",
        "dblink_exec",
        "dblink_connect",
        "query_to_xml",
        "load_extension",
    }
)

_CODE_FENCE_RE = re.compile(r"^\s*```(?:sql)?\s*(.*?)\s*```\s*$", re.DOTALL | re.IGNORECASE)


def strip_sql_fences(raw_sql: str) -> str:
    """Remove optional Markdown ```sql ... ``` wrappers returned by LLMs."""
    match = _CODE_FENCE_RE.match(raw_sql.strip())
    return match.group(1).strip() if match else raw_sql.strip()


@dataclass(frozen=True)
class SQLGuardResult:
    is_safe: bool
    original_sql: str
    safe_sql: str | None
    reason: str | None = None
    violation_type: str | None = None
    limit_injected: bool = False
    limit_clamped: bool = False
    referenced_tables: list[str] = field(default_factory=list)


class SQLAstGuard:
    """Static SQL security gateway built on SQLGlot AST inspection.

    Defense layer 1 (before hitting PostgreSQL read-only role):
    - Rejects multi-statement SQL injection
    - Rejects any non-SELECT root or nested write/DDL/DCL statement (e.g. CTE DELETE)
    - Rejects access to sensitive system tables
    - Automatically injects LIMIT on unbounded queries and clamps oversized LIMITs
    """

    def __init__(
        self,
        default_limit: int = 200,
        max_limit: int = 1000,
        dialect: str = "postgres",
        blocked_tables: frozenset[str] = DEFAULT_BLOCKED_TABLES,
        blocked_functions: frozenset[str] = DEFAULT_BLOCKED_FUNCTIONS,
    ) -> None:
        self.default_limit = default_limit
        self.max_limit = max_limit
        self.dialect = dialect
        self.blocked_tables = blocked_tables
        self.blocked_functions = blocked_functions

    def validate_and_rewrite(
        self, raw_sql: str, target_dialect: str | None = None
    ) -> SQLGuardResult:
        cleaned = strip_sql_fences(raw_sql)
        if not cleaned:
            return SQLGuardResult(
                is_safe=False,
                original_sql=raw_sql,
                safe_sql=None,
                reason="SQL query is empty.",
                violation_type="empty_sql",
            )

        # 1. Parse into AST statements
        try:
            statements = [
                s for s in sqlglot.parse(cleaned, read=self.dialect) if s is not None
            ]
        except ParseError as exc:
            return SQLGuardResult(
                is_safe=False,
                original_sql=raw_sql,
                safe_sql=None,
                reason=f"SQL syntax parse error: {exc}",
                violation_type="syntax_error",
            )

        # 2. Enforce single-statement execution (blocks `; DROP TABLE ...` piggybacking)
        if len(statements) != 1:
            return SQLGuardResult(
                is_safe=False,
                original_sql=raw_sql,
                safe_sql=None,
                reason=f"Expected exactly 1 SQL statement, got {len(statements)}.",
                violation_type="multi_statement",
            )

        stmt = statements[0]

        # 3. Root statement must be a read-only query (SELECT / UNION / INTERSECT / EXCEPT)
        if not isinstance(stmt, ALLOWED_ROOT_NODES):
            return SQLGuardResult(
                is_safe=False,
                original_sql=raw_sql,
                safe_sql=None,
                reason=f"Blocked non-read-only root statement: {type(stmt).__name__}.",
                violation_type="write_or_ddl_operation",
            )

        # 4. Walk entire AST (catches write ops hidden inside CTEs/subqueries & dangerous functions)
        for node in stmt.walk():
            if isinstance(node, FORBIDDEN_AST_NODES):
                return SQLGuardResult(
                    is_safe=False,
                    original_sql=raw_sql,
                    safe_sql=None,
                    reason=f"Blocked forbidden AST operation: {type(node).__name__}.",
                    violation_type="write_or_ddl_operation",
                )
            if isinstance(node, (exp.Func, exp.Anonymous)):
                candidates = {
                    str(getattr(node, "name", "")).lower(),
                    str(node.sql_name()).lower() if hasattr(node, "sql_name") else "",
                }
                blocked_hit = candidates & self.blocked_functions
                if blocked_hit:
                    fn_name = next(iter(blocked_hit))
                    return SQLGuardResult(
                        is_safe=False,
                        original_sql=raw_sql,
                        safe_sql=None,
                        reason=f"Blocked dangerous SQL function: '{fn_name}'.",
                        violation_type="forbidden_function",
                    )

        # 4b. Strip comments before emitting safe SQL so hidden comment payloads never reach DB
        for node in stmt.walk():
            if getattr(node, "comments", None):
                node.comments = None

        # 5. Check referenced tables against sensitive system table denylist
        cte_names = {
            cte.alias_or_name.lower()
            for cte in stmt.find_all(exp.CTE)
            if cte.alias_or_name
        }
        referenced_tables: list[str] = []
        for tbl in stmt.find_all(exp.Table):
            name = tbl.name.lower()
            if not name or name in cte_names:
                continue
            if name in self.blocked_tables:
                return SQLGuardResult(
                    is_safe=False,
                    original_sql=raw_sql,
                    safe_sql=None,
                    reason=f"Blocked access to sensitive system table: '{name}'.",
                    violation_type="forbidden_table",
                )
            if name not in referenced_tables:
                referenced_tables.append(name)

        # 6. Enforce bounded result set: inject default LIMIT or clamp excessive LIMIT
        limit_injected = False
        limit_clamped = False
        existing_limit = stmt.args.get("limit")

        if existing_limit is None:
            stmt = stmt.limit(self.default_limit)
            limit_injected = True
        else:
            limit_expr = existing_limit.expression
            if isinstance(limit_expr, exp.Literal) and limit_expr.is_int:
                val = int(limit_expr.this)
                if val > self.max_limit:
                    stmt = stmt.limit(self.max_limit)
                    limit_clamped = True
            else:
                # Non-integer / dynamic LIMIT expression -> clamp conservatively
                stmt = stmt.limit(self.max_limit)
                limit_clamped = True

        out_dialect = target_dialect or self.dialect
        safe_sql = stmt.sql(dialect=out_dialect)
        return SQLGuardResult(
            is_safe=True,
            original_sql=raw_sql,
            safe_sql=safe_sql,
            limit_injected=limit_injected,
            limit_clamped=limit_clamped,
            referenced_tables=referenced_tables,
        )
