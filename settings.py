"""Central configuration. Every value can be overridden with a GUARDED_ environment variable."""

from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="GUARDED_", env_file=".env", extra="ignore")

    # SQLite by default. For PostgreSQL install the "postgres" extra and set
    # GUARDED_DATABASE_URL=postgresql+psycopg://user:password@host:5432/dbname
    database_url: str = "sqlite:///./data/guarded.db"
    export_dir: Path = Path("data/exports")

    host: str = "127.0.0.1"
    port: int = 8000
    cors_origins: list[str] = ["http://localhost:3000"]
    allowed_hosts: list[str] = ["localhost", "127.0.0.1", "testserver"]

    # Money is always handled as integer cents to avoid floating point errors.
    refund_hard_cap_cents: int = Field(default=50_000, gt=0)
    refund_daily_cap_cents: int = Field(default=80_000, gt=0)
    approval_ttl_seconds: int = Field(default=900, gt=0)


@lru_cache
def get_settings() -> Settings:
    return Settings()
