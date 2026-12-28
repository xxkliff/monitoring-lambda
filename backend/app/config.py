from functools import lru_cache
import os
from pathlib import Path

from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    app_name: str = "MAI-Agent Backend"
    app_env: str = "development"
    database_url: str = Field(
        default="postgresql+psycopg://mai_agent:***@localhost:5432/mai_backend"
    )
    acp_transport: str = "stdio"
    hermes_command: str = "hermes-acp"
    hermes_cwd: str = "."
    acp_startup_timeout_seconds: int = 60
    acp_prompt_timeout_seconds: int = 600
    token_request_limit: int = Field(default=100_000, ge=1)
    token_window_limit: int = Field(default=300_000, ge=1)
    token_session_limit: int = Field(default=1_000_000, ge=1)
    token_window_seconds: int = Field(default=60, ge=1)
    hermes_max_processes: int = Field(default=8, ge=1)
    hermes_idle_timeout_seconds: int = Field(default=900, ge=1)
    db_pool_size: int = Field(default=20, ge=1)
    db_max_overflow: int = Field(default=20, ge=0)
    db_pool_timeout: int = Field(default=10, ge=1)
    db_pool_recycle: int = Field(default=1800, ge=60)
    llm_base_url: str | None = Field(
        default=None, validation_alias=AliasChoices("LLM_BASE_URL", "QWEN_BASE_URL")
    )
    llm_api_key: str | None = Field(
        default=None, validation_alias=AliasChoices("LLM_API_KEY", "QWEN_API_KEY")
    )
    document_model: str | None = Field(
        default=None, validation_alias=AliasChoices("DOCUMENT_MODEL", "QWEN_MODEL")
    )
    ai_api_ca_bundle: str | None = None
    embedding_base_url: str | None = None
    embedding_api_key: str | None = None
    embedding_model: str = "bge-m3"
    max_upload_size_bytes: int = 10 * 1024 * 1024
    max_image_size_bytes: int = 10 * 1024 * 1024
    embedding_dimensions: int = 1024
    official_source_domains: str = "mai.ru,priem.mai.ru"
    official_source_root_urls: str = "https://mai.ru,https://priem.mai.ru"
    telegram_bot_token: str | None = None
    telegram_polling_timeout_seconds: int = 10
    # Data architecture: three independent databases on the same Postgres
    # server. The Backend service DB (database_url above) stores only
    # operational data (agent_sessions, telegram_checkpoints). The agent's
    # own database (applicants, applications, ege_scores, ratings,
    # knowledge_*) is reachable through the read_admissions MCP tool, and the
    # synthetic ФИС ГИА database (EGE results source) through the ФИС MCP
    # tools. The names below are swapped into the database_url path.
    own_db_name: str = "mai_agent"
    fis_db_name: str = "mai_fis_gia"

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")


@lru_cache
def get_settings() -> Settings:
    settings = Settings()
    if path := os.environ.get("LLM_API_KEY_FILE"):
        settings.llm_api_key = Path(path).read_text().strip()
        if not settings.llm_api_key:
            raise RuntimeError("Missing model credential")
    return settings
