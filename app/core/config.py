from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import Field, computed_field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Application (fixed port 8002)
    app_name: str = "Text2SQL Sandbox Analytics Agent"
    app_env: str = "development"
    app_host: str = "0.0.0.0"
    app_port: int = Field(default=8002)
    log_level: str = "INFO"

    # PostgreSQL (fixed port 5432)
    postgres_host: str = "localhost"
    postgres_port: int = Field(default=5432)
    postgres_db: str = "analytics_bi"
    postgres_user: str = "analytics_admin"
    postgres_password: str = "analytics_admin_pwd"

    # Dedicated Read-Only PostgreSQL Account
    postgres_ro_user: str = "text2sql_readonly"
    postgres_ro_password: str = "text2sql_ro_pwd"

    # Optional explicit URL overrides (e.g., sqlite+aiosqlite:///... for local tests)
    admin_database_url_override: str | None = Field(
        default=None, alias="ADMIN_DATABASE_URL"
    )
    readonly_database_url_override: str | None = Field(
        default=None, alias="READONLY_DATABASE_URL"
    )

    # Redis (fixed db1)
    redis_url: str = Field(default="redis://localhost:6379/1")

    # SQL Execution Guardrails
    sql_statement_timeout_ms: int = Field(default=10000, ge=500, le=60000)
    sql_default_limit: int = Field(default=200, ge=1, le=5000)
    sql_max_limit: int = Field(default=1000, ge=1, le=10000)
    sql_max_retries: int = Field(default=3, ge=0, le=5)

    # Optional OpenAI-compatible / vLLM SQL generation endpoint
    llm_api_base_url: str | None = Field(default=None, alias="LLM_API_BASE_URL")
    llm_api_key: str | None = Field(default=None, alias="LLM_API_KEY")
    llm_model: str = Field(default="Qwen2.5-Coder-7B-Instruct", alias="LLM_MODEL")

    @computed_field
    @property
    def admin_database_url(self) -> str:
        if self.admin_database_url_override:
            return self.admin_database_url_override
        return (
            f"postgresql+asyncpg://{self.postgres_user}:{self.postgres_password}"
            f"@{self.postgres_host}:{self.postgres_port}/{self.postgres_db}"
        )

    @computed_field
    @property
    def readonly_database_url(self) -> str:
        if self.readonly_database_url_override:
            return self.readonly_database_url_override
        return (
            f"postgresql+asyncpg://{self.postgres_ro_user}:{self.postgres_ro_password}"
            f"@{self.postgres_host}:{self.postgres_port}/{self.postgres_db}"
        )

    @property
    def project_root(self) -> Path:
        return Path(__file__).resolve().parent.parent.parent


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
