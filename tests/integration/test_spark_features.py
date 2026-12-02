"""Spark job against real Kafka + TimescaleDB. Needs Java 17+ and Docker."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any

import psycopg
import pytest

pytest.importorskip("pyspark")

from pyspark.sql import SparkSession

from infraguard.common.settings import Settings
from infraguard.simulator import FaultKind, Scenario, Simulator, build_leaf_spine
from infraguard.simulator.__main__ import publish_to_kafka
from infraguard.streaming.features_job import JobConfig, build_spark, start_queries

pytestmark = [pytest.mark.integration, pytest.mark.spark]

STEPS = 36  # 6 minutes at 10 s


@pytest.fixture(scope="module")
def spark() -> Iterator[SparkSession]:
    session = build_spark("infraguard-tests", master="local[2]")
    session.sparkContext.setLogLevel("ERROR")
    yield session
    session.stop()


def sim_events() -> list[Any]:
    scenarios = [
        Scenario(FaultKind.REBOOT, "host-01", 15, 17),
        Scenario(FaultKind.CRC_BURST, "leaf-02", 20, 26, component_id="Ethernet1"),
    ]
    return list(Simulator(build_leaf_spine(), scenarios=scenarios).events(STEPS))


def job_cfg(settings: Settings, tmp: Path, topic: str) -> JobConfig:
    return JobConfig(
        kafka_bootstrap=settings.kafka_bootstrap_servers,
        topic=topic,
        checkpoint_dir=str(tmp / "checkpoints"),
        parquet_dir=str(tmp / "parquet"),
        db_conninfo=settings.database_url,
        db_password="test",
    )


def run_to_completion(spark: SparkSession, cfg: JobConfig) -> None:
    for q in start_queries(spark, cfg, available_now=True):
        q.awaitTermination(300)
        assert q.exception() is None, q.exception()


def scalar(conn: psycopg.Connection[Any], sql: str) -> Any:
    row = conn.execute(sql).fetchone()
    assert row is not None
    return row[0]


@pytest.fixture
def clean(conn: psycopg.Connection[Any]) -> psycopg.Connection[Any]:
    conn.execute("TRUNCATE features, metrics_1m")
    return conn


def test_features_rollups_and_parquet(
    spark: SparkSession, migrated: Settings, clean: psycopg.Connection[Any], tmp_path: Path
) -> None:
    topic = f"raw-{uuid.uuid4().hex[:8]}"
    events = sim_events()
    publish_to_kafka(events, migrated.kafka_bootstrap_servers, topic)
    cfg = job_cfg(migrated, tmp_path, topic)

    run_to_completion(spark, cfg)

    conn = clean
    assert scalar(conn, "SELECT count(*) FROM features") == len(events)
    assert scalar(conn, "SELECT count(DISTINCT feature_id) FROM features") == len(events)
    # Counters never produce negative rates; the reboot is flagged instead.
    assert (
        scalar(
            conn,
            "SELECT count(*) FROM features "
            "WHERE value < 0 AND metric_name LIKE 'interface_%octets'",
        )
        == 0
    )
    assert (
        scalar(
            conn,
            "SELECT count(*) FROM features WHERE device_id = 'host-01' "
            "AND metric_name = 'interface_in_octets' AND 'counter_reset' = ANY(flags)",
        )
        == 1
    )
    # The CRC burst shows up as a large positive z-score on leaf-02 Ethernet1.
    assert (
        scalar(
            conn,
            "SELECT max(zscore) FROM features WHERE device_id = 'leaf-02' "
            "AND component_id = 'Ethernet1' AND metric_name = 'interface_crc_errors'",
        )
        > 5
    )

    # Rollups: only windows closed by the watermark (2 min) are written, each complete.
    max_t = max(e.event_time for e in events)
    buckets = conn.execute("SELECT DISTINCT bucket FROM metrics_1m ORDER BY bucket").fetchall()
    assert buckets
    assert all(b[0] + timedelta(minutes=1) <= max_t - timedelta(minutes=2) for b in buckets)
    assert (
        scalar(
            conn,
            "SELECT min(samples) FROM metrics_1m "
            "WHERE device_id = 'spine-01' AND metric_name = 'cpu_utilization'",
        )
        == 6
    )

    assert spark.read.parquet(cfg.parquet_dir).count() == len(events)


def test_restart_resumes_state_without_duplicates(
    spark: SparkSession, migrated: Settings, clean: psycopg.Connection[Any], tmp_path: Path
) -> None:
    topic = f"raw-{uuid.uuid4().hex[:8]}"
    events = sim_events()
    half = len(events) // 2
    cfg = job_cfg(migrated, tmp_path, topic)
    conn = clean

    publish_to_kafka(events[:half], migrated.kafka_bootstrap_servers, topic)
    run_to_completion(spark, cfg)  # first run, then the job "stops"
    publish_to_kafka(events[half:], migrated.kafka_bootstrap_servers, topic)
    run_to_completion(spark, cfg)  # restart from the same checkpoints
    run_to_completion(spark, cfg)  # restart with no new data: nothing changes

    assert scalar(conn, "SELECT count(*) FROM features") == len(events)
    counter_series = len(
        {
            (e.device_id, e.component_id, e.metric_name)
            for e in events
            if e.metric_type.value == "counter"
        }
    )
    # State survived the restart: only each counter's very first sample lacks a rate.
    assert (
        scalar(conn, "SELECT count(*) FROM features WHERE 'first_sample' = ANY(flags)")
        == counter_series
    )


def test_late_event_is_dropped_not_double_counted(
    spark: SparkSession, migrated: Settings, clean: psycopg.Connection[Any], tmp_path: Path
) -> None:
    topic = f"raw-{uuid.uuid4().hex[:8]}"
    events = sim_events()
    cfg = job_cfg(migrated, tmp_path, topic)
    conn = clean
    publish_to_kafka(events, migrated.kafka_bootstrap_servers, topic)
    run_to_completion(spark, cfg)
    before_features = scalar(conn, "SELECT count(*) FROM features")
    before_rollup = scalar(conn, "SELECT sum(samples) FROM metrics_1m")

    # Re-send an early event with a corrected value: same identity, now far behind the watermark.
    early = events[0].model_copy(update={"value": 99.0})
    publish_to_kafka([early], migrated.kafka_bootstrap_servers, topic)
    run_to_completion(spark, cfg)

    assert scalar(conn, "SELECT count(*) FROM features") == before_features
    assert scalar(conn, "SELECT sum(samples) FROM metrics_1m") == before_rollup
