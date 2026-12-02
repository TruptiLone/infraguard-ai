"""Twelve-factor settings: every value comes from the environment.

Each service reads its configuration once at start-up through ``get_settings()``.
Defaults are safe for local Docker Compose development only; no secret has a real default.
"""

from functools import lru_cache

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Process-wide configuration, read from ``INFRAGUARD_*`` environment variables."""

    model_config = SettingsConfigDict(env_prefix="INFRAGUARD_", env_file=".env", extra="ignore")

    environment: str = Field(default="local", description="local | ci | staging | prod")
    log_level: str = Field(default="INFO")

    kafka_bootstrap_servers: str = Field(default="localhost:9092")
    topic_telemetry_raw: str = Field(default="fleet.telemetry.raw")
    topic_invalid: str = Field(default="fleet.events.invalid")
    ingest_group_id: str = Field(default="infraguard-ingest")
    ingest_batch_size: int = Field(default=500, ge=1, le=10_000)

    database_url: str = Field(
        default="postgresql://infraguard@localhost:5432/infraguard",
        description="libpq URL without the password.",
    )
    database_password: SecretStr = Field(default=SecretStr(""))

    api_max_range_hours: int = Field(default=24, ge=1)
    api_max_limit: int = Field(default=5_000, ge=1)

    def sqlalchemy_url(self) -> str:
        """URL for Alembic (SQLAlchemy + psycopg 3 driver)."""
        from sqlalchemy.engine import make_url

        url = make_url(self.database_url).set(drivername="postgresql+psycopg")
        if self.database_password.get_secret_value():
            url = url.set(password=self.database_password.get_secret_value())
        return url.render_as_string(hide_password=False)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return the cached settings object (one per process)."""
    return Settings()
