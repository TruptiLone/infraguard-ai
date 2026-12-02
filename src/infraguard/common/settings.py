"""Twelve-factor settings: every value comes from the environment.

Each service reads its configuration once at start-up through ``get_settings()``.
Defaults are safe for local Docker Compose development only; no secret has a default.
"""

from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Process-wide configuration, read from ``INFRAGUARD_*`` environment variables."""

    model_config = SettingsConfigDict(env_prefix="INFRAGUARD_", env_file=".env", extra="ignore")

    environment: str = Field(default="local", description="local | ci | staging | prod")
    log_level: str = Field(default="INFO")
    kafka_bootstrap_servers: str = Field(default="localhost:9092")
    database_url: str = Field(
        default="postgresql://infraguard@localhost:5432/infraguard",
        description="Password is supplied separately via INFRAGUARD_DATABASE_PASSWORD.",
    )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return the cached settings object (one per process)."""
    return Settings()
