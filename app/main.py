from __future__ import annotations

from contextlib import asynccontextmanager
from typing import AsyncIterator

from fastapi import FastAPI

from app.api.routes.health import router as health_router
from app.api.routes.query import router as query_router
from app.api.routes.schema import router as schema_router
from app.core.config import Settings, get_settings
from app.db.session import DatabaseManager


def create_app(
    settings: Settings | None = None,
    db_manager: DatabaseManager | None = None,
) -> FastAPI:
    app_settings = settings or get_settings()
    owns_db = db_manager is None
    manager = db_manager or DatabaseManager(app_settings)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        yield
        if owns_db:
            await app.state.db_manager.close()

    app = FastAPI(
        title=app_settings.app_name,
        version="0.1.0",
        lifespan=lifespan,
    )
    app.state.settings = app_settings
    app.state.db_manager = manager

    app.include_router(health_router)
    app.include_router(schema_router)
    app.include_router(query_router)
    return app


app = create_app()
