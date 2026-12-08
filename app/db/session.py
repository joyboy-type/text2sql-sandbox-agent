from __future__ import annotations

import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sqlalchemy import event, inspect, text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from app.core.config import Settings, get_settings


@dataclass(frozen=True)
class QueryExecutionResult:
    columns: list[str]
    rows: list[dict[str, Any]]
    row_count: int
    elapsed_ms: float


def _configure_readonly_sqlite(engine: AsyncEngine) -> None:
    """Enforce engine-level read-only mode on SQLite connections."""

    @event.listens_for(engine.sync_engine, "connect")
    def _set_sqlite_readonly(dbapi_connection: Any, _connection_record: Any) -> None:
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys = ON;")
        cursor.execute("PRAGMA query_only = ON;")
        cursor.close()


class DatabaseManager:
    """Manages separate admin and strictly read-only async SQLAlchemy engines."""

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()
        self._admin_engine: AsyncEngine | None = None
        self._readonly_engine: AsyncEngine | None = None

    @property
    def admin_engine(self) -> AsyncEngine:
        if self._admin_engine is None:
            self._admin_engine = create_async_engine(
                self.settings.admin_database_url,
                pool_pre_ping=True,
            )
        return self._admin_engine

    @property
    def readonly_engine(self) -> AsyncEngine:
        if self._readonly_engine is None:
            url = self.settings.readonly_database_url
            connect_args: dict[str, Any] = {}
            if url.startswith("postgresql+asyncpg://"):
                connect_args["server_settings"] = {
                    "default_transaction_read_only": "on",
                    "statement_timeout": str(self.settings.sql_statement_timeout_ms),
                }
            engine = create_async_engine(
                url,
                pool_pre_ping=True,
                connect_args=connect_args,
            )
            if url.startswith("sqlite"):
                _configure_readonly_sqlite(engine)
            self._readonly_engine = engine
        return self._readonly_engine

    async def ping_readonly(self) -> bool:
        try:
            async with self.readonly_engine.connect() as conn:
                await conn.execute(text("SELECT 1"))
            return True
        except Exception:
            return False

    async def execute_readonly(self, sql: str) -> QueryExecutionResult:
        """Execute a SQL statement strictly via the read-only engine."""
        t0 = time.perf_counter()
        async with self.readonly_engine.connect() as conn:
            result = await conn.execute(text(sql))
            columns = list(result.keys())
            raw_rows = result.fetchall()
        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        rows = [dict(zip(columns, row)) for row in raw_rows]
        return QueryExecutionResult(
            columns=columns,
            rows=rows,
            row_count=len(rows),
            elapsed_ms=elapsed_ms,
        )

    async def list_tables(self) -> list[str]:
        """Return sorted list of table names accessible by the read-only role."""
        async with self.readonly_engine.connect() as conn:
            tables = await conn.run_sync(
                lambda sync_conn: inspect(sync_conn).get_table_names()
            )
        return sorted(tables)

    async def get_table_schema(self, table_name: str) -> dict[str, Any]:
        """Inspect columns, primary keys, and foreign keys for a table."""
        async with self.readonly_engine.connect() as conn:
            def _inspect(sync_conn: Any) -> dict[str, Any]:
                insp = inspect(sync_conn)
                cols = [
                    {
                        "name": c["name"],
                        "type": str(c["type"]),
                        "nullable": bool(c.get("nullable", True)),
                    }
                    for c in insp.get_columns(table_name)
                ]
                pk = insp.get_pk_constraint(table_name).get("constrained_columns", [])
                fks = [
                    {
                        "columns": fk.get("constrained_columns", []),
                        "referred_table": fk.get("referred_table"),
                        "referred_columns": fk.get("referred_columns", []),
                    }
                    for fk in insp.get_foreign_keys(table_name)
                ]
                return {
                    "table_name": table_name,
                    "columns": cols,
                    "primary_key": pk,
                    "foreign_keys": fks,
                }

            return await conn.run_sync(_inspect)

    async def seed_from_sql_file(self, sql_path: Path) -> None:
        """Execute a multi-statement SQL init script using the admin engine."""
        sql_text = sql_path.read_text(encoding="utf-8")
        # Split statements cleanly for SQLite / asyncpg compatibility
        statements = [
            stmt.strip()
            for stmt in sql_text.split(";")
            if stmt.strip() and not all(
                line.strip().startswith("--") or not line.strip()
                for line in stmt.strip().splitlines()
            )
        ]
        async with self.admin_engine.begin() as conn:
            for stmt in statements:
                await conn.execute(text(stmt))

    async def close(self) -> None:
        if self._readonly_engine is not None:
            await self._readonly_engine.dispose()
            self._readonly_engine = None
        if self._admin_engine is not None:
            await self._admin_engine.dispose()
            self._admin_engine = None
