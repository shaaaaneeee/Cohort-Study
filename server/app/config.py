"""Settings, all from environment variables. Nothing here has a secret default."""

from functools import lru_cache
from typing import Annotated, Literal

from pydantic import AliasChoices, Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    host: str = "0.0.0.0"  # noqa: S104 - inside the app container, listen on all interfaces
    # A Databricks App must listen on the port the platform gives it.
    port: int = Field(8000, ge=1, le=65535,
                      validation_alias=AliasChoices("databricks_app_port", "port"))
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    log_format: Literal["json", "text"] = "json"
    # Origins allowed to call /mcp from a browser (the workspace URL, for Genie Code).
    cors_origins: Annotated[list[str], NoDecode] = Field(default_factory=list)
    # Optional bearer token for /mcp. Leave unset in a Databricks App (the platform signs callers in).
    mcp_token: SecretStr | None = None
    # The SQL warehouse: the app resource "sql-warehouse".
    databricks_warehouse_id: str | None = None
    db_statement_timeout_ms: int = Field(120_000, ge=1000)
    # Schemas (catalog.schema) the tools may create tables in. Nothing is written anywhere else.
    output_schemas: Annotated[list[str], NoDecode] = Field(default_factory=list)

    @field_validator("output_schemas", mode="before")
    @classmethod
    def _split_schemas(cls, value: object) -> object:
        if isinstance(value, str):
            return [s.strip() for s in value.split(",") if s.strip()]
        return value

    @field_validator("cors_origins", mode="before")
    @classmethod
    def _split(cls, value: object) -> object:
        if isinstance(value, str):
            return [o.strip().rstrip("/") for o in value.split(",") if o.strip()]
        return value

    @field_validator("databricks_warehouse_id", "mcp_token", mode="before")
    @classmethod
    def _blank_is_unset(cls, value: object) -> object:
        return None if value == "" else value


@lru_cache
def get_settings() -> Settings:
    return Settings()
