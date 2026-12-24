"""Central configuration. Every value can be overridden with a GUARDED_ environment variable.

A few deployment switches also accept their plain name, for example PUBLIC_DEMO_MODE,
ALLOWED_HOSTS and PLANNER_MODE, so a hosting dashboard can set them without the prefix.
"""

import json
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import AliasChoices, Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

LOCAL_HOSTS = ["localhost", "127.0.0.1", "testserver"]
CommaSeparated = Annotated[list[str], NoDecode]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="GUARDED_", env_file=".env", extra="ignore", populate_by_name=True
    )

    # SQLite by default. For PostgreSQL install the "postgres" extra and set
    # GUARDED_DATABASE_URL=postgresql+psycopg://user:password@host:5432/dbname
    database_url: str = "sqlite:///./data/guarded.db"
    export_dir: Path = Path("data/exports")

    host: str = "127.0.0.1"
    port: int = Field(
        default=8000, validation_alias=AliasChoices("GUARDED_PORT", "PORT"), ge=1, le=65535
    )
    cors_origins: list[str] = ["http://localhost:3000"]
    # Host headers the server accepts. The local default blocks DNS rebinding.
    allowed_hosts: CommaSeparated = Field(
        default=LOCAL_HOSTS,
        validation_alias=AliasChoices("GUARDED_ALLOWED_HOSTS", "ALLOWED_HOSTS"),
    )

    # Public sandbox: banner with synthetic-data notice, demo reset and rate limiting.
    public_demo_mode: bool = Field(
        default=False,
        validation_alias=AliasChoices("GUARDED_PUBLIC_DEMO_MODE", "PUBLIC_DEMO_MODE"),
    )
    # None means "on in public demo mode, off otherwise".
    demo_reset_enabled: bool | None = Field(
        default=None,
        validation_alias=AliasChoices("GUARDED_DEMO_RESET_ENABLED", "DEMO_RESET_ENABLED"),
    )
    # None means 120 requests per minute per IP in public demo mode, off otherwise. 0 disables.
    rate_limit_per_minute: int | None = Field(
        default=None,
        validation_alias=AliasChoices("GUARDED_RATE_LIMIT_PER_MINUTE", "RATE_LIMIT_PER_MINUTE"),
        ge=0,
    )

    # Planner: "rule" is deterministic and needs no key. "llm" needs OPENAI_API_KEY.
    planner_mode: Literal["rule", "llm"] = Field(
        default="rule", validation_alias=AliasChoices("GUARDED_PLANNER_MODE", "PLANNER_MODE")
    )
    openai_api_key: SecretStr | None = Field(
        default=None, validation_alias=AliasChoices("GUARDED_OPENAI_API_KEY", "OPENAI_API_KEY")
    )
    llm_base_url: str = Field(
        default="https://api.openai.com/v1",
        validation_alias=AliasChoices("GUARDED_LLM_BASE_URL", "LLM_BASE_URL", "OPENAI_BASE_URL"),
    )
    llm_model: str = Field(
        default="gpt-4o-mini", validation_alias=AliasChoices("GUARDED_LLM_MODEL", "LLM_MODEL")
    )
    llm_timeout_seconds: float = Field(default=20.0, gt=0, le=120)

    # Money is always handled as integer cents to avoid floating point errors.
    refund_hard_cap_cents: int = Field(default=50_000, gt=0)
    refund_daily_cap_cents: int = Field(default=80_000, gt=0)
    approval_ttl_seconds: int = Field(default=900, gt=0)

    @field_validator("allowed_hosts", "cors_origins", mode="before")
    @classmethod
    def _split_list(cls, value: Any) -> Any:
        """Accept a JSON list or a comma-separated string."""
        if isinstance(value, str):
            if value.strip().startswith("["):
                return json.loads(value)
            return [item.strip() for item in value.split(",") if item.strip()]
        return value

    @field_validator("demo_reset_enabled", "rate_limit_per_minute", "openai_api_key", mode="before")
    @classmethod
    def _blank_means_unset(cls, value: Any) -> Any:
        return None if isinstance(value, str) and not value.strip() else value

    @model_validator(mode="after")
    def _public_demo_defaults(self) -> "Settings":
        if not self.allowed_hosts:
            self.allowed_hosts = list(LOCAL_HOSTS)
        if self.public_demo_mode:
            if "allowed_hosts" not in self.model_fields_set or self.allowed_hosts == LOCAL_HOSTS:
                # A public host name is not known in advance. The console has no login and
                # serves only synthetic data, so accepting any Host header is acceptable here.
                self.allowed_hosts = ["*"]
            elif "*" not in self.allowed_hosts:
                # Keep the container health check, which calls 127.0.0.1, working.
                self.allowed_hosts = [*self.allowed_hosts, "localhost", "127.0.0.1"]
        return self

    @property
    def reset_enabled(self) -> bool:
        if self.demo_reset_enabled is None:
            return self.public_demo_mode
        return self.demo_reset_enabled

    @property
    def effective_rate_limit(self) -> int:
        if self.rate_limit_per_minute is None:
            return 120 if self.public_demo_mode else 0
        return self.rate_limit_per_minute


@lru_cache
def get_settings() -> Settings:
    return Settings()
