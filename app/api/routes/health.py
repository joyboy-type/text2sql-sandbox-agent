from __future__ import annotations

from fastapi import APIRouter, Request
from pydantic import BaseModel

router = APIRouter(tags=["health"])


class HealthResponse(BaseModel):
    status: str
    app_name: str
    app_port: int
    postgres_port: int
    redis_url: str
    readonly_db_ok: bool


@router.get("/health", response_model=HealthResponse)
async def health_check(request: Request) -> HealthResponse:
    settings = request.app.state.settings
    db_manager = request.app.state.db_manager
    readonly_ok = await db_manager.ping_readonly()
    return HealthResponse(
        status="ok" if readonly_ok else "degraded",
        app_name=settings.app_name,
        app_port=settings.app_port,
        postgres_port=settings.postgres_port,
        redis_url=settings.redis_url,
        readonly_db_ok=readonly_ok,
    )
