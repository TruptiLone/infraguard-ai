"""Real Kafka and TimescaleDB in containers (Testcontainers). Requires Docker."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from testcontainers.kafka import KafkaContainer
from testcontainers.postgres import PostgresContainer

from infraguard.common.settings import Settings
from tests.integration import API_KEY_ENTRY

pytestmark = pytest.mark.integration


@pytest.fixture(scope="session")
def kafka() -> Iterator[str]:
    with KafkaContainer("confluentinc/cp-kafka:7.7.1").with_kraft() as container:
        yield container.get_bootstrap_server()


@pytest.fixture(scope="session")
def pg() -> Iterator[PostgresContainer]:
    with PostgresContainer(
        "timescale/timescaledb:2.17.2-pg16",
        username="infraguard",
        password="test",
        dbname="infraguard",
        driver=None,
    ) as container:
        yield container


@pytest.fixture(scope="session")
def settings(kafka: str, pg: PostgresContainer) -> Settings:
    host, port = pg.get_container_host_ip(), pg.get_exposed_port(5432)
    return Settings(
        _env_file=None,
        kafka_bootstrap_servers=kafka,
        database_url=f"postgresql://infraguard@{host}:{port}/infraguard",
        database_password="test",  # type: ignore[arg-type]
        api_keys=[API_KEY_ENTRY],  # type: ignore[list-item]
    )


@pytest.fixture(scope="session")
def migrated(settings: Settings) -> Settings:
    cfg = Config("alembic.ini")
    cfg.attributes["url"] = settings.sqlalchemy_url()
    command.upgrade(cfg, "head")
    return settings


@pytest.fixture
def conn(migrated: Settings) -> Iterator[psycopg.Connection[Any]]:
    with psycopg.connect(migrated.database_url, password="test", autocommit=True) as c:
        c.execute(
            "TRUNCATE metrics, devices, device_health, device_health_transitions, "
            "anomaly_scores, incidents, incident_alerts, incident_actions, gnmi_targets, "
            "config_snapshots, config_baselines, security_findings"
        )
        yield c
