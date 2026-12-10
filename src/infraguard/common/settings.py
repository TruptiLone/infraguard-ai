"""Twelve-factor settings: every value comes from the environment.

Each service reads its configuration once at start-up through ``get_settings()``.
Defaults are safe for local Docker Compose development only; no secret has a real default.
"""

from functools import lru_cache
from typing import Literal

from pydantic import BaseModel, Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class ApiKeyConfig(BaseModel):
    """One API client. Only the SHA-256 of the key is configured, never the key itself."""

    name: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{0,62}$")
    hash: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    scopes: frozenset[str] = frozenset({"read"})


class Settings(BaseSettings):
    """Process-wide configuration, read from ``INFRAGUARD_*`` environment variables."""

    model_config = SettingsConfigDict(env_prefix="INFRAGUARD_", env_file=".env", extra="ignore")

    environment: str = Field(default="local", description="local | ci | staging | prod")
    log_level: str = Field(default="INFO")

    kafka_bootstrap_servers: str = Field(default="localhost:9092")
    kafka_security_protocol: Literal["PLAINTEXT", "SSL", "SASL_SSL"] = Field(
        default="PLAINTEXT",
        description="PLAINTEXT for tests only; deployments use SASL_SSL (ADR-019)",
    )
    kafka_sasl_mechanism: Literal["SCRAM-SHA-512", "SCRAM-SHA-256", "PLAIN"] = "SCRAM-SHA-512"
    kafka_username: str | None = None
    kafka_password: SecretStr = Field(default=SecretStr(""))
    kafka_ca_file: str | None = Field(
        default=None, description="PEM CA bundle that signed the broker certificate"
    )
    topic_telemetry_raw: str = Field(default="fleet.telemetry.raw")
    topic_invalid: str = Field(default="fleet.events.invalid")
    ingest_group_id: str = Field(default="infraguard-ingest")
    ingest_batch_size: int = Field(default=500, ge=1, le=10_000)

    database_url: str = Field(
        default="postgresql://infraguard@localhost:5432/infraguard",
        description="libpq URL without the password.",
    )
    database_password: SecretStr = Field(default=SecretStr(""))

    metrics_port: int = Field(default=9108, description="Prometheus /metrics port (workers)")

    health_interval_s: float = Field(default=10.0, gt=0)
    health_heartbeat_timeout_s: int = Field(default=60, ge=1)
    health_window_s: int = Field(default=120, ge=1)
    health_lookback_s: int = Field(default=900, ge=1)
    health_recovery_evaluations: int = Field(default=3, ge=1)
    health_clock: Literal["wall", "data"] = Field(
        default="wall", description="'data' judges freshness against the newest event (replays)"
    )

    correlation_interval_s: float = Field(default=10.0, gt=0)
    correlation_window_s: int = Field(default=120, ge=1)
    correlation_resolve_after_s: int = Field(default=600, ge=1)
    correlation_horizon_hours: int = Field(
        default=24, ge=1, description="How far back alerts are re-correlated each cycle"
    )
    inventory_path: str | None = Field(
        default=None, description="Topology JSON; unset = the simulator's leaf-spine lab"
    )
    temporal_address: str | None = Field(
        default=None, description="host:port of Temporal; unset = no incident workflows"
    )
    temporal_namespace: str = Field(default="default")
    temporal_task_queue: str = Field(default="infraguard-incidents")

    gnmi_targets_path: str = Field(
        default="lab/targets.json", description="Devices to stream from and to snapshot"
    )
    gnmi_sample_interval_s: float = Field(default=10.0, gt=0)
    gnmi_stale_after_s: float | None = Field(
        default=None, description="Unset = three sample intervals"
    )
    gnmi_status_flush_s: float = Field(default=10.0, gt=0)
    security_interval_s: float = Field(default=300.0, gt=0)
    security_stale_after_s: float = Field(default=90.0, gt=0)

    api_keys: list[ApiKeyConfig] = Field(
        default_factory=list,
        description="JSON list of {name, hash, scopes}; empty = every /api/v1 request is refused",
    )
    api_max_range_hours: int = Field(default=24, ge=1)
    api_max_limit: int = Field(default=5_000, ge=1)

    # M11 agents (ADR-021/022). They read InfraGuard through its own API with a read-only key.
    agent_api_url: str = Field(default="http://localhost:8000")
    agent_api_key: SecretStr = Field(
        default=SecretStr(""), description="InfraGuard API key with the read scope only"
    )
    agent_model: str = Field(default="claude-opus-5-5")
    agent_effort: Literal["low", "medium", "high", "xhigh", "max"] = "medium"
    agent_max_turns: int = Field(default=8, ge=1, le=50)
    agent_max_tool_calls: int = Field(default=12, ge=1, le=100)
    agent_token_budget: int = Field(
        default=60_000, ge=1_000, description="Input + output tokens one agent may use per run"
    )
    incident_responder: Literal["rules", "agents"] = Field(
        default="rules",
        description="Which workflow new incidents start: M7 rules or the M11 agent crew",
    )

    @model_validator(mode="after")
    def _check_kafka_security(self) -> "Settings":
        if self.kafka_security_protocol == "SASL_SSL" and not (
            self.kafka_username and self.kafka_password.get_secret_value()
        ):
            raise ValueError("SASL_SSL needs INFRAGUARD_KAFKA_USERNAME and _PASSWORD")
        names = [k.name for k in self.api_keys]
        if len(names) != len(set(names)):
            raise ValueError("duplicate API key name")
        return self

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
